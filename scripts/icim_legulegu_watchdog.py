from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from ic_im_daily_valuation import BEIJING, validate_snapshot
from icim_legulegu_production import (
    RECEIPT,
    REPOSITORY,
    completed_session,
    parse_timestamp,
    publication_window,
)

WORKFLOW = "icim-legulegu-daily.yml"
TITLE_PREFIX = "icim-legulegu-daily:scheduled-"


def gh_json(endpoint: str) -> dict:
    result = subprocess.run(["gh", "api", endpoint], capture_output=True, check=True, timeout=30)
    return json.loads(result.stdout)


def identify_run(day, listed: dict) -> dict:
    runs = listed.get("workflow_runs")
    if not isinstance(runs, list) or listed.get("total_count") != len(runs):
        raise ValueError("The dated valuation run list is incomplete")
    release, cutoff = publication_window(day)
    expected = TITLE_PREFIX + day.isoformat() + ":"
    matches = []
    for run in runs:
        title = run.get("display_title", "")
        if not title.startswith(expected):
            continue
        trigger = title[len(expected):]
        if (not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", trigger)
                or run.get("event") != "workflow_dispatch"
                or run.get("head_branch") != "main"
                or run.get("repository", {}).get("full_name") != REPOSITORY
                or run.get("path") != ".github/workflows/" + WORKFLOW
                or not release <= parse_timestamp(trigger) < cutoff
                or not parse_timestamp(trigger).replace(microsecond=0) <= parse_timestamp(run["created_at"]) < cutoff):
            raise ValueError("A valuation run did not match its dated dispatch identity")
        matches.append(run)
    if len(matches) != 1:
        raise ValueError(f"Expected one scheduled valuation producer for {day}; found {len(matches)}")
    run = matches[0]
    if (type(run.get("id")) is not int or run["id"] <= 0 or run.get("status") != "completed"
            or run.get("conclusion") != "success" or run.get("run_attempt") != 1):
        raise ValueError("The dated production valuation run did not complete successfully")
    return run


def verify_receipt(day, run: dict, receipt: dict, raw: str) -> None:
    required = {
        "schema_version", "run_id", "valuation_date", "snapshot_sha256",
        "remote_updated_at", "disposition",
    }
    if (not isinstance(receipt, dict) or set(receipt) != required or type(receipt["schema_version"]) is not int
            or receipt["schema_version"] != 1 or receipt["run_id"] != run["id"]
            or receipt["valuation_date"] != day.isoformat()):
        raise ValueError("Publication receipt identity or schema does not match the scheduled run")
    if not raw or hashlib.sha256(raw.encode("utf-8")).hexdigest() != receipt["snapshot_sha256"]:
        raise ValueError("The independently read formal snapshot differs from the publication digest")
    try:
        snapshot = validate_snapshot(json.loads(raw))
    except (KeyError, TypeError, ValueError):
        raise ValueError("The independently read formal snapshot is invalid") from None
    if snapshot["valuation_date"] != day.isoformat():
        raise ValueError("The independently read formal snapshot is not from the requested trading day")
    release, cutoff = publication_window(day)
    updated = parse_timestamp(receipt["remote_updated_at"])
    if receipt["disposition"] == "submitted":
        if not (max(release, parse_timestamp(run["created_at"])) <= updated < cutoff):
            raise ValueError("Formal publication was outside the scheduled window")
        if not release <= parse_timestamp(snapshot["fetched_at"]) < cutoff:
            raise ValueError("Formal snapshot creation was outside the scheduled window")
    elif receipt["disposition"] == "matched_existing":
        if not parse_timestamp(snapshot["fetched_at"]).replace(microsecond=0) <= updated < parse_timestamp(run["created_at"]):
            raise ValueError("Existing formal snapshot was not present before the scheduled run")
    else:
        raise ValueError("Unrecognized valuation publication disposition")


def verification_day(queued: datetime, event: str, expected_date: str = "") -> date:
    day = queued.date()
    if queued.time() < publication_window(day)[1].time():
        if event != "schedule" and not expected_date:
            raise ValueError("Manual verification before 19:50 requires the last completed slot date")
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    if expected_date and expected_date != day.isoformat():
        raise ValueError("Explicit verification date differs from the latest elapsed slot")
    return day


def main() -> None:
    watchdog_id = os.environ["GITHUB_RUN_ID"]
    if not watchdog_id.isascii() or not watchdog_id.isdecimal():
        raise ValueError("Malformed watchdog run identity")
    watchdog = gh_json(f"repos/{REPOSITORY}/actions/runs/{watchdog_id}")
    queued = parse_timestamp(watchdog["created_at"])
    day = verification_day(queued, watchdog["event"], os.environ.get("EXPECTED_DATE", ""))
    if not completed_session(day, datetime.combine(day, time(20), BEIJING)):
        print(f"IC/IM valuation verification skipped on market closure {day}")
        return
    # The 19:30 Beijing slot is 11:30 UTC on the same calendar date.
    endpoint = (f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW}/runs?"
                f"event=workflow_dispatch&branch=main&created=%3E%3D{day}T11%3A30%3A00Z&per_page=100")
    run = identify_run(day, gh_json(endpoint))
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="icim-legulegu-watchdog-") as scratch:
        subprocess.run(
            ["gh", "run", "download", str(run["id"]), "--repo", REPOSITORY,
             "--name", f"icim-legulegu-publication-{day}", "--dir", scratch],
            capture_output=True, check=True, timeout=30,
        )
        receipt = json.loads((Path(scratch) / RECEIPT).read_text(encoding="utf-8"))
    verify_receipt(day, run, receipt, os.environ.get("FORMAL_SNAPSHOT", ""))
    print(f"Confirmed {day} formal snapshot digest read back in separate workflow; producer run {run['id']}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.SubprocessError:
        sys.exit("The publication watchdog could not retrieve its independent verification evidence")
    except (KeyError, OSError, TypeError) as error:
        sys.exit(f"The publication watchdog received incomplete evidence ({type(error).__name__})")
    except (ValueError, RuntimeError) as error:
        sys.exit(str(error))
