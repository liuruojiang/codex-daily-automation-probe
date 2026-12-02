"""Ordinary-day no-dispatch requires the same original parent and formal period."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from microcap_original_handoff import verify_lineage
from microcap_recovery_plan import SCHEMA


def inputs():
    prev, day, following = '2026-12-01', '2026-12-02', '2026-12-03'
    anchor, period_sha, parent = '2026-11-26', 'a' * 64, 'b' * 64
    plan = dict(schema=SCHEMA, scheduled_task='rebalance', status='no_recovery_due', action='noop',
                run=False, required_rebalance_dates=[], sessions=[anchor, prev, day, following],
                rebalance_dates=[anchor], target=day, latest_completed_session=day, last_required_R=anchor,
                latest_checkpoint_period_anchor=anchor, latest_checkpoint_period_sha256=period_sha,
                latest_checkpoint_as_of_date=prev, latest_checkpoint_sha256=parent, latest_checkpoint_period_status='current')
    schedule = dict(date=day, is_trading_day=True, is_rebalance=False, next_session=following, source='scripts.exchange_calendar')
    result = dict(schema='member_daily_result_v1', status='OK', period_status='current', market_date=day,
                  publication_mode='close_confirmed', checkpoint_sha256=parent, period_sha256=period_sha,
                  member_count=100, observed_member_count=100, quote_coverage='100/100',
                  checkpoint_persistence={'verification': 'success', 'upload': 'success'})
    cp = dict(as_of_date=day, next_trade_date=following, strategy_sha='c'*40, period_status='current', period={'sha256': period_sha})
    period = dict(anchor_day=anchor,effective_from=prev,next_rebalance_date='2026-12-10',
                  effective_members=[{'symbol': f'{i:06}'} for i in range(100)])
    return day,plan,schedule,result,cp,period,'microcap-rebalance-20261202T071044000Z'


def test_verified_legacy_and_current_schedule():
    args = inputs()
    assert len(verify_lineage(*args)[1]) == 100
    args[2].update(actual_target=args[0],requested_recovery_date='',dispatch_key=args[-1])
    assert verify_lineage(*args)[0] == '2026-12-03'


@pytest.mark.parametrize('case',['wrong_close','wrong_original_key','different_parent','changed_period','duplicate_member','rebalance_due','partial_persistence','partial_report'])
def test_gap_does_not_close_original_handoff(case):
    day,plan,schedule,result,cp,period,title = args = inputs()
    if case == 'wrong_close':
        cp['as_of_date'] = '2026-12-01'
    elif case == 'wrong_original_key':
        schedule.update(dispatch_key='another-key',actual_target=day,requested_recovery_date='')
    elif case == 'different_parent':
        result['checkpoint_sha256'] = 'e'*64
    elif case == 'changed_period':
        cp['period']['sha256'] = 'f'*64
    elif case == 'duplicate_member':
        period['effective_members'][1] = period['effective_members'][0]
    elif case == 'rebalance_due':
        plan['required_rebalance_dates'] = [day]
    elif case == 'partial_persistence':
        result['checkpoint_persistence']['upload'] = 'failure'
    else:
        result['observed_member_count'] = 99
    with pytest.raises(ValueError):
        verify_lineage(*args)
