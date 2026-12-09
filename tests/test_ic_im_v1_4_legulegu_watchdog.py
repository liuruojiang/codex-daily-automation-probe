"""Regression coverage for a watchdog scheduled run delivered after midnight."""
import importlib.util
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


BEIJING = timezone(timedelta(hours=8))
ORIGINAL_DAY = date(2026, 12, 8)
LATE_QUEUE_TIME = "2026-12-08T22:40:47Z"


@pytest.fixture
def watchdog(monkeypatch):
    def timestamp(value):
        return datetime.fromisoformat(value).astimezone(BEIJING)

    def publication_window(day):
        return tuple(datetime.combine(day, time(19, minute), BEIJING) for minute in (30, 50))

    monkeypatch.setitem(sys.modules, "ic_im_daily_valuation",
                        SimpleNamespace(BEIJING=BEIJING, validate_snapshot=lambda raw: raw))
    monkeypatch.setitem(sys.modules, "icim_legulegu_production", SimpleNamespace(
        RECEIPT="legulegu-publication.json",
        REPOSITORY="liuruojiang/codex-daily-automation-probe",
        completed_session=lambda day, now: day == ORIGINAL_DAY,
        parse_timestamp=timestamp,
        publication_window=publication_window,
    ))
    path = Path(__file__).resolve().parents[1] / "scripts/icim_legulegu_watchdog.py"
    spec = importlib.util.spec_from_file_location("test_legulegu_watchdog_target", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_actual_delayed_queue_reaches_original_day_run_lookup(watchdog, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "48178939513")
    monkeypatch.delenv("EXPECTED_DATE", raising=False)

    def github(endpoint):
        if endpoint.endswith("/actions/runs/48178939513"):
            return {"created_at": LATE_QUEUE_TIME, "event": "schedule"}
        assert "branch=main" in endpoint
        assert f"{ORIGINAL_DAY}T11%3A30%3A00Z" in endpoint
        return {"total_count": 0, "workflow_runs": []}

    monkeypatch.setattr(watchdog, "gh_json", github)
    with pytest.raises(ValueError, match="scheduled valuation producer for 2026-12-08; found 0"):
        watchdog.main()


@pytest.mark.parametrize(("queued", "event", "explicit_date", "day"), [
    (LATE_QUEUE_TIME, "schedule", "", ORIGINAL_DAY),
    (LATE_QUEUE_TIME, "workflow_dispatch", "2026-12-08", ORIGINAL_DAY),
    ("2026-12-07T00:03:00Z", "schedule", "", date(2026, 12, 4)),
    ("2026-12-09T11:49:59Z", "schedule", "", ORIGINAL_DAY),
    ("2026-12-09T11:50:00Z", "schedule", "", date(2026, 12, 9)),
    ("2026-12-09T11:56:00Z", "workflow_dispatch", "", date(2026, 12, 9)),
])
def test_watchdog_uses_the_elapsed_beijing_slot(watchdog, queued, event, explicit_date, day):
    assert watchdog.verification_day(watchdog.parse_timestamp(queued), event, explicit_date) == day


@pytest.mark.parametrize("explicit_date", ["", "2026-12-07", "2026-12-09"])
def test_manual_watchdog_does_not_guess_or_override_an_elapsed_slot(watchdog, explicit_date):
    with pytest.raises(ValueError):
        watchdog.verification_day(watchdog.parse_timestamp(LATE_QUEUE_TIME), "workflow_dispatch", explicit_date)
