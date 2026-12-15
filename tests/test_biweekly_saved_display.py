"""The renderer must distinguish retained seats, planned rotation and proof gaps."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from build_microcap_member_digest import saved_display


def display(day, *, event=None, risk=None):
    cp = dict(handoff_mode='free_biweekly_open_v1', as_of_date=day)
    if risk is not None:
        cp['member_risk'] = risk
    period = dict(effective_members=[dict(symbol=f'{n:06}') for n in range(1, 101)],
                  next_rebalance_date='2026-12-17' if not event else '2026-12-31', transition=event)
    original = dict(reused_close_checkpoint=True, warnings=['native'])
    view = saved_display(original, dict(saved_close_proof=dict(checkpoint=cp, period=period)))
    assert original == dict(reused_close_checkpoint=True, warnings=['native'])
    return view


def test_selection_without_saved_risk_must_not_publish_a_target():
    view = display('2026-12-17')
    assert view['selection_pending'] is True
    assert view['member_risk']['status'] == 'unresolved'
    assert len(view['member_risk']['unresolved']) == 100
    assert '23:00' in ''.join(view['warnings'])


@pytest.mark.parametrize('fault', ['date', 'outside', 'overlap', 'status'])
def test_risk_is_same_day_disjoint_and_consistent(fault):
    day = '2026-12-17'
    risk = dict(day=day, restricted=['000001'], unresolved=[], status='restricted')
    assert display(day, risk=risk)['member_risk'] == risk
    risk.update(dict(date=dict(day='2026-12-16'), outside=dict(restricted=['600001']),
                     overlap=dict(unresolved=['000001']), status=dict(status='verified'))[fault])
    with pytest.raises(ValueError, match='risk evidence'):
        display(day, risk=risk)


@pytest.mark.parametrize('extra,expected', [
    (dict(opening_action_reason='NO_OPEN_EVIDENCE'), '凭证不足'),
    (dict(opening_action_reason='NO_EXECUTABLE_PAIRS'), '目标与原持有的股票相同'),
    (dict(opening_action_reason='NO_EXECUTABLE_PAIRS', blocked_entries=['600001']), '没有可配对的买卖席位'),
    (dict(bought=['600001'], sold=['000001']), '模拟换入 1 只'),
    (dict(state='CARRY'), '已确认沿用'),
    (dict(state='NO_RECEIPT'), '新名单未确认'),
])
def test_transition_only_belongs_to_opening_day(extra, expected):
    event = dict(day='2026-12-18', state='READY', bought=[], sold=[])
    event.update(extra)
    view = display('2026-12-18', event=event)
    assert view['opening'] == event
    assert expected in ''.join(view['warnings'])
    later = display('2026-12-24', event=event)
    assert 'opening' not in later and 'selection_pending' not in later
    assert expected not in ''.join(later['warnings'])
