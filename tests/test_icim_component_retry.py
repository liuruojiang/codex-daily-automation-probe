from datetime import date

import pytest

from scripts.classify_icim_component_retry import classify


@pytest.fixture
def evidence():
    anchor = dict(verified_day='2026-11-30', sequence=47, digest='a' * 64)
    value = dict(schema='icim_single_product_retry_v1', product='IC', requested_products=['IC'],
                 observed_products=['IC'], market_date='2026-12-01',
                 started_at='2026-12-01T14:35:00+08:00', completed_at='2026-12-01T14:35:20+08:00',
                 persist_confirmed=False, ledger_before=anchor, ledger_after=dict(anchor),
                 ledger_hashes_unchanged=True, signal=dict(product='IC', market_date='2026-12-01',
                 state_anchor_day='2026-11-30', mode='intraday', close_confirmed=False,
                 persistence_eligible=False, signal_complete=True))
    return value, {'before': {'journal': 'b' * 64}, 'after': {'journal': 'b' * 64}}


@pytest.mark.parametrize('native_date_type', [False, True])
def test_exact_component_date_allows_complete_product_only(evidence, native_date_type):
    result, hashes = evidence
    if native_date_type:
        result['market_date'] = date(2026, 12, 1)
        result['signal']['market_date'] = date(2026, 12, 1)
        result['signal']['state_anchor_day'] = date(2026, 11, 30)
    receipt = classify(result, hashes, 'IC', '2026-12-01')
    assert receipt['status'] == 'complete_intraday_product_signal'
    assert receipt['signal_complete'] is True and receipt['pair_status'] == 'partial'
    assert receipt['persistence_eligible'] is False


def test_unconfirmed_native_component_stays_unconfirmed(evidence):
    result, hashes = evidence
    result['signal']['signal_complete'] = False
    assert classify(result, hashes, 'IC', '2026-12-01')['status'] == 'component_unconfirmed'


@pytest.mark.parametrize('mutate,match', [
    (lambda x, _: x['signal'].update(market_date='2026-11-30'), 'does not match'),
    (lambda x, _: x.update(completed_at='2026-12-01T15:00:00+08:00'), 'outside'),
    (lambda _, h: h['after'].update(journal='c' * 64), 'integrity'),
    (lambda x, _: x['signal'].update(persistence_eligible=True), 'does not match'),
])
def test_rejects_invalid_session_or_ledger_state(evidence, mutate, match):
    result, hashes = evidence
    mutate(result, hashes)
    with pytest.raises(ValueError, match=match):
        classify(result, hashes, 'IC', '2026-12-01')
