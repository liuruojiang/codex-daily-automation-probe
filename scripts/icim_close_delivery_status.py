"""Record IC/IM readiness and official delivery without sending or changing the ledger."""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from ic_im_v1_4_delivery_contract import with_calendar_policy, is_session
from resolve_ic_im_v1_4_scheduled_slot import BJ, WORKFLOW, read_actions_json


READINESS_WORKFLOW = "ic-im-v1-4-delivery-readiness.yml"
READINESS_START = time(17, 17)
READINESS_CUTOFF = time(18, 30)
SHA = r"[0-9a-f]{40}"
READINESS_STATUS = "ready|failed|pending|incomplete|outside_window"
PIN = re.compile(r"repository: liuruojiang/ic-im-rolling-arbitrage\s+ref: (" + SHA + r")\b")


def strategy_pin(root):
    pins = set(PIN.findall((root / WORKFLOW).read_text(encoding="utf-8")))
    if len(pins) != 1:
        raise ValueError("IC/IM readiness requires exactly one official strategy pin")
    return pins.pop()


def aware_clock(value):
    observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if observed.utcoffset() is None:
        raise ValueError("Missing timezone in GitHub workflow timestamp")
    return observed.astimezone(BJ)


@with_calendar_policy()
def is_market_session(payload):
    return is_session(date.fromisoformat(payload["market_date"]))


def readiness_slot(created_at, now):
    if now.utcoffset() is None:
        raise ValueError("Missing timezone in readiness clock")
    created = aware_clock(created_at)
    now = now.astimezone(BJ)
    day = created.date().isoformat()
    if not is_market_session({"market_date": day}):
        return "exchange_closed", day
    if created.date() != now.date() or not READINESS_START <= created.time() <= now.time() < READINESS_CUTOFF:
        return "outside_window", day
    return "due", day


def verify_readiness_window(day, now):
    if now.utcoffset() is None:
        raise ValueError("Missing timezone in readiness clock")
    local = now.astimezone(BJ)
    if local.date().isoformat() != day or not READINESS_START <= local.time() < READINESS_CUTOFF:
        raise ValueError("Scheduled IC/IM readiness missed its original same-day window")


def workflow_run_matches(run, repository, workflow):
    origin = run.get("repository")
    return (run.get("head_branch") == "main" and
            str(run.get("path", "")).split("@", 1)[0] == ".github/workflows/" + workflow and
            isinstance(origin, dict) and origin.get("full_name") == repository)


def official_preview_receipts(api, repository, day, pin, now):
    first = datetime.combine(day, time(15), BJ).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time(), BJ).astimezone(timezone.utc)
    created = "..".join(value.strftime("%Y-%m-%dT%H:%M:%SZ") for value in (first, end))
    query = urlencode({"branch": "main", "status": "completed", "created": created, "per_page": 20})
    runs = api(f"/workflows/{READINESS_WORKFLOW}/runs?{query}")["workflow_runs"]
    dated = re.compile(rf"icim-close-readiness-{day.isoformat()}-({SHA})-([1-9][0-9]*)-({READINESS_STATUS})")
    receipts = []
    for run in sorted(runs, key=lambda run: (run["created_at"], run["id"]), reverse=True):
        if (not workflow_run_matches(run, repository, READINESS_WORKFLOW)
                or run.get("event") not in {"schedule", "workflow_dispatch", "push"}
                or run.get("status") != "completed" or not first <= aware_clock(run["created_at"]) < end
                or type(run["id"]) is not int or type(run["run_attempt"]) is not int):
            continue
        items = api(f"/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        matches = {}
        for item in items:
            marker = dated.fullmatch(item.get("name", ""))
            origin = item.get("workflow_run") or {}
            if (marker is None or item.get("expired") is not False
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", item.get("digest") or "")
                    or origin.get("id") != run["id"] or origin.get("head_sha") != run["head_sha"]
                    or not 1 <= int(marker[2]) <= run["run_attempt"] or type(item.get("id")) is not int
                    or not first <= aware_clock(item["created_at"]) < end):
                continue
            if aware_clock(item["created_at"]) > now:
                continue
            matches.setdefault(int(marker[2]), []).append((item, marker))
        for attempt, items in matches.items():
            if len(items) != 1:
                continue
            item, marker = items[0]
            evidence = run if attempt == run["run_attempt"] else api(f"/runs/{run['id']}/attempts/{attempt}")
            if (evidence.get("id") != run["id"] or evidence.get("run_attempt") != attempt
                    or evidence.get("head_sha") != run["head_sha"] or evidence.get("status") != "completed"
                    or (marker[3] == "ready" and evidence.get("conclusion") != "success")):
                continue
            started = aware_clock(evidence.get("run_started_at") or evidence["created_at"])
            published = aware_clock(item["created_at"])
            if not first <= started <= published:
                continue
            receipts.append({"run_id": run["id"], "attempt": attempt,
                             "artifact_id": item["id"], "artifact_sha256": item["digest"],
                             "started_at": started.isoformat(), "published_at": published.isoformat(),
                             "strategy_sha": marker[1], "same_strategy": marker[1] == pin,
                             "status": marker[3]})
    return sorted(receipts, key=lambda item: (item["published_at"], item["artifact_id"]), reverse=True)


def readiness_resolution(receipts):
    same_strategy = next((item for item in receipts if item["same_strategy"]), None)
    failure = next((item for item in receipts if item["status"] != "ready"), None)
    if same_strategy is None:
        return {"status": "no_current_strategy_receipt"}
    if same_strategy["status"] != "ready":
        return {"status": same_strategy["status"], "run_id": same_strategy["run_id"]}
    state = {"status": "ready", "run_id": same_strategy["run_id"], "attempt": same_strategy["attempt"]}
    if failure is not None:
        if same_strategy["started_at"] >= failure["published_at"]:
            state.update(status="recovered", previous_run_id=failure["run_id"], previous_attempt=failure["attempt"])
        else:
            state.update(status="unresolved_concurrent_failure",
                         previous_run_id=failure["run_id"], previous_attempt=failure["attempt"])
    return state


def readiness_result(results, route, qualification):
    for stage in ("scope", "regression", "readiness"):
        if results[stage] in {"failure", "cancelled"}:
            return "failed", stage
    if route in {"exchange_closed", "outside_window"}:
        return route, "scope"
    if results["readiness"] == "success":
        if qualification in {"ready", "pending"}:
            return qualification, "readiness"
    return "incomplete", "readiness"


def close_result(results, route, delivered, early_status=""):
    for stage in ("preflight", "regression", "send"):
        if results[stage] in {"failure", "cancelled"}:
            return "failed", stage
    if (early_status in {"probe_ready", "waiting_valuation"} and route == "scheduled"
            and results == dict(preflight="success", regression="skipped", send="skipped") and not delivered):
        return early_status, "preflight"
    if delivered == "already_delivered":
        return delivered, "preflight"
    if delivered == "delivered" and results["send"] == "success":
        return delivered, "send"
    if route in {"non_trading_slot", "legacy_external_not_due"}:
        return "not_due", "preflight"
    return "unconfirmed", "send" if results["send"] == "success" else "preflight"


def failed_steps(api, run_id, attempt, stage):
    jobs = api(f"/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    return [
        {"job": job["name"], "job_id": job["id"],
         "steps": [step["name"] for step in job.get("steps", []) if step["conclusion"] in {"failure", "cancelled"}]}
        for job in jobs
        if job["conclusion"] in {"failure", "cancelled"} and
        (job["name"] == stage or job["name"].startswith(stage + " / "))
    ]


def outputs(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={value}\n")


def report_status(env, api, kind, root, now):
    date_value = env.get("MARKET_DATE", "")
    if date_value:
        date_value = date.fromisoformat(date_value).isoformat()
    pin = strategy_pin(root)
    run_id, attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    repository = env["GITHUB_REPOSITORY"]
    stages = ("scope", "regression", "readiness") if kind == "readiness" else ("preflight", "regression", "send")
    results = {stage: env[stage.upper() + "_RESULT"] for stage in stages}
    if kind == "readiness":
        status, stage = readiness_result(results, env["ROUTE"], env["QUALIFICATION"])
    else:
        status, stage = close_result(results, env["ROUTE"], env["DELIVERY_PROOF"], env.get("EARLY_STATUS", ""))
    report = {"schema": "icim_close_delivery_status_v1", "kind": kind, "status": status,
              "stage": stage, "market_date": date_value or None, "recorded_at": now.isoformat(),
              "strategy_sha": pin, "automation_sha": env["GITHUB_SHA"], "run_id": run_id,
              "attempt": attempt, "jobs": results}
    if status == "failed":
        try:
            report["failures"] = failed_steps(api, run_id, attempt, stage)
        except (OSError, KeyError, ValueError) as exc:
            report["failure_lookup"] = type(exc).__name__
    if kind == "close" and date_value and status != "not_due":
        try:
            report["readiness"] = official_preview_receipts(api, repository, date.fromisoformat(date_value), pin, now)
            report["readiness_resolution"] = readiness_resolution(report["readiness"])
        except (OSError, KeyError, TypeError, ValueError) as exc:
            report["readiness_lookup"] = type(exc).__name__
    return report


def write_status(report, repository, output):
    kind, status = report["kind"], report["status"]
    day, stage = report["market_date"], report["stage"]
    lines = [f"## IC/IM {kind} {day or '(market date unresolved)'}", "",
             f"- Status: **{status}** at stage `{stage}`.",
             f"- Strategy: `{report['strategy_sha']}`.",
             "- Jobs: " + ", ".join(f"`{job}` {result}" for job, result in report["jobs"].items()) + "."]
    if kind == "readiness" and status in {"failed", "pending", "incomplete", "outside_window"}:
        lines.append("- Investigate the failed stage before the 20:00 Beijing Time close run. "
                     "A repeat of this readiness workflow uses an isolated ledger and no SMTP DATA.")
    origin = f"https://github.com/{repository}/actions"
    for item in report.get("failures", []):
        names = ", ".join(item["steps"]) or item["job"]
        lines.append(f"- Failed steps: [{names}]({origin}/runs/{report['run_id']}/job/{item['job_id']}).")
    for item in report.get("readiness", []):
        owner = "same strategy" if item["same_strategy"] else f"earlier or different strategy {item['strategy_sha']}"
        lines.append(f"- Readiness [{item['status']}]({origin}/runs/{item['run_id']}/attempts/{item['attempt']}) "
                     f"at {item['published_at']}, {owner}.")
    if "readiness_resolution" in report:
        lines.append(f"- Readiness resolution: **{report['readiness_resolution']['status']}**.")
    if kind == "close" and day and status != "not_due" and not report.get("readiness"):
        lines.append("- No verified on-demand readiness receipt was recorded for this trading day.")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if kind == "readiness" and day and status in READINESS_STATUS.split("|"):
        artifact = f"icim-close-readiness-{day}-{report['strategy_sha']}-{report['attempt']}-{status}"
    else:
        artifact = f"icim-{kind}-status-{report['run_id']}-{report['attempt']}"
    outputs(artifact=artifact, status=status)
    if status in {"failed", "pending", "incomplete", "outside_window", "unconfirmed"}:
        severity = "error" if status == "failed" or kind == "readiness" else "warning"
        print(f"::{severity} title=IC/IM {kind} {status}::{day or 'Market date unresolved'} at stage {stage}. See the run summary.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("slot", "verify-window", "readiness", "close"))
    parser.add_argument("--root", type=Path, default=Path("automation"))
    parser.add_argument("--output", type=Path, default=Path("icim-status/status.json"))
    args = parser.parse_args()
    env = os.environ
    now = datetime.now(BJ)
    if args.command == "verify-window":
        verify_readiness_window(env["MARKET_DATE"], now)
        return
    api_base = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/actions"

    def api(path):
        return read_actions_json(api_base + path, env["GITHUB_TOKEN"], max_bytes=750_000)

    if args.command == "slot":
        run_id = int(env["GITHUB_RUN_ID"])
        run = api(f"/runs/{run_id}")
        if (run.get("id") != run_id or run.get("event") != "schedule" or
                run.get("head_sha") != env["GITHUB_SHA"] or
                not workflow_run_matches(run, env["GITHUB_REPOSITORY"], READINESS_WORKFLOW)):
            raise ValueError("GitHub metadata does not identify the current main readiness schedule")
        route, market_date = readiness_slot(run["created_at"], now)
        outputs(route=route, market_date=market_date)
    else:
        write_status(report_status(env, api, args.command, args.root, now),
                     env["GITHUB_REPOSITORY"], args.output)


if __name__ == "__main__":
    main()
