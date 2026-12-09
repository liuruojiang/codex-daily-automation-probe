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


def report_readback(out, result, day, ledger, finished):
    if (result.get('publication_mode') != 'realtime' or result.get('market_date') != day
            or result.get('verified_day') != ledger['verified_day']
            or result.get('completed_day') != ledger['verified_day']
            or result.get('digest') != ledger['digest'] or result.get('advanced_sessions') != 0
            or (finished.date().isoformat() != day or finished.time() >= time(15))):
        raise ValueError('IC/IM result differs from its intraday session or opened ledger')
    if result.get('report_file') != 'ic_im_v1_4_realtime_signal.md':
        raise ValueError('The native report has a different publication mode')
    report = out / result['report_file']
    digest = sha256(report.read_bytes()).hexdigest()
    if digest != result.get('report_sha256'):
        raise ValueError('IC/IM intraday report differs from the native result')
    incomplete = result.get('incomplete_components', [])
    signals = result.get('signals', {})
    if (not isinstance(incomplete, list) or not isinstance(signals, dict)
            or any(not isinstance(key, str) or key.split('.', 1)[0] not in PRODUCTS for key in incomplete)):
        raise ValueError('Invalid native product results')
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
            value.update(report_readback(out, result, args.session, ledger, finish),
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
