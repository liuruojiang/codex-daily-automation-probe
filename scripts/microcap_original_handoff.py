"""Prove an ordinary member close from the two original scheduled GitHub runs."""
from __future__ import annotations

import io
import json
from pathlib import PurePosixPath
import re
import subprocess
from zipfile import ZipFile

from member_checkpoint_policy import validate_checkpoint_core
from microcap_recovery_plan import SCHEMA, ordered_days
from prepare_microcap_local import sha


def require(condition, message):
    if not condition:
        raise ValueError(message)


def original_run(api, base, slot, workflow):
    require(slot['status'] == 'found' and len(slot['runs']) == 1, 'Original slot missing or ambiguous')
    row = slot['runs'][0]
    run = api('GET', f"{base}/runs/{row['id']}")
    require(run['id'] == row['id'] and run['head_sha'] == row['head_sha']
            and run['path'] == '.github/workflows/' + workflow
            and run['status'] == 'completed' and run['conclusion'] == 'success'
            and run['head_branch'] == 'main' and run['event'] == 'workflow_dispatch'
            and run['run_attempt'] == 1, 'Original scheduled first attempt not confirmed')
    payload = api('GET', f"{base}/runs/{run['id']}/artifacts?per_page=100")
    rows = payload['artifacts']
    require(isinstance(rows, list) and len(rows) == payload['total_count']
            and all(x['workflow_run']['id'] == run['id']
                    and x['workflow_run']['head_sha'] == run['head_sha'] for x in rows),
            'Original run artifact inventory incomplete')
    return run, rows


def artifact(rows, name):
    matches = [r for r in rows if r['name'] == name]
    require(len(matches) == 1 and matches[0]['expired'] is False, 'Missing or ambiguous artifact: ' + name)
    return matches[0]


def download(base, item, limit):
    require(type(item['id']) is int and item['id'] > 0 and 0 < item['size_in_bytes'] <= limit,
            'Original artifact size exceeds ordinary-day verification budget')
    path = f"{base}/artifacts/{item['id']}/zip"
    require(item['archive_download_url'] == 'https://api.github.com/' + path, 'Original artifact URL differs')
    raw = subprocess.check_output(['gh', 'api', path], stderr=subprocess.DEVNULL, timeout=60)
    require(len(raw) == item['size_in_bytes'] and item['digest'] == 'sha256:' + sha(raw),
            'Original artifact download digest differs')
    return raw


def member(archive, name, *, suffix=False, limit=8 << 20):
    matches = [i for i in archive.infolist()
               if i.filename == name or (suffix and i.filename.endswith('/' + name))]
    require(len(matches) == 1 and matches[0].file_size <= limit, 'Missing, ambiguous or oversized ' + name)
    return archive.read(matches[0])


def verify_lineage(day, plan, schedule, result, cp, period, dispatch_key):
    sessions = ordered_days(plan['sessions'], 'original session calendar')
    balances = ordered_days(plan['rebalance_dates'], 'original rebalance calendar')
    i = sessions.index(day)
    require(0 < i < len(sessions) - 1, 'Target requires verified adjacent exchange sessions')
    previous, following = sessions[i - 1], sessions[i + 1]
    anchor = max(x for x in balances if x <= day)
    # Early original slot artifacts predate the three dispatch fields. Their
    # enclosing artifact is still bound to the exact dated, unique first run.
    if any(field in schedule for field in ('dispatch_key', 'actual_target', 'requested_recovery_date')):
        require(schedule.get('dispatch_key') == dispatch_key and schedule.get('actual_target') == day
                and schedule.get('requested_recovery_date') == '', 'Scheduled rebalance key or date differs')
    require(day not in balances and set(balances) <= set(sessions)
            and plan['schema'] == SCHEMA and plan['scheduled_task'] == 'rebalance'
            and plan['status'] == 'no_recovery_due' and plan['action'] == 'noop'
            and plan['run'] is False and plan['required_rebalance_dates'] == []
            and plan['target'] == plan['latest_completed_session'] == schedule['date'] == day
            and schedule['is_trading_day'] is True and schedule['is_rebalance'] is False
            and schedule['next_session'] == following and schedule['source'] == 'scripts.exchange_calendar'
            and plan['latest_checkpoint_as_of_date'] == previous
            and plan['latest_checkpoint_period_status'] == 'current', 'Original plan does not cover an ordinary close')
    require(plan['latest_checkpoint_period_anchor'] == plan['last_required_R'] == period['anchor_day'] == anchor
            and plan['latest_checkpoint_period_sha256'] == result['period_sha256'] == cp['period']['sha256']
            and plan['latest_checkpoint_sha256'] == result['checkpoint_sha256']
            and cp['as_of_date'] == result['market_date'] == day and cp['next_trade_date'] == following
            and cp['period_status'] == result['period_status'] == 'current'
            and period['effective_from'] <= day < period['next_rebalance_date']
            and re.fullmatch('[0-9a-f]{40}', cp['strategy_sha'])
            and result['schema'] == 'member_daily_result_v1' and result['status'] == 'OK'
            and result['publication_mode'] == 'close_confirmed' and result['member_count'] == 100
            and result['observed_member_count'] == 100 and result['quote_coverage'] == '100/100'
            and result['checkpoint_persistence'] == {'verification': 'success', 'upload': 'success'},
            '16:00 checkpoint does not advance the original 15:10 input and period')
    symbols = [row['symbol'] for row in period['effective_members']]
    require(len(symbols) == len(set(symbols)) == 100 and all(re.fullmatch('[0-9]{6}', s) for s in symbols),
            'Current period requires 100 distinct original members')
    return following, symbols


def verify(day, api, repository, rebalance_slot, daily_slot, normal, local, require_local):
    from check_microcap_scheduled_delivery import _local_checkpoint, WORKFLOW, MAINTENANCE_WORKFLOW
    from member_checkpoint_policy import validate_checkpoint_directory
    key = day.isoformat()
    base = f'repos/{repository}/actions'
    planned, maintenance = original_run(api, base, rebalance_slot, MAINTENANCE_WORKFLOW)
    closed, daily = original_run(api, base, daily_slot, WORKFLOW)
    require(normal['state'] == 'smtp_accepted' and normal['smtp_run_ids'] == [closed['id']]
            and len(normal['proofs']) == 1
            and normal['smtp_receipt_ids'] == [artifact(daily, normal['marker'] + '-smtp-accepted')['id']]
            and normal['marker_ids'] == [artifact(daily, normal['marker'])['id']],
            'Original close SMTP acceptance and delivery marker must agree')
    plan_artifact = artifact(maintenance, 'microcap-scoped-maintenance-rebalance')
    with ZipFile(io.BytesIO(download(base, plan_artifact, 4 << 20))) as archive:
        plan_raw = member(archive, 'scoped-recovery-plan.json', suffix=True)
        plan = json.loads(plan_raw)
        schedule = json.loads(member(archive, 'scoped-schedule.json', suffix=True))
    report = artifact(daily, 'microcap-member-daily-report')
    with ZipFile(io.BytesIO(download(base, report, 12 << 20))) as archive:
        metadata_raw = member(archive, 'artifacts/metadata.json')
        metadata = json.loads(metadata_raw)
        result_raw = member(archive, 'artifacts/delivery_result.json')
        result = json.loads(result_raw)
        checkpoint_raw = member(archive, 'daily-result/checkpoint.json')
    require(sha(metadata_raw) == normal['proofs'][0]['metadata_sha256']
            and metadata['result_sha256'] == sha(result_raw) and metadata['signal_date'] == key
            and {v['version'] for v in metadata['versions'] if v['status'] == 'verified'} == {'v2.0', 'v2.3', 'v2.5'}
            and len(metadata['versions']) == 3
            and metadata['status'] == 'OK' and metadata['publication_mode'] == 'close_confirmed',
            'Original report differs from accepted SMTP evidence')
    cp = json.loads(checkpoint_raw)
    package_name = f"microcap-member-checkpoint-v2-{cp['strategy_sha']}-{key}-current-{cp['period']['sha256'][:12]}"
    package = artifact(daily, package_name)
    raw = download(base, package, 8 << 20)
    with ZipFile(io.BytesIO(raw)) as archive:
        require(member(archive, 'checkpoint.json') == checkpoint_raw, 'Published checkpoint differs from report')
        for role in ('period', 'history', 'turnover', 'version_state', 'prices'):
            name = cp[role]['path']
            require(PurePosixPath(name).name == name and sha(member(archive, name)) == cp[role]['sha256'],
                    'Published checkpoint role hash or name differs')
        period = json.loads(member(archive, cp['period']['path']))
    validate_checkpoint_core(raw, None)
    next_session, symbols = verify_lineage(key, plan, schedule, result, cp, period,
                                         planned['display_title'].removeprefix('microcap-dispatch:'))
    digest = sha(checkpoint_raw)
    evidence = dict(rebalance_run=planned['id'], plan_artifact=plan_artifact['id'], plan_sha256=sha(plan_raw),
                    daily_run=closed['id'], report_artifact=report['id'], checkpoint_artifact=package['id'],
                    period_sha256=cp['period']['sha256'], member_count=len(symbols), status='current_period_confirmed',
                    checkpoint_session=key, checkpoint_sha256=digest, rebalance_date=period['anchor_day'],
                    next_consumer_session=next_session, period_status='current', period_anchor=period['anchor_day'])
    if local is not None and local.is_file():
        readback = _local_checkpoint(local, next_session, key)
        if readback and readback[1] == digest and sha(readback[0].read_bytes()) == digest:
            validate_checkpoint_directory(readback[0], None)
            for item in (cp[k] for k in ('period', 'history', 'turnover', 'version_state', 'prices')):
                require(sha((readback[0].parent / item['path']).read_bytes()) == item['sha256'],
                        'Local checkpoint member payload changed')
            return dict(evidence, status='verified_next_local_consumer', local_preparation=str(local),
                        local_checkpoint_sha256=digest)
    if require_local or local is not None:
        return dict(evidence, status='local_consumer_has_not_read_current_handoff', owner='local_10_00_14_15_member_reader')
    return evidence
