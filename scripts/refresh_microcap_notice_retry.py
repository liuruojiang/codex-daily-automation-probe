"""Run native refresh with bounded retries confined to failed source requests.

This launcher does not alter strategy files, stored data, or validation results.
Every notice attempt uses the native transactional archive and retains its own
raw pages. All other stages execute once through the unchanged native CLI.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import uuid4


PAGINATION_CHANGED = "Daily notice pagination total changed"


def retry_notice_refresh(refresh, error_type, log_phase, **kwargs):
    for attempt in range(1, 4):
        try:
            return refresh(**kwargs)
        except error_type as exc:
            if str(exc) != PAGINATION_CHANGED or attempt == 3:
                raise
            log_phase(f"retry_notice_pagination_{attempt}_of_2")


def failed_pagination_day(root, start, end, error_type):
    """Identify the single incomplete day using the original collector's failure receipt."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    matches = []
    for offset in range((last - first).days + 1):
        folder = root / (first + timedelta(days=offset)).isoformat()
        if folder.is_symlink():
            raise ValueError("Linked native notice day")
        if not folder.is_dir() or (folder / "manifest.json").exists():
            continue
        for path in folder.glob("page_*.receipt.json"):
            if path.is_symlink():
                raise ValueError("Linked native notice receipt")
            receipt = json.loads(path.read_bytes())
            if receipt.get("error") != error_type.__name__ or receipt.get("detail") != PAGINATION_CHANGED:
                continue
            if any(receipt["params"].get(field) != folder.name for field in ("begin_time", "end_time")):
                raise ValueError("Original failed notice date differs")
            raw = folder / path.name.replace(".receipt.json", ".json")
            if raw.is_symlink() or sha256(raw.read_bytes()).hexdigest() != receipt["sha256"]:
                raise ValueError("Original failed notice response hash differs")
            matches.append(folder)
    if len(matches) != 1:
        raise ValueError("Cannot identify exactly one native pagination failure day")
    return matches[0]


def retry_scoped_notice_days(collect, error_type, log_phase, root, start, end, **options):
    """Retry the failed date without mixing its old and new pages."""
    root = Path(root).resolve()
    failed = None

    def attempt():
        nonlocal failed
        if failed is not None:
            saved = root / f"failed-pagination-{failed.name}-{uuid4().hex}"
            failed.rename(saved)
            log_phase(f"notice_pagination_preserved_{saved.name}")
        try:
            # The native collector re-verifies completed days by their manifests.
            return collect(root, start, end, **options)
        except error_type as exc:
            if str(exc) == PAGINATION_CHANGED:
                failed = failed_pagination_day(root, start, end, error_type)
            raise

    return retry_notice_refresh(attempt, error_type, log_phase)


def scoped_maintenance(argv):
    launcher = Path(__file__).resolve().with_name("maintain_microcap_local.py")
    if len(argv) < 2 or Path(argv[0]).resolve() != launcher or argv[1] != "run":
        raise ValueError("Dated notice retry requires the original scoped maintain command")
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", type=Path, required=True)
    args, _ = parser.parse_known_args(argv[2:])
    sys.path.insert(0, str(args.root.resolve()))
    from maintain_microcap_local import main as maintain
    from scripts.realtime_state_bundle import _log_refresh_phase
    from scripts import st_notice_refresh
    from scripts.st_notice_evidence import StNoticeEvidenceError

    original = st_notice_refresh.collect_days

    def collect(*args, **kwargs):
        return retry_scoped_notice_days(original, StNoticeEvidenceError, _log_refresh_phase, *args, **kwargs)

    st_notice_refresh.collect_days = collect
    try:
        return maintain(argv[1:])
    finally:
        st_notice_refresh.collect_days = original


def retry_universe_timeout(fetch, log_phase, provider, **kwargs):
    # Actual 2026-11-06 cloud trace: 55/59 pages after 240 seconds.
    # Keep the caller's explicit deadline; only the native default needs room
    # for this paginated all-market source to finish, without accepting a tail.
    if provider == 'stock_zh_a_spot_em' and 'timeout' not in kwargs:
        kwargs = {**kwargs, 'timeout': 360}
    try:
        return fetch(provider, **kwargs)
    except TimeoutError:
        if provider not in {'stock_zh_a_spot', 'stock_zh_a_spot_em'}:
            raise
        log_phase(f"retry_universe_timeout_{provider}_1_of_1")
        return fetch(provider, **kwargs)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "scoped-maintain":
        return scoped_maintenance(argv[1:])
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--root', type=Path, required=True)
    args, _ = parser.parse_known_args(argv)
    sys.path.insert(0, str(args.root.resolve()))
    from scripts import realtime_state_bundle as state
    from scripts import st_notice_refresh as notice
    from scripts import bounded_market_data as market
    from scripts.st_notice_evidence import StNoticeEvidenceError

    original = notice.refresh_notice_archive
    original_market = market.fetch_akshare_frame
    def retry(**kwargs):
        return retry_notice_refresh(original, StNoticeEvidenceError, state._log_refresh_phase, **kwargs)
    notice.refresh_notice_archive = retry
    def retry_market(provider, **kwargs):
        return retry_universe_timeout(original_market, state._log_refresh_phase, provider, **kwargs)
    market.fetch_akshare_frame = retry_market
    try:
        return state.main(argv)
    finally:
        notice.refresh_notice_archive = original
        market.fetch_akshare_frame = original_market


if __name__ == '__main__':
    raise SystemExit(main())
