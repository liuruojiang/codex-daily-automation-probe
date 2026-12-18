"""Pre-close availability, provenance and report guards without network or ledger writes."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_icim_intraday_cloud as entry


@pytest.fixture
def native():
    day = '2026-12-18'
    anchor = '2026-08-14'
    inputs = {'anchor': anchor, 'IC': .016964, 'IM': .016964}
    rows, body = {}, 'header'
    for product in ('IC', 'IM'):
        rows[product] = dict(
            signal_generated_at=day + 'T14:15:00+08:00',
            valuation_provenance=dict(
                market_date=day, revision='legulegu_daily_v1', mode='proxy', proxy_anchor_date=anchor,
                reason='未收到VIP估值快照', auxiliary_inputs='股息和相对估值阈值沿用原冻结口径',
                gov10y=dict(revision='chinabond_10y_daily_v1', mode='frozen_fallback', used_date=anchor,
                            yield_decimal=inputs[product], reason='未接入中债当日快照',
                            source='https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh')))
        text = ('代理估值／非当日真实PE、PB：未收到VIP估值快照；可用真实数据日期 未收到/未通过校验；'
                f'代理锚点 {anchor}，按指数价格比例推算。国债利率回退：未接入中债当日快照；'
                f'沿用 {anchor} 冻结值 1.6964%，非当日利率；本次源日期 未取得（估值与期权定价共用）。'
                '股息和相对估值阈值沿用原冻结口径。')
        rows[product]['data_notes'] = [text]
        body += f'\n### {product} 1.4 / test\n**{text}**\n- 数据审计：{text}\n'
    return {'market_date': day, 'signals': rows}, body.encode(), inputs


@pytest.mark.parametrize('vip,bond', [(True, True), (False, True), (True, False), (False, False)])
def test_no_ineligible_snapshots_cross_into_realtime(vip, bond, monkeypatch, tmp_path, native):
    for key, present in [('ICIM_LEGULEGU_DAILY_SNAPSHOT', vip), ('ICIM_LEGULEGU_SNAPSHOT_FILE', vip),
                         ('ICIM_CHINABOND_SNAPSHOT_FILE', bond)]:
        monkeypatch.delenv(key, raising=False)
        if present:
            monkeypatch.setenv(key, 'must-not-leak')
    env = entry.ledger_environment(tmp_path)
    assert 'must-not-leak' not in env.values()
    assert env['ICIM_DISABLE_INTERNAL_REFRESH'] == '1' and env['ICIM_REQUIRE_MIGRATION'] == '1'
    receipt, note = entry.intraday_inputs(*native)
    assert receipt['note_sha256'] == entry.sha256(note).hexdigest()
    assert receipt['report_sha256'] == entry.sha256(native[1]).hexdigest()
    assert set(receipt['products']) == {'IC', 'IM'}
    assert all(x in note.decode() for x in ['代理', '网格', '期权', '15:00', '17:30', '2026-08-14', '1.6964%'])


@pytest.mark.parametrize('path,value', [
    ('signal_generated_at', '2026-12-18T15:00:00+08:00'),
    ('signal_generated_at', '2026-12-18T14:00:00+08:00'),
    ('signal_generated_at', '2026-12-18T14:15:00'),
    ('signal_generated_at', '2026-12-17T14:15:00+08:00'),
    ('valuation_provenance.reason', '当日完整VIP估值校验通过'),
    ('valuation_provenance.gov10y.reason', '当日中债官方10年期数据'),
    ('valuation_provenance.mode', 'vip_actual'),
    ('valuation_provenance.real_data_date', '2026-12-19'),
    ('valuation_provenance.market_date', '2026-12-17'),
    ('valuation_provenance.proxy_anchor_date', '2026-12-17'),
    ('valuation_provenance.gov10y.mode', 'official_actual'),
    ('valuation_provenance.gov10y.fetched_at', '2026-12-18T17:30:00+08:00'),
    ('valuation_provenance.gov10y.yield_decimal', float('nan')),
    ('valuation_provenance.gov10y.yield_decimal', .0169641),
    ('valuation_provenance.gov10y.yield_decimal', True),
    ('valuation_provenance.gov10y.source', 'wrong-provider'),
    ('valuation_provenance.gov10y.used_date', '2026-12-19'),
    ('valuation_provenance.gov10y', None),
    ('valuation_provenance', None),
])
def test_invalid_fallback(native, path, value):
    target = native[0]['signals']['IM']
    *parents, key = path.split('.')
    for parent in parents:
        target = target[parent]
    target[key] = value
    with pytest.raises(ValueError):
        entry.intraday_inputs(*native)


def test_report_mismatch(native):
    result, report, expected = native
    with pytest.raises(ValueError):
        entry.intraday_inputs(result, report.replace(b'1.6964%', b'1.0000%', 1), expected)
    with pytest.raises(ValueError):
        entry.intraday_inputs(result, report + '国债利率：中债官方10年期'.encode(), expected)
    for tag in ('本次源日期 未取得', '可用真实数据日期 未收到/未通过校验', '未收到VIP估值快照'):
        with pytest.raises(ValueError):
            entry.intraday_inputs(result, report.replace(tag.encode(), b'2026-12-18', 1), expected)


def test_intraday_numeric_disclosures():
    signal = dict(market_date="2026-12-09", next_trade_date="2026-12-10",
                  fear_greed_index=25.5, fear_data_date="2026-12-09", fear_data_status="current",
                  fear_fallback_applied=False, fear_source_warning="综合仅观察",
                  grid_current=0.0, grid_target=0.0, grid_action="HOLD",
                  grid_entry_source_current="none", grid_entry_source_target="none",
                  core_units_current=0.5, core_units_target=0.5, core_current="IC", core_target="IC",
                  momentum_units_current=0.25, momentum_units_target=0.25, momentum_units_change=0,
                  momentum_current_weight=0.5, momentum_next_weight=0.5,
                  total_units_current=0.75, total_units_target=0.75, total_units_change=0)
    msg = """信号日：**2026-12-09**；下一交易日：**2026-12-10**；状态：**盘中值，必须等待本交易日收盘确认**。
- 恐贪读数：**25.5**；数据日 `2026-12-09`；数据状态 `current`；使用口径：**当日读数**；网格来源 `none` → `none`。
- **百分位取数提示：综合仅观察**
| 裸滚核心袖 | 0.5倍 `IC` | 0.5倍 `IC` |
| 动量指引袖 | 0.25倍（权重 0.5） | 0.25倍（权重 0.5） | +0倍 |
| 独立网格（估值/恐慌） | 0.0倍 | 0.0倍 | +0倍 |
| **期货合计** | **0.75倍** | **0.75倍** | **+0倍** |
**当前总期货：0.75倍；下一交易日预估目标：0.75倍；净变化：+0倍。**"""
    entry._check_section(msg, signal, False)
    for field in ("综合仅观察", "0.5倍", "0.25倍", "0.0倍 | +0倍", "→ `none`"):
        with pytest.raises(ValueError):
            entry._check_section(msg.replace(field, "mismatch", 1), signal, False)
    with pytest.raises(ValueError):
        entry._check_section(msg, dict(signal, grid_action="ADD_GRID"), False)
