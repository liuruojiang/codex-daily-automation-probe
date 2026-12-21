from datetime import date
from pathlib import Path
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import icim_close_delivery_status as status


DAY = date(2026, 12, 4)
PIN = "b" * 40
OLD = "a" * 40
REPOSITORY = "liuruojiang/codex-daily-automation-probe"


@pytest.mark.parametrize(
    "created, clock, expected",
    [
        ("04T09:17:00Z", "04T09:17:00Z", "due"),
        ("04T09:17:00Z", "04T10:29:59Z", "due"),
        ("04T10:29:59Z", "04T10:30:00Z", "outside_window"),
        ("04T09:17:00Z", "05T09:17:00Z", "outside_window"),
        ("04T09:16:59Z", "04T09:17:00Z", "outside_window"),
        ("04T09:17:01Z", "04T09:17:00Z", "outside_window"),
        ("05T09:17:00Z", "05T09:17:00Z", "exchange_closed"),
    ],
)
def test_schedule_never_runs_same_day_producer_outside_window(created, clock, expected):
    result, day = status.readiness_slot("2026-12-" + created, status.aware_clock("2026-12-" + clock))
    assert result == expected and day == "2026-12-" + created[:2]
    if expected == "due":
        status.verify_readiness_window(day, status.aware_clock("2026-12-" + clock))


def test_schedule_checks_exchange_holiday_and_rejects_cross_day_clock():
    # National Day 2026 is a Thursday, despite matching the weekday cron.
    clock = "2026-10-01T09:17:00Z"
    assert status.readiness_slot(clock, status.aware_clock(clock)) == ("exchange_closed", "2026-10-01")
    with pytest.raises(ValueError, match="original same-day window"):
        status.verify_readiness_window("2026-12-04", status.aware_clock("2026-12-05T09:17:00Z"))


def make_run(run_id, start, *, attempt=1, conclusion="success", branch="main"):
    return {"repository": {"full_name": REPOSITORY}, "head_branch": branch, "id": run_id,
            "path": ".github/workflows/" + status.READINESS_WORKFLOW,
            "head_sha": "0" * 40, "created_at": f"2026-12-04T{start}:00Z", "event": "schedule",
            "status": "completed", "run_attempt": attempt, "conclusion": conclusion}


def make_artifact(run, qualifier, pin, clock, *, attempt=None, day=DAY):
    attempt = run["run_attempt"] if attempt is None else attempt
    return {"name": f"icim-close-readiness-{day}-{pin}-{attempt}-{qualifier}",
            "id": run["id"] * 100 + attempt, "digest": "sha256:" + "0" * 64, "expired": False,
            "created_at": f"2026-12-04T{clock}:00Z",
            "workflow_run": {"id": run["id"], "head_sha": run["head_sha"]}}


def test_readiness_keeps_original_failure_and_proves_current_recovery():
    original = make_run(1, "09:17", conclusion="failure")
    recovery = make_run(2, "10:10", attempt=2)
    unrelated = make_run(3, "10:20", branch="preview")
    red = make_artifact(original, "failed", OLD, "09:40")
    green = make_artifact(recovery, "ready", PIN, "10:19")
    artifacts = {
        1: [red, make_artifact(original, "ready", PIN, "10:41", day=date(2026, 12, 3))],
        2: [green, make_artifact(recovery, "failed", PIN, "10:18", attempt=3)],
        3: [make_artifact(unrelated, "ready", PIN, "10:22")],
    }

    def api(path):
        if path.startswith("/workflows/"):
            assert "branch=main" in path and "status=completed" in path
            return {"workflow_runs": [unrelated, recovery, original]}
        return {"artifacts": artifacts[int(path.split("/")[2])]}

    receipts = status.official_preview_receipts(api, REPOSITORY, DAY, PIN, status.aware_clock("2026-12-04T12:00:00Z"))
    assert [(item["run_id"], item["status"], item["same_strategy"]) for item in receipts] == [
        (2, "ready", True), (1, "failed", False)
    ]
    assert status.readiness_resolution(receipts) == {
        "status": "recovered", "run_id": 2, "attempt": 2, "previous_run_id": 1, "previous_attempt": 1
    }
    receipts[0]["started_at"] = "2026-12-04T17:25:00+08:00"
    assert status.readiness_resolution(receipts)["status"] == "unresolved_concurrent_failure"
    receipts[0]["same_strategy"] = False
    assert status.readiness_resolution(receipts)["status"] == "no_current_strategy_receipt"


def test_rerun_uses_actual_attempt_start_and_keeps_independent_failure_receipt():
    failed = make_run(4, "09:17", conclusion="failure")
    recovered = make_run(4, "09:17", attempt=2)
    recovered["run_started_at"] = "2026-12-04T10:10:00Z"
    red = make_artifact(failed, "failed", PIN, "09:30")
    green = make_artifact(recovered, "ready", PIN, "10:15")

    def api(path):
        if path == "/runs/4/attempts/1":
            return failed
        if path.startswith("/workflows/"):
            return {"workflow_runs": [recovered]}
        return {"artifacts": [red, green]}

    receipts = status.official_preview_receipts(api, REPOSITORY, DAY, PIN, status.aware_clock("2026-12-04T12:00:00Z"))
    assert status.readiness_resolution(receipts) == {
        "status": "recovered", "run_id": 4, "attempt": 2, "previous_run_id": 4, "previous_attempt": 1
    }


@pytest.mark.parametrize("kind, stages", [("readiness", ("scope", "regression", "readiness")),
                                          ("close", ("preflight", "regression", "send"))])
def test_first_blocking_stage_is_recorded_even_when_later_jobs_are_skipped(kind, stages):
    classify = status.readiness_result if kind == "readiness" else status.close_result
    for stage in stages:
        results = {name: "success" if index < stages.index(stage) else "skipped"
                   for index, name in enumerate(stages)}
        results[stage] = "failure"
        assert classify(results, "due", "") == ("failed", stage)


def test_job_success_alone_never_confirms_delivery_or_unqualified_readiness():
    assert status.close_result(dict(preflight="success", regression="success", send="success"), "scheduled", "") == ("unconfirmed", "send")
    assert status.close_result(dict(preflight="success", regression="success", send="success"), "scheduled", "delivered") == ("delivered", "send")
    assert status.close_result(dict(preflight="success", regression="skipped", send="skipped"), "scheduled", "already_delivered") == ("already_delivered", "preflight")
    assert status.readiness_result(dict(scope="success", regression="success", readiness="success"), "due", "pending") == ("pending", "readiness")


def test_preview_and_close_reporting_has_no_smtp_or_formal_publication_dependency():
    ready = yaml.safe_load((ROOT / ".github/workflows" / status.READINESS_WORKFLOW).read_text(encoding="utf-8"))
    close = yaml.safe_load((ROOT / status.WORKFLOW).read_text(encoding="utf-8"))
    assert ready["permissions"] == close["permissions"] == {"contents": "read", "actions": "read"}
    assert close["jobs"]["send"]["needs"] == ["preflight", "regression"]
    assert close["jobs"]["close_status"]["needs"] == ["preflight", "regression", "send"]
    assert "always()" in close["jobs"]["close_status"]["if"]
    assert close["jobs"]["close_status"]["continue-on-error"] is True
    assert "always()" in ready["jobs"]["readiness_status"]["if"]
    for job in (close["jobs"]["close_status"], ready["jobs"]["readiness_status"]):
        assert "secrets" not in str(job) and "send_report" not in str(job)
        assert "icim-status/status.json" in str(job)
    producer = close["jobs"]["send"]
    delivery_proof = producer["outputs"]["delivery_proof"]
    for name in ("send_intent", "upload_ledger", "send_gmail", "smtp_receipt", "delivered_marker"):
        assert f"steps.{name}.outcome == 'success'" in delivery_proof


def test_read_only_probe_waits_without_masking_failures():
    jobs = dict(preflight="success", regression="skipped", send="skipped")
    for expected in ("probe_ready", "waiting_valuation"):
        assert status.close_result(jobs, "scheduled", "", expected) == (expected, "preflight")
        assert status.close_result({**jobs, "preflight":"failure"}, "scheduled", "", expected) == ("failed","preflight")
    assert status.close_result(jobs, "scheduled", "") == ("unconfirmed", "preflight")
