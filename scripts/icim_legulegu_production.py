from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, time
from pathlib import Path

import ic_im_daily_valuation as valuation
from ic_im_daily_valuation import BEIJING, ENV, SOURCE_URLS, validate_snapshot
from poe_ic_im_mainline_v1_3_bot import (
    _is_exchange_trading_day,
    _latest_completed_exchange_day,
    _require_official_exchange_calendar,
)

REPOSITORY = "liuruojiang/codex-daily-automation-probe"
SECRET_ENDPOINT = f"repos/{REPOSITORY}/actions/secrets/{ENV}"


def require_slot(day: date, mode: str, now: datetime) -> None:
    if now.date() != day:
        raise ValueError("Requested day is not the current Beijing date")
    if mode == "scheduled" and not time(19, 30) <= now.time() < time(19, 50):
        raise ValueError("Scheduled acquisition is outside 19:30–19:50 Beijing time")


def read_remote_timestamp() -> str:
    result = subprocess.run(
        ["gh", "api", SECRET_ENDPOINT], capture_output=True, check=False, timeout=15
    )
    if result.returncode:
        raise RuntimeError("Cloud publisher cannot read the formal Secret metadata")
    metadata = json.loads(result.stdout)
    timestamp = metadata.get("updated_at")
    if metadata.get("name") != ENV or not isinstance(timestamp, str) or not timestamp:
        raise RuntimeError("Formal Secret metadata did not identify the expected Secret")
    return timestamp


def prepare_observation(scratch: Path, day: date) -> tuple[Path, Path, dict]:
    evidence = scratch / "observations.json"
    rendered = json.loads(evidence.read_text(encoding="utf-8"))
    if rendered.get("valuation_date") != day.isoformat():
        raise ValueError("Hosted observation date differs from the requested day")
    start = datetime.fromisoformat(rendered["browser_started_at"]).astimezone(BEIJING)
    finish = datetime.fromisoformat(rendered["browser_finished_at"]).astimezone(BEIJING)
    if start.date() != day or finish.date() != day or finish < start:
        raise ValueError("Invalid hosted observation timestamps")
    payload = {
        "valuation_date": day.isoformat(),
        "indices": rendered["indices"],
        "source_urls": SOURCE_URLS,
    }
    observations = scratch / "validated-observations.json"
    with observations.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream)
    return observations, evidence, payload


def verify_reference(payload: dict, mode: str) -> bool:
    raw = os.environ.get("REFERENCE_SNAPSHOT", "")
    try:
        reference = validate_snapshot(json.loads(raw)) if raw else None
    except (ValueError, TypeError):
        raise ValueError("Formal reference snapshot failed schema validation") from None
    if reference and reference["valuation_date"] > payload["valuation_date"]:
        raise ValueError("Formal Secret contains a future date")
    if not reference or reference["valuation_date"] != payload["valuation_date"]:
        if mode == "preflight":
            raise ValueError("Preflight requires the matching day's formal snapshot")
        return False
    if reference["indices"] != payload["indices"]:
        raise ValueError("Same-day hosted and formal snapshot differ")
    print("All four values match the existing formal snapshot")
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["gate", "preflight", "publish", "permission"])
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--mode", required=True, choices=["scheduled", "preflight", "permission"])
    parser.add_argument("--scratch", required=True, type=Path)
    args = parser.parse_args()
    now = datetime.now(BEIJING)
    require_slot(args.date, args.mode, now)
    _require_official_exchange_calendar(args.date, "Hosted Legulegu valuation")
    is_session = _is_exchange_trading_day(args.date)
    if args.stage == "gate":
        if is_session and _latest_completed_exchange_day(now) != args.date:
            raise ValueError("Requested trading session has not completed")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"is_session={str(is_session).lower()}", file=output)
        print(f"Official calendar gate: {args.date}, trading_day={is_session}")
        return
    if not is_session or _latest_completed_exchange_day(now) != args.date:
        raise ValueError("The date is not a completed official trading session")
    if args.stage == "permission":
        if args.mode != "permission" or not os.environ.get("GH_TOKEN"):
            raise ValueError("Expected authorized cloud publisher credential")
        read_remote_timestamp()
        run_id = os.environ["GITHUB_RUN_ID"]
        if not run_id.isdecimal():
            raise ValueError("Invalid permission probe run ID")
        probe_name = f"ICIM_LEGULEGU_PUBLISH_PROBE_{run_id}"
        result = subprocess.run(
            ["gh", "secret", "set", probe_name, "--repo", REPOSITORY],
            input="cloud-publisher-permission-check",
            text=True,
            capture_output=True,
            check=False,
            timeout=25,
        )
        if result.returncode:
            raise RuntimeError("Cloud publisher cannot write to the repository Secrets")
        result = subprocess.run(
            ["gh", "api", f"repos/{REPOSITORY}/actions/secrets/{probe_name}",
             "--jq", ".name"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode or result.stdout.strip() != probe_name:
            raise RuntimeError("Cloud publisher probe could not be verified")
        result = subprocess.run(
            ["gh", "secret", "delete", probe_name, "--repo", REPOSITORY],
            capture_output=True,
            check=False,
            timeout=15,
        )
        if result.returncode:
            raise RuntimeError("Isolated permission probe cleanup failed")
        print("Cloud publisher Secrets write verified using a separate probe")
        return
    if (args.stage, args.mode) not in {("preflight", "preflight"), ("publish", "scheduled")}:
        raise ValueError("Incompatible production stage and mode")
    observation, evidence, payload = prepare_observation(args.scratch, args.date)
    same_day = verify_reference(payload, args.mode)
    command = [
        sys.executable, "-B", str(Path(valuation.__file__).with_name("sync_ic_im_daily_valuation.py")),
        "--input", str(observation), "--evidence", str(evidence),
        "--expected-date", args.date.isoformat(), "--out-dir", str(args.scratch / "snapshot"),
    ]
    if args.stage == "publish":
        if not os.environ.get("GH_TOKEN"):
            raise RuntimeError("Missing isolated GitHub publisher credential")
        remote = read_remote_timestamp()
        run_created_at = datetime.fromisoformat(os.environ["RUN_CREATED_AT"])
        if datetime.fromisoformat(remote) >= run_created_at:
            raise RuntimeError("Formal Secret changed at or after run creation; inspect before writing")
        if same_day:
            return
        require_slot(args.date, args.mode, datetime.now(BEIJING))
        command.append("--upload")
    subprocess.run(command, check=True, timeout=100)
    if args.stage == "publish":
        marker = json.loads((args.scratch / "snapshot" / "upload.json").read_text(encoding="utf-8"))
        if marker["valuation_date"] != args.date.isoformat() or read_remote_timestamp() != marker["remote_updated_at"]:
            raise RuntimeError("Hosted upload receipt does not match the published date and remote metadata")
        print(f"Verified formal GitHub snapshot publication for {args.date}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # CLI subprocess errors can retain their arguments. No payload or token is logged.
        if isinstance(error, subprocess.SubprocessError):
            sys.exit("Hosted publication subprocess failed or timed out; inspect before any retry")
        sys.exit(str(error))
