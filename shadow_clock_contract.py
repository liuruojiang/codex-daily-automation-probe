"""Read-only verification of native Microcap observation receipts."""
from datetime import date, datetime, time, timedelta, timezone


BJT = timezone(timedelta(hours=8))
SLOTS = {"intraday": "30 5 8-10 12 *", "close_confirmed": "15 7 8-10 12 *"}
SLOT_CLOCKS = {"intraday": time(14, 15), "close_confirmed": time(16)}
PINNED_STRATEGY = "e1e014b9af50eadaa9b52d6f881e3e0855ac4846"
PINNED_AUTOMATION = "3380b6028db616d4436fa1143d34747b4e1b4a0d"
VERSIONS = {"v2.0", "v2.3", "v2.5"}
PREVIOUS_SESSION = {"2026-12-07": "2026-12-04", "2026-12-08": "2026-12-07",
                    "2026-12-09": "2026-12-08", "2026-12-10": "2026-12-09"}
START_LIMIT = 60
REPORT_LIMIT = 120


def stamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Observation timestamp has no UTC offset")
    return parsed


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def native_clock(receipt, day, mode):
    due = datetime.combine(date.fromisoformat(day), SLOT_CLOCKS[mode], BJT)
    require(stamp(receipt["collection_scheduled_at"]) == due, "scheduled_clock_mismatch")
    stages = {}
    for name in ("collect_native_same_day_inputs", "compute_native_three_versions", "render_report_without_sending"):
        matches = [stage for stage in receipt["stages"] if stage["name"] == name]
        require(len(matches) == 1 and matches[0]["exit_code"] == 0, "invalid_native_stage:" + name)
        stage = matches[0]
        stages[name] = stamp(stage["started_at"]), stamp(stage["completed_at"])
    (start, collected), (compute_start, computed), (render_start, rendered) = stages.values()
    admitted, collection_admitted, ready = (
        stamp(receipt[key]) for key in ("runner_admitted_at", "collection_admission_at", "report_ready_at")
    )
    require(admitted <= collection_admitted and due <= collection_admitted <= start <= collected
            <= compute_start <= computed <= render_start <= rendered <= ready, "invalid_native_chronology")
    return due, start, ready, collected


def verify_native(receipt, day, mode):
    due, start, ready, collected = native_clock(receipt, day, mode)
    result, calendar, checkpoint = (receipt[key] for key in ("result", "calendar", "checkpoint"))
    close = mode == "close_confirmed"
    require(receipt["mode"] == mode and calendar["session"] == day and result["market_date"] == day
            and result["publication_mode"] == mode, "native_identity_mismatch")
    anchor = calendar["previous_session"]
    require(anchor == PREVIOUS_SESSION[day] and result["anchor_date"] == checkpoint["date"] == anchor,
            "native_anchor_mismatch")
    require(receipt["strategy_sha"] == PINNED_STRATEGY and receipt["automation_sha"] == PINNED_AUTOMATION,
            "native_runtime_mismatch")
    require(receipt["sending"] == "skipped" and receipt["orders_placed"] is False
            and receipt["production_writes"] is False, "native_isolation_failed")
    cutoff = due.replace(hour=16, minute=30) if close else due.replace(hour=15, minute=0)
    require(stamp(receipt["acceptance_cutoff"]) == cutoff and receipt["report_ready_by_cutoff"] is (ready < cutoff)
            and receipt["status"] == "complete_on_time" and ready < cutoff, "native_completion_failed")
    require(result["status"] == "OK" and result["quote_coverage"] == "100/100"
            and result["hedge_source_present"] is True and result["hedge_error"] is False, "native_coverage_failed")
    require(all(start <= stamp(result[key]) <= collected for key in ("quotes_collected_at", "hedge_collected_at")),
            "native_input_chronology")
    versions = result["versions"]
    require(len(versions) == len(VERSIONS) and {row["version"] for row in versions} == VERSIONS
            and all(row["status"] == "verified" and row["market_date"] == day
                    and row["confirmed_close"] is close for row in versions), "native_version_coverage_failed")
    start_delay, report_delay = (start - due).total_seconds(), (ready - due).total_seconds()
    return {"collection_due": due.isoformat(), "collection_started": start.isoformat(), "report_ready": ready.isoformat(),
            "collection_delay_seconds": start_delay, "report_delay_seconds": report_delay,
            "test_threshold_start_seconds": START_LIMIT, "test_threshold_report_seconds": REPORT_LIMIT,
            "punctual": start_delay <= START_LIMIT and report_delay <= REPORT_LIMIT}


def verify_timing_claim(claim, native, day, mode, run_id):
    require(claim["session"] == day and claim["mode"] == mode and claim["github_run_id"] == run_id
            and claim["scheduled_github_prelaunch_utc"] == SLOTS[mode]
            and claim["production_writes"] is False, "timing_identity_mismatch")
    for key in ("collection_due", "collection_started", "report_ready"):
        require(stamp(claim[key]) == stamp(native[key]), "timing_timestamp_mismatch:" + key)
    for key in ("collection_delay_seconds", "report_delay_seconds",
                "test_threshold_start_seconds", "test_threshold_report_seconds"):
        require(type(claim[key]) in (int, float) and claim[key] == native[key], "timing_value_mismatch:" + key)
    require(claim["punctual"] is native["punctual"], "timing_flag_mismatch")


def availability(created, native):
    visible = stamp(created)
    due, ready = stamp(native["collection_due"]), stamp(native["report_ready"])
    # GitHub's artifact metadata is precise to the second.
    require(visible >= ready.replace(microsecond=0), "artifact_predates_report")
    delay = (visible - due).total_seconds()
    return delay, delay <= REPORT_LIMIT
