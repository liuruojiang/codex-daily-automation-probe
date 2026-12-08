"""Independently verify all six scheduled shadow observations."""
import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from shadow_clock_contract import BJT, SLOTS, SLOT_CLOCKS, availability, require, stamp, verify_native, verify_timing_claim


WORKFLOW = "microcap-shadow-punctuality.yml"
DAYS = ("2026-12-08", "2026-12-09", "2026-12-10")


def github(*args, allow_missing=False):
    result = subprocess.run(["gh", *args], text=True, encoding="utf-8", capture_output=True)
    if result.returncode != 0:
        if allow_missing:
            return None
        raise RuntimeError("Unable to read the pinned shadow workflow from GitHub")
    return result.stdout


def read_receipt(path):
    require(path.is_file(), "missing_" + path.name)
    return json.loads(path.read_bytes())


def inspect_run(repo, output, run, day, mode, *, legacy=False):
    run_id = run["databaseId"]
    row = {"run_id": run_id, "run_created_at": run["createdAt"], "run_url": run["url"],
           "github_conclusion": run["conclusion"], "trigger": run.get("event", "schedule")}
    if run["status"] != "completed":
        return dict(row, status="in_progress")
    root = f"repos/{repo}/actions/runs/{run_id}"
    artifact_name = ("microcap-shadow-20261207-" + mode + "-evidence" if legacy
                     else "microcap-shadow-clock-" + mode)
    try:
        artifacts = json.loads(github("api", root + "/artifacts"))["artifacts"]
        candidates = [x for x in artifacts if x["name"] == artifact_name and not x["expired"]]
        require(len(candidates) == 1, "missing_artifact" if not candidates else "ambiguous_artifact")
        artifact = candidates[0]
        row.update(artifact_id=artifact["id"], artifact_created_utc=artifact["created_at"])
        with TemporaryDirectory(prefix="shadow-receipt-", dir=output) as temporary:
            target = Path(temporary) / "payload"
            require(github("run", "download", str(run_id), "--repo", repo, "--name", artifact_name,
                           "--dir", str(target), allow_missing=True) is not None, "artifact_unreadable")
            outcome = read_receipt(target / "receipt.json")
            original = output / "original" / str(run_id) / str(artifact["id"])
            original.mkdir(parents=True, exist_ok=True)
            for name in ("receipt.json", "punctuality.json"):
                if (target / name).is_file():
                    (original / name).write_bytes((target / name).read_bytes())
            row.update(shadow_status=outcome.get("status"), python_runner_admitted_at=outcome.get("runner_admitted_at"),
                       original_receipts=str(original.relative_to(output)))
            native = verify_native(outcome, day, mode)
            row.update(native)
            if not legacy:
                verify_timing_claim(read_receipt(target / "punctuality.json"), native, day, mode, run_id)
        jobs = json.loads(github("api", root + "/jobs"))["jobs"]
        if legacy:
            label = "intraday-1415 / run" if mode == "intraday" else "close-1600 / run"
            observer = [j for j in jobs if j["name"] == label]
        else:
            observer = [j for j in jobs if j["name"].endswith(" / observe")]
        require(len(observer) == 1, "missing_or_ambiguous_observer")
        row["github_runner_started_at"] = observer[0]["started_at"]
        step_name = ("Preserve only shadow timing, coverage and identity evidence" if legacy
                     else "Preserve the observation receipt")
        uploads = [step for step in observer[0]["steps"] if step["name"] == step_name]
        require(len(uploads) == 1 and uploads[0]["conclusion"] == "success", "artifact_upload_unverified")
        uploaded = uploads[0]["completed_at"]
        available_by = max((artifact["created_at"], uploaded), key=stamp)
        artifact_delay, visible = availability(available_by, native)
        row.update(artifact_upload_completed_utc=uploaded, artifact_available_utc=available_by,
                   artifact_delay_seconds=artifact_delay, artifact_punctual=visible)
        require(observer[0]["conclusion"] == "success" and (legacy or run["conclusion"] == "success"),
                "github_run_or_observer_failed")
        row["status"] = ("late_native" if not native["punctual"] else
                         "late_artifact" if not visible else "punctual")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, OverflowError) as error:
        row.update(status="invalid", reason=str(error))
    return row


def summarize(repo, output, *, as_of=None, legacy_run=None, allow_pending=False):
    output.mkdir(parents=True, exist_ok=True)
    as_of = as_of or datetime.now(BJT)
    fields = "databaseId,displayTitle,status,conclusion,createdAt,url,event"
    runs = json.loads(github("run", "list", "--repo", repo, "--workflow", WORKFLOW, "--limit", "50",
                             "--json", fields))
    observations = []
    for day in DAYS:
        for mode, cron in SLOTS.items():
            created_by_day = [run for run in runs if stamp(run["createdAt"]).astimezone(BJT).date().isoformat() == day]
            scheduled = [run for run in created_by_day if run.get("event", "schedule") == "schedule"
                         and run["displayTitle"] == f"Microcap shadow clock ({cron})"]
            fallback = [run for run in created_by_day if run.get("event") == "workflow_dispatch"
                        and run["displayTitle"] == f"Microcap shadow clock ({mode})"]
            due = datetime.combine(datetime.fromisoformat(day).date(), SLOT_CLOCKS[mode], BJT)
            row = {"date": day, "mode": mode, "expected_cron_utc": cron,
                   "status": "pending_dispatch" if as_of < due - timedelta(minutes=45) else "missing_dispatch"}
            if len(scheduled) > 1 or len(fallback) > 1:
                row.update(status="ambiguous_dispatch", run_ids=[run["databaseId"] for run in scheduled + fallback])
            elif scheduled or fallback:
                attempts = [inspect_run(repo, output, run, day, mode) for run in scheduled + fallback]
                row.update(attempts[0])
                if fallback:
                    row["fallback"] = attempts[-1]
                    if not scheduled:
                        row.update(status="fallback_punctual" if attempts[-1]["status"] == "punctual"
                                   else "fallback_" + attempts[-1]["status"])
            observations.append(row)
    result = {"observations": observations, "expected": len(DAYS) * len(SLOTS),
              "passed": sum(row["status"] == "punctual" for row in observations),
              "fallback_passed": sum(row.get("fallback", {}).get("status") == "punctual" for row in observations),
              "production_writes": False}
    if legacy_run:
        raw = json.loads(github("run", "view", str(legacy_run), "--repo", repo, "--json", fields))
        result["prior_dec07"] = {mode: inspect_run(repo, output, raw, "2026-12-07", mode, legacy=True)
                                 for mode in SLOTS}
    (output / "three-session-summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not allow_pending and result["passed"] != result["expected"]:
        raise SystemExit("One or more real scheduled slots did not pass punctuality acceptance")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--output", type=Path, default=Path("evidence"))
    parser.add_argument("--prior-dec07", type=int)
    parser.add_argument("--allow-pending", action="store_true")
    args = parser.parse_args()
    summarize(args.repo, args.output, allow_pending=args.allow_pending, legacy_run=args.prior_dec07)
