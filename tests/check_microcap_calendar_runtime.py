"""Offline CI against the native checkout. No report, broker or dispatch access."""
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parents[1] / "scripts")]
from scripts import exchange_calendar as calendar
import microcap_open as daily

# Last month of the Dec 26 AkShare 1.18.46 readback, prior to the exchange extension.
december = [f"2026-12-{n:02d}" for n in (1,2,3,4,7,8,9,10,11,14,15,16,17,18,21,22,23,24,25,28,29,30,31)]
t = date(2026, 12, 31)
r = date(2027, 1, 4)


def read(values, target=t):
    calendar.sessions_for_day.cache_clear()
    with patch.object(calendar.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(values))):
        return calendar.sessions_for_day(target)


def reject(values, target):
    try:
        read(values, target)
    except RuntimeError:
        return
    raise AssertionError(f"Unverified boundary admitted for {target}")


sessions = read(december)
assert sessions[:len(december)] == tuple(map(date.fromisoformat, december))
year = [str(d) for d in sessions if d.year == 2027]
# Independent SSE letter 4229 and SZSE 2027 calendar extraction, 26 December.
assert len(year) == 243 and sha256(",".join(year).encode()).hexdigest() == (
    "cfba22f5f6946a135fc579676f1a5205c04945d116b75edec5ebba4edd15bcf8")
assert sessions[sessions.index(t)+1] == r
assert read(december + year[:5], r) == read(december + year, r) == sessions
assert not any(date(2027, 1, day) in sessions for day in (1, 2, 3, 31))
assert daily.due(t, sessions) and not daily.due(r, sessions)
assert [str(d) for d in sessions if d.year == 2027 and d.month == 1 and daily.due(d, sessions)] == [
    "2027-01-14", "2027-01-28"]
daily.validate_next_session({"as_of_date":str(t), "next_trade_date":str(r)}, r, sessions)
with patch.object(calendar.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(december))):
    for stamp in ("2027-01-01T16:00:00+08:00", "2027-01-04T06:59:59+00:00"):
        assert calendar.latest_completed_session(datetime.fromisoformat(stamp)) == t
    assert calendar.latest_completed_session(datetime.fromisoformat("2027-01-04T15:00:00+08:00")) == r
# Truncation is not a holiday. A clean earlier prefix is usable only through
# its last observed session. An interior hole or extra weekend must fail even
# if the provider has also dropped Dec 31.
for end in range(december.index("2026-12-24")+1, len(december)):
    prefix = december[:end]
    bound = date.fromisoformat(prefix[-1])
    actual = read(prefix, bound)
    assert actual == tuple(map(date.fromisoformat, prefix))
    successor = calendar.checkpoint_successor(bound, actual)
    assert successor.isoformat() == december[end]
    daily.validate_next_session({"as_of_date":str(bound), "next_trade_date":str(successor)}, successor, sessions)
    reject(prefix, t)
    for missing in range(end-1):
        reject(prefix[:missing] + prefix[missing+1:], bound)
reject([d for d in december[:-1] if d != "2026-12-28"], date(2026, 12, 28))
reject(december[:-1] + ["2026-12-26"], date(2026, 12, 26))
reject(december[:-1], r)
reject(december[:-2] + [str(t)], r)
reject(december + ["2027-01-01"], t)
reject(december + ["2027-01-05"], r)
reject(december, date(2028, 1, 3))
assert calendar.checkpoint_successor(t, sessions) == r
assert calendar.checkpoint_successor(sessions[-1], sessions) is None
try:
    calendar.checkpoint_successor(date(2026, 12, 30), tuple(d for d in actual if d.day != 28))
except ValueError:
    pass
else:
    raise AssertionError("An interior gap cannot support a checkpoint declaration")
print("PASS verified 243 sessions, partial and conflicting calendars, T/R and 15:00 rollover")

# Exercise the actual Worker's empty-index branch against every date in the
# exchange year. Only the native calendar determines the expected R sessions.
openings = [str(nxt) for day, nxt in zip(sessions, sessions[1:])
            if nxt.year == 2027 and daily.due(day, sessions)]
assert len(openings) == 27 and openings[0] == str(r)
subprocess.run(["node", str(Path(__file__).with_name("check_microcap_opening_dates.mjs")),
                json.dumps(openings)], check=True)
