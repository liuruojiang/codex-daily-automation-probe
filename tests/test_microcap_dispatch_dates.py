from datetime import date

import pytest

from scripts.microcap_dispatch_dates import daily_target, recovery_request, recovery_target


DAY = date(2026, 12, 1)
NEXT = date(2026, 12, 2)
DAILY_KEY = 'microcap-daily-20261201T080000741Z'
RECOVERY_KEY = 'microcap-recovery-v1-2026-12-01'


def test_external_daily_uses_original_same_day_close():
    assert daily_target(DAILY_KEY, DAY, DAY, external=True, mode='close_confirmed', is_trading=True) == DAY


@pytest.mark.parametrize('completed', [DAY, NEXT])
def test_external_daily_cannot_relabel_an_older_slot(completed):
    with pytest.raises(ValueError, match='original slot'):
        daily_target(DAILY_KEY, NEXT, completed, external=True, mode='close_confirmed', is_trading=True)


def test_manual_daily_retains_existing_completed_session_contract():
    assert daily_target('', NEXT, DAY, external=False, mode='close_confirmed', is_trading=True) == DAY


def test_dated_recovery_holds_request_date_and_regular_check_still_uses_latest():
    assert recovery_target('rebalance_recovery', RECOVERY_KEY, DAY.isoformat(), DAY.isoformat()) == DAY.isoformat()
    assert recovery_target('rebalance', 'microcap-rebalance-20261202T071000000Z', '', NEXT.isoformat()) == NEXT.isoformat()
    with pytest.raises(ValueError, match='outside its collection window'):
        recovery_target('rebalance_recovery', RECOVERY_KEY, DAY.isoformat(), NEXT.isoformat())
    with pytest.raises(ValueError, match='differs from the dispatch key'):
        recovery_target('rebalance_recovery', RECOVERY_KEY, NEXT.isoformat(), NEXT.isoformat())


def test_maintenance_cannot_borrow_reserved_recovery_key():
    with pytest.raises(ValueError, match='matching recovery dispatch key'):
        recovery_request('maintenance', RECOVERY_KEY, '')
