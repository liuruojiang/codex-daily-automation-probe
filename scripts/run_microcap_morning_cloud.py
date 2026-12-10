"""Run the existing 903-stage producer against an independently restored seed."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from maintain_microcap_local import (
    CLOUD_NOTICE_OWNER_SCHEMA, SOURCE_RUNTIMES, cloud_source_caller, import_notice_evidence, validate_runtime,
)
from microcap_local_due import BJ, completed, morning_target, pool_binding
from microcap_morning_producer_notice import digest, verify
from prepare_microcap_local import atomic, encode, writer_lock


SCRIPTS = Path(__file__).resolve().parent
NATIVE_TIMEOUT_SECONDS = 4_200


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


def run_native(name, command, out, *, timeout=4_200):
    log = out / (name + '.log')
    with log.open('xb') as stream:
        subprocess.run([sys.executable, '-B', *map(str, command)], stdout=stream,
                       stderr=subprocess.STDOUT, check=True, timeout=timeout)
    return log


RETRYABLE_SOURCE_ERRORS = {
    'TimeoutError', 'ConnectTimeout', 'ReadTimeout', 'ConnectionError',
    'ConnectionResetError', 'RemoteDisconnected',
}


def maintenance_checkpoint(run, target, scope):
    receipts = [path for path in (run / 'result.json', run / 'progress.json') if path.is_file()]
    if not receipts:
        return None
    checkpoint = json.loads(max(receipts, key=lambda path: path.stat().st_mtime_ns).read_bytes())
    if checkpoint.get('target') != target or checkpoint.get('scope_sha256') != scope:
        raise ValueError('Maintenance checkpoint belongs to another date or roster')
    return checkpoint


def share_followups(checkpoint):
    observed = checkpoint.get('share_recovery', {})
    followups = {symbol: {'status': 'recovered', 'retry_after': item['retry_after']}
                 for symbol, item in observed.items() if item['status'] == 'recovered'}
    for symbol, stages in checkpoint.get('failures', {}).items():
        if 'share' not in stages:
            continue
        gap = stages['share']
        reason = gap.get('error_type') or gap.get('status')
        if reason == 'QuoteRecoveryPending':
            status = 'provider_cooldown'
        elif reason == 'QuoteRecoveryExhausted' or reason in RETRYABLE_SOURCE_ERRORS:
            status = 'provider_unavailable'
        else:
            status = 'review_required'
        item = followups[symbol] = {'status': status, 'reason': reason}
        if gap.get('retry_after'):
            item['retry_after'] = gap['retry_after']
        if symbol in observed:
            item['backup_outcome'] = observed[symbol]['status']
    return followups


def native_maintenance(command, out, run, target, scope, receipt, *, native=run_native):
    failures = receipt.setdefault('maintenance_attempts', [])
    for attempt in (1, 2):
        deadline = datetime.combine(datetime.now(BJ).date(), time(12), tzinfo=BJ)
        remaining = int((deadline - datetime.now(BJ)).total_seconds())
        if remaining < 60:
            raise TimeoutError('Original morning slot has insufficient time for another native attempt')
        try:
            native('maintain' if attempt == 1 else 'maintain-resume',
                   command, out, timeout=min(NATIVE_TIMEOUT_SECONDS, remaining))
        except subprocess.CalledProcessError as error:
            checkpoint = maintenance_checkpoint(run, target, scope)
            gaps = {}
            if checkpoint:
                receipt['share_followups'] = share_followups(checkpoint)
                gaps = {symbol: {stage: detail.get('error_type') or detail.get('status')
                                 for stage, detail in stages.items()}
                        for symbol, stages in checkpoint.get('failures', {}).items()}
            retryable = (checkpoint is not None
                         and (checkpoint.get('status') == 'interrupted_after_symbol'
                              or (checkpoint.get('status') == 'incomplete' and bool(gaps)
                                  and all(checkpoint.get(key) == 'complete'
                                          for key in ('notice_status', 'current_names_status', 'metadata_status'))
                                  and all(reason in RETRYABLE_SOURCE_ERRORS or reason == 'waiting_for_price'
                                          for stages in gaps.values() for reason in stages.values()))))
            failures.append(dict(attempt=attempt, exit_code=error.returncode,
                                 status=checkpoint.get('status') if checkpoint else 'no_checkpoint',
                                 gaps=gaps, checkpointed_stages=bool(checkpoint), retryable=retryable,
                                 automatic_resume=attempt == 1 and retryable))
            if attempt == 2 or not retryable:
                raise
        else:
            checkpoint = maintenance_checkpoint(run, target, scope)
            if checkpoint:
                receipt['share_followups'] = share_followups(checkpoint)
            failures.append(dict(attempt=attempt, status='native_exit_zero',
                                 reused_stages=checkpoint.get('reused_stages') if checkpoint else None))
            return


def select_approved_seed(host, scoped, *, private_preparation):
    stock, whole = host['scoped_inputs'], scoped['whole_seed']
    if not scoped['enabled'] or not stock or not whole or stock['target'] != whole['date']:
        raise ValueError('The actual main branch has not approved matching source and whole assets')
    if stock['runtime_sha'] != scoped['producer_sha'] and not (
            private_preparation and cloud_source_caller() and stock['runtime_sha'] in SOURCE_RUNTIMES):
        raise ValueError('The approved seed producer differs from the configured runtime')
    return stock, whole


def cloud_notice_owner(archived, notice, target):
    seed = archived['seed_date']
    native = archived.get('native_restore', {})
    installed = native.get('installed_file_readback', {})
    if (archived.get('restored') is not True or archived.get('historical_release_files_equivalent') is not True
            or native.get('ok') is not True or native.get('expected_date') != seed
            or installed.get('method') != 'sha256' or not installed.get('verified_count', 0) > 0
            or notice.get('status') != 'verified_producer_notice' or notice.get('target') != seed
            or notice.get('whole_bundle_sha256') != archived['bundle_sha256']):
        raise ValueError('Cloud notice owner requires an exact independently read-back prior seed')
    return dict(schema=CLOUD_NOTICE_OWNER_SCHEMA, target=target, seed_date=seed,
                reader_sha=archived['runtime_sha'], whole_bundle_sha256=archived['bundle_sha256'],
                source_bundle_sha256=notice['source_bundle_sha256'], binding_sha256=notice['binding_sha256'],
                notice_authority=notice['notice_authority'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('consumer', 'producer', 'state', 'pool', 'binding', 'restore', 'out'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--dispatch-key', required=True)
    parser.add_argument('--binding-sha256', required=True)
    parser.add_argument('--stock-sha256', required=True)
    parser.add_argument('--whole-sha256', required=True)
    parser.add_argument('--resume-checkpoint', action='store_true')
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
                or archived['bundle_sha256'] != args.whole_sha256 or archived['seed_date'] > target):
            raise ValueError('The input was not restored from the exact accepted whole asset')
        seed = archived['seed_date']
        notice = verify(consumer, seed, args.binding, args.binding_sha256, args.stock_sha256, args.whole_sha256)
        value.update(verified_producer_notice=notice)
        if seed == target:
            value.update(status='already_approved_and_read_back', source_sha256=args.stock_sha256)
            return
        # Match the same-day roster before opening the source role, independently
        # of the approved whole archive used to seed the source runtime.
        symbols, scope = pool_binding(state, target, args.pool)
        runtime = validate_runtime(producer, consumer)
        common = ['--root', producer, '--protected-root', consumer, '--state-root', state,
                  '--pool', args.pool.resolve(), '--as-of', target]
        owner_args = []
        if cloud_source_caller():
            owner = cloud_notice_owner(archived, notice, target)
            owner_path = out / 'cloud-notice-owner.json'
            raw = encode(owner)
            atomic(owner_path, raw)
            owner_sha = sha256(raw).hexdigest()
            value['cloud_notice_owner'] = dict(owner, sha256=owner_sha)
            owner_args = ['--cloud-notice-owner', owner_path, '--cloud-notice-owner-sha256', owner_sha]
        run = state / 'runs' / target
        if args.resume_checkpoint:
            checkpoint = maintenance_checkpoint(run, target, scope)
            if checkpoint is None or not (state / 'bootstrap.json').is_file():
                raise ValueError('Private checkpoint is missing its original native journal')
            value.update(restored_private_checkpoint=True, previous_native_status=checkpoint['status'])
        else:
            run_native('bootstrap', [SCRIPTS / 'maintain_microcap_local.py', 'bootstrap', *common], out)
            with writer_lock(state / 'writer.lock'):
                import_notice_evidence(consumer, producer, seed)
        gates = dict(expected_scope=scope, expected_symbols=symbols)
        if not args.resume_checkpoint or not completed(run, producer, target, **gates):
            now = datetime.now(BJ)
            deadline = min(datetime.combine(now.date(), time(12), tzinfo=BJ),
                           now + timedelta(seconds=NATIVE_TIMEOUT_SECONDS)) - timedelta(minutes=2)
            native_maintenance([SCRIPTS / 'maintain_microcap_local.py', 'run', *common, *owner_args,
                                '--share-backup-deadline', deadline.isoformat()],
                               out, run, target, scope, value)
        if not completed(run, producer, target, **gates):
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
