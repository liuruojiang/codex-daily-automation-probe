"""No-send IC/IM cloud handoff. All inputs below are offline contract fixtures."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_ic_im_v1_4_contract_adversarial_20261009 import valid_fix11_payload
import check_ic_im_v1_4_delivery as gate
import ic_im_put_execution_contract as execution
import ic_im_v1_4_delivery_contract as contract
from run_icim_intraday_cloud import report_readback


DAY = '2026-12-15'
PREVIOUS = '2026-12-14'
FINISH = datetime.fromisoformat(DAY + 'T14:16:10+08:00')
LEDGER = dict(verified_day=PREVIOUS, sequence=9, digest='a' * 64)


def write_report(folder, result, text):
    raw = text.encode('utf8')
    for name in (result['report_file'], 'diagnostic_report.md'):
        (folder / name).write_bytes(raw)
    result['report_sha256'] = sha256(raw).hexdigest()


def sample(folder, monkeypatch, *, partial=False):
    monkeypatch.setattr(contract, '_validation_clock', lambda: FINISH)
    result = valid_fix11_payload()
    timing = 'intraday_hypothetical_if_now_close'
    result.update(LEDGER, publication_mode='realtime', signal_timing=timing, advanced_sessions=0,
                  market_date=DAY, completed_day=PREVIOUS, next_trade_day='2026-12-16',
                  build=gate.FIX12_BUILD, signal_build=gate.FIX12_BUILD,
                  delivery_revision=gate.FIX12_DELIVERY_REVISION,
                  signal_rule_revision='ic_im_v1_4_im_volume_d_seller_hedge_tight_grid_20261203_v1',
                  grid_policy_revision='ic_im_or_fear15_paired_exit50_20261203_v1',
                  generated_at=DAY + 'T14:15:00.900000+08:00', report_generated_at=DAY + 'T14:16:00+08:00',
                  report_file='ic_im_v1_4_realtime_signal.md')
    if partial:
        result.update(status='partial', signal_completeness='partial',
                      incomplete_components=['IC.grid', 'IC.total_futures', 'IM.grid', 'IM.total_futures'])
    text = f'## IC / IM 1.4 实时信号（联网刷新）｜构建 {gate.FIX12_BUILD}（{DAY} 14:15:00 北京时间）\n'
    result['signals']['IM'].update(im_volume_policy_revision='im_volume_ma160_085_exit2_entry5_fast125_20261203_v1',
                                   momentum_volume_pass=True, v13_parent_puts_per_full_core=3)
    for name, row in result['signals'].items():
        row.update(mode='intraday', close_confirmed=False, market_phase='盘中',
                   v14_execution_revision=execution.REVISION, v14_opening_events=[],
                   v14_short_put_cost_basis=None, v14_short_put_open_pending=None,
                   v14_short_put_entry_price_day=None, v14_short_put_entry_premium=None,
                   signal_generation_timing=timing, signal_complete=not partial, persistence_eligible=False,
                   signal_generated_at=DAY + 'T14:15:50+08:00', state_anchor_day=PREVIOUS,
                   market_date=DAY, next_trade_date='2026-12-16', v14_build_id=gate.FIX12_BUILD,
                   v14_rule_revision=result['signal_rule_revision'], grid_policy_revision=result['grid_policy_revision'],
                   fear_source_policy_revision=contract.SOURCE_POLICY_REVISION,
                   fear_strategy_metric='legacy_six_component_sentiment',
                   fear_fetch_started_at=DAY + 'T14:15:02+08:00', fear_retrieved_at=DAY + 'T14:15:03+08:00',
                   fear_available_sources=['csv'], fear_selected_source='csv', fear_cross_validation='single_source',
                   fear_source_url=contract.CSV_URL, fear_source_warning='仅 CSV，沿用上一交易日 2026-12-14',
                   fear_data_date=PREVIOUS, fear_data_status='intraday_previous_session',
                   fear_previous_exchange_date=PREVIOUS, fear_latest_available_date=PREVIOUS,
                   fear_csv_latest_date=PREVIOUS, fear_csv_latest_value=40., fear_csv_observations={PREVIOUS: 40.},
                   fear_fallback_applied=True, fear_fallback_timing='intraday', fear_fallback_reason='same_day_not_published')
        row.update(core_current=name+"2612", core_target=name+"2612", grid_action='HOLD')
        text += (f'\n### {name} 1.4 / Fixture\n'
                 '信号日：**2026-12-15**；下一交易日：**2026-12-16**；状态：**盘中值，必须等待本交易日收盘确认**。\n')
        if partial:
            row.update(fear_greed_index=None, fear_data_date=None, fear_data_status='unavailable',
                       fear_available_sources=[], fear_selected_source=None, fear_cross_validation='unavailable',
                       fear_source_url=None, fear_csv_sha256=None, fear_csv_observations=None,
                       fear_csv_latest_date=None, fear_csv_latest_value=None, fear_latest_available_date=None,
                       fear_fallback_applied=False, fear_fallback_reason=None, fear_fallback_timing=None,
                       fear_previous_exchange_date=None, fear_unavailable_reason='未发布', fear_source_warning='未发布',
                       signal_completeness='partial', incomplete_components=['grid', 'total_futures'],
                       grid_target_confirmed=False, total_units_target_confirmed=False, grid_action='UNCONFIRMED',
                       reference_grid_target=0., reference_grid_action='HOLD', reference_grid_entry_source_target='none',
                       reference_total_units_target=.5, reference_total_units_change=0., grid_target=None,
                       grid_entry_source_target=None, total_units_target=None, total_units_change=None)
            text += ('当前总期货：0.5倍；下一交易日预估目标：N/A；净变化：N/A。\n'
                     '| 独立网格（估值/恐慌） | 0.0倍 | N/A（当日恐慌未核验） | N/A | 未确认 |\n'
                     '| **期货合计** | **0.5倍** | **N/A** | **N/A** | 网格目标未确认 |\n'
                     '- 恐贪读数：**N/A（未核验/未发布）**；数据日 `未发布`；数据状态 `unavailable`；使用口径：**以数据日及状态为准**；\n')
        else:
            text += ('**当前总期货：0.5倍；下一交易日预估目标：0.5倍；净变化：+0倍。**\n'
                     '| 独立网格（估值/恐慌） | 0.0倍 | 0.0倍 | +0倍 | T收盘信号 → T+1开盘 |\n'
                     '| **期货合计** | **0.5倍** | **0.5倍** | **+0倍** | 三条期货腿相加 |\n'
                     '- 恐贪读数：**40.0**；数据日 `2026-12-14`；数据状态 `intraday_previous_session`；'
                     '使用口径：**沿用上一交易日 2026-12-14（当日未发布；盘中预估）**；\n')
        source = "N/A（未确认）" if partial else "none"
        text = text.rstrip() + f"网格来源 `none` → `{source}`。\n"
        text += (f"| 裸滚核心袖 | 0.5倍 `{name}2612` | 0.5倍 `{name}2612` | 维持 |\n"
                 "| 动量指引袖 | 0倍（权重 0） | 0倍（权重 0） | +0倍 |\n"
                 f"- **百分位取数提示：{row['fear_source_warning']}**\n")
    write_report(folder, result, text)
    return result


@pytest.mark.parametrize('partial', [True, False])
def test_no_send_complete_or_bounded_partial(tmp_path, monkeypatch, partial):
    result = sample(tmp_path, monkeypatch, partial=partial)
    proof = report_readback(tmp_path, result, DAY, LEDGER, FINISH)
    assert proof['status'] == ('partial' if partial else 'verified')
    assert proof['products'] == dict.fromkeys(('IC', 'IM'), proof['status'])


@pytest.mark.parametrize('change', [
    {'sequence': 10}, {'signals': {'IC': {}, 'IM': {}}}, {'generated_at': DAY + 'T14:14:59+08:00'},
    {'report_generated_at': DAY + 'T14:16:12+08:00'}, {'status': 'partial'},
    {'incomplete_components': ['IC.grid']}, {'signal_timing': 'retrospective_replay'},
])
def test_invalid_manifest_never_passes(tmp_path, monkeypatch, change):
    result = sample(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        report_readback(tmp_path, dict(result, **change), DAY, LEDGER, FINISH)


@pytest.mark.parametrize('change', [
    {'signal_complete': False}, {'persistence_eligible': True}, {'mode': 'close'},
    {'signal_generated_at': None}, {'fear_fetch_started_at': DAY + 'T14:14:59+08:00'},
    {'state_anchor_day': '2026-12-11'}, {'close_confirmed': True}, {'fear_previous_exchange_date': '2026-12-13'},
])
def test_one_bad_signal_never_passes(tmp_path, monkeypatch, change):
    result = sample(tmp_path, monkeypatch)
    result['signals']['IM'].update(change)
    with pytest.raises(ValueError):
        report_readback(tmp_path, result, DAY, LEDGER, FINISH)


@pytest.mark.parametrize('fragment', ['### IC', '信号日：', '下一交易日预估目标', '独立网格', '期货合计', '沿用上一交易日'])
def test_rehashed_different_markdown_is_rejected(tmp_path, monkeypatch, fragment):
    result = sample(tmp_path, monkeypatch)
    text = (tmp_path / result['report_file']).read_text('utf8')
    write_report(tmp_path, result, text.replace(fragment, 'unexpected', 1))
    with pytest.raises(ValueError):
        report_readback(tmp_path, result, DAY, LEDGER, FINISH)


def test_report_must_belong_to_this_collection(tmp_path, monkeypatch):
    result = sample(tmp_path, monkeypatch)
    later = datetime.fromisoformat(DAY + 'T14:15:30+08:00')
    with pytest.raises(ValueError, match='outside this collection'):
        report_readback(tmp_path, result, DAY, LEDGER, FINISH, started=later)
    with pytest.raises(ValueError, match='intraday session'):
        report_readback(tmp_path, result, DAY, LEDGER, datetime.fromisoformat(DAY + 'T14:16:10+07:00'))


def test_cloud_readback_compares_intraday_lock_to_the_opened_ledger(tmp_path, monkeypatch):
    from copy import deepcopy
    from test_ic_im_v1_4_valuation_only_20261221 import modern, NOW
    import build_ic_im_v1_4_digest as digest

    # Keep the grid and report text controls. Isolate the ledger comparison
    # from the maintenance calendar, which has its own decision-day tests.
    result = modern(tmp_path, monkeypatch)
    monkeypatch.setattr(digest, "validate_success_payload", lambda payload: None)
    ledger = {k: result[k] for k in ("sequence", "digest", "verified_day")}
    plan = dict(new=dict(core=dict(contract="MO2703-P-6200", qty=1.5)))
    ledger["monthly_put_locks"] = {"IM": plan}
    def read():
        return report_readback(tmp_path, result, result["market_date"], ledger, NOW)

    with pytest.raises(ValueError, match="opened ledger"):
        read()
    result["signals"]["IM"]["monthly_put_locked"] = deepcopy(plan)
    assert read()["status"] == "verified"
    for key, wrong in (("contract", "MO2703-P-5900"), ("qty", 99.)):
        bad = deepcopy(plan)
        bad["new"]["core"][key] = wrong
        result["signals"]["IM"]["monthly_put_locked"] = bad
        with pytest.raises(ValueError, match="opened ledger"):
            read()
    del ledger["monthly_put_locks"]
    with pytest.raises(ValueError, match="opened ledger"):
        read()
