"""Read the exact Dec 11 checked whole state from its original continuation seal."""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import stat
import zipfile

DISPATCH_KEY = 'microcap-accept-v1-2026-12-11-packed-nav'
DATE = '2026-12-11'
CONSUMER = '5264e467ff211d1d09e177bf57a79d67ac5ea5d9'
PRODUCER = 'b0e8b550c42b1c0ff4a0dacbeca9d74df8dbad4a'
SOURCE_HEAD = '2e48a255dd53eb71a616b3d12e5054d536f8d225'
REPOSITORY = 'liuruojiang/codex-daily-automation-probe'
REPOSITORY_ID = 1236131103
WORKFLOW = '.github/workflows/microcap-member-maintenance.yml'
RUN_ID = 48783951996
JOB_ID = 149979305793
ATTEMPT = 1
ARTIFACT_ID = 16530469283
ARTIFACT_BYTES = 1460302154
ARTIFACT_SHA = 'b6fb39120fd193a1099cfe17bab72c631035385e752eecaaa8da86d5c39fa263'
MANIFEST_SHA = '70d9bd3eca75a990a84ab7a002b97adb03b5f9a04af28d696b10d9a5e364a52f'
PACK_RECEIPT_SHA = 'be4c7e9f01a0d21efb733b26457c7475c2f5a2b8d9ab2d191cea49fba05e9f46'
CONTEXT_SHA = '5b0feb0564e144fea21dc3bb8e5896e5bc35b18054c063a4c910df18cc89e289'
ARCHIVE_BYTES = 926802592
ARCHIVE_SHA = '4d20d4a2891129728a6df53afe27b57e2a7aa8b998a087ddc616dc29608fdd4a'
ARCHIVE_PATH = 'scoped-delivery/formal-state.zip'
DELIVERY_PREFIX = 'scoped-delivery/'
MANIFEST = 'scoped-recovery-manifest.json'
STEPS = {
    'Earn original formal rebalance and next-session handoff': 'failure',
    'Seal resumable scoped recovery state': 'success',
    'Preserve resumable scoped recovery state': 'success',
}


def checked_source(read, token):
    """Verify the fixed artifact belongs to the original completed pack attempt."""
    base = f'https://api.github.com/repos/{REPOSITORY}/actions'
    download = f'{base}/artifacts/{ARTIFACT_ID}/zip'
    artifact = read(f'{base}/artifacts/{ARTIFACT_ID}', token)
    run = read(f'{base}/runs/{RUN_ID}', token)
    attempt = read(f'{base}/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs?per_page=100', token)
    identity = {
        'id': RUN_ID,
        'head_branch': 'main',
        'head_sha': SOURCE_HEAD,
        'repository_id': REPOSITORY_ID,
        'head_repository_id': REPOSITORY_ID,
    }
    if (artifact.get('id') != ARTIFACT_ID or artifact.get('expired') is not False
            or artifact.get('name') != f'microcap-scoped-resume-v1-{CONSUMER}'
            or artifact.get('archive_download_url') != download
            or artifact.get('digest') != f'sha256:{ARTIFACT_SHA}'
            or artifact.get('size_in_bytes') != ARTIFACT_BYTES
            or any((artifact.get('workflow_run') or {}).get(k) != v for k, v in identity.items())):
        raise ValueError('Packed NAV source artifact metadata differs')
    if (run.get('id') != RUN_ID or run.get('run_attempt') != ATTEMPT
            or run.get('status') != 'completed' or run.get('conclusion') != 'failure'
            or run.get('head_branch') != 'main' or run.get('head_sha') != SOURCE_HEAD
            or run.get('path') != WORKFLOW or run.get('event') != 'workflow_dispatch'
            or run.get('display_title') != f'microcap-dispatch:microcap-recovery-v1-{DATE}'
            or (run.get('actor') or {}).get('login') != 'liuruojiang'
            or any((run.get(role) or {}).get('id') != REPOSITORY_ID
                   or (run.get(role) or {}).get('full_name') != REPOSITORY
                   for role in ('repository', 'head_repository'))):
        raise ValueError('Packed NAV source run metadata differs')
    jobs = [job for job in attempt['jobs'] if job.get('id') == JOB_ID]
    if attempt.get('total_count') != len(attempt['jobs']) or len(jobs) != 1:
        raise ValueError('Packed NAV original job inventory differs')
    job = jobs[0]
    if (job.get('name') != 'scoped' or job.get('run_id') != RUN_ID
            or job.get('run_attempt') != ATTEMPT or job.get('head_sha') != SOURCE_HEAD
            or job.get('status') != 'completed' or job.get('conclusion') != 'failure'):
        raise ValueError('Packed NAV original job metadata differs')
    steps = {name: [step for step in job['steps'] if step.get('name') == name] for name in STEPS}
    if any(len(steps[name]) != 1 or steps[name][0].get('conclusion') != result
           for name, result in STEPS.items()):
        raise ValueError('Packed NAV original seal steps differ')
    upload = steps['Preserve resumable scoped recovery state'][0]
    stamp = datetime.fromisoformat
    if not stamp(upload['started_at']) <= stamp(artifact['created_at']) <= stamp(upload['completed_at']):
        raise ValueError('Packed NAV artifact is not from the original upload step')
    return download


def _member(archive, path, sizes, names):
    matches = names.get(path, 0)
    info = archive.getinfo(path)
    if (matches != 1 or info.is_dir() or stat.S_ISLNK(info.external_attr >> 16)
            or (sizes is not None and info.file_size != sizes[path])):
        raise ValueError('Packed NAV seal object identity differs: ' + path)
    return info


def unpack(outer, destination):
    """Recover only the checked inner ZIP and verify its sealed original proofs."""
    from collections import Counter
    from restore_microcap_rebalance_recovery import (
        STATE_MAX_FILES, STATE_MAX_MANIFEST_BYTES, parse_manifest, verify_manifest, verify_plan_binding,
    )

    destination = Path(destination)
    if destination.exists():
        raise ValueError('Packed NAV destination already exists')
    with zipfile.ZipFile(outer) as archive:
        names = Counter(archive.namelist())
        info = _member(archive, MANIFEST, None, names)
        if len(names) > STATE_MAX_FILES + 256 or info.file_size > STATE_MAX_MANIFEST_BYTES:
            raise ValueError('Packed NAV seal exceeds its manifest budget')
        raw = archive.read(info)
        if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA:
            raise ValueError('Packed NAV seal manifest SHA differs')
        manifest = verify_manifest(parse_manifest(raw, phase='state'), CONSUMER, PRODUCER, DATE)
        if (manifest['phase'] != 'state' or manifest['source_run_id'] != RUN_ID
                or manifest['source_run_attempt'] != ATTEMPT or manifest['producer_commit'] != SOURCE_HEAD
                or manifest['target'] != DATE or manifest['required_rebalance_dates'] != ['2026-12-10']
                or manifest['formal_state_archive'] != {
                    'path': ARCHIVE_PATH, 'sha256': ARCHIVE_SHA, 'bytes': ARCHIVE_BYTES,
                }):
            raise ValueError('Packed NAV native archive differs from its exact seal')
        sizes = manifest['sizes']
        files = manifest['files']

        def original(path, upper=4 * 1024 * 1024):
            entry = _member(archive, path, sizes, names)
            if entry.file_size > upper:
                raise ValueError('Packed NAV original proof exceeds its limit')
            body = archive.read(entry)
            if hashlib.sha256(body).hexdigest() != files[path]:
                raise ValueError('Packed NAV original proof bytes differ: ' + path)
            return body

        verify_plan_binding(manifest, original('scoped-recovery-plan.json'))
        receipt = original(f'{DELIVERY_PREFIX}stage-receipts/pack-formal.json')
        context = original(f'{DELIVERY_PREFIX}stage-receipts/context.json')
        pack = json.loads(receipt)
        ctx = json.loads(context)
        if (hashlib.sha256(receipt).hexdigest() != PACK_RECEIPT_SHA
                or hashlib.sha256(context).hexdigest() != CONTEXT_SHA
                or pack.get('schema') != 'microcap_scoped_successful_stage_v1'
                or pack.get('context_sha256') != CONTEXT_SHA or pack.get('exit_code') != 0
                or ctx.get('target') != DATE or ctx.get('consumer_sha') != CONSUMER):
            raise ValueError('Packed NAV original successful pack receipt differs')
        entries = pack['objects']
        packed = [obj for obj in entries if obj.get('role') == 'out' and obj.get('path') == 'formal-state.zip']
        if packed != [{'role': 'out', 'path': 'formal-state.zip', 'sha256': ARCHIVE_SHA}]:
            raise ValueError('Packed NAV receipt does not bind its exact inner archive')
        for member in entries:
            path = f'{DELIVERY_PREFIX}{member["path"]}'
            if member.get('role') != 'out' or files.get(path) != member.get('sha256'):
                raise ValueError('Packed NAV receipt refers to an unsealed object')
            if path != ARCHIVE_PATH:
                original(path)
        digest = hashlib.sha256()
        written = 0
        entry = _member(archive, ARCHIVE_PATH, sizes, names)
        with archive.open(entry) as source, destination.open('xb') as target:
            while chunk := source.read(1024 ** 2):
                written += len(chunk)
                if written > ARCHIVE_BYTES:
                    raise ValueError('Packed NAV archive exceeds its exact size')
                digest.update(chunk)
                target.write(chunk)
        if written != ARCHIVE_BYTES or digest.hexdigest() != ARCHIVE_SHA:
            raise ValueError('Packed NAV inner archive bytes differ')
