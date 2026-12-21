"""Real saved monthly maintenance result plus clearly marked synthetic guards."""
from copy import deepcopy
import pytest
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import build_ic_im_v1_4_digest as digest
import ic_im_v1_4_put_display as display

FIXTURES = Path(__file__).parent / 'fixtures/icim'


def real_result():
    return json.loads((FIXTURES/'maintenance_20261016/result.json').read_text(encoding='utf-8'))


def test_real_provenance_and_candidate_identity():
    source = FIXTURES/'maintenance_20261016/result.json'
    provenance = json.loads((source.parent/'provenance.json').read_text(encoding='utf-8'))
    assert provenance['run_id'] == '38853603565'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == provenance['sha256']
    signal = real_result()['signals']['IC']
    assert signal['v14_core_put_contract'] == '510500P2612M07500'
    assert signal['put_target_contract'] == '510500P2612M06500'
    assert display.ic_contract(signal, 'current', 'core') == '510500P2612M07500'
    assert display.ic_contract(signal, 'target', 'core') == '510500P2612M06500'
    assert '17张' in digest.put_text('IC', signal, True)
    assert '510500P2612M07500' not in digest.put_text('IC', signal, True)


def test_real_builder_plain_html_separate_futures_and_today_put_without_mutation():
    item = real_result()
    before = deepcopy(item)
    subject, plain, _ = digest.build_success(item, '', '')
    html = digest.build_success_html(item, '')
    assert '月度Put需维护' in subject
    for text in (plain, html):
        assert text.count('今日（2026-10-16）') == 2
        assert text.count('2026-10-16 当天收盘完成换仓') == 2
        assert '期货：下一交易日2026-10-19研究目标' in text
        assert 'Put：2026-10-16收盘维护候选（盘尾复核）' in text
        assert '下一交易日2026-10-19研究目标 期货 / Put' not in text
        assert '当日维护候选 核心' in text
        assert '2026-10-16收盘维护候选，盘尾复核：合计17张（核心17张 510500P2612M06500' in text
        assert '2026-10-16收盘维护候选，盘尾复核：合计1.5张（核心1.5张 MO2612-P-6900' in text
        assert '不提前锁定新合约' in text
    assert item == before


def test_synthetic_pending_3x_stays_separate_from_monthly_candidate():
    signal = real_result()['signals']['IC']
    signal['v14_profit_reentry_status'] = 'scheduled_t_plus_1_open'
    signal['v14_profit_reentry_contract'] = 'SYNTHETIC_3X_REPLACEMENT'
    signal['v14_profit_reentry_pending'] = {'new_contract': 'SYNTHETIC_3X_REPLACEMENT'}
    assert display.ic_contract(signal, 'target', 'core') == signal['put_target_contract']
    assert 'SYNTHETIC_3X_REPLACEMENT' not in digest.put_text('IC', signal, True)
    assert signal['v14_core_put_contract'] == '510500P2612M07500'


def test_synthetic_wrong_node_cannot_select_monthly_candidate():
    signal = real_result()['signals']['IC']
    signal.update(market_date='2026-10-19', next_trade_date='2026-10-20',
                  option_monthly_reset_execution_date='2026-10-19')
    assert not display.monthly_candidate(signal)
    assert display.ic_contract(signal, 'target', 'core') == signal['v14_core_put_contract']


def test_saved_oct09_render_hashes_unchanged():
    provenance = json.loads((FIXTURES/'maintenance_20261016/provenance.json').read_text(encoding='utf-8'))
    item = json.loads((FIXTURES/'readiness_20261009/result.json').read_text(encoding='utf-8'))
    subject, plain, _ = digest.build_success(item, '', '')
    html = digest.build_success_html(item, '')
    actual = {k: hashlib.sha256(v.encode('utf-8')).hexdigest()
              for k, v in dict(subject=subject, plain=plain, html=html).items()}
    assert actual == provenance['oct09_render_sha256_before_patch']


def test_deferred_monthly_reference_actual_report_both_formats(monkeypatch):
    from datetime import date
    import ic_im_option_maintenance_notice as notice
    monkeypatch.setattr(notice, "MONTHLY_FROM", date(2026, 10, 16))
    item = real_result()
    for product, signal in item["signals"].items():
        signal["monthly_put_reference"] = {leg: dict(
            qty=signal[f"put_target_{leg}_qty" if product == "IC" else f"{leg}_put_target_qty_normalized"],
            contract=signal["put_target_contract" if product == "IC" else f"{leg}_put_target_contract"],
            security_id=signal.get("put_target_security_id") if product == "IC" else None)
            for leg in ("core", "momentum")}
    subject, plain, _ = digest.build_success(item, "", "")
    html = digest.build_success_html(item, "")
    for text in (plain, html):
        assert text.count("盘中参考换仓合约（未锁定）") == 2
        assert "510500P2612M06500" in text
        assert item["signals"]["IM"]["core_put_target_contract"] in text
        assert text.count("2026-10-19 收盘执行") >= 2
        assert "自行判断" not in text and "当天收盘完成换仓" not in text

    item["signals"]["IC"]["monthly_put_reference"]["core"]["qty"] += 1
    with pytest.raises(ValueError, match="选约目标"):
        digest.build_success(item, "", "")
    with pytest.raises(ValueError, match="选约目标"):
        digest.build_success_html(item, "")


def test_monthly_execution_holiday_and_bad_snapshot():
    from datetime import date
    import ic_im_option_maintenance_notice as notice
    holiday = {date(2026, 12, 18), date(2026, 12, 22)}
    session = lambda day: day.weekday() < 5 and day not in holiday
    ordinary = dict(market_date="2026-12-25", option_monthly_reset_execution_date="2026-12-25", close_confirmed=False)
    assert not notice.reminder("IC", ordinary, is_session=session)
    notice.validate_monthly("IC", ordinary, session)
    core = dict(contract="MO2703-P-5600", security_id=None, qty=1.)
    legs = dict(core=core, momentum=dict(contract=None, security_id=None, qty=0.))
    plan = dict(revision="monthly_put_next_close_20261218_v1", decision="2026-12-21",
                product="IM", execution="2026-12-23", old=legs, new=legs)
    row = dict(contract=core["contract"], security_id=None, source="中金所官方日行情", close=400., day=plan["execution"])
    event = dict(phase="close", plan=plan, prices=[row])
    signal = dict(market_date=plan["execution"], close_confirmed=True, monthly_put_close_event=event)
    notice.validate_monthly("IM", signal, session)
    assert "合约和数量未变" in notice.reminder("IM", signal, is_session=session)
    for bad in [None, dict(event, phase="open"), dict(event, prices=[]), dict(event, prices=[row,row]),
                dict(event, prices=[dict(row, source="settlement")]), dict(event, prices=[dict(row, source="Sina")]),
                dict(event, prices=[dict(row, close=0)]), dict(event, prices=[dict(row, day=plan["decision"])]),
                dict(event, plan=dict(plan, execution="2026-12-25")), dict(event, plan=dict(plan, decision="2026-12-18"))]:
        changed = dict(signal, monthly_put_close_event=bad)
        with pytest.raises(ValueError):
            notice.validate_monthly("IM", changed, session)
        assert "模型换仓" not in notice.reminder("IM", changed, is_session=session)
    with pytest.raises(ValueError):
        notice.validate_monthly("IM", dict(market_date=plan["decision"], close_confirmed=False,
                                            next_trade_date=plan["execution"], monthly_put_plan=plan), session)


def test_monthly_short_open_requires_old_hedge_quote():
    from datetime import date
    from ic_im_put_execution_contract import REVISION, _plan
    import ic_im_v1_4_delivery_contract as contract
    quotes = [dict(contract=code, security_id=None, kind=kind)
              for code, kind in [("IM2703", "future"), ("MO2703-P-5500", "option"), ("MO2703-P-5600", "option")]]
    plan = dict(product="IM", action="ENTER_SHORT_PUT", new_contract=quotes[1]["contract"], new_qty=1.,
                core_eod_contract="IM2703", signal_premium=100., execution_revision=REVISION,
                signal_day="2026-12-18", execution_day="2026-12-21", required_quotes=quotes,
                previous_anchor=dict(v14_route_state="future", verified_core_put_qty_normalized=1.5,
                                     post_core_put_contract=quotes[2]["contract"]), monthly_cap_open_qty=1.)
    check = lambda data: _plan("IM", data, "short_put", date(2026,12,18), contract.is_session, contract.adjacent_session)
    check(plan)
    for changed in [dict(plan, required_quotes=quotes[:2]), dict(plan, monthly_cap_open_qty=1.5)]:
        with pytest.raises(ValueError):
            check(changed)


@pytest.mark.parametrize("product", ["IC", "IM"])
def test_ordinary_open_binds_each_changed_identity_to_the_session(product):
    from datetime import date
    from ic_im_put_execution_contract import _validate_ordinary
    import ic_im_v1_4_delivery_contract as contract

    if product == "IC":
        old, new = "510500P2703M06250", "510500P2703M06500"
        ids, source = ("10012284", "10012285"), "Sina:dated_open"
    else:
        old, new = "MO2703-P-6200", "MO2703-P-6400"
        ids, source = (None, None), "中金所官方"
    core = dict(changed=True, old_qty=1., new_qty=1., old_contract=old, new_contract=new,
                old_security_id=ids[0], new_security_id=ids[1])
    mom = dict(changed=False, old_qty=0., new_qty=0., old_contract=None, new_contract=None)
    plan = dict(product=product, signal_day="2026-12-18", execution_day="2026-12-21",
                legs=dict(core=core, momentum=mom))
    prices = [dict(contract=code, security_id=sid, price_day=plan["execution_day"],
                   source=source, openprice=.25) for code, sid in zip((old, new), ids)]

    def check(p=plan, rows=prices):
        signal = dict(v14_ordinary_put_open_plan=p, v14_ordinary_put_open_prices=rows)
        _validate_ordinary(product, signal, date(2026, 12, 21),
                           contract.is_session, contract.adjacent_session)

    check()
    check(dict(plan, legs=dict(core=dict(core, new_contract=old, new_security_id=ids[0],
                                         new_qty=2.), momentum=mom)), prices[:1])
    for bad in [None, dict(plan, execution_day="2026-12-22"), dict(plan, signal_day="2026-12-17"),
                dict(plan, legs=dict(core=core)), dict(plan, legs=dict(core=dict(core, changed=False), momentum=mom))]:
        with pytest.raises(ValueError):
            check(bad)
    for changed in [prices[0], dict(prices[1], contract="MO2703-C-6200"), dict(prices[1], contract="MO"),
                    dict(prices[1], kind="future", contract="IM2703", source="中金所官方"),
                    dict(prices[1], source="settlement"), dict(prices[1], openprice=True),
                    dict(prices[1], price_day="2026-12-18"), dict(prices[1], security_id="wrong")]:
        with pytest.raises(ValueError):
            check(rows=[prices[0], changed])
