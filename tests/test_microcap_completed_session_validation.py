"""Run the real workflow resolver under an explicit software midnight clock."""
from contextlib import redirect_stdout
from datetime import date, datetime
import io
from pathlib import Path
import sys
import types
from unittest.mock import patch

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]


def resolve(*, validation, persist='false', external='false', completed='2026-11-12',
            key='', mode='close_confirmed', prepare='false', observed='2026-11-13T00:30:00+08:00'):
    flow=yaml.load((ROOT/'.github/workflows/microcap-member-daily.yml').read_text(encoding='utf-8'),Loader=yaml.BaseLoader)
    step=next(s for s in flow['jobs']['send']['steps'] if s.get('name')=='Resolve independent completed session')
    assert step['env']['CATCH_UP'] == "${{ inputs.catch_up_date }}"
    body=step['run'].split('\n',1)[1].rsplit('\nPY',1)[0]
    # Only wall-clock and calendar transport are software adapters. Execute
    # the actual resolver and its original guard, without faking a run result.
    body=body.replace('from datetime import datetime','')
    body=body.replace("'../automation/scripts'", repr(str(ROOT/'scripts')))
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            instant=datetime.fromisoformat(observed)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    calendar=types.ModuleType('scripts.exchange_calendar')
    calendar.sessions_for_day=lambda _: (date(2026,11,12),date(2026,11,13))
    calendar.latest_completed_session=lambda: date.fromisoformat(completed)
    output=io.StringIO()
    with patch.dict('os.environ',dict(MODE=mode,VALIDATE=validation,CLOUD_PREPARE=prepare,CATCH_UP='',ROUTE_DATE='',
            PERSIST_CHECKPOINT=persist,EXTERNAL_SCHEDULE=external,DISPATCH_KEY=key)), \
         patch.object(sys,'path',list(sys.path)), \
         patch.dict(sys.modules,{'scripts.exchange_calendar':calendar}),redirect_stdout(output):
        try:
            exec(compile(body,'actual-daily-session-resolver','exec'),{'datetime':Clock})
        except SystemExit as done:
            if done.code != 0:
                raise
    return output.getvalue()


def test_readonly_midnight_validation_uses_actual_completed_day_without_retagging():
    assert resolve(validation='true')=='trading=true\ncatch_up=\ndate=2026-11-12\n'


@pytest.mark.parametrize('validation,persist,external',[
    ('false','false','false'),('true','true','false'),('true','false','true')])
def test_sending_persistence_or_external_schedule_keeps_same_day_close_guard(validation,persist,external):
    message = 'original slot' if external == 'true' else 'earlier completed session'
    with pytest.raises(ValueError,match=message):
        resolve(validation=validation,persist=persist,external=external,
                key='microcap-daily-20261112T080000000Z' if external == 'true' else '')


def test_same_completed_day_still_follows_original_normal_path():
    assert resolve(validation='false',completed='2026-11-13')=='trading=true\ncatch_up=\ndate=2026-11-13\n'


def test_delayed_external_slot_cannot_adopt_tomorrows_close():
    with pytest.raises(ValueError, match='original slot'):
        resolve(validation='false', external='true', completed='2026-11-13',
                key='microcap-daily-20261112T080000000Z', observed='2026-11-13T16:20:00+08:00')


@pytest.mark.parametrize('key,mode', [
    ('microcap-daily-20261112T080000000Z', 'close_confirmed'),
    ('microcap-daily-20261113T080000000Z', 'close_confirmed'),
    ('microcap-daily-20261112T080000000Z', 'realtime'),
    ('microcap-daily-20261113T080000000Z', 'realtime'),
    ('microcap-prepare-2026-11-12', 'close_confirmed'),
    ('microcap-prepare-2026-11-13', 'close_confirmed'),
])
def test_reserved_slot_cannot_be_reinterpreted_as_manual_delivery(key, mode):
    with pytest.raises(ValueError, match='reserved'):
        resolve(validation='false', key=key, mode=mode, completed='2026-11-13',
                observed='2026-11-13T16:20:00+08:00')


def test_external_close_requires_its_original_mode_and_day():
    args = dict(validation='false', external='true', completed='2026-11-13',
                key='microcap-daily-20261113T080000000Z', observed='2026-11-13T16:20:00+08:00')
    assert resolve(**args) == 'trading=true\ncatch_up=\ndate=2026-11-13\n'
    with pytest.raises(ValueError, match='external microcap close'):
        resolve(**args, mode='realtime')


@pytest.mark.parametrize('phase,prepare,mode,hour', [
    ('prepare', 'true', 'close_confirmed', '10:00'),
    ('intraday', 'false', 'realtime', '14:15'),
])
def test_dated_no_send_session_still_binds_anchor_and_day(phase, prepare, mode, hour):
    args = dict(prepare=prepare, mode=mode, observed=f'2026-11-13T{hour}:00+08:00')
    key = f'microcap-{phase}-2026-11-13'
    assert resolve(**args, validation='true', key=key) == (
        'trading=true\ncatch_up=\nanchor=2026-11-12\ndate=2026-11-13\n')
    with pytest.raises(ValueError, match='no-send'):
        resolve(**args, validation='false', key=key)
    with pytest.raises(ValueError, match='no-send'):
        resolve(**args, validation='true', key=f'microcap-{phase}-2026-11-12')
