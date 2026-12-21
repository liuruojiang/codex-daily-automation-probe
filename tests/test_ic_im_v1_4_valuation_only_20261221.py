"""Valuation-only publication contracts. Offline boundary fixtures, no market estimates."""
from datetime import date, datetime
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_ic_im_v1_4_digest as digest
import ic_im_v1_4_delivery_contract as gate
import ic_im_put_execution_contract as puts
import plan_icim_preopen as preopen
import run_icim_intraday_cloud as cloud
from test_ic_im_v1_4_cloud_readback import sample, write_report


DAY = "2026-12-22"
NOW = datetime.fromisoformat(DAY + "T14:46:10+08:00")
BAND = ("普通底仓校准：收盘低于45%或高于55%时，次日开盘调向50%，边界不动，无整数解保留。"
        "模型核心目标 0.5 倍。缺分账净权益或实际底仓手数，实盘偏离与调量未判定。不联动保护张数。")


def modern(tmp_path, monkeypatch):
    previous = sample(tmp_path, monkeypatch)
    monkeypatch.setattr(gate, "_validation_clock", lambda: NOW)
    def convert(s):
        return (s.replace("2026-12-15", DAY).replace("2026-12-14", "2026-12-21")
                .replace("2026-12-16", "2026-12-23").replace("14:15:", "14:45:").replace("14:16:", "14:46:"))

    value = json.loads(convert(json.dumps(previous)))
    value["grid_policy_revision"] = gate.VALUATION_ONLY_GRID
    body = convert((tmp_path / value["report_file"]).read_text(encoding="utf8"))
    for product, s in value["signals"].items():
        for k in list(s):
            if k.startswith(("fear_", "jiu_")):
                del s[k]
        entry, exit_ = (.5, 1.) if product == "IC" else (.9, 1.7)
        s.update(grid_policy_revision=gate.VALUATION_ONLY_GRID, grid_transition_reason="hold_flat",
                 grid_policy=dict(entry=entry, exit=exit_, units=.5), score=1.25,
                 signal_calculation_started_at=DAY+"T14:45:01+08:00",
                 valuation_provenance=dict(mode="proxy", revision="legulegu_daily_v1",
                      market_date=DAY, proxy_anchor_date="2026-08-14", reason="未收到VIP估值快照"),
                 core_calibration=dict(revision="icim_ordinary_band_20261221_v1",
                      lower=.45, upper=.55, target_weight=.5, status="missing_economic_account", target_lots=None, model_target=.5),
                 core_calibration_text=BAND)
    rows = []
    for line in body.splitlines():
        if line.startswith("- 恐贪读数："):
            line = "- 纯估值网格：估值分 **1.250**；网格来源 \x60none\x60 → \x60none\x60。"
        elif line.startswith("- **百分位取数提示："):
            rows.append("- " + BAND)
            line = "- 底仓买 Put 按连续持仓加权平均成本满三倍兑现并重买，减持不重置成本。"
        rows.append(line.replace("独立网格（估值/恐慌）", "独立网格（纯估值）"))
    write_report(tmp_path, value, "\n".join(rows))
    return value


def test_full_intraday_without_sentiment(tmp_path, monkeypatch):
    result = modern(tmp_path, monkeypatch)
    ledger = {k: result[k] for k in ("sequence", "digest", "verified_day")}
    assert cloud.report_readback(tmp_path, result, DAY, ledger, NOW)["status"] == "verified"
    digest.validate_success_payload(result)
    for body in (digest.build_success(result, "", "")[1], digest.build_success_html(result, "")):
        assert all(word in body for word in ("纯估值网格", "普通底仓校准", "连续持仓加权平均成本"))
        assert not any(word in body for word in ("恐贪", "恐慌", "9圈", "百分位取数提示"))


def test_dated_rule_overrides_stale_release_note(tmp_path, monkeypatch):
    result = modern(tmp_path, monkeypatch)
    result["grid_release_note"] = "恐慌≤15 仍开仓"
    for body in (digest.build_success(result, "", "")[1], digest.build_success_html(result, "")):
        assert "恐慌" not in body and "IM估值≤0.9进、≥1.7出" in body
    result["market_date"] = "2026-12-18"
    assert digest.grid_release_note(result) == result["grid_release_note"]


@pytest.mark.parametrize("change", [
    {"proxy_anchor_date": "2026-08-13"}, {"fetched_at": None}, {"snapshot_sha256": "a"*64},
    {"reason": "   "}, {"reason": 123},
])
def test_mixed_proxy_rejected(change, tmp_path, monkeypatch):
    result = modern(tmp_path, monkeypatch)
    result["signals"]["IC"]["valuation_provenance"].update(change)
    with pytest.raises(ValueError):
        gate.validate_fear_publication(result)


def test_actual_valuation_is_available_before_use(tmp_path, monkeypatch):
    result = modern(tmp_path, monkeypatch)
    signal = result["signals"]["IM"]
    evidence = signal["valuation_provenance"]
    evidence.update(mode="vip_actual", real_data_date=DAY, snapshot_sha256="a"*64,
                    fetched_at=DAY+"T15:00:00+08:00", reason="当日完整VIP估值校验通过")
    with pytest.raises(ValueError):
        gate.validate_valuation_grid("IM", signal, date.fromisoformat(DAY), "realtime")
    monkeypatch.setattr(gate, "_validation_clock", lambda: NOW.replace(hour=21))
    signal.update(close_confirmed=True, persistence_eligible=True, signal_generation_timing="close_confirmed",
                  signal_generated_at=DAY+"T20:00:02+08:00", signal_calculation_started_at=DAY+"T20:00:01+08:00")

    def check():
        gate.validate_valuation_grid("IM", signal, date.fromisoformat(DAY), "close_confirmed")

    for fetched in (DAY+"T15:00:00+08:00", DAY+"T12:00:01.123456+00:00"):
        evidence["fetched_at"] = fetched
        check()
    for fetched in (None, DAY+"T19:00:00", DAY+"T14:59:59+08:00", DAY+"T20:00:02+08:00"):
        evidence["fetched_at"] = fetched
        with pytest.raises(ValueError):
            check()
    evidence.update(fetched_at=DAY+"T18:00:00+08:00", snapshot_sha256=int("1"*64))
    with pytest.raises(ValueError):
        check()


@pytest.mark.parametrize("change", [
    {"grid_target": .5}, {"score": None}, {"score": True}, {"grid_entry_source_current": "fear_only"},
    {"grid_action": "ADD_GRID"}, {"grid_transition_reason": "exit_valuation"},
    {"grid_policy": {"entry": .5, "exit": True, "units": .5}},
    {"grid_decision_status": "confirmed_preopen"}, {"fear_greed_index": 1.},
    {"jiu_reference_only": True}, {"core_calibration": None}, {"core_calibration_text": BAND + "加一手"}, {"signal_generation_timing": "close_confirmed"},
    {"signal_generated_at": DAY+"T15:05:00+08:00"}, {"valuation_provenance": {}},
])
def test_changed_valuation_data_rejected(tmp_path, monkeypatch, change):
    result = modern(tmp_path, monkeypatch)
    result["signals"]["IC"].update(change)
    with pytest.raises(ValueError):
        digest.validate_success_payload(result)


def test_close_and_thresholds(tmp_path, monkeypatch):
    result = modern(tmp_path, monkeypatch)
    monkeypatch.setattr(gate, "_validation_clock", lambda: NOW.replace(hour=21))
    for product, s in result["signals"].items():
        s.update(close_confirmed=True, persistence_eligible=True, signal_generation_timing="close_confirmed",
                 signal_generated_at=DAY+"T20:00:02+08:00",signal_calculation_started_at=DAY+"T20:00:01+08:00")
        for held, score, target, reason, action in (
            (0., s["grid_policy"]["entry"], .5, "enter_valuation_only", "ADD_GRID"),
            (.5, s["grid_policy"]["exit"], 0., "exit_valuation", "EXIT_GRID"),
            (.5, (s["grid_policy"]["entry"] + s["grid_policy"]["exit"])/2, .5, "hold_grid", "HOLD"),
        ):
            s.update(grid_current=held, grid_target=target, score=score, grid_action=action,
                     grid_transition_reason=reason, grid_entry_source_current="valuation_only" if held else "none",
                     grid_entry_source_target="valuation_only" if target else "none")
            gate.validate_valuation_grid(product, s, date.fromisoformat(DAY), "close_confirmed")


def test_legacy_pending_cutover():
    for expiry in [True, False]:
        for day, expected in [(21, "true"), (22, "false")]:
            now = NOW.replace(day=day, hour=9, minute=35 if expiry else 5)
            key = "icim-" + ("expiry-" if expiry else "preopen-") + now.date().isoformat()
            assert preopen.plan("workflow_dispatch", "", key, now, now, expiry=expiry)["eligible"] == expected


def test_pending_weighted_cost(tmp_path, monkeypatch):
    s = modern(tmp_path, monkeypatch)["signals"]["IM"]
    s.update(close_confirmed=True, v14_profit_pending=True, v14_profit_trigger_day=DAY,
             v14_core_put_profit3x_eligible=True, v14_core_put_entry_premium=100., v14_core_put_mark=299.)
    with pytest.raises(ValueError, match="weighted-cost"):
        puts.validate_execution("IM", s, is_session=gate.is_session, adjacent_session=gate.adjacent_session)
    leg = dict(contract="MO2701-P-7200", security_id=None, qty=2.)
    s.update(v14_core_put_mark=300., v14_profit_old_contract=leg["contract"], v14_profit_old_qty=2.,
             monthly_put_close_event=dict(plan=dict(new=dict(core=leg)),
                                          prices=[dict(contract=leg["contract"], day=DAY, close=300.)]))
    puts.validate_execution("IM", s, is_session=gate.is_session, adjacent_session=gate.adjacent_session)
    for change in (dict(v14_core_put_mark=301.), dict(v14_profit_old_qty=3.),
                   dict(v14_profit_old_contract="MO2702-P-7200")):
        with pytest.raises(ValueError, match="monthly closing"):
            puts.validate_execution("IM", {**s, **change}, is_session=gate.is_session, adjacent_session=gate.adjacent_session)



@pytest.mark.parametrize("mode", ["realtime", "close_confirmed"])
def test_complete_marker_roundtrip(mode, tmp_path, monkeypatch):
    import prepare_ic_im_v1_4_marker as marker
    import check_ic_im_v1_4_delivery as delivery
    result = modern(tmp_path, monkeypatch)
    result.update(publication_mode=mode)
    if mode == "close_confirmed":
        monkeypatch.setattr(gate, "_validation_clock", lambda: NOW.replace(hour=21))
        for s in result["signals"].values():
            s.update(close_confirmed=True, persistence_eligible=True, signal_generation_timing=mode,
                     signal_generated_at=DAY+"T20:00:02+08:00", signal_calculation_started_at=DAY+"T20:00:01+08:00")
    name = marker.marker_name(result)
    prefix = delivery.marker_prefix(date.fromisoformat(DAY), mode)
    for expired in (False, True):
        assert delivery.marker_exists({"artifacts":[dict(name=name, expired=expired)]}, prefix) is not expired
