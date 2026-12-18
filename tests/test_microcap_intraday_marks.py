"""Exercise the late-afternoon purchase-mark gate with no network or strategy credentials."""
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import microcap_open as mo

DAY = '2026-12-18'
CODE = '002910'


def at(hms):
    return datetime.fromisoformat(DAY + 'T' + hms + '+08:00')


@pytest.fixture
def marks(monkeypatch, tmp_path):
    row = [''] * 49
    row[:7] = ['v_sz002910="51', 'test', CODE, '10.00', '10.00', '10.00', '42']
    row[30], row[47], row[48] = '20261218141454', '11.00', '9.00'
    held = dict(market_date=DAY, collected_at=at('14:15:17').isoformat(),
                rows=[dict(quote_time=at('14:14:33')), dict(quote_time=at('14:15:06'))])
    calls = []
    clock = [at('14:15:19'), at('14:15:20')]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[min(len(calls), 1)].astimezone(tz)

    def fetch(codes, out, prefix):
        calls.append(prefix)
        return {CODE: row}

    def valid(quoted, fetched, session, now):
        return (quoted.date().isoformat() == session and quoted <= fetched <= now
                and now - quoted <= timedelta(seconds=120))

    base = SimpleNamespace(parse_realtime_source_timestamp=lambda x: x,
                           realtime_quote_clock_is_valid=valid)
    monkeypatch.setitem(sys.modules, 'microcap_top100_mom16_biweekly_live_v2_0',
                        SimpleNamespace(realtime_core=SimpleNamespace(base_mod=base)))
    monkeypatch.setattr(mo, 'datetime', Clock)
    monkeypatch.setattr(mo, 'quote_rows', fetch)
    return SimpleNamespace(row=row, held=held, calls=calls, clock=clock,
                           fetch=lambda: mo.market([CODE], DAY, 'intraday', tmp_path, member_quotes=held))


@pytest.mark.parametrize('timestamp', ['20261218141454', '20261218141500', '20261218141501',
                                       '20261218141320', '20261218141520'])
def test_last_trade_is_not_the_request_clock(marks, timestamp):
    marks.row[30] = timestamp
    assert marks.fetch()[CODE][3] == Decimal('10.00')
    assert marks.calls == ['open']


@pytest.mark.parametrize('field,value,reason', [
    (30, '20261217141454', 'wrong-day'),
    (30, '20261218141319', 'stale'),
    (30, '20261218141521', 'future'),
    (30, '2026121814152', 'timestamp'),
    (1, '', 'identity'),
    (0, 'v_sh002910="51', 'identity'),
    (2, '000001', 'identity'),
    (6, '0', 'suspension'),
    (6, 'Infinity', 'volume'), (6, '1E10000', 'volume'), (6, 'NaN', 'volume'),
    (3, '11.01', 'price limit'),
    (47, '11.01', 'price limit'),
])
def test_reject_stale_inconsistent_or_untradeable_marks(marks, field, value, reason):
    marks.row[field] = value
    with pytest.raises(ValueError, match=reason):
        marks.fetch()


@pytest.mark.parametrize('stamp', [
    '2026-12-18T14:14:59+08:00', '2026-12-18T14:15:17', '2026-12-18T14:15:17+00:00',
    '2026-12-17T14:15:17+08:00', '2026-12-18T14:15:20+08:00',
])
def test_invalid_basket_collection_blocks_before_request(marks, stamp):
    marks.held['collected_at'] = stamp
    with pytest.raises(ValueError, match='outside intraday slot'):
        marks.fetch()
    assert not marks.calls


def test_utc_collection_matches_beijing_and_accepts_exact_start(marks):
    marks.held['collected_at'] = '2026-12-18T06:15:00Z'
    marks.held['rows'][-1]['quote_time'] = at('14:15:00')
    marks.clock[0] = at('14:15:00')
    assert marks.fetch()[CODE]


@pytest.mark.parametrize('start,end,requests', [
    ('14:14:59', '14:15:20', 0), ('15:00:00', '15:00:01', 0),
    ('14:15:19', '15:00:00', 1), ('14:15:19', '14:15:18', 1),
])
def test_actual_slot_and_response_deadline(marks, start, end, requests):
    marks.clock[:] = [at(start), at(end)]
    with pytest.raises(ValueError, match='outside intraday slot'):
        marks.fetch()
    assert len(marks.calls) == requests


@pytest.mark.parametrize('stamp,reason', [
    ('14:10:05', 'five minutes'), ('14:15:18', 'cannot align'),
])
def test_alignment_and_future_basket(marks, stamp, reason):
    marks.held['rows'][0]['quote_time'] = at(stamp)
    with pytest.raises(ValueError, match=reason):
        marks.fetch()


@pytest.mark.parametrize('index,value', [(5, '10.01'), (1, 'ST test')])
def test_frozen_price_and_risk_still_checked(marks, tmp_path, index, value):
    marks.row[index] = value
    available = {key: ('name', *map(Decimal, ('10', '10', '9', '11'))) for key in ['000001', CODE]}
    for row, symbol in zip(marks.held['rows'], ['000001', '000002']):
        row['symbol'] = symbol
    with pytest.raises(ValueError, match='frozen open'):
        mo.settled_rotation(['000001', '000002'], [CODE, '000002'], marks.held,
                            available, DAY, 'intraday', tmp_path)


def test_close_has_no_preclose_grace(marks, tmp_path):
    marks.clock[:] = [at('15:01:00')] * 2
    marks.row[30] = '20261218145959'
    with pytest.raises(ValueError, match='opening clock'):
        mo.market([CODE], DAY, 'close_confirmed', tmp_path)


@pytest.mark.parametrize("volume", ["Infinity", "1E10000", "NaN", "0", "-1"])
def test_sealed_volume_restricts_only_the_bad_row(volume):
    def record(symbol, size):
        return [symbol, "test", "10", "10", size, "20261218093500", "11", "9"]
    frozen = dict(observed_at=DAY+"T09:35:01+08:00", batch_sha256=["a"*64],
                  rows=[record(CODE, volume), record("000001", "1.5")])
    good, blocked = mo.sealed_opening(frozen, [CODE, "000001"], DAY)
    assert set(good) == {"000001"} and set(blocked) == {CODE}
