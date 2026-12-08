"""Rerun adversarial cases against the actual shadow readback contracts."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys

from shadow_clock_contract import BJT, stamp
from shadow_handoff_contract import digest, validate_icim, icim_native


def main(sources, local_icim, readback, output):
    results = []
    day, run, anchor = "2026-12-08", 50001, "2026-12-07"
    baseline = json.loads((local_icim / "result.json").read_bytes())
    native_bytes = (local_icim / baseline["report_file"]).read_bytes()
    ledger = {"verified_day": anchor, "digest": baseline["digest"], "sequence": baseline["sequence"]}
    due = datetime(2026, 12, 8, 14, 15, tzinfo=BJT)
    at = lambda n: (due + timedelta(seconds=n)).isoformat()
    common = {"status": "verified", "source": "cloud", "sending": "skipped", "production_writes": False,
              "orders_placed": False, "session": day, "anchor": anchor, "github_run_id": str(run), "smoke": False}
    prep = {**common, "started_at": at(-16200), "finished_at": at(-16190), "ledger": ledger, "artifact_id": 123}
    prep_bytes = json.dumps(prep).encode()
    prepared = {"receipt": prep, "sha256": digest(prep_bytes), "available_at": at(-16185), "job_conclusion": "success"}
    report = {**common, "started_at": at(-180), "gate_started_at": at(0), "collection_started_at": at(1),
              "report_ready_at": at(80), "finished_at": at(81), "artifact_id": 123, "ledger": ledger,
              "signal_completeness": "partial", "incomplete_components": baseline["incomplete_components"],
              "report_sha256": baseline["report_sha256"], "morning_receipt_sha256": prepared["sha256"]}
    observed = {"receipt": report, "runner_id": 992, "runner_started_at": at(-200),
                "job_conclusion": "success", "available_at": at(85)}
    injected = {**baseline, "generated_at": at(3), "report_generated_at": at(79)}

    def check(name, expected, exercise):
        try:
            actual = exercise()
        except (ValueError, KeyError, TypeError) as exc:
            actual = str(exc)
        results.append({"case": name, "observed": actual, "expected": expected, "pass": actual == expected})

    def check_icim(name, expected, edit=lambda o, p, r: None):
        o, p, r = deepcopy((observed, prepared, injected))
        edit(o, p, r)
        check(name, expected, lambda: validate_icim(o, p, r, native_bytes, day, run))

    good = {"timing_accepted": True, "full_signal_accepted": False, "signal_completeness": "partial",
            "morning_link_verified": True, "afternoon_recovery_verified": False,
            "external_availability_delay_seconds": 85.0}
    good_late = {**good, "timing_accepted": False, "external_availability_delay_seconds": 121.0}
    check("authentic native report bytes bind a partial signal", "partial",
          lambda: icim_native(baseline, native_bytes, day, ledger))
    check_icim("partial can be punctual without becoming full", good)
    check_icim("same report with upload one second late", good_late, lambda o, p, r: o.update(available_at=at(121)))
    check_icim("wrong morning bytes despite all timestamps within deadline", "icim_preparation_link_or_ledger_mismatch",
               lambda o, p, r: p.update(sha256="f" * 64))
    check_icim("wrong formal artifact with exact morning receipt hash", "icim_preparation_link_or_ledger_mismatch",
               lambda o, p, r: o["receipt"].update(artifact_id=124))
    check_icim("smoke masquerading as morning handoff", "shadow_session_or_run_mismatch",
               lambda o, p, r: p["receipt"].update(smoke=True))
    check_icim("previous day inserted as current future quote", "icim_native_missing_current_product",
               lambda o, p, r: r["signals"]["IM"].update(future_quote_date=anchor))
    check_icim("different report checksum", "icim_native_report_bytes_mismatch",
               lambda o, p, r: r.update(report_sha256="0" * 64))
    check_icim("IC grid marked partial while IC total marked confirmed", "icim_partial_components_invalid",
               lambda o, p, r: r.update(incomplete_components=["IC.grid"]))
    check_icim("unverified report published before it existed", "icim_report_chronology_invalid",
               lambda o, p, r: o.update(available_at=at(75)))
    check_icim("gate ran a second before observation clock", "icim_report_chronology_invalid",
               lambda o, p, r: o["receipt"].update(gate_started_at=at(-1)))
    check_icim("no runner assigned even when jobs API yields a start timestamp", "icim_runner_not_proven",
               lambda o, p, r: o.update(runner_id=0))
    check_icim("copying current signal from a different run", "shadow_session_or_run_mismatch",
               lambda o, p, r: o["receipt"].update(github_run_id="999"))
    check_icim("claimed complete native report is still partial", "icim_summary_disagrees_with_native",
               lambda o, p, r: o["receipt"].update(signal_completeness="complete"))
    check_icim("failed morning can be recovered before gate without claiming morning success",
        {**good, "afternoon_recovery_verified": True, "morning_link_verified": False},
        lambda o, p, r: (o["receipt"].update(used_afternoon_recovery=True), p.update(available_at=at(-60)),
                         p["receipt"].update(recovery=True, started_at=at(-181), finished_at=at(-60))))
    check_icim("afternoon recovery finished after gate", "icim_report_chronology_invalid",
        lambda o, p, r: (o["receipt"].update(used_afternoon_recovery=True), p.update(available_at=at(1)),
                         p["receipt"].update(recovery=True, started_at=at(-195), finished_at=at(1))))

    dispatch = json.loads((readback / "dispatch-provenance.json").read_bytes())
    dec8 = next(row for row in dispatch["observations"] if row["date"] == day and row["mode"] == "close_confirmed")
    check("real previously punctual fallback was human-started", "manual", lambda: dec8["fallback"]["origin"])
    check("real human-started slot excluded from automatic success", False, lambda: dec8["fallback"]["automatic_punctual"])

    raw = json.loads((sources / "cloud-shadow-20261207" / "checkpoint-preupload-48012180437" /
                      "pre-upload-recovery.json").read_bytes())
    check("aborted upload retained previous checkpoint only", True, lambda: (
          raw["interrupted_checkpoint_uploaded"] is False and raw["failed_costed_nav_reused"] is False
          and raw["verified_factor_files"] == 21756 and raw["reused_proxy_files"] == 6
          and stamp(raw["start_utc"]) < stamp(raw["finished_utc"])))
    commands = subprocess.run(["node", "--test", str(Path(__file__).parent / "cloudflare-shadow-audit" / "dispatch.test.mjs"),
                               ], capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "SHADOW_EVIDENCE": str(sources)})
    (output / "cloudflare-node-results.txt").write_text(commands.stdout + commands.stderr, encoding="utf-8")
    check("Cloudflare runtime fault injections", 0, lambda: commands.returncode)
    (output / "two-strategy-audit.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Python contract checks {sum(r['pass'] for r in results)}/{len(results)}")
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main(*(Path(arg) for arg in sys.argv[1:])))
