"""Run the existing 903-stage producer against an independently restored seed."""
from __future__ import annotations

import argparse
from datetime import datetime, time
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from maintain_microcap_local import import_notice_evidence, validate_runtime
from microcap_local_due import BJ, completed, morning_target, pool_binding
from microcap_morning_producer_notice import digest, verify
from prepare_microcap_local import atomic, encode, writer_lock


SCRIPTS = Path(__file__).resolve().parent


def original_target(consumer, key):
    sys.path.insert(0, str(consumer))
    from scripts.exchange_calendar import sessions_for_day

    now = datetime.now(BJ)
    if key != f'microcap-source-prepare-{now.date().isoformat()}' or not time(9) <= now.time() < time(12):
        raise ValueError('Cloud source preparation must belong to the original dated morning slot')
    target = morning_target(now, sessions_for_day(now.date()))
    if target is None:
        raise ValueError('There is no source preparation due on this exchange date')
    return target


def run_native(name, command, out):
    log = out / (name + '.log')
    with log.open('xb') as stream:
        subprocess.run([sys.executable, '-B', *map(str, command)], stdout=stream,
                       stderr=subprocess.STDOUT, check=True, timeout=4_200)
    return log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('consumer', 'producer', 'state', 'pool', 'binding', 'restore', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--dispatch-key', required=True)
    parser.add_argument('--binding-sha256', required=True)
    parser.add_argument('--stock-sha256', required=True)
    parser.add_argument('--whole-sha256', required=True)
    args = parser.parse_args()
    consumer, producer, state, out = (path.resolve() for path in (args.consumer, args.producer, args.state, args.out))
    if not producer.is_relative_to(state) or consumer.is_relative_to(state) or out.is_relative_to(state):
        parser.error('Use separate immutable consumer, native producer state and evidence roots')
    out.mkdir(parents=True, exist_ok=False)
    target = original_target(consumer, args.dispatch_key)
    value = dict(schema='microcap_cloud_source_candidate_v1', target=target, dispatch_key=args.dispatch_key,
                 status='blocked', sending='skipped', formal_source_publication=False)
    try:
        archived = json.loads(args.restore.read_bytes())
        if (archived['status'] != 'scoped_whole_restore_verified'
                or archived['bundle_sha256'] != args.whole_sha256 or archived['seed_date'] >= target):
            raise ValueError('The input was not restored from the exact accepted whole asset')
        seed = archived['seed_date']
        notice = verify(consumer, seed, args.binding, args.binding_sha256, args.stock_sha256, args.whole_sha256)
        value.update(verified_producer_notice=notice)
        # Match the same-day roster before opening the source role, independently
        # of the approved whole archive used to seed the source runtime.
        symbols, scope = pool_binding(state, target, args.pool)
        runtime = validate_runtime(producer, consumer)
        common = ['--root', producer, '--protected-root', consumer, '--state-root', state,
                  '--pool', args.pool.resolve(), '--as-of', target]
        run_native('bootstrap', [SCRIPTS / 'maintain_microcap_local.py', 'bootstrap', *common], out)
        with writer_lock(state / 'writer.lock'):
            import_notice_evidence(consumer, producer, seed)
        run_native('maintain', [SCRIPTS / 'maintain_microcap_local.py', 'run', *common], out)
        run = state / 'runs' / target
        if not completed(run, producer, target, expected_scope=scope, expected_symbols=symbols):
            raise ValueError('Candidate did not pass all 903 original native source gates')
        bundle = out / 'sources.zip'
        run_native('export', [SCRIPTS / 'microcap_scoped_inputs.py', 'export', '--root', producer,
                              '--state-root', state, '--pool', args.pool.resolve(), '--date', target,
                              '--bundle', bundle], out)
        source_sha = digest(bundle)
        staged = run_native('independent-source-readback',
                            [SCRIPTS / 'microcap_scoped_inputs.py', 'import', '--root', consumer,
                             '--date', target, '--bundle', bundle, '--sha256', source_sha], out)
        proof = json.loads(staged.read_bytes().splitlines()[-1])
        if (proof['status'] != 'native_scoped_sources_staged' or proof['source_target'] != target
                or proof['bundle_sha256'] != source_sha or proof['issuer_count'] != 300):
            raise ValueError('Independent native receiver did not read the same source package')
        value.update(status='verified_cloud_source_candidate', runtime=runtime, roster_sha256=scope,
                     source_sha256=source_sha, original_stages=903, issuers=300,
                     independent_receipt_sha256=sha256(staged.read_bytes()).hexdigest())
    except Exception as error:
        value.update(error_type=type(error).__name__, reason=str(error)[:500])
        raise
    finally:
        atomic(out / 'receipt.json', encode(value))


if __name__ == '__main__':
    main()
