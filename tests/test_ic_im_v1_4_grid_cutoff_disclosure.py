from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_ic_im_v1_4_digest as digest
import ic_im_v1_4_delivery_contract as contract


def test_pinned_release_covers_both_morning_entry_points(tmp_path):
    docs = Path(__file__).resolve().parents[1] / "docs"
    raw = (docs / "ic_im_same_session_fear_20261202_v1_manifest.json").read_bytes()
    manifest = json.loads(raw)
    prior = json.loads((docs / "ic_im_fear_formal_page_20261202_v1_manifest.json").read_bytes())
    assert set(manifest["files"]) == set(prior["files"]) | {
        "run_icim_preopen_confirmation.py", "run_icim_preopen_fear.py"}
    assert set(manifest["required_local_tests"]) == set(prior["required_local_tests"]) | {
        "test_icim_preopen_confirmation.py", "test_icim_preopen_fear.py"}
    assert manifest["daily_gate_deselections"] == prior["daily_gate_deselections"]
    assert manifest["support_files"] == prior["support_files"]
    release = "20261202-same-session-fear-v1"
    assert manifest["release"] == release
    sha = "b" * 40
    proof = {"status": "verified", "release": release, "strategy_sha": sha,
             "manifest_sha256": hashlib.sha256(raw).hexdigest(), "source_sha256": manifest["files"],
             "support_sha256": manifest["support_files"], "verified_at": datetime.now(timezone.utc).isoformat()}
    path = tmp_path / "source.json"
    path.write_text(json.dumps(proof))
    assert digest.source_provenance(str(path), sha, release) == proof
    for mismatch in ({"release": prior["release"]}, {"source_sha256": prior["files"]},
                     {"manifest_sha256": "a" * 64}):
        path.write_text(json.dumps({**proof, **mismatch}))
        with pytest.raises(ValueError):
            digest.source_provenance(str(path), sha, release)


def test_redteam_release_requires_exact_updated_manifest(tmp_path):
    docs = Path(__file__).resolve().parents[1] / "docs"
    raw = (docs / "ic_im_same_session_fear_20261202_v2_manifest.json").read_bytes()
    current = json.loads(raw)
    prior = json.loads((docs / "ic_im_same_session_fear_20261202_v1_manifest.json").read_bytes())
    assert current["files"].keys() == prior["files"].keys()
    assert current["required_local_tests"] == prior["required_local_tests"]
    assert current["daily_gate_deselections"] == prior["daily_gate_deselections"]
    assert current["release"] == "20261202-same-session-fear-v2"
    sha = "b" * 40
    proof = {"status": "verified", "release": current["release"], "strategy_sha": sha,
             "manifest_sha256": hashlib.sha256(raw).hexdigest(), "source_sha256": current["files"],
             "support_sha256": current["support_files"], "verified_at": datetime.now(timezone.utc).isoformat()}
    path = tmp_path / "source.json"
    path.write_text(json.dumps(proof))
    assert digest.source_provenance(str(path), sha, current["release"]) == proof
    path.write_text(json.dumps({**proof, "source_sha256": prior["files"]}))
    with pytest.raises(ValueError):
        digest.source_provenance(str(path), sha, current["release"])


def test_morning_confirmation_requires_a_close_reading_and_completes_before_open(monkeypatch):
    day = date(2026, 12, 2)
    monkeypatch.setattr(contract, "_validation_clock",
                        lambda: datetime.fromisoformat("2026-12-03T09:30:00+08:00"))
    signal = {
        "market_date": str(day), "next_trade_date": "2026-12-03", "close_confirmed": True,
        "signal_generated_at": "2026-12-02T20:00:00+08:00",
        "grid_decision_status": "confirmed_preopen", "grid_pending_digest": "b" * 64,
        "grid_decision_deadline": "2026-12-03T09:30:00+08:00",
        "grid_decision_recorded_at": "2026-12-03T09:29:59+08:00",
        "fear_retrieved_at": "2026-12-03T09:29:58+08:00",
        "fear_fetch_started_at": "2026-12-03T09:29:55+08:00",
        "fear_source_policy_revision": contract.SOURCE_POLICY_REVISION,
        "fear_greed_index": 57.34, "fear_data_date": str(day), "fear_fallback_applied": False,
        "fear_page_updated_at": "2026-12-02T18:00:00+08:00", "fear_page_data_date": str(day),
        "fear_data_status": "retrospective_replay", "fear_latest_available_date": str(day),
        "fear_available_sources": ["page"], "fear_selected_source": "page",
        "fear_page_value": 57.34, "fear_source_url": contract.PAGE_URL,
        "fear_page_sha256": "c" * 64, "fear_cross_validation": "single_source",
        "fear_source_warning": "网页单侧观察",
    }
    contract.validate_fear_clock(signal, day, "close_confirmed")
    assert "盘前补齐" in digest.fear_observation_text(
        {"status": "ok", "market_date": str(day), "signals": {"IC": signal}})
    for changed in ({"fear_page_updated_at": "2026-12-02T14:59:59+08:00"},
                    {"grid_decision_recorded_at": signal["grid_decision_deadline"]},
                    {"fear_data_date": "2026-12-01"}):
        with pytest.raises((ValueError, RuntimeError)):
            contract.validate_fear_clock({**signal, **changed}, day, "close_confirmed")


def test_close_missing_t_shows_wait_and_expiry():
    text = digest.fear_observation_text({
        "market_date": "2026-12-02", "status": "failed",
        "fear_latest_available_date": "2026-12-01", "fear_greed_index": None})
    assert "信号日 2026-12-02" in text and "来源最新数据日 2026-12-01" in text
    assert "保留原网格仓位" in text and "收盘再按该日各项条件" in text


def test_freshness_required_by_consumer_even_with_legacy_flag():
    stale = {"market_date": "2026-12-02", "fear_fallback_applied": True,
             "fear_data_status": "close_previous_session",
             "fear_data_date": "2026-12-01", "fear_greed_index": 37.60}
    with pytest.raises(ValueError, match="信号日"):
        contract.validate_fear_clock(stale, date(2026, 12, 2), "close_confirmed")
    stale["fear_source_policy_revision"] = contract.SOURCE_POLICY_REVISION
    with pytest.raises(RuntimeError, match="旧恐慌数据"):
        contract.validate_fear_clock(stale, date(2026, 12, 2), "close_confirmed")


@pytest.mark.parametrize("units,source", [(0.0, "none"), (0.5, "fear_only"), (0.5, "both")])
def test_missed_open_keeps_position_and_original_exit_rule(monkeypatch, units, source):
    monkeypatch.setattr(contract, "_validation_clock",
                        lambda: datetime.fromisoformat("2026-12-03T20:00:00+08:00"))
    day = date(2026, 12, 2)
    record = {"market_date": str(day), "fear_source_policy_revision": contract.SOURCE_POLICY_REVISION,
              "signal_generated_at": "2026-12-02T20:02:00+08:00", "next_trade_date": "2026-12-03",
              "grid_decision_status": "expired_preopen_no_trade", "grid_action": "HOLD",
              "close_confirmed": True, "fear_fallback_applied": False,
              "fear_greed_index": None, "fear_data_date": None,
              "grid_decision_deadline": "2026-12-03T09:30:00+08:00",
              "grid_decision_recorded_at": "2026-12-03T18:00:00+08:00",
              "grid_pending_digest": "a" * 64,
              "grid_current": units, "grid_target": units,
              "grid_entry_source_current": source, "grid_entry_source_target": source,
              "grid_transition_reason": "expired_preopen_no_trade"}
    contract.validate_grid_deadline(record, day)
    assert "该次开盘保留原网格仓位" in digest.fear_observation_text(
        {"status": "ok", "market_date": str(day), "signals": {"IC": record}})
    for altered in [{"grid_target": 0.5 - units}, {"grid_entry_source_target": "valuation_only"},
                    {"grid_decision_recorded_at": "2026-12-03T09:29:59+08:00"}]:
        with pytest.raises(ValueError):
            contract.validate_grid_deadline({**record, **altered}, day)
