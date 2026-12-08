"""Read the actual isolated job outputs and confirm the dates and stored bytes."""
from datetime import datetime, time
import hashlib
import json
import os
from pathlib import Path

from shadow_clock_contract import BJT, require, stamp
from summarize_shadow_clock import github, summarize


def one(items, message):
    require(len(items) == 1, message)
    return items[0]


def main():
    repo, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
    out = Path("readback")
    out.mkdir(exist_ok=True)
    base = f"repos/{repo}/actions/runs/{run}"
    artifacts = json.loads(github("api", base + "/artifacts"))["artifacts"]
    jobs = json.loads(github("api", base + "/jobs"))["jobs"]

    def fetch(label, job, upload):
        record = {"artifact_name": label}
        try:
            item = one([a for a in artifacts if a["name"] == label and not a["expired"]],
                       "missing or ambiguous artifact")
            target = out / label
            github("run", "download", run, "--repo", repo, "--name", label, "--dir", str(target))
            receipt = (target / "receipt.json").read_bytes()
            record.update(receipt=json.loads(receipt), sha256=hashlib.sha256(receipt).hexdigest(),
                          artifact_id=item["id"])
            producer = one([j for j in jobs if j["name"] == job], "missing or ambiguous job")
            record["runner_started_at"] = producer["started_at"]
            step = one([s for s in producer["steps"] if s["name"] == upload], "missing upload step")
            require(step["conclusion"] == "success", "upload failed")
            record["available_at"] = max(item["created_at"], step["completed_at"], key=stamp)
            record["job_conclusion"] = producer["conclusion"]
        except (ValueError, RuntimeError, KeyError, OSError) as exc:
            record["error"] = str(exc)
        return record

    micro = summarize(repo, out, as_of=datetime.now(BJT), legacy_run=47494629623, allow_pending=True)
    rows = []
    for day in ("2026-12-09", "2026-12-10"):
        shadow_day = {"session": day}
        for strategy in ("microcap", "icim"):
            shadow_day[strategy + "_morning"] = fetch(f"shadow-morning-{strategy}-{day}",
                f"morning ({day}, {strategy})", "Preserve the morning handoff receipt")
        observed = fetch(f"shadow-icim-intraday-{day}", f"icim-intraday ({day})",
                         "Preserve the observation and its timing")
        shadow_day["icim"] = observed
        try:
            receipt, due = observed["receipt"], datetime.combine(datetime.fromisoformat(day).date(), time(14, 15), BJT)
            observed["morning_link_verified"] = (receipt["morning_receipt_sha256"] ==
                shadow_day["icim_morning"].get("sha256"))
            observed["external_availability_delay_seconds"] = (stamp(observed["available_at"]) - due).total_seconds()
            observed["timing_accepted"] = (
                observed["job_conclusion"] == "success" and receipt["status"] == "verified" and
                receipt["session"] == day and not receipt["production_writes"] and
                not receipt["orders_placed"] and receipt["sending"] == "skipped" and
                0 <= (stamp(receipt["collection_started_at"]) - due).total_seconds() <= 60 and
                0 <= (stamp(receipt["report_ready_at"]) - due).total_seconds() <= 120 and
                0 <= observed["external_availability_delay_seconds"] <= 120)
        except (KeyError, ValueError, TypeError) as exc:
            observed.update(timing_accepted=False, timing_error=str(exc))

        slot = one([r for r in micro["observations"] if r["date"] == day and r["mode"] == "intraday"],
                   "missing microcap observation")
        shadow_day["microcap"] = slot
        observed_artifact = slot if slot.get("original_receipts") else slot.get("fallback", {})
        if observed_artifact.get("original_receipts") and shadow_day["microcap_morning"].get("receipt"):
            native = json.loads((out / observed_artifact["original_receipts"] / "receipt.json").read_bytes())
            slot["same_checkpoint_as_morning"] = (native.get("checkpoint") ==
                shadow_day["microcap_morning"]["receipt"].get("checkpoint"))
        rows.append(shadow_day)
    (out / "handoff-summary.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
