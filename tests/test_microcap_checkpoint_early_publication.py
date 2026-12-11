"""Bind a pre-archive checkpoint to the exact successful publication attempt."""
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import restore_microcap_member_checkpoint as restore

REPO = 'liuruojiang/codex-daily-automation-probe'
DAY = '2026-11-11'
BASE = f'https://api.github.com/repos/{REPO}/actions'
RUNTIME = 'e1e014b9af50eadaa9b52d6f881e3e0855ac4846'
HEAD = 'a' * 40


def stamp(minute):
    return f'{DAY}T08:{minute:02d}:00Z'


def zip_intent(value):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('checkpoint-publication-intent.json', json.dumps(value))
    return output.getvalue()


@pytest.fixture
def source(monkeypatch):
    raw = (ROOT / 'tests/fixtures/member_checkpoint_local_read_20261111/checkpoint-13838054871.zip').read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        objects = {entry.filename: archive.read(entry) for entry in archive.infolist() if not entry.is_dir()}
    period_hash = json.loads(objects['checkpoint.json'])['period']['sha256']
    run = dict(id=7, status='in_progress', run_attempt=2, head_branch='main', head_sha=HEAD,
               event='workflow_dispatch', path=restore.SCOPED_WORKFLOW, run_started_at=stamp(0),
               display_title='microcap-dispatch:microcap-recovery-v1-' + DAY,
               repository=dict(id=100, full_name=REPO), head_repository=dict(id=100, full_name=REPO))

    def item(number, name, body, minute):
        return dict(id=number, name=name, expired=False, size_in_bytes=len(body),
                    digest='sha256:' + hashlib.sha256(body).hexdigest(), created_at=stamp(minute),
                    archive_download_url=f'{BASE}/artifacts/{number}/zip',
                    workflow_run=dict(id=7, head_branch='main', head_sha=HEAD, repository_id=100, head_repository_id=100))

    title = f'{restore.V2_PREFIX}{RUNTIME}-{DAY}-current-{period_hash[:12]}'
    checkpoint = item(42, title, raw, 10)
    names = (
        'Earn original formal rebalance and next-session handoff',
        'Verify exact dated handoff with the existing E1 daily reader',
        'Describe verified scoped member checkpoint',
        'Preserve checkpoint publication intent before upload',
        'Publish verified member checkpoint',
    )
    steps = [dict(name=name, status='completed', conclusion='success',
                  started_at=stamp(index * 2 + 1), completed_at=stamp(index * 2 + 2))
             for index, name in enumerate(names)]
    job = dict(name='scoped', run_id=7, run_attempt=2, head_sha=HEAD, status='in_progress',
               started_at=stamp(0), steps=steps)
    intent = dict(schema='microcap_scoped_publication_intent_v1', status='armed_before_single_upload',
                  source_run_id=7, source_run_attempt=2, producer_commit=HEAD, kind='checkpoint',
                  namespace=RUNTIME, target=DAY, artifact_name=title,
                  files={name: hashlib.sha256(data).hexdigest() for name, data in objects.items()},
                  sizes={name: len(data) for name, data in objects.items()})
    journal = item(41, 'microcap-scoped-checkpoint-intent-v1-' + RUNTIME, zip_intent(intent), 8)
    context = dict(run=run, checkpoint=checkpoint, journal=journal, job=job, step=steps, intent=intent,
                   downloads=[], calls=[], artifacts=[checkpoint, journal], raw=raw)

    def get(url):
        context['calls'].append(url)
        if url.startswith(f'{BASE}/artifacts?'):
            return dict(artifacts=[dict(checkpoint)])
        if url == f'{BASE}/runs/7/attempts/2/jobs?per_page=100':
            return dict(total_count=1, jobs=[job])
        if url == f'{BASE}/runs/7/artifacts?per_page=100':
            artifacts = context['artifacts']
            return dict(total_count=len(artifacts), artifacts=artifacts)
        if url == f'{BASE}/runs/7':
            return run if context['calls'].count(url) == 1 else context.get('reread', run)
        raise AssertionError(f'Unexpected GitHub read: {url}')

    def download(artifact, token):
        context['downloads'].append(artifact['id'])
        return zip_intent(intent) if artifact['id'] == 41 else raw

    monkeypatch.setattr(restore, 'api_request', lambda url, token: url)
    monkeypatch.setattr(restore, 'checkpoint_json', get)
    monkeypatch.setattr(restore, 'download', download)
    return context


def select(ceiling=DAY):
    return restore.fetch_latest(REPO, 'fixture', RUNTIME, ceiling)


def rehash_intent(source):
    raw = zip_intent(source['intent'])
    source['journal'].update(size_in_bytes=len(raw), digest='sha256:' + hashlib.sha256(raw).hexdigest())


def test_original_selector_accepts_closed_small_checkpoint_before_parent_archive(source):
    chosen = select()
    assert chosen['id'] == 42
    assert chosen['_publication_acceptance'] == 'current_attempt_scoped_checkpoint_published'
    assert chosen['_selection']['as_of_date'] == DAY
    assert chosen['_selection']['period_status'] == 'current'
    assert chosen['_payload'] == source['raw']
    assert source['downloads'] == [41, 42]


@pytest.mark.parametrize('fault', [
    'old_attempt_checkpoint', 'old_attempt_intent', 'old_intent_time', 'old_jobs', 'duplicate_checkpoint',
    'wrong_run_key', 'fork', 'unclosed_upload', 'no_e1_reader', 'missing_intent', 'missing_attempt',
    'unbound_ceiling', 'other_date_ceiling', 'wrong_job',
])
def test_rejects_live_candidates_without_unique_closed_current_attempt(source, fault):
    ceiling = DAY
    if fault == 'old_attempt_checkpoint':
        source['checkpoint']['created_at'] = stamp(0)
    elif fault == 'old_attempt_intent':
        source['intent']['source_run_attempt'] = 1
        rehash_intent(source)
    elif fault == 'old_intent_time':
        source['journal']['created_at'] = stamp(0)
    elif fault == 'old_jobs':
        source['job']['run_attempt'] = 1
    elif fault == 'duplicate_checkpoint':
        other = dict(source['checkpoint'], id=43, archive_download_url=f'{BASE}/artifacts/43/zip')
        source['artifacts'].append(other)
    elif fault == 'wrong_run_key':
        source['run']['display_title'] = 'microcap-dispatch:microcap-rebalance-20261111T071055000Z'
    elif fault == 'fork':
        source['run']['head_repository'] = dict(id=201, full_name='different/fork')
    elif fault == 'unclosed_upload':
        source['step'][-1]['conclusion'] = 'failure'
    elif fault == 'no_e1_reader':
        source['step'].pop(1)
    elif fault == 'missing_intent':
        source['artifacts'].remove(source['journal'])
    elif fault == 'missing_attempt':
        source['run'].pop('run_attempt')
    elif fault == 'unbound_ceiling':
        ceiling = None
    elif fault == 'other_date_ceiling':
        ceiling = '2026-11-12'
    elif fault == 'wrong_job':
        source['job']['name'] = 'other'
    with pytest.raises(restore.NoPublishedCheckpoint):
        select(ceiling)
    assert 42 not in source['downloads']


@pytest.mark.parametrize('fault,reason', [
    ('checkpoint_digest', 'original size/digest differs'),
    ('intent_digest', 'publication intent original size/digest differs'),
    ('intent_objects', 'current-attempt publication intent'),
    ('concurrent_rerun', 'run attempt changed'),
])
def test_never_falls_back_after_integrity_failure(source, fault, reason):
    if fault == 'checkpoint_digest':
        source['checkpoint']['digest'] = 'sha256:' + '0' * 64
    elif fault == 'intent_digest':
        source['journal']['digest'] = 'sha256:' + '0' * 64
    elif fault == 'intent_objects':
        source['intent']['files']['checkpoint.json'] = '0' * 64
        rehash_intent(source)
    elif fault == 'concurrent_rerun':
        source['reread'] = dict(source['run'], run_attempt=3)
    with pytest.raises(ValueError, match=reason):
        select()
