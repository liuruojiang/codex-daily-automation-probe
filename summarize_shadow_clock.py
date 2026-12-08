"""Combine six cloud timing receipts and record missing slots explicitly."""
import json
import os
from pathlib import Path
import subprocess


WORKFLOW = "microcap-shadow-punctuality.yml"
SLOTS = {"intraday": "30 5 8-10 12 *", "close_confirmed": "15 7 8-10 12 *"}
DAYS = ("2026-12-08", "2026-12-09", "2026-12-10")


def github(*args, allow_missing=False):
    result = subprocess.run(["gh", *args], text=True, encoding="utf-8", capture_output=True)
    if result.returncode != 0:
        if allow_missing:
            return None
        raise RuntimeError("Unable to read the pinned shadow workflow from GitHub")
    return result.stdout


def summarize(repo, output):
    runs = json.loads(github("run", "list", "--repo", repo, "--workflow", WORKFLOW, "--limit", "30",
                             "--event", "schedule", "--json", "databaseId,displayTitle,status,conclusion,createdAt,url"))
    observations = []
    for day in DAYS:
        for mode, slot in SLOTS.items():
            matching = [run for run in runs if run["createdAt"].startswith(day + "T")
                        and run["displayTitle"] == f"Microcap shadow clock ({slot})"]
            row = {"date": day, "mode": mode, "expected_cron_utc": slot,
                   "status": "missing_dispatch" if not matching else "ambiguous_dispatch"}
            if len(matching) == 1:
                run = matching[0]
                run_id = str(run["databaseId"])
                artifact = "microcap-shadow-clock-" + mode
                target = output / (day + "-" + mode)
                row.update(run_id=run["databaseId"], run_created_at=run["createdAt"], run_url=run["url"],
                           github_conclusion=run["conclusion"], status="missing_receipt")
                jobs = json.loads(github("api", f"repos/{repo}/actions/runs/{run_id}/jobs"))["jobs"]
                observer = [j for j in jobs if j["name"].endswith(" / observe")]
                if len(observer) == 1:
                    row["github_runner_started_at"] = observer[0]["started_at"]
                if github("run", "download", run_id, "--repo", repo, "--name", artifact, "--dir", str(target), allow_missing=True) is not None:
                    artifacts = json.loads(github("api", f"repos/{repo}/actions/runs/{run_id}/artifacts"))["artifacts"]
                    artifact_ids = [x for x in artifacts if x["name"] == artifact and not x["expired"]]
                    if len(artifact_ids) == 1:
                        row["artifact_available_utc"] = artifact_ids[0]["created_at"]
                    if (target / "receipt.json").is_file():
                        outcome = json.loads((target / "receipt.json").read_bytes())
                        row["shadow_status"] = outcome["status"]
                        row["python_runner_admitted_at"] = outcome["runner_admitted_at"]
                    timing_file = target / "punctuality.json"
                    if timing_file.is_file():
                        timing = json.loads(timing_file.read_bytes())
                        if timing["session"] == day and timing["mode"] == mode and timing["github_run_id"] == run["databaseId"]:
                            row.update(timing, status="punctual" if timing["punctual"] else "late")
                        else:
                            row["status"] = "identity_mismatch"
            observations.append(row)
    result = {"observations": observations, "expected":6,
              "passed":sum(row["status"] == "punctual" for row in observations), "production_writes":False}
    (output / "three-session-summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if result["passed"] != result["expected"]:
        raise SystemExit("One or more real shadow slots did not pass punctuality acceptance")


if __name__ == "__main__":
    summarize(os.environ["GITHUB_REPOSITORY"], Path("evidence"))
