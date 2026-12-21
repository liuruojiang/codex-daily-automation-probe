"""Check the report envelope and each signal independently of the producing repository."""
from copy import deepcopy

import pytest

from test_ic_im_v1_4_valuation_only_20261221 import DAY, NOW, digest, gate, modern


@pytest.mark.parametrize("level", ["header", "IC", "IM"])
def test_reject_conflicting_completion_markers(tmp_path, monkeypatch, level):
    original = modern(tmp_path, monkeypatch)
    digest.validate_success_payload(original)
    for field, value in (
        ("reference_grid_target", None), ("reference_total_units_target", .5),
        ("reference_total_units_change", 0.), ("grid_unconfirmed_reason", ""),
        ("pending_fear_digest", None), ("grid_pending_digest", "a" * 64),
        ("grid_decision_status", "expired_preopen_no_trade"),
        ("incomplete_components", ["grid"]), ("incomplete_components", None),
        ("incomplete_components", 0), ("incomplete_components", False),
        ("incomplete_components", {}), ("incomplete_components", ""),
        ("signal_complete", False), ("signal_complete", 1), ("signal_completeness", "partial"),
        ("grid_target_confirmed", 1), ("total_units_target_confirmed", False),
        ("diagnostic_only", True), ("diagnostic_only", 0), ("calendar_provisional", ""),
        ("calendar_provisional", True), ("v14_action", "HOLD_FAIL_CLOSED"),
        ("input_evidence_status", "incomplete"), ("input_evidence_status", None),
        ("close_confirmed", 0), ("persistence_eligible", True),
    ):
        payload = deepcopy(original)
        row = payload if level == "header" else payload["signals"][level]
        row[field] = value
        with pytest.raises(ValueError):
            gate.validate_fear_publication(payload)
        with pytest.raises(ValueError):
            digest.validate_success_payload(payload)


@pytest.mark.parametrize("close", [False, True])
def test_optional_header_flags_do_not_replace_missing_leg_flags(tmp_path, monkeypatch, close):
    result = modern(tmp_path, monkeypatch)
    if close:
        monkeypatch.setattr(gate, "_validation_clock", lambda: NOW.replace(hour=20))
        result.update(publication_mode="close_confirmed", signal_timing="close_confirmed")
        for signal in result["signals"].values():
            signal.update(signal_calculation_started_at=DAY+"T17:00:00+08:00",
                          signal_generated_at=DAY+"T17:00:01+08:00", signal_generation_timing="close_confirmed",
                          close_confirmed=True, persistence_eligible=True)
    gate.validate_fear_publication(result)
    for row in (result, *result["signals"].values()):
        row.update(signal_complete=True, close_confirmed=close, persistence_eligible=close,
                   diagnostic_only=False, calendar_provisional=False, input_evidence_status="complete",
                   signal_completeness="complete", incomplete_components=[])
    gate.validate_fear_publication(result)
    for field in ("signal_complete", "persistence_eligible", "close_confirmed"):
        payload = deepcopy(result)
        del payload["signals"]["IM"][field]
        with pytest.raises(ValueError):
            gate.validate_fear_publication(payload)


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("phase", ["current", "target"])
def test_consistent_totals_cannot_mask_invalid_core(product, phase, tmp_path, monkeypatch):
    signal = modern(tmp_path, monkeypatch)["signals"][product]
    gate.validate_quantities(product, signal)
    signal["core_units_" + phase] += 5
    signal["total_units_" + phase] += 5
    signal["total_units_change"] += 5 if phase == "target" else -5
    with pytest.raises(ValueError, match="core position"):
        gate.validate_quantities(product, signal)
