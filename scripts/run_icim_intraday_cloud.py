"""Start IC/IM preparation and no-send realtime with the same verified ledger."""
from __future__ import annotations

import argparse
from datetime import datetime, time
from hashlib import sha256
import json
import os
from pathlib import Path
from time import sleep
import subprocess
import sys
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo('Asia/Shanghai')
PRODUCTS = {'IC', 'IM'}


def ledger_environment(directory):
    return {**os.environ, 'ICIM_STATE_DIR': str(Path(directory).resolve()),
            'ICIM_REQUIRE_MIGRATION': '1', 'ICIM_DISABLE_INTERNAL_REFRESH': '1'}


def check_ledger(strategy, directory, anchor):
    # Import in the same process environment as the digest. Its imports start
    # the server coordinator before argparse can consume --state-dir.
    command = [
        sys.executable, '-B', '-X', 'utf8', '-c',
        'import json,sys; import run_ic_im_v1_4_github_digest; '
        'from poe_ic_im_v1_4_server import coordinator; '
        'row=coordinator.store.load_latest(); '
        'print(json.dumps({k:row[k] for k in ("verified_day","sequence","digest")})); ',
    ]
    result = subprocess.check_output(command, cwd=strategy, env=ledger_environment(directory), timeout=45)
    ledger = json.loads(result.splitlines()[-1])
    if ledger['verified_day'] != anchor:
        raise ValueError('IC/IM native entry opened a different completed session')
    return ledger


INTRADAY_TIMING = 'intraday_hypothetical_if_now_close'


def _instant(value):
    stamp = datetime.fromisoformat(str(value))
    if stamp.tzinfo is None:
        raise ValueError('IC/IM timestamps require a timezone')
    return stamp.astimezone(BEIJING)


def _check_section(section, signal, partial):
    """Check the native product section against the published numerical fields."""
    def unique(prefix):
        rows = [line for line in section.splitlines() if line.startswith(prefix)]
        if len(rows) != 1:
            raise ValueError('Missing or duplicate IC/IM report row: ' + prefix)
        return rows[0]

    date_row = unique('信号日：').replace('期货下一交易日', '下一交易日')
    if date_row != (f"信号日：**{signal['market_date']}**；下一交易日：**{signal['next_trade_date']}**；"
                    "状态：**盘中值，必须等待本交易日收盘确认**。"):
        raise ValueError('IC/IM report dates or phase differ from the native result')
    score = 'N/A（未核验/未发布）' if partial else signal['fear_greed_index']
    data_day = signal.get('fear_data_date') or '未发布'
    basis = ('以数据日及状态为准' if partial else
             f'沿用上一交易日 {data_day}（当日未发布；盘中预估）' if signal['fear_fallback_applied'] else '当日读数')
    if not unique('- 恐贪读数：').startswith(
            f"- 恐贪读数：**{score}**；数据日 `{data_day}`；"
            f"数据状态 `{signal['fear_data_status']}`；使用口径：**{basis}**；"):
        raise ValueError('IC/IM report differs from its dated Fear observation')
    target = 'N/A' if partial else f"{signal['total_units_target']:g}倍"
    delta = 'N/A' if partial else f"{signal['total_units_change']:+g}倍"
    current = f"{signal['total_units_current']:g}倍"
    grid = 'N/A（当日恐慌未核验）' if partial else f"{signal['grid_target']}倍"
    if (unique('当前总期货：' if partial else '**当前总期货：').strip('*') !=
            f'当前总期货：{current}；下一交易日预估目标：{target}；净变化：{delta}。'
            or not unique('| **期货合计**').startswith(
                f'| **期货合计** | **{current}** | **{target}** | **{delta}** |')
            or not unique('| 独立网格').startswith(
                f"| 独立网格（估值/恐慌） | {signal['grid_current']}倍 | {grid} |")):
        raise ValueError('IC/IM report grid or total differs from the native result')


def _check_current_result(out, result, ledger, finished, started, raw):
    # The producer saves a diagnostic copy before validating the native result.
    # Both copies must describe the same no-send calculation.
    from build_ic_im_v1_4_digest import validate_success_payload

    signals = result['signals']
    if (set(signals) != PRODUCTS or any(not isinstance(row, dict) or not row for row in signals.values())
            or result.get('signal_timing') != INTRADAY_TIMING
            or type(result.get('sequence')) is not int or type(ledger.get('sequence')) is not int
            or result['sequence'] != ledger['sequence']
            or type(result['advanced_sessions']) is not int):
        raise ValueError('IC/IM current result lacks two signals or matches a different ledger')
    begin = _instant(result['generated_at'])
    end = _instant(result['report_generated_at'])
    # Header and signal timestamps have only whole-second precision.
    second = begin.replace(microsecond=0)
    slot = finished.replace(hour=14, minute=15, second=0, microsecond=0)
    if (not slot <= begin <= finished
            or not second <= end <= finished or (started is not None and begin < _instant(started))):
        raise ValueError('IC/IM report falls outside this collection')
    diagnostic = out / 'diagnostic_report.md'
    if diagnostic.is_symlink() or not diagnostic.is_file() or diagnostic.read_bytes() != raw:
        raise ValueError('IC/IM report differs from the original native diagnostic')
    parts = raw.decode('utf8').split('\n### ')
    if len(parts) != 3 or parts[0].splitlines()[0] != (
            f"## IC / IM 1.4 实时信号（联网刷新）｜构建 {result['build']}（{begin:%Y-%m-%d %H:%M:%S} 北京时间）"):
        raise ValueError('IC/IM native report header or product sections differ')
    missing = []
    for product, section in zip(('IC', 'IM'), parts[1:]):
        row = signals[product]
        partial = row.get('fear_greed_index') is None
        expected = ['grid', 'total_futures'] if partial else []
        missing.extend(f'{product}.{key}' for key in expected)
        if (not section.startswith(product + ' 1.4 / ') or row.get('mode') != 'intraday'
                or row.get('persistence_eligible') is not False
                or row.get('signal_generation_timing') != INTRADAY_TIMING
                or row.get('signal_complete') is not (not partial)
                or row.get('incomplete_components', []) != expected
                or row.get('signal_completeness', 'complete') != ('partial' if partial else 'complete')
                or row.get('grid_target_confirmed', True) is not (not partial)
                or row.get('total_units_target_confirmed', True) is not (not partial)
                or not second <= _instant(row['fear_fetch_started_at']) <= _instant(row['fear_retrieved_at'])
                <= _instant(row['signal_generated_at']) <= end):
            raise ValueError(f'{product} result is inconsistent with the intraday collection')
        _check_section(section, row, partial)
    if (result.get('status') != ('partial' if missing else 'ok')
            or result.get('signal_completeness', 'complete') != ('partial' if missing else 'complete')
            or sorted(result.get('incomplete_components', [])) != sorted(missing)):
        raise ValueError('IC/IM incomplete products differ from the native manifest')
    # Offline delivery validator covers calendar, session, sources, grid, quantities
    # and the hidden-target rules for partial reports. It neither sends nor persists.
    validate_success_payload(result)



def report_readback(out, result, day, ledger, finished, *, started=None):
    if day >= '2026-12-15':
        finished = _instant(finished)
    if (result.get('publication_mode') != 'realtime' or result.get('market_date') != day
            or result.get('verified_day') != ledger['verified_day']
            or result.get('completed_day') != ledger['verified_day']
            or result.get('digest') != ledger['digest'] or result.get('advanced_sessions') != 0
            or (finished.date().isoformat() != day or finished.time() >= time(15))):
        raise ValueError('IC/IM result differs from its intraday session or opened ledger')
    if result.get('report_file') != 'ic_im_v1_4_realtime_signal.md':
        raise ValueError('The native report has a different publication mode')
    report = out / result['report_file']
    if report.is_symlink() or not report.is_file():
        raise ValueError('Missing or linked native report')
    raw = report.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != result.get('report_sha256'):
        raise ValueError('IC/IM intraday report differs from the native result')
    incomplete = result.get('incomplete_components', [])
    signals = result.get('signals', {})
    if (not isinstance(incomplete, list) or not isinstance(signals, dict)
            or any(not isinstance(key, str) or key.split('.', 1)[0] not in PRODUCTS for key in incomplete)):
        raise ValueError('Invalid native product results')
    if day >= '2026-12-15':
        try:
            _check_current_result(out, result, ledger, finished, started, raw)
        except (KeyError, TypeError, RuntimeError, IndexError) as exc:
            raise ValueError('Invalid current native result: ' + str(exc)) from exc
    products = {}
    for name in sorted(PRODUCTS):
        components = [key for key in incomplete if key.startswith(name + '.')]
        products[name] = 'missing' if name not in signals else 'partial' if components else 'verified'
    complete = (result.get('status') == 'ok' and set(signals) == PRODUCTS and not incomplete)
    return dict(status='verified' if complete else 'partial', products=products,
                incomplete_components=incomplete, report_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'intraday'))
    parser.add_argument('--strategy', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--session', required=True)
    parser.add_argument('--anchor', required=True)
    parser.add_argument('--ledger-artifact', type=int, required=True)
    args = parser.parse_args()
    root, state, out = (p.resolve() for p in (args.strategy, args.state_dir, args.out))
    if out.is_relative_to(state) or state.is_relative_to(out) or args.ledger_artifact <= 0:
        parser.error('Use distinct ledger and evidence directories and the verified artifact ID')
    out.mkdir(parents=True, exist_ok=False)
    now = datetime.now(BEIJING)
    value = dict(schema='icim_cloud_intraday_entry_v1', phase=args.phase,
                 session=args.session, anchor=args.anchor, ledger_artifact_id=args.ledger_artifact,
                 started_at=now.isoformat(), sending='skipped', production_writes=False)
    try:
        ledger = check_ledger(root, state, args.anchor)
        value.update(ledger=ledger, status='ledger_verified')
        if args.phase == 'intraday':
            current = datetime.now(BEIJING)
            admit = current.replace(hour=14, minute=15, second=0, microsecond=0)
            if current.date().isoformat() != args.session or (admit - current).total_seconds() > 600:
                raise ValueError('IC/IM cloud preparation is outside the current intraday slot')
            while (remaining := (admit - datetime.now(BEIJING)).total_seconds()) > 0:
                sleep(min(remaining, 15))
            start = datetime.now(BEIJING)
            if start.date().isoformat() != args.session or not time(14, 15) <= start.time() < time(15):
                raise ValueError('IC/IM native collection is outside the authorized intraday window')
            value['collection_started_at'] = start.isoformat()
            remaining = (start.replace(hour=15, minute=0, second=0, microsecond=0) - start).total_seconds()
            subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(root / 'run_ic_im_v1_4_github_digest.py'),
                 '--state-dir', str(state), '--out-dir', str(out), '--mode', 'realtime',
                 '--max-sessions', '1', '--network-budget-per-product', '90',
                 '--expected-market-date', args.session],
                cwd=root, env=ledger_environment(state), timeout=min(275, remaining), check=True,
            )
            finish = datetime.now(BEIJING)
            if check_ledger(root, state, args.anchor) != ledger:
                raise ValueError('Realtime calculation advanced the prepared ledger')
            result = json.loads((out / 'result.json').read_bytes())
            value.update(report_readback(out, result, args.session, ledger, finish, started=start),
                         report_ready_at=finish.isoformat())
    except Exception as error:
        value.update(status='blocked', error_type=type(error).__name__, reason=str(error)[:500])
        raise
    finally:
        value['finished_at'] = datetime.now(BEIJING).isoformat()
        (out / 'cloud-entry.json').write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n',
                                              encoding='utf8')


if __name__ == '__main__':
    main()
