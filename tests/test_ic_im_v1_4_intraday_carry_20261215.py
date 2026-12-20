"""Independent delivery guard for a pre-close estimate."""
from datetime import date, datetime
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_ic_im_v1_4_digest as digest
import ic_im_v1_4_delivery_contract as contract


# Exercise the previous-session feed policy before its retirement.
DAY = date(2026, 12, 18)
PRIOR = "2026-12-17"


@pytest.fixture
def estimate(monkeypatch):
    clock = datetime.fromisoformat("2026-12-18T14:20:00+08:00")
    monkeypatch.setattr(contract, "_validation_clock", lambda: clock)
    return dict(
        fear_strategy_metric="legacy_six_component_sentiment",
        market_date=DAY.isoformat(), close_confirmed=False, mode="intraday",
        signal_generation_timing="intraday_hypothetical_if_now_close",
        fear_source_warning=f"沿用上一交易日 {PRIOR}",
        fear_source_policy_revision=contract.SOURCE_POLICY_REVISION,
        fear_greed_index=37.6, fear_data_date=PRIOR, fear_previous_exchange_date=PRIOR,
        fear_latest_available_date=PRIOR, fear_data_status="intraday_previous_session",
        fear_fallback_applied=True, fear_fallback_reason="same_day_not_published",
        fear_fallback_timing="intraday", fear_available_sources=["csv", "page"],
        fear_selected_source="csv", fear_cross_validation="matched", fear_source_url=contract.CSV_URL,
        fear_csv_sha256="1" * 64, fear_page_sha256="2" * 64,
        fear_csv_observations={PRIOR: 37.6}, fear_csv_latest_date=PRIOR, fear_csv_latest_value=37.6,
        fear_page_data_date=PRIOR, fear_page_value=37.6,
        fear_page_updated_at="2026-12-18T06:19:00+08:00",
        fear_fetch_started_at="2026-12-18T14:15:00+08:00",
        fear_retrieved_at="2026-12-18T14:15:05+08:00",
        signal_generated_at="2026-12-18T14:16:00+08:00",
    )


def test_report_names_real_previous_session(estimate):
    contract.validate_fear_clock(estimate, DAY, "realtime")
    contract.validate_fear_fallback(estimate, DAY, "realtime")
    message = digest.fear_observation_text(dict(status="ok", market_date=DAY.isoformat(),
                                                signals={"IC": estimate}))
    assert PRIOR in message and "上一交易日" in message


@pytest.mark.parametrize("mode,patch", [
    ("close_confirmed", {}), ("close_confirmed", {"close_confirmed": True}),
    ("realtime", {"fear_data_date": "2026-12-16"}),
    ("realtime", {"fear_page_value": 40.0, "fear_cross_validation": "mismatch"}),
    ("realtime", {"fear_latest_available_date": DAY.isoformat()}),
    ("realtime", {"fear_fallback_applied": False}),
])
def test_intraday_carry_cannot_be_promoted(estimate, mode, patch):
    with pytest.raises((ValueError, RuntimeError)):
        contract.validate_fear_clock({**estimate, **patch}, DAY, mode)


@pytest.mark.parametrize("patch", [
    {"signal_generated_at": None}, {"signal_generation_timing": "close_confirmed"},
    {"mode": "close"}, {"fear_page_updated_at": "2026-12-17T15:00:00+08:00"},
    {"fear_fetch_started_at": "2026-12-18T08:45:00+08:00"},
    {"fear_source_warning": ""}, {"fear_retrieved_at": "2026-12-18T12:10:00+08:00"},
])
def test_carry_requires_consistent_clock_and_disclosure(estimate, patch):
    with pytest.raises(RuntimeError):
        contract.validate_source_evidence({**estimate, **patch})


def test_page_only_rejects_hidden_csv_evidence(estimate):
    row = {**estimate, "fear_available_sources": ["page"], "fear_selected_source": "page",
           "fear_cross_validation": "single_source", "fear_source_url": contract.PAGE_URL}
    for field in ("fear_csv_latest_date", "fear_csv_latest_value", "fear_csv_sha256", "fear_csv_observations"):
        row[field] = None
    contract.validate_source_evidence(row)
    with pytest.raises(RuntimeError):
        contract.validate_source_evidence({**row, "fear_csv_observations": {DAY.isoformat(): 12}})


def test_selected_source_is_exact_even_at_a_grid_boundary(estimate):
    row = {**estimate, "fear_greed_index": 15, "fear_page_value": 15.004,
           "fear_csv_latest_value": 15, "fear_csv_observations": {PRIOR: 15}}
    contract.validate_source_evidence(row)
    for changes in ({"fear_greed_index": 15.004}, {"fear_strategy_metric": None},
                    {"fear_csv_latest_value": 15.004}):
        with pytest.raises(RuntimeError):
            contract.validate_source_evidence({**row, **changes})
