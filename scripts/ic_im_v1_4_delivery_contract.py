"""Independent offline date and quantity checks for modern IC/IM delivery.

The calendar below is the published common CFFEX/SSE 2022–2026 calendars already
used by the official strategy.  Its source is
liuruojiang/ic-im-rolling-arbitrage@e3f26824a8ff0a89b6125d4385f75e0a6cfa2a7e,
poe_ic_im_mainline_v1_4_bot.py::_EXCHANGE_CLOSURES and
_OFFICIAL_EXCHANGE_CALENDAR_YEARS.  This is an explicit covered-year snapshot,
never a NAV-derived calendar. Separately, the explicitly approved 2027
State Council derivation is accepted only under the payload's policy day
from 2026-11-12, with its source hashes and unconfirmed exchange status kept.
Other unknown years fail closed.
"""
from datetime import date, datetime, time, timedelta
from contextvars import ContextVar
from functools import wraps
import math
import re
from typing import Any

from check_ic_im_v1_4_delivery import FIX12_EFFECTIVE_DATE
from zoneinfo import ZoneInfo
import ic_im_state_council_calendar_v1 as approved_calendar


_CALENDAR_POLICY_DAY = ContextVar('icim_delivery_calendar_policy_day', default=None)


def _calendar_trace_uses(product, signal):
    """Project consumed date/purpose pairs; month coverage is not a session."""
    uses = set()

    def covered(value, purpose):
        if value is None:
            return
        day = date.fromisoformat(str(value)[:10])
        if day.year == 2027:
            uses.add((day.isoformat(), purpose))
        elif day.year not in CALENDAR_YEARS:
            raise ValueError('calendar trace consumes an unsupported year')

    def contract(value, purpose, execution=None):
        if not value:
            return
        text = str(value)
        match = re.fullmatch(r'(?:IC|IM)([0-9]{2})([0-9]{2})', text)
        option = False
        if match is None:
            match = re.fullmatch(r'MO([0-9]{2})([0-9]{2})-[PC]-[0-9]+', text)
        if match is None:
            match = re.fullmatch(r'510500P([0-9]{2})([0-9]{2})[MA][0-9]{5}', text)
            option = True
        if match is None:
            raise ValueError('calendar trace contract identity is invalid')
        year, month = 2000 + int(match[1]), int(match[2])
        first = date(year, month, 1)
        covered(first, purpose)
        if execution is not None:
            weekday, occurrence = (2, 4) if option else (4, 3)
            expiry = first + timedelta(days=(weekday-first.weekday()) % 7 + 7*(occurrence-1))
            while not is_session(expiry):
                expiry += timedelta(days=1)
            covered(expiry, purpose)

    def positive(value):
        try:
            return float(value) > 0
        except (TypeError, ValueError):
            return False

    covered(signal.get('market_date'), 'market date')
    covered(signal.get('next_trade_date'), 'next session')
    contract(signal.get('core_target'), 'core target')
    target_day = (signal.get('market_date') if signal.get('option_monthly_reset_due')
                  and str(signal.get('market_date'))[:10] < '2026-12-18'
                  else signal.get('next_trade_date', signal.get('market_date')))
    shared_qty = (signal.get('put_target_momentum_qty') if signal.get('v14_core_put_contract')
                  and signal.get('v14_core_put_contract') != signal.get('put_target_contract')
                  else signal.get('put_target_total_qty'))
    quantities = ({'put_target_contract': shared_qty, 'v14_core_put_contract': signal.get('v14_core_put_qty')}
                  if product == 'IC' else
                  {'put_target_contract': signal.get('core_put_target_qty_normalized'),
                   'core_put_target_contract': signal.get('core_put_target_qty_normalized'),
                   'momentum_put_target_contract': signal.get('momentum_put_target_qty_normalized')})
    for key in ('put_target_contract', 'core_put_target_contract', 'v14_core_put_contract', 'momentum_put_target_contract'):
        contract(signal.get(key), key, target_day if positive(quantities.get(key)) else None)
    opening = signal.get('v14_action') in {'ENTER_SHORT_PUT', 'ROLL_SHORT_PUT'}
    if opening or positive(signal.get('v14_short_put_qty_normalized')):
        covered(signal.get('v14_short_put_expiry'), 'new short Put expiry')
        contract(signal.get('v14_short_put_contract'), 'new short Put', signal.get('next_trade_date') if opening else None)
    if signal.get('v14_profit_pending'):
        covered(signal.get('v14_profit_execution_day'), 'profit reentry execution')
        contract(signal.get('v14_profit_reentry_contract'), 'profit reentry', signal.get('v14_profit_execution_day'))
    for key in ('v14_ordinary_put_open_plan', 'v14_ordinary_put_pending', 'v14_short_put_open_pending'):
        plan = signal.get(key)
        if not isinstance(plan, dict):
            continue
        covered(plan.get('execution_day'), key)
        contract(plan.get('new_contract'), key, plan.get('execution_day'))
        legs = plan.get('legs', {})
        for leg in (legs.values() if isinstance(legs, dict) else legs):
            if leg.get('changed') and positive(leg.get('new_qty')):
                contract(leg.get('new_contract'), key, plan.get('execution_day'))
    if signal.get('option_monthly_reset_due') or signal.get('option_monthly_reset_preview'):
        covered(signal.get('option_monthly_reset_execution_date'), 'monthly maintenance')
    if signal.get('option_monthly_reset_due') or signal.get('put_monthly_reset_preview'):
        covered(signal.get('put_monthly_reset_execution_date'), 'Put monthly maintenance')
    if signal.get('roll_confirmed') or signal.get('core_target') != signal.get('core_current'):
        covered(signal.get('roll_execution_date'), 'future roll execution')
    return uses


def _validate_calendar_trace(evidence, expected_uses):
    source = approved_calendar.load().evidence()
    if (not isinstance(evidence, dict) or set(evidence) != {'policy_revision', 'exchange_notice_verified', 'sources'}
            or evidence['policy_revision'] != approved_calendar.REVISION
            or evidence['exchange_notice_verified'] is not False
            or not isinstance(evidence['sources'], list) or not 1 <= len(evidence['sources']) <= 128):
        raise ValueError('derived calendar source identity/hash/evidence is invalid')
    uses = []
    for row in evidence['sources']:
        if (not isinstance(row, dict) or set(row) != set(source) | {'date', 'purpose'}
                or {key: row[key] for key in source} != source
                or type(row['year']) is not int or row['accepted_for_research'] is not True
                or row['exchange_notice_verified'] is not False
                or not isinstance(row['date'], str) or not isinstance(row['purpose'], str)):
            raise ValueError('derived calendar source identity/hash/evidence is invalid')
        uses.append((row['date'], row['purpose']))
    if len(set(uses)) != len(uses) or set(uses) != expected_uses:
        raise ValueError('derived calendar consumed date/purpose trace is invalid')


def with_calendar_policy(*, verify_source_metadata=False):
    """Use the immutable payload's policy day; never today's wall clock."""
    def decorate(function):
        @wraps(function)
        def scoped(payload, *args, **kwargs):
            value = payload.get('market_date')
            try:
                policy_day = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
            except ValueError:
                policy_day = None
            token = _CALENDAR_POLICY_DAY.set(policy_day)
            try:
                result = function(payload, *args, **kwargs)
                if verify_source_metadata:
                    required = any(str(payload.get(field, '')).startswith('2027-') for field in
                                   ('market_date', 'completed_day', 'verified_day', 'next_trade_day'))
                    for product, signal in payload.get('signals', {}).items():
                        evidence = signal.get('calendar_source_evidence')
                        uses = (_calendar_trace_uses(product, signal) if policy_day is not None
                                and policy_day >= approved_calendar.EFFECTIVE_SIGNAL_DATE else set())
                        if evidence is None and not required and not uses:
                            continue
                        if policy_day is None or policy_day < approved_calendar.EFFECTIVE_SIGNAL_DATE:
                            raise ValueError('derived calendar is outside its approved signal-day scope')
                        _validate_calendar_trace(evidence, uses)
                return result
            finally:
                _CALENDAR_POLICY_DAY.reset(token)
        return scoped
    return decorate


CALENDAR_SOURCE_REVISION = "e3f26824a8ff0a89b6125d4385f75e0a6cfa2a7e"
CALENDAR_YEARS = frozenset({2022, 2023, 2024, 2025, 2026})
EXCHANGE_CLOSURES = frozenset(
    {
        date(2022, 1, 3),
        date(2022, 1, 31),
        *[date(2022, 2, day) for day in range(1, 5)],
        date(2022, 4, 4),
        date(2022, 4, 5),
        *[date(2022, 5, day) for day in range(2, 5)],
        date(2022, 6, 3),
        date(2022, 9, 12),
        *[date(2022, 10, day) for day in range(3, 8)],
        date(2023, 1, 2),
        *[date(2023, 1, day) for day in range(23, 28)],
        date(2023, 4, 5),
        *[date(2023, 5, day) for day in range(1, 4)],
        date(2023, 6, 22),
        date(2023, 6, 23),
        date(2023, 9, 29),
        *[date(2023, 10, day) for day in range(2, 7)],
        date(2024, 1, 1),
        date(2024, 2, 9),
        *[date(2024, 2, day) for day in range(12, 17)],
        date(2024, 4, 4),
        date(2024, 4, 5),
        *[date(2024, 5, day) for day in range(1, 4)],
        date(2024, 6, 10),
        date(2024, 9, 16),
        date(2024, 9, 17),
        *[date(2024, 10, day) for day in range(1, 5)],
        date(2024, 10, 7),
        date(2025, 1, 1),
        *[date(2025, 1, day) for day in range(28, 32)],
        date(2025, 2, 3),
        date(2025, 2, 4),
        date(2025, 4, 4),
        date(2025, 5, 1),
        date(2025, 5, 2),
        date(2025, 5, 5),
        date(2025, 6, 2),
        *[date(2025, 10, day) for day in range(1, 4)],
        *[date(2025, 10, day) for day in range(6, 9)],
        date(2026, 1, 1),
        date(2026, 1, 2),
        *[date(2026, 2, day) for day in range(16, 24)],
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 5, 4),
        date(2026, 5, 5),
        date(2026, 6, 19),
        date(2026, 9, 25),
        *[date(2026, 10, day) for day in range(1, 8)],
    }
)


def is_session(day: date) -> bool:
    if day.year not in CALENDAR_YEARS:
        policy_day = _CALENDAR_POLICY_DAY.get()
        if policy_day is not None:
            try:
                derived = approved_calendar.for_day(day, policy_day)
            except approved_calendar.CalendarEvidenceError as exc:
                raise ValueError(str(exc)) from exc
            if derived is not None:
                return derived.trading_day(day)
        raise ValueError(f"independent exchange calendar does not cover {day.year}")
    return day.weekday() < 5 and day not in EXCHANGE_CLOSURES


def adjacent_session(day: date, direction: int = 1) -> date:
    if direction not in {-1, 1}:
        raise ValueError("calendar direction must be -1 or 1")
    candidate = day + timedelta(days=direction)
    while not is_session(candidate):
        candidate += timedelta(days=direction)
    return candidate


def validate_session_dates(days: dict[str, date], publication_mode: str) -> None:
    for field, day in days.items():
        if not is_session(day):
            raise ValueError(f"{field} is not a common exchange trading session")
    if days["next_trade_day"] != adjacent_session(days["market_date"]):
        raise ValueError("next_trade_day is not the next actual common exchange session")
    if publication_mode == "realtime" and days["completed_day"] != adjacent_session(days["market_date"], -1):
        raise ValueError("realtime completed day is not the previous actual common exchange session")


def _validation_clock() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def validate_fear_clock(signal: dict[str, Any], day: date, mode: str) -> None:
    validate_grid_deadline(signal, day)
    if day >= date(2026, 12, 2) and not flexible_source(signal):
        raise ValueError("网格需要信号日对应的百分位来源证据")
    if flexible_source(signal):
        if (day >= date(2026, 12, 15) and signal.get("fear_fallback_applied") is True
                and (mode != "realtime" or signal.get("market_date") != day.isoformat())):
            raise ValueError("Previous-session sentiment is restricted to the matching intraday report")
        validate_source_evidence(signal)
        return
    if day < date(2026, 10, 14):
        return
    carried = signal.get("fear_data_status") in {"close_previous_session", "intraday_previous_session"}
    applied = signal.get("fear_fallback_applied")
    if applied is not None and type(applied) is not bool:
        raise ValueError("Fear fallback flag must be boolean")
    if not carried and (applied is True or signal.get("fear_fallback_reason") is not None
                        or signal.get("fear_fallback_timing") is not None):
        raise ValueError("nonfallback Fear status has contradictory carry evidence")
    beijing = ZoneInfo("Asia/Shanghai")
    fields = ["fear_retrieved_at", "fear_page_updated_at"]
    if carried or signal.get("fear_fetch_started_at") is not None:
        fields.append("fear_fetch_started_at")
    if signal.get("signal_generated_at") is not None:
        fields.append("signal_generated_at")
    stamps = {}
    for field in fields:
        stamp = datetime.fromisoformat(str(signal.get(field)))
        if stamp.tzinfo is None:
            raise ValueError("Fear collection/generation clock lacks timezone")
        stamps[field] = stamp.astimezone(beijing)
    retrieved = stamps["fear_retrieved_at"]
    if stamps["fear_page_updated_at"] > retrieved:
        raise ValueError("Fear page update is later than completed retrieval")
    checked = _validation_clock()
    if checked.tzinfo is None or retrieved > checked.astimezone(beijing):
        raise ValueError("Fear retrieval is later than independent validation clock")
    if "fear_fetch_started_at" in stamps and stamps["fear_fetch_started_at"] > retrieved:
        raise ValueError("Fear collection starts after completed retrieval")
    if mode == "realtime" and (retrieved.date() != day or retrieved.time() >= time(15)):
        raise ValueError("Fear realtime retrieval must complete on T before 15:00")
    generated = stamps.get("signal_generated_at")
    if generated is not None and not retrieved <= generated <= checked.astimezone(beijing):
        raise ValueError("Fear generation is outside collection/independent validation interval")
    if (retrieved.date() > day or (generated is not None and generated.date() > day)) and (generated is None
            or signal.get("signal_generation_timing") != "retrospective_replay"):
        raise ValueError("cross-day Fear signal must retain real generation and retrospective identity")


def validate_report_clock(payload: dict[str, Any], day: date) -> None:
    if day < date(2026, 10, 14):
        return
    values = [s.get("signal_generated_at") for s in payload["signals"].values()
              if s.get("signal_generated_at") is not None]
    if not values and payload.get("report_generated_at") is None:
        return  # Read-only sparse archives predate the real completion field.
    completed = datetime.fromisoformat(str(payload.get("report_generated_at")))
    checked = _validation_clock()
    if completed.tzinfo is None or not completed <= checked:
        raise ValueError("report completion is later than independent validation clock or lacks timezone")
    if day >= date(2026, 12, 15) and payload.get("publication_mode") == "realtime":
        if (not _continuous_session(completed.astimezone(BEIJING), day)
                or payload.get("signal_timing") != "intraday_hypothetical_if_now_close"):
            raise ValueError("intraday report timing differs from its trading session")
    for value in values:
        generated = datetime.fromisoformat(str(value))
        if generated.tzinfo is None or generated > completed:
            raise ValueError("signal generation is later than actual report completion")


def validate_fear_fallback(signal: dict[str, Any], day: date, mode: str) -> None:
    if flexible_source(signal):
        if (day >= date(2026, 12, 15) and signal.get("fear_fallback_applied") is True
                and (mode != "realtime" or signal.get("market_date") != day.isoformat())):
            raise ValueError("Previous-session sentiment is restricted to the matching intraday report")
        validate_source_evidence(signal)
        return
    """Independent source/date/time boundary for the explicitly approved carry."""
    close = mode == "close_confirmed"
    expected_status = "close_previous_session" if close else "intraday_previous_session"
    revision_field = "fear_close_policy_revision" if close else "fear_intraday_policy_revision"
    revision = ("ic_im_close_fear_previous_session_20261015_v1" if close else
                "ic_im_intraday_fear_previous_session_20261014_v1")
    if day < date(2026, 10, 14) or not is_session(day):
        raise ValueError("Fear fallback is outside its approved signal-day/calendar scope")
    validate_fear_clock(signal, day, mode)
    prior = adjacent_session(day, -1)
    reason = signal.get("fear_fallback_reason")
    source_day = day if close and reason == "same_day_not_close_confirmed" else prior
    if (signal.get("fear_data_status") != expected_status or signal.get(revision_field) != revision
            or signal.get("fear_fallback_applied") is not True
            or reason not in ({"same_day_not_published", "same_day_not_close_confirmed"} if close else {"same_day_not_published"})
            or signal.get("close_confirmed") is not close
            or any(signal.get(field) != prior.isoformat() for field in (
                "fear_data_date", "fear_previous_exchange_date"))
            or any(signal.get(field) != source_day.isoformat() for field in ("fear_latest_available_date", "fear_page_data_date"))):
        raise ValueError("Fear fallback revision/date/mode evidence invalid")
    value = signal.get("fear_greed_index")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("Fear fallback score invalid")
    if signal.get("fear_source_url") != "https://baifenwei.com/data/fear-greed/fear-greed-full.csv" or re.fullmatch(
        r"[0-9a-f]{64}", str(signal.get("fear_csv_sha256", ""))
    ) is None:
        raise ValueError("Fear fallback source/hash invalid")
    stamps = {}
    beijing = ZoneInfo("Asia/Shanghai")
    for field in ("fear_retrieved_at", "fear_page_updated_at"):
        stamp = datetime.fromisoformat(str(signal.get(field)))
        if stamp.tzinfo is None:
            raise ValueError("Fear fallback time lacks timezone")
        stamps[field] = stamp.astimezone(beijing)
    retrieved, updated = stamps["fear_retrieved_at"], stamps["fear_page_updated_at"]
    if updated > retrieved or updated <= datetime.combine(prior, time(15), tzinfo=beijing):
        raise ValueError("Fear fallback page lacks prior-session close evidence")
    if close:
        if reason == "same_day_not_close_confirmed" and (updated.date() != day or updated > datetime.combine(day, time(15), tzinfo=beijing)):
            raise ValueError("qualified T close evidence cannot be discarded for carried Fear")
        if retrieved.date() < day or (retrieved.date() == day and retrieved.time() <= time(15)):
            raise ValueError("Fear close fallback was not acquired after signal close")
        timing = "retrospective_replay" if retrieved.date() > day else "same_day_post_close"
        if signal.get("fear_fallback_timing") != timing:
            raise ValueError("Fear fallback replay timing invalid")
        if timing == "retrospective_replay":
            generated = datetime.fromisoformat(str(signal.get("signal_generated_at")))
            if (generated.tzinfo is None or generated.astimezone(beijing) < retrieved
                    or signal.get("signal_generation_timing") != "retrospective_replay"):
                raise ValueError("Fear fallback replay must retain real signal generation time")
    elif retrieved.date() != day or retrieved.time() >= time(15):
        raise ValueError("Fear intraday fallback was not acquired on T before 15:00")


def quantity(value: Any, label: str, *, signed: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} requires a finite numeric quantity")
    if not signed and value < 0:
        raise ValueError(f"{label} quantity must be nonnegative")
    return float(value)


def _same(left: float, right: float, label: str) -> None:
    if not math.isclose(left, right, abs_tol=1e-9, rel_tol=1e-9):
        raise ValueError(f"{label} quantity formula does not match")


def validate_quantities(product: str, signal: dict[str, Any]) -> None:
    """Check recorded quantities; never infer missing optional archive fields.

    Sparse older presentation payloads can omit a complete sleeve table.
    Every present quantity is checked, and every complete table is reconciled.
    Momentum weights have no invented upper cap: 0.5 * weight is the producer
    conversion, including legitimate weights above one.
    """
    signed_fields = {"total_units_change", "momentum_units_change"}
    fields = {
        "core_units_current", "core_units_target", "momentum_units_current",
        "momentum_units_target", "total_units_current", "total_units_target",
        "momentum_current_weight", "momentum_next_weight", "grid_current", "grid_target",
        "v14_short_put_qty_normalized", "v14_core_put_qty", *signed_fields,
        "v14_profit_old_qty", "v14_profit_reentry_qty",
    }
    if product == "IC":
        fields.update(f"put_{when}_{leg}_qty" for when in ("current", "target")
                      for leg in ("core", "momentum", "grid", "total"))
    else:
        fields.update(f"{leg}_put_{when}_qty_normalized" for when in ("current", "target")
                      for leg in ("core", "momentum", "total"))
    # Current fix11 producers always emit the complete table.  Deleting a leg
    # must not turn its sum check into an archive compatibility shortcut.
    if date.fromisoformat(signal["market_date"]) >= date(2026, 10, 8):
        missing = fields - signal.keys()
        if missing:
            raise ValueError(f"{product} current producer lacks required quantity fields: {sorted(missing)}")
    for field in fields:
        if field in signal:
            quantity(signal[field], f"{product} {field}", signed=field in signed_fields)
    if date.fromisoformat(signal["market_date"]) >= VALUATION_ONLY_FROM:
        # The opening position precedes today's route decision.
        if signal["core_units_current"] not in (0., .5):
            raise ValueError(f"{product} current core position is outside the FIX12 routes")
        route_target = .5 if signal.get("v14_route_state") in {"future", "recovery_future"} else 0.
        _same(signal["core_units_target"], route_target, f"{product} target core position")
    for when, weight_field in (("current", "momentum_current_weight"), ("target", "momentum_next_weight")):
        momentum = f"momentum_units_{when}"
        if momentum in signal:
            _same(signal[momentum], .5 * signal[weight_field], f"{product} {momentum}")
        legs = (f"core_units_{when}", momentum, f"grid_{when}")
        if all(field in signal for field in legs):
            _same(signal[f"total_units_{when}"], sum(signal[field] for field in legs), f"{product} futures {when} total")
        if product == "IC":
            put_legs = [f"put_{when}_{leg}_qty" for leg in ("core", "momentum", "grid")]
            total = f"put_{when}_total_qty"
            grid = f"put_{when}_grid_qty"
            if grid in signal and signal[grid] != 0:
                raise ValueError("IC grid has no Put protection quantity")
        else:
            put_legs = [f"{leg}_put_{when}_qty_normalized" for leg in ("core", "momentum")]
            total = f"total_put_{when}_qty_normalized"
        if total in signal and all(field in signal for field in put_legs):
            _same(signal[total], sum(signal[field] for field in put_legs), f"{product} Put {when} total")
    if product == "IM" and date.fromisoformat(signal["market_date"]) >= FIX12_EFFECTIVE_DATE:
        route = signal.get("v14_route_state", "future")
        parent = signal.get("v13_parent_puts_per_full_core")
        if type(parent) is not int or parent not in range(5):
            raise ValueError("FIX12 IM core Put requires a valid ordinary parent tier")
        core_target = 0.5 * parent
        if route == "short_put" and not signal.get("v14_settlement_pending"):
            core_target = min(core_target, signal["v14_short_put_qty_normalized"])
        elif route not in {"future", "recovery_future"}:
            core_target = 0.
        _same(signal["core_put_target_qty_normalized"], core_target, "FIX12 IM ordinary core Put")
    for sleeve in ("total", "momentum"):
        field = f"{sleeve}_units_change"
        if field in signal and all(f"{sleeve}_units_{when}" in signal for when in ("current", "target")):
            _same(signal[field], signal[f"{sleeve}_units_target"] - signal[f"{sleeve}_units_current"], f"{product} {field}")


def _day(value: Any, label: str) -> date:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError(f"{label} requires ISO date")
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} requires ISO date") from exc
    if not is_session(day):
        raise ValueError(f"{label} is not an exchange session")
    return day


def validate_pending_plans(product: str, signal: dict[str, Any]) -> None:
    if date.fromisoformat(signal["market_date"]) >= date(2026, 10, 8):
        required = {
            "v14_route_state", "v14_ordinary_put_pending", "v14_profit_pending",
            "v14_roll_pending", "v14_settlement_pending", "v14_profit_trigger_day",
            "v14_profit_execution_day", "v14_profit_old_contract", "v14_profit_reentry_contract",
        }
        if required - signal.keys():
            raise ValueError(f"{product} current producer lacks required pending-plan state")
    plan = signal.get("v14_ordinary_put_pending")
    scheduled = signal.get("v14_ordinary_put_plan_status") == "scheduled_t_plus_1_open"
    if (plan is not None) != scheduled:
        raise ValueError(f"{product} ordinary Put pending/status mismatch")
    for flag in ("v14_profit_pending", "v14_roll_pending", "v14_settlement_pending"):
        if flag in signal and type(signal[flag]) is not bool:
            raise ValueError(f"{product} {flag} must be boolean")
    route = signal.get("v14_route_state", "future")
    fix12 = date.fromisoformat(signal["market_date"]) >= FIX12_EFFECTIVE_DATE
    if route not in {"future", "short_put", "assigned_etf", "cash_wait", "recovery_future"}:
        raise ValueError(f"{product} core route state is invalid")
    for kind in ("roll", "settlement"):
        if signal.get(f"v14_{kind}_pending"):
            if route != "short_put":
                raise ValueError(f"{product} {kind} pending requires the short-Put route")
            trigger = _day(signal.get(f"v14_{kind}_trigger_day"), f"{product} {kind} trigger")
            if trigger > _day(signal.get("market_date"), f"{product} signal day"):
                raise ValueError(f"{product} {kind} trigger cannot be later than its signal")
    if plan is not None:
        day = date.fromisoformat(signal["market_date"])
        replay = (signal.get("signal_generation_timing") == "retrospective_replay"
                  or signal.get("fear_data_status") == "retrospective_replay"
                  or signal.get("fear_fallback_timing") == "retrospective_replay"
                  or any(datetime.fromisoformat(str(signal[field])).astimezone(ZoneInfo("Asia/Shanghai")).date() > day
                         for field in ("fear_retrieved_at", "signal_generated_at")
                         if signal.get(field) is not None))
        if (day >= date(2026, 10, 14) and replay
                and plan.get("signal_day") == signal.get("market_date")):
            if signal.get("signal_generation_timing") != "retrospective_replay":
                raise ValueError("replayed ordinary Put plan cannot erase real replay identity")
            if plan.get("creation_timing") != "retrospective_replay" or plan.get("research_scope") != "retrospective_model_plan":
                raise ValueError("replayed ordinary Put plan lacks creation identity")
            stamps = [datetime.fromisoformat(str(value)) for value in (
                signal.get("signal_calculation_started_at" if day >= VALUATION_ONLY_FROM else "fear_retrieved_at"),
                plan.get("created_at"), signal.get("signal_generated_at"))]
            if (any(stamp.tzinfo is None for stamp in stamps)
                    or not stamps[0] <= stamps[1] <= stamps[2] <= _validation_clock()):
                raise ValueError("replayed ordinary Put plan creation is outside actual collection interval")
        if signal.get("option_monthly_reset_due"):
            raise ValueError(f"{product} ordinary Put plan conflicts with monthly maintenance")
        if ((not fix12 and route != "future") or signal.get("v14_profit_pending")
                or signal.get("v14_action") in {"CORE_PUT_PROFIT3X_REENTER", "EXECUTE_CORE_PUT_PROFIT3X_REENTER"}):
            legs = plan.get("legs") if isinstance(plan, dict) else None
            core = legs.get("core") if isinstance(legs, dict) else None
            if not isinstance(core, dict) or core.get("changed") is not False:
                raise ValueError(f"{product} ordinary Put plan cannot change a route/3x-owned core")
            # The digest's per-leg gate binds both unchanged core identities,
            # security IDs and quantities to the appropriate held stage.
    if signal.get("v14_profit_pending"):
        protected_route = route == "future" or (
            fix12 and (route == "recovery_future" or (product == "IC" and route == "assigned_etf")
                       or (route == "short_put" and not signal.get("v14_settlement_pending")))
        )
        if not protected_route:
            raise ValueError(f"{product} 3x plan requires a protected core route")
        maintenance_premium = signal.get("v14_core_put_target_entry_premium")
        # The producer retains an auditable unresolved plan if maintenance
        # has no price.  A completed priced monthly reset supersedes it.
        if (signal.get("option_monthly_reset_due") and signal.get("close_confirmed") is True
                and isinstance(maintenance_premium, (int, float))
                and not isinstance(maintenance_premium, bool)
                and math.isfinite(maintenance_premium) and maintenance_premium > 0):
            raise ValueError(f"{product} priced monthly maintenance supersedes the 3x pending plan")
        trigger = _day(signal.get("v14_profit_trigger_day"), f"{product} 3x trigger")
        execution = _day(signal.get("v14_profit_execution_day"), f"{product} 3x execution")
        if trigger > _day(signal.get("market_date"), f"{product} signal day"):
            raise ValueError(f"{product} 3x trigger cannot be later than its signal")
        if execution != adjacent_session(trigger):
            raise ValueError(f"{product} 3x execution must be the next common session")
        if trigger >= date(2026, 9, 28):
            for side in ("old", "reentry"):
                field = f"v14_profit_{side}_qty"
                if quantity(signal.get(field), f"{product} {field}") <= 0:
                    raise ValueError(f"{product} 3x quantity must be positive")
                if not signal.get(f"v14_profit_{side}_contract"):
                    raise ValueError(f"{product} 3x plan lacks {side} contract")
                if product == "IC" and not signal.get(f"v14_profit_{side}_security_id"):
                    raise ValueError("IC 3x plan lacks security id")
    elif signal.get("v14_profit_execution_day") is not None:
        raise ValueError(f"{product} 3x execution day lacks pending trigger")



SOURCE_POLICY_REVISION = "baifenwei_either_source_20261016_v1"
SOURCE_POLICY_DATE = date(2026, 10, 16)
BEIJING = ZoneInfo("Asia/Shanghai")
CSV_URL = "https://baifenwei.com/data/fear-greed/fear-greed-full.csv"
PAGE_URL = "https://baifenwei.com/indicator/fear-greed/"
CLOSE_FALLBACK_STATUS = "close_previous_session"
INTRADAY_FALLBACK_STATUS = "intraday_previous_session"

def flexible_source(signal):
    return signal.get("fear_source_policy_revision") == SOURCE_POLICY_REVISION

def _continuous_session(stamp: datetime, day: date) -> bool:
    # The exchange calendar is checked independently by adjacent_session.
    return stamp.date() == day and (
        time(9, 30) <= stamp.time() < time(11, 30) or time(13) <= stamp.time() < time(15)
    )


def validate_source_evidence(signal: dict[str, Any], *, validation_clock: datetime | None = None) -> None:
    """Independent consumer checks; missing page clocks are never fabricated."""
    if not flexible_source(signal):
        raise RuntimeError("恐贪取数修订身份无效")
    day = date.fromisoformat(str(signal.get("market_date"))[:10])
    if signal.get("grid_decision_status") == "confirmed_preopen":
        validate_grid_deadline(signal, day)
        # Other legs keep their original evening timestamps. Validate the
        # overnight source against the grid's actual morning decision time.
        signal = {**signal, "signal_generated_at": signal["grid_decision_recorded_at"],
                  "signal_generation_timing": "retrospective_replay"}
    intraday_carry = (
        day >= date(2026, 12, 15) and signal.get("close_confirmed") is False
        and signal.get("fear_fallback_applied") is True
        and signal.get("fear_data_status") == INTRADAY_FALLBACK_STATUS
        and signal.get("fear_greed_index") is not None
        and signal.get("fear_fallback_reason") == "same_day_not_published"
    )
    if day >= date(2026, 12, 2) and not intraday_carry and (
        signal.get("fear_fallback_applied") is not False
        or signal.get("fear_data_status") in {CLOSE_FALLBACK_STATUS, INTRADAY_FALLBACK_STATUS}
        or (signal.get("fear_greed_index") is not None and signal.get("fear_data_date") != day.isoformat())
    ):
        raise RuntimeError("旧恐慌数据不得生成当前信号日的网格判断")
    stamps = {}
    for key in ("fear_fetch_started_at", "fear_retrieved_at", "fear_page_updated_at", "signal_generated_at"):
        value = signal.get(key)
        if value is None and key in {"fear_page_updated_at", "signal_generated_at"}:
            continue
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            raise RuntimeError("恐贪证据时间必须含时区")
        stamps[key] = stamp.astimezone(BEIJING)
    retrieved = stamps["fear_retrieved_at"]
    checked = validation_clock or _validation_clock()
    if (retrieved.date() < SOURCE_POLICY_DATE or day > retrieved.date()
            or not stamps["fear_fetch_started_at"] <= retrieved <= checked.astimezone(BEIJING)
            or stamps.get("fear_page_updated_at", retrieved) > retrieved):
        raise RuntimeError("恐贪取数时间证据非法")
    generated = stamps.get("signal_generated_at")
    if generated is not None and not retrieved <= generated <= checked.astimezone(BEIJING):
        raise RuntimeError("恐贪生成时间不在采集与校验之间")
    if (retrieved.date() > day or (generated is not None and generated.date() > day)) and (generated is None or signal.get("signal_generation_timing") != "retrospective_replay"):
        raise RuntimeError("跨日补录必须标记真实生成时点与retrospective_replay")
    if signal.get("close_confirmed") is False and (retrieved.date() != day or retrieved.time() >= time(15)):
        raise RuntimeError("盘中采集窗口已结束")
    available = signal.get("fear_available_sources")
    if not isinstance(available, list) or len(set(available)) != len(available) or any(x not in {"csv", "page"} for x in available):
        raise RuntimeError("恐贪来源清单无效")
    if day >= date(2026, 12, 15) and signal.get("close_confirmed") is False:
        # A single source cannot silently discard contradictory evidence.
        for source, fields in (
                ("csv", ("fear_csv_latest_date", "fear_csv_latest_value", "fear_csv_observations", "fear_csv_sha256")),
                ("page", ("fear_page_updated_at", "fear_page_data_date", "fear_page_value", "fear_page_sha256"))):
            if source not in available and any(signal.get(field) is not None for field in fields):
                raise RuntimeError("盘中来源清单与留存的恐慌数据不一致")
    selected = signal.get("fear_selected_source")
    quality = signal.get("fear_cross_validation")
    if len(available) == 2:
        csv_day = date.fromisoformat(str(signal.get("fear_csv_latest_date")))
        page_day = date.fromisoformat(str(signal.get("fear_page_data_date")))
        csv_value, page_value = float(signal.get("fear_csv_latest_value")), float(signal.get("fear_page_value"))
        if (not all(math.isfinite(v) and 0 <= v <= 100 for v in (csv_value, page_value))
                or max(csv_day, page_day) > retrieved.date()):
            raise RuntimeError("双侧快照日期或读数非法")
        agrees = csv_day == page_day and math.isclose(csv_value, page_value, abs_tol=.005, rel_tol=0)
        if (quality == "matched") != agrees:
            raise RuntimeError("双侧验证标识与实际快照不符")
    expected = "unavailable" if not available else "single_source" if len(available) == 1 else None
    if (expected is not None and quality != expected) or (expected is None and quality not in {"matched", "mismatch"}):
        raise RuntimeError("恐贪双侧验证状态与来源数量不符")
    for source in available:
        digest = signal.get(f"fear_{source}_sha256")
        if re.fullmatch(r"[0-9a-f]{64}", str(digest)) is None:
            raise RuntimeError("恐贪可用来源缺少哈希")
    if "page" in available and ("fear_page_updated_at" not in stamps or signal.get("fear_page_data_date") is None):
        raise RuntimeError("网页来源缺少真实日期与更新时间")
    if "page" not in available and (signal.get("fear_page_updated_at") is not None or signal.get("fear_page_data_date") is not None):
        raise RuntimeError("不可虚构网页发布时间")
    observations = signal.get("fear_csv_observations")
    if "csv" in available:
        if not isinstance(observations, dict):
            raise RuntimeError("CSV缺少信号日/上一交易日读数快照")
        csv_day = date.fromisoformat(str(signal.get("fear_csv_latest_date")))
        csv_value = signal.get("fear_csv_latest_value")
        if (isinstance(csv_value, bool) or not math.isfinite(float(csv_value))
                or not 0 <= float(csv_value) <= 100 or csv_day > retrieved.date()):
            raise RuntimeError("CSV最新快照非法")
        for observed_day, observed_value in observations.items():
            if (date.fromisoformat(observed_day) > csv_day or isinstance(observed_value, bool)
                    or not math.isfinite(float(observed_value)) or not 0 <= float(observed_value) <= 100):
                raise RuntimeError("CSV读数快照非法")
        if csv_day in {day, adjacent_session(day, -1)} and csv_day.isoformat() not in observations:
            raise RuntimeError("CSV最新交易日不可从观察快照删除")
        if csv_day.isoformat() in observations and not math.isclose(float(observations[csv_day.isoformat()]), float(csv_value), abs_tol=.005, rel_tol=0):
            raise RuntimeError("CSV最新读数与快照冲突")
    if "page" in available:
        page_value = signal.get("fear_page_value")
        if isinstance(page_value, bool) or not math.isfinite(float(page_value)) or not 0 <= float(page_value) <= 100:
            raise RuntimeError("网页读数快照非法")
    value = signal.get("fear_greed_index")
    if value is None:
        if signal.get("fear_data_date") is not None or signal.get("fear_data_status") != "unavailable" or not signal.get("fear_unavailable_reason"):
            raise RuntimeError("恐贪缺值状态非法")
        return
    if (isinstance(value, bool) or not math.isfinite(float(value)) or not 0 <= float(value) <= 100
            or selected not in available or signal.get("fear_source_url") != {"csv": CSV_URL, "page": PAGE_URL}[selected]):
        raise RuntimeError("恐贪读数或选中来源非法")
    data_day = date.fromisoformat(str(signal.get("fear_data_date")))
    status = signal.get("fear_data_status")
    observed_value = (observations.get(data_day.isoformat()) if selected == "csv" else signal.get("fear_page_value"))
    if observed_value is None or not math.isclose(float(observed_value), float(value), abs_tol=.005, rel_tol=0):
        raise RuntimeError("选中恐贪读数与来源快照不符")
    if signal.get("fear_fallback_applied") is True:
        prior = adjacent_session(day, -1)
        if (data_day != prior or signal.get("fear_previous_exchange_date") != prior.isoformat()
                or status != (CLOSE_FALLBACK_STATUS if signal.get("close_confirmed") else INTRADAY_FALLBACK_STATUS)
                or signal.get("fear_fallback_reason") not in {"same_day_not_published", "same_day_not_close_confirmed"}):
            raise RuntimeError("恐贪只允许严格上一实际交易日值")
        # Cross-source display precision may vary, but the selected input is
        # copied from one exact observation, including at a grid threshold.
        if intraday_carry and (
                signal.get("fear_strategy_metric") != "legacy_six_component_sentiment"
                or float(value) != float(observed_value)
                or ("csv" in available and (csv_day != prior or float(observations[prior.isoformat()]) != float(csv_value)))
                or generated is None or signal.get("mode") != "intraday"
                or signal.get("signal_generation_timing") != "intraday_hypothetical_if_now_close"
                or not all(_continuous_session(t, day) for t in
                           (stamps["fear_fetch_started_at"], retrieved, generated))
                or ("page" in available and stamps["fear_page_updated_at"] <=
                    datetime.combine(prior, time(15), tzinfo=BEIJING))
                or prior.isoformat() not in str(signal.get("fear_source_warning") or "")
                or "上一交易日" not in str(signal.get("fear_source_warning") or "")
                or quality not in {"matched", "single_source"}
                or signal.get("fear_latest_available_date") != prior.isoformat()
                or ("page" in available and signal.get("fear_page_data_date") != prior.isoformat())):
            raise RuntimeError("盘中沿用须在当日收盘前取得一致的上一交易日证据")
        today_observed = ("csv" in available and (day.isoformat() in observations or csv_day == day)) or (
            "page" in available and signal.get("fear_page_data_date") == day.isoformat())
        if signal.get("fear_fallback_reason") == "same_day_not_published" and today_observed:
            raise RuntimeError("来源已有当日值，不得伪造当日未发布")
        if signal.get("fear_fallback_reason") == "same_day_not_close_confirmed" and (
                not signal.get("close_confirmed") or "page" not in available
                or signal.get("fear_page_data_date") != day.isoformat()
                or stamps["fear_page_updated_at"] > datetime.combine(day, time(15), tzinfo=BEIJING)):
            raise RuntimeError("未确认收盘沿用必须有当日盘中网页证据")
        expected_timing = ("retrospective_replay" if retrieved.date() > day else
                           "same_day_post_close" if signal.get("close_confirmed") else "intraday")
        if signal.get("fear_fallback_timing") != expected_timing:
            raise RuntimeError("沿用时点标签与真实采集不符")

    elif data_day != day or status not in {"same_day_post_close", "same_day_unverified_close", "intraday_provisional", "retrospective_replay"}:
        raise RuntimeError("恐贪数据日或状态非法")
    if signal.get("close_confirmed") and retrieved.date() == day and retrieved.time() <= time(15):
        raise RuntimeError("收盘模式必须在收盘后采集")
    latest = date.fromisoformat(str(signal.get("fear_latest_available_date")))
    if not data_day <= latest <= retrieved.date():
        raise RuntimeError("恐贪来源最新日期非法")
    if selected == "page" and signal.get("fear_page_data_date") != data_day.isoformat():
        raise RuntimeError("网页单点数据日与选中值不符")
    if (day >= date(2026, 12, 2) and signal.get("close_confirmed") is True
            and "page" in available and signal.get("fear_page_data_date") == day.isoformat()
            and stamps["fear_page_updated_at"] <= datetime.combine(day, time(15), tzinfo=BEIJING)):
        raise RuntimeError("当日网页仅有盘中更新，收盘网格须等待合格当日观察")
    carried = status in {CLOSE_FALLBACK_STATUS, INTRADAY_FALLBACK_STATUS}
    if type(signal.get("fear_fallback_applied")) is not bool or carried != signal.get("fear_fallback_applied"):
        raise RuntimeError("恐贪沿用状态与标识矛盾")
    if not carried and any(signal.get(key) is not None for key in ("fear_fallback_reason", "fear_fallback_timing")):
        raise RuntimeError("非沿用状态不得附带沿用证据")
    close = signal.get("close_confirmed") is True
    if status == "same_day_post_close" and (not close or retrieved.date() != day
            or "page" not in available or signal.get("fear_page_data_date") != day.isoformat()
            or not math.isclose(float(signal.get("fear_page_value", float("nan"))), float(value), abs_tol=.005, rel_tol=0)
            or stamps.get("fear_page_updated_at", retrieved) <= datetime.combine(day, time(15), tzinfo=BEIJING)):
        raise RuntimeError("收盘后发布证明不足")
    if status == "same_day_unverified_close" and (not close or retrieved.date() != day or not signal.get("fear_source_warning")):
        raise RuntimeError("未验证收盘观察值必须披露")
    if status == "intraday_provisional" and close:
        raise RuntimeError("盘中观察不得伪装为收盘")
    if status == "retrospective_replay" and retrieved.date() <= day:
        raise RuntimeError("回放状态必须保留真实跨日时点")
    if quality != "matched" and not signal.get("fear_source_warning"):
        raise RuntimeError("非双侧一致必须披露提示")


def validate_grid_deadline(signal: dict[str, Any], day: date) -> None:
    status = signal.get("grid_decision_status")
    if status is None:
        return
    if status not in {"expired_preopen_no_trade", "confirmed_preopen"}:
        raise ValueError("unknown grid deadline status")
    deadline = datetime.combine(adjacent_session(day), time(9, 30), tzinfo=BEIJING)
    recorded = datetime.fromisoformat(str(signal.get("grid_decision_recorded_at")))
    generated = datetime.fromisoformat(str(signal.get("signal_generated_at")))
    if (day < date(2026, 12, 2) or not flexible_source(signal) or signal.get("close_confirmed") is not True
            or signal.get("fear_fallback_applied") is not False
            or signal.get("grid_decision_deadline") != deadline.isoformat()
            or str(signal.get("next_trade_date")) != deadline.date().isoformat()
            or generated.utcoffset() is None or generated.astimezone(BEIJING).date() != day
            or recorded.utcoffset() is None or generated > recorded
            or recorded > _validation_clock()
            or re.fullmatch(r"[a-f0-9]{64}", str(signal.get("grid_pending_digest"))) is None):
        raise ValueError("invalid grid deadline evidence")
    if status == "confirmed_preopen":
        retrieved = datetime.fromisoformat(str(signal.get("fear_retrieved_at")))
        started = datetime.fromisoformat(str(signal.get("fear_fetch_started_at")))
        if (retrieved.utcoffset() is None or started.utcoffset() is None or not started <= retrieved <= recorded < deadline
                or started.astimezone(BEIJING).date() != deadline.date()
                or signal.get("fear_data_date") != day.isoformat() or signal.get("fear_greed_index") is None):
            raise ValueError("grid confirmation missed the opening deadline")
    elif (recorded < deadline or signal.get("grid_action") != "HOLD"
          or signal.get("fear_greed_index") is not None or signal.get("fear_data_date") is not None
          or signal.get("grid_current") not in (0.0, 0.5) or signal.get("grid_target") != signal["grid_current"]
          or signal.get("grid_entry_source_current") not in {"none", "valuation_only", "fear_only", "both"}
          or signal.get("grid_entry_source_target") != signal["grid_entry_source_current"]
          or signal.get("grid_transition_reason") != status):
        raise ValueError("expired grid must preserve positions and entry source")


VALUATION_ONLY_FROM = date(2026, 12, 21)
VALUATION_ONLY_GRID = "icim_valuation_only_20261221_v1"


def _validate_valuation_completeness(row, mode, *, header):
    """Reject contradictory legacy and diagnostic markers even on the report envelope."""
    if (mode not in ("realtime", "close_confirmed")
            or any(k.startswith(("fear_", "jiu_", "pending_fear_", "grid_decision_", "grid_pending_",
                                 "reference_grid_", "reference_total_units_", "grid_unconfirmed_")) for k in row)):
        raise ValueError("valuation publication has invalid mode or legacy data")
    # Only the envelope may omit the three per-leg completion/phase flags.
    close = mode == "close_confirmed"
    missing = row.get("incomplete_components", [])
    if (row.get("signal_complete", header) is not True
            or row.get("close_confirmed", close if header else None) is not close
            or row.get("persistence_eligible", close if header else None) is not close
            or row.get("grid_target_confirmed", True) is not True
            or row.get("total_units_target_confirmed", True) is not True
            or row.get("signal_completeness", "complete") != "complete"
            or not isinstance(missing, list) or missing
            or row.get("diagnostic_only", False) is not False
            or row.get("calendar_provisional", False) is not False
            or row.get("v14_action") == "HOLD_FAIL_CLOSED"
            or row.get("input_evidence_status", "complete") != "complete"):
        raise ValueError("valuation publication is incomplete or diagnostic")


def validate_valuation_grid(product, signal, day, mode):
    """Rebuild both legs of the valuation-only transition without a feed lookup."""
    if day < VALUATION_ONLY_FROM or product not in ("IC", "IM"):
        raise ValueError("wrong date or product for valuation grid")
    if (not isinstance(signal, dict) or signal.get("product") != product
            or signal.get("market_date") != day.isoformat()
            or signal.get("grid_policy_revision") != VALUATION_ONLY_GRID):
        raise ValueError("valuation grid has mismatched identity")
    _validate_valuation_completeness(signal, mode, header=False)
    entry, exit_ = (.5, 1.) if product == "IC" else (.9, 1.7)
    rule = signal.get("grid_policy")
    if (rule != dict(entry=entry, exit=exit_, units=.5)
            or any(type(x) is bool for x in rule.values())):
        raise ValueError("valuation grid thresholds are inconsistent")
    provenance = signal.get("valuation_provenance")
    if (not isinstance(provenance, dict) or provenance.get("market_date") != str(day)
            or provenance.get("revision") != "legulegu_daily_v1"
            or not isinstance(provenance.get("reason"), str) or not provenance["reason"].strip()
            or provenance.get("mode") not in ("vip_actual", "proxy")):
        raise ValueError("missing valuation evidence")
    if provenance["mode"] == "vip_actual":
        if (mode == "realtime" or provenance.get("real_data_date") != str(day)
                or not isinstance(provenance.get("snapshot_sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", provenance["snapshot_sha256"])):
            raise ValueError("unverified close valuation")
    elif (provenance.get("proxy_anchor_date") != "2026-08-14"
          or "snapshot_sha256" in provenance or "fetched_at" in provenance):
        raise ValueError("proxy valuation has wrong anchor or conflicting actual data")
    score = quantity(signal.get("score"), "valuation score", signed=True)
    held = quantity(signal.get("grid_current"), "grid held")
    target = quantity(signal.get("grid_target"), "grid target")
    if held not in (0., .5) or target != (.5 if score <= entry else 0. if score >= exit_ else held):
        raise ValueError("valuation grid transition mismatch")
    action, reason = (("ADD_GRID", "enter_valuation_only") if target > held else
                      ("EXIT_GRID", "exit_valuation") if target < held else
                      ("HOLD", "hold_grid" if held else "hold_flat"))
    if (signal.get("grid_action") != action or signal.get("grid_transition_reason") != reason
            or signal.get("grid_entry_source_current") != ("valuation_only" if held else "none")
            or signal.get("grid_entry_source_target") != ("valuation_only" if target else "none")):
        raise ValueError("valuation grid state or source differs")
    stamps = [datetime.fromisoformat(str(signal.get(k))) for k in
              ("signal_calculation_started_at", "signal_generated_at")]
    if (any(t.utcoffset() is None for t in stamps) or not stamps[0] <= stamps[1] <= _validation_clock()):
        raise ValueError("invalid valuation grid generation clock")
    begin, end = [t.astimezone(BEIJING) for t in stamps]
    if provenance["mode"] == "vip_actual":
        fetched = datetime.fromisoformat(str(provenance.get("fetched_at")))
        # Producer records the calculation start at second precision.
        if (fetched.utcoffset() is None or fetched < datetime.combine(day, time(15), BEIJING)
                or fetched.replace(microsecond=0) > begin):
            raise ValueError("close valuation was unavailable at signal calculation")
    if mode == "realtime":
        if not all(_continuous_session(t, day) for t in (begin, end)):
            raise ValueError("valuation preview is outside the trading session")
        timing = "intraday_hypothetical_if_now_close"
    elif mode == "close_confirmed" and begin >= datetime.combine(day, time(15), BEIJING):
        timing = ("retrospective_replay" if end.date() > day or signal.get("signal_generation_timing") == "retrospective_replay"
                  else "close_confirmed")
    else:
        raise ValueError("wrong publication phase for valuation")
    if signal.get("signal_generation_timing") != timing:
        raise ValueError("valuation signal phase inconsistent")
    route = signal.get("v14_route_state")
    if route not in {"future", "short_put", "recovery_future", "assigned_etf", "cash_wait"}:
        raise ValueError("unrecognized core route")
    model_target = .5 if route in {"future", "recovery_future"} else 0.
    if route != "future" or signal.get("core_units_current") != .5 or signal.get("v14_action") == "EXIT_RECOVERY_AT_BREAKEVEN":
        status, note = "not_ordinary", "本期非连续普通底仓，按原路线处理，不另作校准"
    elif signal.get("roll_confirmed") or signal.get("core_current") != signal.get("core_target"):
        status, note = "contract_transition", "按换约计划处理，不重复校准"
    else:
        status, note = "missing_economic_account", "缺分账净权益或实际底仓手数，实盘偏离与调量未判定"
    text = ("普通底仓校准：收盘低于45%或高于55%时，次日开盘调向50%，边界不动，无整数解保留。"
            f"模型核心目标 {model_target:g} 倍。{note}。不联动保护张数。")
    cal = signal.get("core_calibration")
    if (cal != dict(revision="icim_ordinary_band_20261221_v1", lower=.45, upper=.55, target_weight=.5,
                    model_target=model_target, status=status, target_lots=None)
            or isinstance(cal.get("model_target"), bool) or signal.get("core_units_target") != model_target
            or signal.get("core_calibration_text") != text):
        raise ValueError("unverified calibration, model route or economic lots")


def validate_fear_publication(payload: dict[str, Any]) -> None:
    """A missing feed cannot be promoted to a complete publication or marker."""
    signals = payload.get("signals") or {}
    if str(payload.get("market_date", ""))[:10] >= str(VALUATION_ONLY_FROM):
        if (payload.get("status") != "ok" or not isinstance(signals, dict) or set(signals) != {"IC", "IM"}
                or payload.get("grid_policy_revision") != VALUATION_ONLY_GRID):
            raise ValueError("valuation-only signals cannot use a Fear checkpoint")
        _validate_valuation_completeness(payload, payload.get("publication_mode"), header=True)
        for product, signal in signals.items():
            if (not isinstance(signal, dict) or signal.get("product") != product
                    or (signal.get("signal_generation_timing") == "retrospective_replay"
                        and payload.get("signal_timing") != "retrospective_replay")):
                raise ValueError("wrong product or undisclosed valuation replay")
            validate_valuation_grid(product, signal, date.fromisoformat(payload["market_date"]),
                                    payload["publication_mode"])
        return
    missing = []
    for product, signal in signals.items():
        if isinstance(signal, dict) and signal.get("grid_decision_status") in {"expired_preopen_no_trade", "confirmed_preopen"}:
            validate_grid_deadline(signal, date.fromisoformat(str(signal["market_date"])[:10]))
            validate_source_evidence(signal)
            continue
        if not isinstance(signal, dict) or not flexible_source(signal) or signal.get("fear_greed_index") is not None:
            continue
        missing.extend([f"{product}.grid", f"{product}.total_futures"])
        if (signal.get("grid_action") != "UNCONFIRMED"
                or signal.get("signal_completeness") != "partial"
                or set(signal.get("incomplete_components") or []) != {"grid", "total_futures"}
                or signal.get("grid_target_confirmed") is not False
                or signal.get("total_units_target_confirmed") is not False
                or any(signal.get(key) is not None for key in (
                    "grid_target", "grid_entry_source_target", "grid_transition_reason",
                    "total_units_target", "total_units_change"))):
            raise ValueError("missing Fear must hide grid/total targets and publish UNCONFIRMED")
    if missing and (payload.get("status") != "partial" or payload.get("signal_completeness") != "partial"
                    or set(payload.get("incomplete_components") or []) != set(missing)):
        raise ValueError("missing Fear requires an exact partial publication manifest")


def pending_close_payload(payload: dict[str, Any]) -> bool:
    """An original close missing only Fear is distinct from a complete ledger."""
    fields = {"pending_fear_digest", "pending_fear_parent_digest"}
    if not fields.intersection(payload):
        return False
    if (not fields <= payload.keys() or payload.get("publication_mode") != "close_confirmed"
            or payload.get("status") != "partial" or payload.get("signal_completeness") != "partial"
            or payload.get("market_date") != payload.get("completed_day")
            or not "2026-12-02" <= payload.get("market_date", "") < str(VALUATION_ONLY_FROM)
            or any(re.fullmatch(r"[a-f0-9]{64}", str(payload.get(key))) is None
                   for key in (*fields, "digest"))
            or payload["pending_fear_parent_digest"] != payload["digest"]
            or set(payload.get("incomplete_components") or []) != {
                "IC.grid", "IC.total_futures", "IM.grid", "IM.total_futures"}
            or set(payload.get("signals") or {}) != {"IC", "IM"}):
        raise ValueError("invalid original pending close publication identity")
    day = date.fromisoformat(payload["market_date"])
    if payload.get("verified_day") != adjacent_session(day, -1).isoformat():
        raise ValueError("pending close ledger must point to the preceding verified session")
    validate_fear_publication(payload)
    if any(s.get("grid_action") != "UNCONFIRMED" or s.get("fear_greed_index") is not None
           for s in payload["signals"].values()):
        raise ValueError("pending close requires both original grid decisions to remain unconfirmed")
    return True


