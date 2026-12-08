"""Independently re-accept the original, already scheduled shadow runs."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re

from shadow_clock_contract import BJT, require, stamp
from shadow_handoff_contract import (FALLBACK_PARENT, NATIVE_REPORT, digest, fallback_origin,
                                     morning_shown, validate_icim)
from summarize_shadow_clock import github, summarize


ARMED_HANDOFF = 48060887026
ARMED_SHA = "f235461d8f24e4c7ea545617189ee42b7fabe412"
HANDOFF_WORKFLOW = ".github/workflows/cloud-handoff-shadow.yml"
EVIDENCE_ERRORS = (ValueError, RuntimeError, KeyError, TypeError, OSError)


def one(items, message):
    require(len(items) == 1, message)
    return items[0]


def main(repo, run, out):
    out.mkdir(parents=True, exist_ok=True)
    base = f"repos/{repo}/actions/runs/{run}"
    run_info = json.loads(github("api", base))
    require(run == ARMED_HANDOFF and run_info["head_sha"] == ARMED_SHA
            and run_info["path"] == HANDOFF_WORKFLOW and run_info["event"] == "push"
            and run_info["run_attempt"] == 1, "unexpected_handoff_run")
    artifacts = json.loads(github("api", base + "/artifacts"))["artifacts"]
    jobs = json.loads(github("api", base + "/attempts/1/jobs"))["jobs"]
    parent = f"repos/{repo}/actions/runs/{FALLBACK_PARENT}"
    parent_info = json.loads(github("api", parent))
    require(parent_info["head_sha"] == "8f5be891983ada78a53d9faee4e2ef05404482e3",
            "unexpected_fallback_controller")
    parent_jobs = json.loads(github("api", parent + "/attempts/1/jobs"))["jobs"]

    def fetch(label, job, upload):
        record = {"artifact_name": label}
        target = out / label
        try:
            item = one([a for a in artifacts if a["name"] == label and not a["expired"]],
                       "missing_or_ambiguous_artifact")
            github("run", "download", str(run), "--repo", repo, "--name", label, "--dir", str(target))
            receipt = (target / "receipt.json").read_bytes()
            record.update(receipt=json.loads(receipt), sha256=digest(receipt), artifact_id=item["id"])
            producer = one([j for j in jobs if j["name"] == job], "missing_or_ambiguous_job")
            record.update(runner_started_at=producer["started_at"], runner_id=producer["runner_id"])
            step = one([s for s in producer["steps"] if s["name"] == upload], "missing_upload_step")
            require(step["conclusion"] == "success" and producer["runner_id"] is not None,
                    "upload_or_runner_unverified")
            record["available_at"] = max(item["created_at"], step["completed_at"], key=stamp)
            record["job_conclusion"] = producer["conclusion"]
        except EVIDENCE_ERRORS as exc:
            record["error"] = str(exc)
        return record, target

    micro = summarize(repo, out, as_of=datetime.now(BJT), legacy_run=47494629623, allow_pending=True)
    for slot in micro["observations"]:
        if attempt := slot.get("fallback"):
            child = json.loads(github("api", f"repos/{repo}/actions/runs/{attempt['run_id']}"))
            attempt["origin"] = fallback_origin(child, parent_jobs, slot["date"], slot["mode"])
            attempt["automatic_punctual"] = attempt["origin"] == "automatic" and attempt["status"] == "punctual"
            if slot.get("status") == "fallback_punctual" and attempt["origin"] != "automatic":
                slot["status"] = attempt["origin"] + "_punctual"
    micro["fallback_passed"] = sum(bool(slot.get("fallback", {}).get("automatic_punctual"))
                                   for slot in micro["observations"])
    (out / "dispatch-provenance.json").write_text(json.dumps(micro, indent=2) + "\n", encoding="utf-8")
    rows = []
    for day in ("2026-12-09", "2026-12-10"):
        shadow_day = {"session": day}
        for strategy in ("microcap", "icim"):
            prep, _ = fetch(f"shadow-morning-{strategy}-{day}", f"morning ({day}, {strategy})",
                            "Preserve the morning handoff receipt")
            try:
                morning_shown(prep, day, run, strategy)
                prep["accepted"] = True
            except EVIDENCE_ERRORS as exc:
                prep.update(accepted=False, verdict=prep.get("error", str(exc)))
            shadow_day[strategy + "_morning"] = prep

        observed, target = fetch(f"shadow-icim-intraday-{day}", f"icim-intraday ({day})",
                                 "Preserve the observation and its timing")
        shadow_day["icim"] = observed
        try:
            require("error" not in observed, observed.get("error", "invalid_observation_artifact"))
            preparation = shadow_day["icim_morning"]
            if observed["receipt"].get("used_afternoon_recovery", False):
                raw = (target / "recovered-morning.json").read_bytes()
                recovered = json.loads(raw)
                preparation = {"receipt": recovered, "sha256": digest(raw), "available_at": recovered["finished_at"]}
                shadow_day["icim_recovery"] = preparation
            native = json.loads((target / "report" / "result.json").read_bytes())
            native_report = (target / "report" / NATIVE_REPORT).read_bytes()
            observed.update(validate_icim(observed, preparation, native, native_report, day, run))
        except EVIDENCE_ERRORS as exc:
            observed.update(timing_accepted=False, full_signal_accepted=False, timing_error=str(exc))

        slot = one([r for r in micro["observations"] if r["date"] == day and r["mode"] == "intraday"],
                   "missing_microcap_observation")
        shadow_day["microcap"] = slot
        prep = shadow_day["microcap_morning"]
        for attempt in (slot, slot.get("fallback", {})):
            if attempt.get("original_receipts") and prep["accepted"]:
                native = json.loads((out / attempt["original_receipts"] / "receipt.json").read_bytes())
                attempt["same_checkpoint_as_morning"] = native.get("checkpoint") == prep["receipt"]["checkpoint"]
        rows.append(shadow_day)
    (out / "handoff-summary.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "liuruojiang/codex-daily-automation-probe"))
    parser.add_argument("--run", type=int, default=ARMED_HANDOFF)
    parser.add_argument("--out", type=Path, default=Path("readback"))
    args = parser.parse_args()
    main(args.repo, args.run, args.out)
