from datetime import datetime
import json

import pytest

from scripts import icim_local_handoff as handoff


def clock(value):
    return datetime.fromisoformat(f"2026-12-04T{value}+08:00")


@pytest.mark.parametrize(
    "official,installed,source,proof,status,differences",
    [
        ("a", "a", "a", ("a", "a"), "aligned", set()),
        ("b", "a", "a", ("a", "a"), "handoff_required", {"installed", "source", "acceptance"}),
        ("a", "b", "b", ("b", "a"), "handoff_required", {"installed", "source", "acceptance"}),
        ("a", "a", "b", ("a", "a"), "handoff_required", {"source"}),
        ("a", "a", "a", ("a", "b"), "handoff_required", {"acceptance"}),
    ],
)
def test_version_handoff_requires_all_entry_points(
        official, installed, source, proof, status, differences):
    result = handoff.version_receipt(
        {"strategy_pin": official * 40, "workflow_sha256": "a" * 64},
        {"strategy_pin": installed * 40}, {"strategy_pin": source * 40},
        {"strategy_pin": proof[0] * 40, "workflow_sha256": proof[1] * 64},
        clock("14:14:59"))
    assert result["status"] == status
    assert set(result["differences"]) == differences
    assert result["intraday_authorized"] is False


@pytest.mark.parametrize("missing_artifact", [False, True])
def test_publication_can_change_during_same_check(tmp_path, monkeypatch, missing_artifact):
    from types import SimpleNamespace
    import sys

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    pin = "a" * 40
    pointer = {
        "automation_root": str(tmp_path), "prepared": str(tmp_path / "prepared"),
        "prepared_receipt_sha256": "b" * 64, "acceptance": str(tmp_path / "acceptance.json"),
    }
    proof_path = tmp_path / "proof.xml"
    proof_path.write_text("<report/>", encoding="utf-8")
    acceptance = {
        "pass": True, "prepared": pointer["prepared"],
        "prepared_sha256": pointer["prepared_receipt_sha256"],
        "workflow": {"strategy_pin": pin, "workflow_sha256": "a" * 64},
        "artifacts": {str(proof_path): handoff.sha(proof_path)},
    }
    if missing_artifact:
        proof_path.rename(tmp_path / "outdated.xml")
    handoff.write_new(tmp_path / "acceptance.json", acceptance)
    pointer["acceptance_sha256"] = handoff.sha(tmp_path / "acceptance.json")
    handoff.write_new(tmp_path / "icim_local_install.json", pointer)
    handoff.write_new(scripts / "realtime_daily_gate.json", {"icim_source": str(tmp_path)})
    readback = dict(installation=pointer, icim_release={"strategy_pin": pin},
                    pointer_sha256=handoff.sha(tmp_path / "icim_local_install.json"))
    workflows = iter((acceptance["workflow"], {**acceptance["workflow"], "workflow_sha256": "b" * 64}))
    installed_gate = SimpleNamespace(
        __file__=str(scripts / "run_icim_local_independent.py"),
        native_module=lambda _: object(), remote_workflow=lambda _: next(workflows),
        verify_group_evidence=lambda _: None, verify_icim=lambda *_: None)
    monkeypatch.setattr(handoff, "_load_installation", lambda _: readback)
    monkeypatch.setattr(handoff.subprocess, "check_output", lambda *_args, **_kw: pin)
    monkeypatch.setitem(sys.modules, "run_icim_local_independent", installed_gate)
    monkeypatch.setattr(sys, "path", list(sys.path))
    result = handoff.check_version(tmp_path, clock=lambda: clock("14:14:59"))
    assert result["status"] == "verification_unavailable"
    assert result["intraday_authorized"] is False
    assert ("proof.xml" if missing_artifact else "changed during") in result["errors"]["verification"]


def classification(tmp_path, start, end, *, complete=False):
    directory = tmp_path / start.replace(":", "")
    directory.mkdir()
    date = "2026-12-04"
    anchor = dict(verified_day="2026-12-03", sequence=50, digest="a" * 64)
    signal = dict(product="IC", market_date=date, mode="intraday", state_anchor_day="2026-12-03",
                  close_confirmed=False, persistence_eligible=False, signal_complete=complete)
    raw = dict(schema="icim_single_product_retry_v1", product="IC", market_date=date,
               requested_products=["IC"], observed_products=["IC"], ledger_before=anchor,
               ledger_after=anchor, persist_confirmed=False, ledger_hashes_unchanged=True,
               started_at=clock(start).isoformat(), completed_at=clock(end).isoformat(), signal=signal)
    hashes = {"before": {"j": "e" * 64}, "after": {"j": "e" * 64}}
    result_path, hashes_path = directory / "result.json", directory / "ledger_hashes.json"
    handoff.write_new(result_path, raw)
    handoff.write_new(hashes_path, hashes)
    projection = handoff.component.classify(raw, hashes, "IC", date)
    projection.update(source_result=str(result_path), source_result_sha256=handoff.sha(result_path),
                      ledger_hashes=str(hashes_path), ledger_hashes_sha256=handoff.sha(hashes_path))
    path = directory / "classification.json"
    handoff.write_new(path, projection)
    return path


def test_three_attempts_cannot_close_two_missing_slots(tmp_path):
    paths = [classification(tmp_path, f"14:{minute}:00", f"14:{minute}:45")
             for minute in (35, 40, 45)]
    before = handoff.retry_receipt("IC", "2026-12-04", paths, clock("14:54:59"))
    assert before["status"] == "open"
    assert before["slots"]["14:50"]["status"] == "awaiting_evidence"
    after = handoff.retry_receipt("IC", "2026-12-04", paths, clock("15:00:00"))
    assert after["status"] == "requires_followup"
    assert after["slots"]["14:50"]["status"] == "missed_without_disposition"
    assert after["slots"]["14:55"]["status"] == "missed_without_disposition"


def test_effective_confirmation_cancels_future_slots_but_not_earlier_gap(tmp_path):
    paths = [classification(tmp_path, "14:40:10", "14:40:45", complete=True)]
    result = handoff.retry_receipt("IC", "2026-12-04", paths, clock("15:00:00"))
    assert result["status"] == "requires_followup"
    assert result["slots"]["14:35"]["status"] == "missed_without_disposition"
    assert result["slots"]["14:45"]["status"] == "not_needed_component_confirmed"
    assert result["slots"]["14:55"]["status"] == "not_needed_component_confirmed"


def test_explicit_stop_has_evidence_and_preserves_earlier_gaps(tmp_path):
    evidence = tmp_path / "failure.json"
    handoff.write_new(evidence, {"status": "BLOCKED"})
    stop = tmp_path / "stop.json"
    handoff.write_new(stop, handoff.retry_stop(
        "IC", "2026-12-04", "prerequisite_blocked", evidence, clock("14:51:00")))
    result = handoff.retry_receipt("IC", "2026-12-04", [], clock("15:00:00"), stop)
    assert result["slots"]["14:45"]["status"] == "missed_without_disposition"
    assert result["slots"]["14:50"]["status"] == "stopped_with_evidence"
    assert result["slots"]["14:55"]["status"] == "stopped_with_evidence"
    with pytest.raises(ValueError, match="Stop evidence"):
        handoff.retry_receipt("IM", "2026-12-04", [], clock("15:00:00"), stop)
    with pytest.raises(ValueError, match="active intraday"):
        handoff.retry_stop("IC", "2026-12-04", "prerequisite_blocked", evidence, clock("15:00:00"))


def test_duplicate_or_changed_underlying_evidence_rejected(tmp_path):
    first = classification(tmp_path, "14:35:02", "14:35:45")
    other = classification(tmp_path, "14:35:59", "14:36:02")
    with pytest.raises(ValueError, match="duplicate"):
        handoff.retry_receipt("IC", "2026-12-04", [first, other], clock("15:00:00"))
    changed = json.loads(first.read_bytes())
    changed["status"] = "complete_intraday_product_signal"
    first.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="differs from its source"):
        handoff.retry_receipt("IC", "2026-12-04", [first], clock("15:00:00"))


def test_prior_retry_already_in_flight_and_no_overlap(tmp_path):
    first = classification(tmp_path, "14:35:02", "14:45:00")
    through = handoff.retry_receipt("IC", "2026-12-04", [first], clock("15:00:00"))
    assert through["slots"]["14:40"]["status"] == "previous_retry_in_flight"
    assert through["slots"]["14:45"]["status"] == "missed_without_disposition"
    other = classification(tmp_path, "14:44:59", "14:46:00")
    with pytest.raises(ValueError, match="Concurrent"):
        handoff.retry_receipt("IC", "2026-12-04", [first, other], clock("15:00:00"))
