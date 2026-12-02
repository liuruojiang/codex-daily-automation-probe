import copy
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_ic_im_v1_4_digest as digest
import ic_im_v1_4_delivery_contract as contract
import prepare_ic_im_v1_4_marker as marker
import ic_im_v1_4_mail_transaction as mail
from datetime import date
from check_ic_im_v1_4_delivery import expected_identity_for_day, marker_prefix


def payload(monkeypatch, source="csv", missing=False):
    saved = json.loads((ROOT / "tests/fixtures/icim/readiness_20261009/result.json").read_text(encoding="utf-8"))
    clock = datetime(2026, 10, 16, 12, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(contract, "_validation_clock", lambda: clock)
    saved.update(signal_timing="retrospective_replay", report_generated_at=clock.isoformat())
    for s in saved["signals"].values():
        s.update(fear_source_policy_revision="baifenwei_either_source_20261016_v1",
                 signal_generated_at=clock.isoformat(), signal_generation_timing="retrospective_replay",
                 fear_fetch_started_at="2026-10-16T12:00:00+08:00", fear_retrieved_at="2026-10-16T12:01:00+08:00",
                 fear_greed_index=None if missing else 40., fear_data_date=None if missing else "2026-10-09",
                 fear_data_status="unavailable" if missing else "retrospective_replay", fear_fallback_applied=False,
                 fear_available_sources=[] if missing else [source],
                 fear_csv_observations={"2026-10-09": 40.} if source == "csv" and not missing else None,
                 fear_csv_latest_date="2026-10-09" if source == "csv" and not missing else None,
                 fear_csv_latest_value=40. if source == "csv" and not missing else None,
                 fear_page_value=40. if source == "page" and not missing else None, fear_selected_source=None if missing else source,
                 fear_cross_validation="unavailable" if missing else "single_source",
                 fear_source_url=None if missing else contract.CSV_URL if source == "csv" else contract.PAGE_URL,
                 fear_csv_sha256="a"*64 if source == "csv" and not missing else None,
                 fear_page_sha256="b"*64 if source == "page" and not missing else None,
                 fear_page_updated_at="2026-10-09T15:03:00+08:00" if source == "page" and not missing else None,
                 fear_page_data_date="2026-10-09" if source == "page" and not missing else None,
                 fear_latest_available_date=None if missing else "2026-10-09",
                 fear_source_warning="百分位没有合格读数" if missing else "仅取得单侧数据，未完成双侧验证",
                 fear_unavailable_reason="百分位没有合格读数" if missing else None)
        if missing:
            s.update(signal_completeness="partial", grid_target_confirmed=False, total_units_target_confirmed=False, incomplete_components=["grid", "total_futures"],
                     reference_grid_target=s["grid_current"], reference_grid_action="HOLD",
                     reference_grid_entry_source_target=s["grid_entry_source_current"],
                     reference_grid_transition_reason="fear_unavailable", reference_total_units_target=s["total_units_target"],
                     reference_total_units_change=0, grid_target=None, grid_action="UNCONFIRMED",
                     grid_entry_source_target=None, grid_transition_reason=None, total_units_target=None, total_units_change=None)
    if missing:
        saved.update(status="partial", signal_completeness="partial", incomplete_components=["IC.grid", "IC.total_futures", "IM.grid", "IM.total_futures"])
    saved["jiu_reference"] = dict(jiu_fear_greed_index=2.28, jiu_data_date="2026-10-08",
        jiu_retrieved_at=clock.isoformat(), jiu_status="reference_only", jiu_reference_only=True)
    return saved


def test_pending_close_has_its_own_noncomplete_delivery_transaction(monkeypatch):
    data = payload(monkeypatch, missing=True)
    day = date(2026, 12, 2)
    build, revision = expected_identity_for_day(day)
    data.update(market_date=str(day), completed_day=str(day), verified_day="2026-12-01",
                publication_mode="close_confirmed", build=build, delivery_revision=revision,
                digest="a"*64, pending_fear_digest="b"*64, pending_fear_parent_digest="a"*64)
    assert contract.pending_close_payload(data)
    with pytest.raises(ValueError, match="complete delivery marker"):
        marker.marker_name(data)
    transaction = mail.build_transaction(data, b"pending report", day, "close_confirmed", "pending")
    assert transaction["marker_name"] == mail.pending_marker(day, "close_confirmed")
    assert transaction["marker_name"] != marker_prefix(day, "close_confirmed") + "a"*12
    artifacts = {"artifacts": [{"name": transaction["marker_name"], "expired": False}]}
    assert mail.check_transaction(artifacts, day, "close_confirmed", "pending", None) == ("delivered", None)
    assert mail.check_transaction(artifacts, day, "close_confirmed", "normal", None) == ("due", None)
    for altered in ({"verified_day": str(day)}, {"pending_fear_parent_digest": "c"*64},
                    {"status": "ok"}, {"publication_mode": "realtime"}):
        with pytest.raises(ValueError):
            contract.pending_close_payload({**data, **altered})
    stale = {k: v for k, v in data.items() if not k.startswith("pending_fear_")}
    with pytest.raises(ValueError, match="original pending checkpoint"):
        marker.marker_name(stale)


@pytest.mark.parametrize("source", ["csv", "page"])
def test_one_source_and_jiu_survive_mail_and_marker(monkeypatch, source):
    data = payload(monkeypatch, source)
    original = copy.deepcopy(data)
    subject, text, _ = digest.build_success(data, "", "")
    html = digest.build_success_html(data, "")
    assert "未完成双侧验证" in text and "未完成双侧验证" in html
    assert "9圈恐慌贪婪指数：2.28" in text and "数据日不同" in html
    assert "仅供参考，不参与网格信号" in digest.grid_reason("IC", {**data["signals"]["IC"], **data["jiu_reference"]})
    assert marker.marker_name(data)
    assert data == original


def test_no_fear_keeps_partial_mail_and_other_modules(monkeypatch):
    data = payload(monkeypatch, missing=True)
    subject, text, _ = digest.build_success(data, "", "")
    html = digest.build_success_html(data, "")
    assert "网格未确认" in subject and "其他模块照常展示" in text
    assert "Put" in text and "动量" in text and "N/A" in html
    assert marker.marker_name(data)
    assert data["signals"]["IC"]["grid_target"] is None


def test_partial_does_not_allow_hidden_grid_change(monkeypatch):
    data = payload(monkeypatch, missing=True)
    data["signals"]["IC"]["reference_grid_target"] = .5
    with pytest.raises(ValueError, match="preserve grid state"):
        digest.validate_success_payload(data)


def test_missing_fear_cannot_disguise_complete_or_create_marker(monkeypatch):
    data = payload(monkeypatch, missing=True)
    data.update(status="ok", signal_completeness="complete")
    for signal in data["signals"].values():
        for field in ("grid_target", "grid_action", "grid_entry_source_target", "grid_transition_reason", "total_units_target", "total_units_change"):
            signal[field] = signal["reference_" + field]
    for boundary in [digest.validate_success_payload, marker.marker_name]:
        with pytest.raises(ValueError, match="missing Fear"):
            boundary(data)


def test_missing_fear_cannot_hide_one_component_from_manifest(monkeypatch):
    data = payload(monkeypatch, missing=True)
    data["incomplete_components"].remove("IM.total_futures")
    with pytest.raises(ValueError, match="partial publication manifest"):
        marker.marker_name(data)


def test_dynamic_page_documents_can_differ_when_semantic_observation_matches(monkeypatch):
    data = payload(monkeypatch, source="page")
    data["signals"]["IM"]["fear_page_sha256"] = "c" * 64
    digest.validate_success_payload(data)
    assert digest.build_success(data, "", "")[0]


def test_cross_product_page_update_times_must_match(monkeypatch):
    data = payload(monkeypatch, source="page")
    data["signals"]["IM"]["fear_page_updated_at"] = "2026-10-09T15:04:00+08:00"
    with pytest.raises(ValueError, match="snapshots disagree"):
        digest.validate_success_payload(data)


def test_cross_product_selected_values_must_match_even_if_each_is_valid(monkeypatch):
    data = payload(monkeypatch, source="page")
    data["signals"]["IM"].update(fear_greed_index=20., fear_page_value=20.)
    with pytest.raises(ValueError, match="snapshots disagree"):
        digest.validate_success_payload(data)
