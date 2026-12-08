"""Acceptance rules for isolated IC/IM handoff and dispatch provenance."""
from datetime import datetime, time
import hashlib
import re

from shadow_clock_contract import BJT, PREVIOUS_SESSION, REPORT_LIMIT, SLOTS, START_LIMIT, require, stamp

FALLBACK_PARENT = 48013968924
BOT = "github-actions[bot]"
NATIVE_REPORT = "ic_im_v1_4_realtime_signal.md"
PRODUCTS = {"IC", "IM"}
PARTIAL_FIELDS = {f"{p}.{c}" for p in PRODUCTS for c in ("grid", "total_futures")}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def is_sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def require_isolated(receipt):
    require(receipt["source"] == "cloud" and receipt["sending"] == "skipped"
            and receipt["production_writes"] is False and receipt["orders_placed"] is False,
            "shadow_isolation_unproved")


def identities(receipt, day, run):
    require_isolated(receipt)
    require(receipt["session"] == day and receipt["anchor"] == PREVIOUS_SESSION[day]
            and receipt["github_run_id"] == str(run) and receipt["smoke"] is False
            and receipt["status"] == "verified", "shadow_session_or_run_mismatch")


def icim_native(result, report_bytes, day, ledger):
    require(result["publication_mode"] == "realtime"
            and result["signal_timing"] == "intraday_hypothetical_if_now_close"
            and result["market_date"] == day
            and result["completed_day"] == result["verified_day"] == PREVIOUS_SESSION[day]
            and result["advanced_sessions"] == 0
            and result["digest"] == ledger["digest"] and result["sequence"] == ledger["sequence"],
            "icim_native_date_mode_or_ledger_mismatch")
    require(set(result["signals"]) == PRODUCTS
            and all(signal["market_date"] == day and signal["future_quote_date"] == day
                    and signal["future_quote_source"] for signal in result["signals"].values()),
            "icim_native_missing_current_product")
    require(result["report_file"] == NATIVE_REPORT and digest(report_bytes) == result["report_sha256"],
            "icim_native_report_bytes_mismatch")
    incomplete = set(result.get("incomplete_components", []))
    if result["status"] == "ok":
        require(not incomplete and result.get("signal_completeness", "complete") == "complete",
                "icim_unexpected_incomplete_fields")
        return "complete"
    require(result["status"] == result.get("signal_completeness") == "partial"
            and incomplete and incomplete <= PARTIAL_FIELDS
            and all((f"{p}.grid" in incomplete) == (f"{p}.total_futures" in incomplete) for p in PRODUCTS),
            "icim_partial_components_invalid")
    return "partial"


def morning_shown(item, day, run, strategy, *, recovery=False):
    receipt = item["receipt"]
    identities(receipt, day, run)
    require(bool(receipt.get("recovery", False)) == recovery, "wrong_preparation_stage")
    opened = stamp(receipt["started_at"]).astimezone(BJT)
    finished = stamp(receipt["finished_at"]).astimezone(BJT)
    available = stamp(item["available_at"]).astimezone(BJT)
    if not recovery:
        require(item["job_conclusion"] == "success", "morning_job_failed")
    require(opened.date().isoformat() == day and opened <= finished
            and finished.replace(microsecond=0) <= available, "morning_chronology_invalid")
    require((time(12) <= opened.time() < time(14, 12)) if recovery else
            (time(8, 30) <= opened.time() < time(12) and available.time() < time(12)
             and available.date() == opened.date()), "outside_preparation_window")
    if strategy == "icim":
        ledger = receipt["ledger"]
        require(ledger["verified_day"] == PREVIOUS_SESSION[day] and is_sha(ledger["digest"])
                and type(ledger["sequence"]) is int and ledger["sequence"] >= 0
                and type(receipt["artifact_id"]) is int and receipt["artifact_id"] > 0,
                "icim_morning_ledger_invalid")
    else:
        calendar, cp = receipt["calendar"], receipt["checkpoint"]
        require(calendar["session"] == day and calendar["previous_session"] == cp["date"] == PREVIOUS_SESSION[day]
                and type(cp["artifact_id"]) is int and cp["artifact_id"] > 0 and is_sha(cp["sha256"]),
                "microcap_morning_checkpoint_invalid")
    return receipt


def validate_icim(observed, preparation, result, report_bytes, day, run):
    receipt = observed["receipt"]
    identities(receipt, day, run)
    require(observed["job_conclusion"] == "success" and observed["runner_id"] > 0,
            "icim_runner_not_proven")
    recovered = receipt.get("used_afternoon_recovery", False)
    require(type(recovered) is bool, "recovery_flag_invalid")
    morning = morning_shown(preparation, day, run, "icim", recovery=recovered)
    require(receipt["morning_receipt_sha256"] == preparation["sha256"]
            and is_sha(preparation["sha256"]) and receipt["artifact_id"] == morning["artifact_id"]
            and receipt["ledger"] == morning["ledger"], "icim_preparation_link_or_ledger_mismatch")
    completeness = icim_native(result, report_bytes, day, morning["ledger"])
    require(receipt["report_sha256"] == result["report_sha256"] and receipt["signal_completeness"] in ({completeness, "ok"} if completeness == "complete" else {"partial"})
            and sorted(receipt.get("incomplete_components") or []) == sorted(result.get("incomplete_components", [])),
            "icim_summary_disagrees_with_native")
    due = datetime.combine(datetime.fromisoformat(day).date(), time(14, 15), BJT)
    runner, opened, prepared, gate, start, born, ready, done, available = (
        stamp(value) for value in (observed["runner_started_at"], receipt["started_at"], morning["finished_at"],
        receipt["gate_started_at"], receipt["collection_started_at"], result["generated_at"],
        receipt["report_ready_at"], receipt["finished_at"], observed["available_at"]))
    require(runner <= opened <= gate and prepared <= gate and due <= gate <= start <= born <= ready <= done
            and done.replace(microsecond=0) <= available, "icim_report_chronology_invalid")
    require((recovered and runner <= stamp(morning["started_at"])) or
            (not recovered and stamp(preparation["available_at"]) <= gate),
            "icim_preparation_was_unavailable_at_gate")
    native_generated = stamp(result["report_generated_at"])
    require(born.replace(microsecond=0) <= native_generated <= ready,
            "icim_native_report_chronology_invalid")
    delays = tuple((value - due).total_seconds() for value in (start, ready, available))
    punctual = delays[0] <= START_LIMIT and delays[1] <= REPORT_LIMIT and delays[2] <= REPORT_LIMIT
    return {"timing_accepted": punctual, "full_signal_accepted": punctual and completeness == "complete",
            "signal_completeness": completeness, "morning_link_verified": not recovered,
            "afternoon_recovery_verified": recovered, "external_availability_delay_seconds": delays[2]}


def fallback_origin(run, parent_jobs, day, mode):
    require(run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
            and run["run_attempt"] == 1
            and run["display_title"] == f"Microcap shadow clock ({mode})", "fallback_run_identity_invalid")
    actors = {run["actor"]["login"], run["triggering_actor"]["login"]}
    if BOT not in actors:
        return "manual"
    if actors != {BOT}:
        return "automation_unproven"
    target = f"fallback ({day}, {mode}, {SLOTS[mode]},"
    created = stamp(run["created_at"])
    steps = [step for job in parent_jobs if job["name"].startswith(target) and job["conclusion"] == "success"
             for step in job["steps"] if step["name"].startswith("Dispatch only the isolated slot")
             and step["conclusion"] == "success" and stamp(step["started_at"]) <= created <= stamp(step["completed_at"])]
    return "automatic" if len(steps) == 1 else "automation_unproven"
