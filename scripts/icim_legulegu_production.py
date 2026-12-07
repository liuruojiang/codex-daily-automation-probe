from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import date, datetime, time
from pathlib import Path
import subprocess
import sys

from ic_im_daily_valuation import BEIJING, ENV, SOURCE_URLS, validate_snapshot
from poe_ic_im_mainline_v1_4_bot import (
    _is_exchange_trading_day,
    _latest_completed_exchange_day,
    _require_official_exchange_calendar,
)

REPOSITORY = "liuruojiang/codex-daily-automation-probe"
SECRET_ENDPOINT = f"repos/{REPOSITORY}/actions/secrets"
WRITE_GATE = "ICIM_LEGULEGU_CLOUD_WRITE_ENABLED"
RECEIPT = "legulegu-publication.json"


def publication_window(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, time(19, 30), BEIJING), datetime.combine(day, time(19, 50), BEIJING)


def require_slot(day: date, mode: str, now: datetime) -> None:
    if now.date() != day:
        raise ValueError("Requested day is not the current Beijing date")
    release, cutoff = publication_window(day)
    if mode == "scheduled" and not release <= now < cutoff:
        raise ValueError("Scheduled acquisition is outside 19:30–19:50 Beijing time")


def completed_session(day: date, now: datetime) -> bool:
    _require_official_exchange_calendar(day, "Hosted Legulegu valuation")
    if not _is_exchange_trading_day(day):
        return False
    if _latest_completed_exchange_day(now) != day:
        raise ValueError("Requested trading session has not completed")
    return True


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp is missing its timezone")
    return parsed.astimezone(BEIJING)


def read_secret_timestamp(name: str) -> str:
    result = subprocess.run(
        ["gh", "api", f"{SECRET_ENDPOINT}/{name}"], capture_output=True, check=False, timeout=10
    )
    if result.returncode:
        if name == WRITE_GATE:
            raise RuntimeError("Live cloud write gate is disabled or unreadable")
        raise RuntimeError("Cloud publisher cannot read repository Secret metadata")
    metadata = json.loads(result.stdout)
    timestamp = metadata.get("updated_at")
    if metadata.get("name") != name or not isinstance(timestamp, str) or not timestamp:
        raise RuntimeError("Repository Secret metadata did not identify the expected Secret")
    parse_timestamp(timestamp)
    return timestamp


def prepare_snapshot(scratch: Path, day: date, mode: str, now: datetime) -> dict:
    evidence = (scratch / "observations.json").read_bytes()
    rendered = json.loads(evidence)
    if rendered.get("valuation_date") != day.isoformat():
        raise ValueError("Hosted observation date differs from the requested day")
    start = parse_timestamp(rendered["browser_started_at"])
    finish = parse_timestamp(rendered["browser_finished_at"])
    if start.date() != day or finish.date() != day or not start <= finish <= now:
        raise ValueError("Invalid hosted observation timestamps")
    if mode == "scheduled":
        require_slot(day, mode, start)
        require_slot(day, mode, finish)
    # The hosted producer and formal consumer use the same v1.4 calendar and
    # the same minimal snapshot schema.
    return validate_snapshot({
        "schema_version": 1,
        "valuation_date": day.isoformat(),
        "indices": rendered["indices"],
        "source_urls": SOURCE_URLS,
        "fetched_at": now.isoformat(),
        "evidence_sha256": hashlib.sha256(evidence).hexdigest(),
    })


def match_reference(snapshot: dict, mode: str) -> str | None:
    raw = os.environ.get("REFERENCE_SNAPSHOT", "")
    try:
        reference = validate_snapshot(json.loads(raw)) if raw else None
    except (KeyError, ValueError, TypeError):
        raise ValueError("Formal reference snapshot failed schema validation") from None
    if reference and reference["valuation_date"] > snapshot["valuation_date"]:
        raise ValueError("Formal Secret contains a future date")
    if not reference or reference["valuation_date"] != snapshot["valuation_date"]:
        if mode == "preflight":
            raise ValueError("Preflight requires the matching day's formal snapshot")
        return None
    if reference["indices"] != snapshot["indices"]:
        raise ValueError("Same-day hosted and formal snapshot differ")
    print("All four values match the existing formal snapshot")
    return raw


def require_publisher() -> str:
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if not run_id.isascii() or not run_id.isdecimal() or int(run_id) < 1 or not os.environ.get("GH_TOKEN"):
        raise ValueError("Expected authorized hosted publisher identity")
    return run_id


def put_secret(name: str, raw: str, timeout: float) -> None:
    result = subprocess.run(
        ["gh", "secret", "set", name, "--repo", REPOSITORY],
        input=raw, encoding="utf-8", capture_output=True, check=False, timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError("GitHub Secret upload unconfirmed; inspect before any retry")


def publish(snapshot: dict, reference: str | None, day: date, scratch: Path) -> None:
    run_id = require_publisher()
    previous = read_secret_timestamp(ENV)
    run_created_at = parse_timestamp(os.environ["RUN_CREATED_AT"])
    if parse_timestamp(previous) >= run_created_at:
        raise RuntimeError("Formal Secret changed at or after run creation; inspect before writing")
    # The startup variable is buffered by GitHub. Read a live stop gate just
    # before submission and drain existing runs before resuming a second writer.
    read_secret_timestamp(WRITE_GATE)
    release, cutoff = publication_window(day)
    now = datetime.now(BEIJING)
    require_slot(day, "scheduled", now)
    if reference is None:
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        budget = (cutoff - now).total_seconds()
        if budget < 5:
            raise RuntimeError("Insufficient time to submit the formal snapshot before cutoff")
        put_secret(ENV, raw, min(25, budget))
        observed = read_secret_timestamp(ENV)
        updated = parse_timestamp(observed)
        if (not release <= updated < cutoff or updated <= parse_timestamp(previous)
                or updated < now.replace(microsecond=0)):
            raise RuntimeError("Formal upload timestamp is stale, unconfirmed or outside the publication window")
        disposition = "submitted"
    else:
        raw = reference
        observed = previous
        disposition = "matched_existing"
    receipt = {
        "schema_version": 1,
        "run_id": int(run_id),
        "valuation_date": day.isoformat(),
        "snapshot_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "remote_updated_at": observed,
        "disposition": disposition,
    }
    with (scratch / RECEIPT).open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, sort_keys=True)
    print(f"Formal snapshot {disposition} for {day}; independent content readback pending")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["gate", "preflight", "publish", "permission"])
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--mode", required=True, choices=["scheduled", "preflight", "permission"])
    parser.add_argument("--scratch", required=True, type=Path)
    args = parser.parse_args()
    now = datetime.now(BEIJING)
    require_slot(args.date, args.mode, now)
    is_session = completed_session(args.date, now)
    if args.stage == "gate":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"is_session={str(is_session).lower()}", file=output)
        print(f"Formal IC/IM calendar gate: {args.date}, trading_day={is_session}")
        if args.mode == "scheduled" and not is_session:
            with (args.scratch / RECEIPT).open("x", encoding="utf-8") as stream:
                json.dump({"schema_version": 1, "run_id": int(os.environ["GITHUB_RUN_ID"]),
                           "valuation_date": args.date.isoformat(), "disposition": "market_closed"}, stream)
        return
    if not is_session:
        raise ValueError("The date is not a completed IC/IM trading session")
    if args.stage == "permission" and args.mode == "permission":
        run_id = require_publisher()
        read_secret_timestamp(WRITE_GATE)
        read_secret_timestamp(ENV)
        probe_name = f"ICIM_LEGULEGU_PUBLISH_PROBE_{run_id}"
        put_secret(probe_name, "cloud-publisher-permission-check", 25)
        read_secret_timestamp(probe_name)
        subprocess.run(
            ["gh", "secret", "delete", probe_name, "--repo", REPOSITORY],
            capture_output=True, check=True, timeout=15,
        )
        print("Cloud publisher Secrets write verified using a separate probe")
        return
    if (args.stage, args.mode) not in {("preflight", "preflight"), ("publish", "scheduled")}:
        raise ValueError("Incompatible production stage and mode")
    snapshot = prepare_snapshot(args.scratch, args.date, args.mode, now)
    reference = match_reference(snapshot, args.mode)
    if args.stage == "publish":
        publish(snapshot, reference, args.date, args.scratch)
    else:
        print(f"Validated formal snapshot schema for {args.date}; no upload")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if isinstance(error, subprocess.SubprocessError):
            sys.exit("Hosted publication subprocess failed or timed out; inspect before any retry")
        sys.exit(str(error))
