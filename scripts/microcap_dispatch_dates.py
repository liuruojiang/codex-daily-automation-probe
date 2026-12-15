"""Bind automated microcap work to its requested exchange session."""
from datetime import date, datetime, time
import re


def daily_target(key, today, latest_completed, *, external, mode, is_trading):
    if not external:
        # The workflow handles dated no-send slots before reaching this
        # resolver. A missing dispatch flag must not turn one into a manual run.
        if key.strip().lower().startswith(('microcap-daily-', 'microcap-prepare-', 'microcap-intraday-')):
            raise ValueError('A reserved microcap dispatch key requires its matching scheduled route')
        return latest_completed if mode == 'close_confirmed' else today
    match = re.fullmatch(r'microcap-daily-(\d{8}T0800[0-5]\d)\d{3}Z', key)
    if not match or mode != 'close_confirmed':
        raise ValueError('An external microcap close requires the original 16:00 dispatch key')
    original = datetime.strptime(match[1], '%Y%m%dT%H%M%S').date()
    if original != today or (is_trading and latest_completed != original):
        raise ValueError('Original 16:00 slot is outside its collection day; reconcile the original slot')
    return original


def recovery_request(task, key, requested):
    prefix = 'microcap-recovery-v1-'
    if not requested and not key.startswith(prefix):
        return None
    if task != 'rebalance_recovery' or not key.startswith(prefix):
        raise ValueError('A requested recovery session requires its matching recovery dispatch key')
    bound = requested or key.removeprefix(prefix)
    if date.fromisoformat(bound).isoformat() != bound or key != prefix + bound:
        raise ValueError('Requested recovery session differs from the dispatch key')
    return bound


def recovery_target(task, key, requested, latest_completed):
    bound = recovery_request(task, key, requested)
    if bound is None:
        return latest_completed
    if latest_completed != bound:
        raise ValueError(f'Recovery session {bound} is outside its collection window ({latest_completed})')
    return bound
