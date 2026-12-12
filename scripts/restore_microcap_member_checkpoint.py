"""Recover only a published small member checkpoint; never fall back to a whole state."""
from __future__ import annotations
import argparse
import csv
from datetime import date, datetime
from decimal import Decimal, DecimalException
import io
import hashlib
from http.client import IncompleteRead
import json
import math
import os
import re
import stat
import sys
from time import sleep
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from restore_microcap_verified_state import api_request, download
from restore_microcap_verified_state import StripCrossOriginAuthRedirectHandler
from build_microcap_member_digest import REVISIONS
from member_checkpoint_policy import load_read_policy, validate_checkpoint_core

SCOPED_WORKFLOW = ".github/workflows/microcap-member-maintenance.yml"
SCOPED_REPOSITORY = "liuruojiang/codex-daily-automation-probe"
WORKFLOWS = {".github/workflows/microcap-member-daily.yml", ".github/workflows/microcap-member-bootstrap.yml",
             SCOPED_WORKFLOW}
MAX_BYTES = 64 * 1024 * 1024
V2_PREFIX = 'microcap-member-checkpoint-v2-'
MAX_LEGACY_READS = 8


class NoPublishedCheckpoint(RuntimeError):
    """The verified publication lookup found no eligible package."""


def retry_checkpoint_read(read, label, *, pause=None):
    """Retry only the failed idempotent read; never select an older state."""
    for attempt in range(3):
        try:
            return read()
        except urllib.error.HTTPError as exc:
            # Permission/rate-limit responses and missing objects require an
            # explicit diagnosis. They must not become a seed/older-state read.
            if exc.code not in {408, 500, 502, 503, 504} or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead):
            if attempt == 2:
                raise
        print(f'Retrying {label} after transient transport failure ({attempt + 1}/2)', file=sys.stderr)
        (sleep if pause is None else pause)(2 ** attempt)


def checkpoint_json(request):
    def read():
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    return retry_checkpoint_read(read, 'checkpoint metadata request')


def _semantic(value):
    """Canonical scalar representation, with no numerical tolerance."""
    if isinstance(value,dict):return {k:_semantic(v) for k,v in sorted(value.items())}
    if isinstance(value,list):return [_semantic(v) for v in value]
    if value is None or value=='':return None
    if isinstance(value,bool):return value
    if isinstance(value,str) and value.lower() in ('true','false'):return value.lower()=='true'
    if isinstance(value,str) and value[:1] in ('{','['):
        try:return _semantic(json.loads(value))
        except ValueError:pass
    try:
        number=Decimal(str(value))
        if number.is_nan():return None
        return {'number':str(number.normalize())}
    except DecimalException:return value


def _turnover_semantic(raw):
    events=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    for event in events:
        for key in ('rebalance_date','constraint_trade_date','execution_date','effective_date','return_start_date'):
            value=event.get(key)
            if value:
                stamp=datetime.fromisoformat(value)
                if stamp.tzinfo is not None or any((stamp.hour,stamp.minute,stamp.second,stamp.microsecond)):
                    raise ValueError('Invalid daily turnover event date')
                event[key]=stamp.date().isoformat()
    return _semantic(events)


def checkpoint_identity(raw, *, namespace=None):
    """Read verified transport metadata without extracting any candidate."""
    if len(raw) > MAX_BYTES:
        raise ValueError('Member checkpoint archive exceeds budget')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        if len(infos) > 32 or sum(x.file_size for x in infos) > MAX_BYTES:
            raise ValueError('Member checkpoint payload exceeds budget')
        names = set()
        for item in infos:
            p=PurePosixPath(item.filename)
            if (p.is_absolute() or '..' in p.parts or '\\' in item.filename or ':' in item.filename or any(x.endswith(('.', ' ')) for x in p.parts)
                    or item.filename.casefold() in names or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError('Unsafe member checkpoint archive path')
            names.add(item.filename.casefold())
        cp=json.loads(archive.read('checkpoint.json'))
        if cp.get('schema')!='member_daily_checkpoint_v1':
            raise ValueError('Unpublishable checkpoint schema')
        anchor=date.fromisoformat(cp['as_of_date']).isoformat()
        next_day=cp.get('next_trade_date')
        if next_day is not None:
            if (not isinstance(next_day,str) or date.fromisoformat(next_day).isoformat()!=next_day
                    or next_day<=anchor):
                raise ValueError('Checkpoint next execution date must be canonical and after its close')
        payload={}
        for key in ('period','history','turnover','version_state','prices'):
            spec=cp[key];p=PurePosixPath(spec['path'])
            if p.is_absolute() or '..' in p.parts or '\\' in spec['path'] or ':' in spec['path']:
                raise ValueError('Checkpoint dependency path escapes archive')
            data=archive.read(spec['path'])
            if hashlib.sha256(data).hexdigest()!=spec['sha256']:
                raise ValueError('Checkpoint dependency SHA mismatch')
            payload[key]=data
        period=json.loads(payload['period']);members=period['effective_members']
        from microcap_recovery_handoff import DEC10_FORMAL_PRODUCER, RETURN_GUARD_RUNTIME, validate_recovery_payload
        if cp.get('strategy_sha')==DEC10_FORMAL_PRODUCER and namespace is not None and namespace!=RETURN_GUARD_RUNTIME:
            raise ValueError('B703 recovery checkpoint belongs to the existing E1 daily namespace')
        if cp.get('handoff_mode')=='free_biweekly_open_v1':
            from microcap_open import verify, PIN
            if namespace!=PIN:raise ValueError("Opening checkpoint needs its E1 namespace")
            verify(cp,payload)
        else:
            validate_recovery_payload(cp,payload)
        symbols=[m['symbol'] for m in members]
        if (period.get('schema')!='member_period_v1' or len(symbols)!=100 or len(set(symbols))!=100
                or any(re.fullmatch(r'\d{6}',s,flags=re.ASCII) is None for s in symbols)
                or [int(m['rank']) for m in members]!=list(range(1,101))):
            raise ValueError('Checkpoint member identity invalid')
        state=cp.get('period_status','current')
        if state not in ('current','awaiting_handoff'):
            raise ValueError('Unpublishable period state')
        history=list(csv.DictReader(io.StringIO(payload['history'].decode('utf-8-sig'))))
        days=[date.fromisoformat(x['date'][:10]).isoformat() for x in history]
        if not days or days!=sorted(set(days)) or days[-1]!=anchor:
            raise ValueError('Checkpoint history date invalid')
        semantic=[]
        for row in history:
            values=[Decimal(row[k]) for k in ('microcap','hedge')]
            if any(not v.is_finite() or v<=0 for v in values):
                raise ValueError('Checkpoint history price invalid')
            semantic.append((row['date'][:10],*[str(v.normalize()) for v in values]))
        prices=json.loads(payload['prices']);basis=prices['rows']
        if (prices.get('schema')!='member_price_basis_v1' or prices.get('as_of_date')!=anchor or sorted(r['symbol'] for r in basis)!=sorted(symbols)
                or any(r['previous_raw_date']!=anchor or not math.isfinite(float(r['previous_raw_close'])) or float(r['previous_raw_close'])<=0 for r in basis)):
            raise ValueError('Checkpoint price basis invalid')
        versions=json.loads(payload['version_state'])['versions']
        if set(versions)!=set(REVISIONS) or any(str(r['date'])[:10]!=anchor or r.get('strategy_revision')!=REVISIONS[v] for v,r in versions.items()):
            raise ValueError('Checkpoint version-state date invalid')
        raw_basis=sorted([[r['symbol'],r['previous_raw_date'],_semantic(r['previous_raw_close'])] for r in basis])
        economic_period={key:period.get(key) for key in ('anchor_day','effective_from','effective_members','target_members','rebalance_events')}
        # A different execution clock is a conflicting state, even when every
        # member, price and model value agrees. Missing legacy clocks stay None.
        fingerprint=hashlib.sha256(json.dumps([semantic,_semantic(economic_period),raw_basis,_semantic(versions),next_day,
                            _turnover_semantic(payload['turnover'])],sort_keys=True).encode()).hexdigest()
        return dict(as_of_date=anchor,period_status=state,period_sha=cp['period']['sha256'],fingerprint=fingerprint)


def checkpoint_artifact_name(path, sha):
    if re.fullmatch('[0-9a-f]{40}',sha) is None:
        raise ValueError('Exact runtime SHA required')
    path=Path(path);cp=json.loads(path.read_bytes())
    from microcap_recovery_handoff import DEC10_FORMAL_PRODUCER, RETURN_GUARD_RUNTIME
    if cp.get('strategy_sha')==DEC10_FORMAL_PRODUCER and sha!=RETURN_GUARD_RUNTIME:
        raise ValueError('B703 recovery checkpoint belongs to the existing E1 daily namespace')
    date.fromisoformat(cp['as_of_date'])
    phase=cp.get('period_status','current')
    if phase not in ('current','awaiting_handoff') or re.fullmatch('[0-9a-f]{64}',cp['period']['sha256']) is None:
        raise ValueError('Publishable checkpoint phase and period hash required')
    return f"{V2_PREFIX}{sha}-{cp['as_of_date']}-{phase}-{cp['period']['sha256'][:12]}"


def unpack(raw: bytes, out: Path):
    if len(raw) > MAX_BYTES:
        raise ValueError("Member checkpoint archive exceeds small-package budget")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        if len(infos) > 32 or sum(x.file_size for x in infos) > MAX_BYTES:
            raise ValueError("Member checkpoint payload exceeds budget")
        seen = set()
        for item in infos:
            name = PurePosixPath(item.filename)
            if (name.is_absolute() or ".." in name.parts or "\\" in item.filename or ":" in item.filename
                    or any(part.endswith(('.', ' ')) for part in name.parts)
                    or item.filename.casefold() in seen or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError("Unsafe member checkpoint archive path")
            seen.add(item.filename.casefold())
        if "checkpoint.json" not in seen:
            raise ValueError("Member checkpoint root is missing")
        out.mkdir(parents=True, exist_ok=False)
        for item in infos:
            target = out.joinpath(*PurePosixPath(item.filename).parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(archive.read(item))


def publication_accepted(jobs, *, allow_reconciliation=False):
    """A closed server object can resolve a lost upload response, never absence.

    The exception is confined to the scoped maintenance publisher after its
    actual formal handoff and name verification succeeded. The caller still
    authenticates the original artifact/run/digest and every payload object.
    """
    for job in jobs:
        steps=job.get('steps',[])
        if any(s.get('name')=='Publish verified member checkpoint' and s.get('conclusion')=='success' for s in steps):
            return 'published_step_success'
    if not allow_reconciliation:
        return None
    for job in jobs:
        steps=job.get('steps',[])
        earned=any(s.get('name')=='Earn original formal rebalance and next-session handoff' and s.get('conclusion')=='success' for s in steps)
        described=any(s.get('name')=='Describe verified scoped member checkpoint' and s.get('conclusion')=='success' for s in steps)
        if not earned or not described:
            continue
        for step in steps:
            if (step.get('name')!='Publish verified member checkpoint'
                    or step.get('conclusion') not in ('failure','cancelled','timed_out')
                    or step.get('status')!='completed'):
                continue
            try:
                started=datetime.fromisoformat(step['started_at'].replace('Z','+00:00'))
            except (KeyError,TypeError,ValueError):
                continue
            if started.tzinfo is not None and started.year>=2020:
                return 'server_object_reconciled_after_upload_response_loss'
    return None


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Missing GitHub timestamp')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('GitHub timestamp lacks an offset')
    return stamp


def _publication_window(job, sequence):
    steps = {name: [step for step in job.get('steps', []) if step.get('name') == name] for name in sequence}
    if any(len(found) != 1 or found[0].get('status') != 'completed'
           or found[0].get('conclusion') != 'success' for found in steps.values()):
        return None
    try:
        start = _timestamp(job.get('started_at'))
        windows = {}
        for name, (step,) in steps.items():
            began, ended = _timestamp(step.get('started_at')), _timestamp(step.get('completed_at'))
            if not start <= began <= ended:
                return None
            windows[name] = (began, ended)
            start = ended
        return windows
    except ValueError:
        return None


def _artifact_during(item, run, base, window, limit):
    binding = item.get('workflow_run') or {}
    number = item.get('id')
    if (type(number) is not int or number <= 0 or item.get('expired') is not False
            or binding.get('id') != run['id'] or binding.get('head_branch') != 'main'
            or binding.get('head_sha') != run['head_sha']
            or binding.get('repository_id') != run['repository']['id']
            or binding.get('head_repository_id') != run['head_repository']['id']
            or item.get('archive_download_url') != f"{base}/artifacts/{number}/zip"
            or re.fullmatch('sha256:[0-9a-f]{64}', str(item.get('digest', ''))) is None
            or type(item.get('size_in_bytes')) is not int or not 0 < item['size_in_bytes'] <= limit):
        return False
    try:
        return window[0] <= _timestamp(item.get('created_at')) <= window[1]
    except ValueError:
        return False


def _early_publication_intent(base, token, repository, sha, ceiling, run, artifact):
    """Prove this live run's upload with its exact attempt and pre-upload journal."""
    declared = artifact.get('_declared') or {}
    day = declared.get('as_of_date')
    run_id, attempt = run.get('id'), run.get('run_attempt')
    repository_info, head_info = run.get('repository') or {}, run.get('head_repository') or {}
    if (repository != SCOPED_REPOSITORY or not day or day != ceiling or declared.get('period_status') != 'current'
            or run.get('event') != 'workflow_dispatch' or run.get('path') != SCOPED_WORKFLOW
            or run.get('display_title') != 'microcap-dispatch:microcap-recovery-v1-' + day
            or repository_info.get('full_name') != repository or head_info.get('full_name') != repository
            or type(repository_info.get('id')) is not int or repository_info['id'] <= 0
            or repository_info['id'] != head_info.get('id')
            or re.fullmatch('[0-9a-f]{40}', str(run.get('head_sha', ''))) is None
            or type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0):
        return None
    close = _timestamp(day + 'T15:00:00+08:00')
    try:
        started = _timestamp(run.get('run_started_at'))
    except ValueError:
        return None
    if started < close or started.astimezone(close.tzinfo).date() != close.date():
        return None
    jobs = checkpoint_json(api_request(f'{base}/runs/{run_id}/attempts/{attempt}/jobs?per_page=100', token))
    if jobs.get('total_count') != len(jobs['jobs']) or len(jobs['jobs']) > 100:
        return None
    scoped = [job for job in jobs['jobs'] if job.get('name') == 'scoped']
    if len(scoped) != 1:
        return None
    job = scoped[0]
    if (job.get('run_id') != run_id or job.get('run_attempt') != attempt or job.get('head_sha') != run['head_sha']
            or job.get('status') not in ('in_progress', 'completed')):
        return None
    intent_step = 'Preserve checkpoint publication intent before upload'
    publish_step = 'Publish verified member checkpoint'
    windows = _publication_window(job, (
        'Earn original formal rebalance and next-session handoff',
        'Verify exact dated handoff with the existing E1 daily reader',
        'Describe verified scoped member checkpoint', intent_step, publish_step,
    ))
    if not windows or min(window[0] for window in windows.values()) < started:
        return None
    if not _artifact_during(artifact, run, base, windows[publish_step], MAX_BYTES):
        return None
    objects = checkpoint_json(api_request(f'{base}/runs/{run_id}/artifacts?per_page=100', token))
    if objects.get('total_count') != len(objects['artifacts']) or len(objects['artifacts']) > 100:
        return None
    current_prefix = f'{V2_PREFIX}{sha}-{day}-current-'
    matching = [item for item in objects['artifacts'] if str(item.get('name', '')).startswith(current_prefix)
                and _artifact_during(item, run, base, windows[publish_step], MAX_BYTES)]
    identity = ('id', 'name', 'digest', 'size_in_bytes', 'created_at', 'archive_download_url', 'workflow_run')
    if len(matching) != 1 or any(matching[0].get(key) != artifact.get(key) for key in identity):
        return None
    intent_name = 'microcap-scoped-checkpoint-intent-v1-' + sha
    intents = [item for item in objects['artifacts'] if item.get('name') == intent_name
               and _artifact_during(item, run, base, windows[intent_step], 1024**2)]
    if len(intents) != 1:
        return None
    intent_item = intents[0]
    raw = retry_checkpoint_read(lambda: download(intent_item, token), 'checkpoint publication intent request')
    if len(raw) != intent_item['size_in_bytes'] or hashlib.sha256(raw).hexdigest() != intent_item['digest'][7:]:
        raise ValueError('Early checkpoint publication intent original size/digest differs')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        intent_files = {'checkpoint-publication-intent.json', f'checkpoint-publication-intent-run-{run_id}.json'}
        if (len(entries) != 1 or entries[0].filename not in intent_files
                or entries[0].file_size > 512 * 1024 or stat.S_ISLNK(entries[0].external_attr >> 16)):
            return None
        intent = json.loads(archive.read(entries[0]))
    if (intent.get('schema') != 'microcap_scoped_publication_intent_v1'
            or intent.get('status') != 'armed_before_single_upload' or intent.get('kind') != 'checkpoint'
            or intent.get('source_run_id') != run_id or intent.get('source_run_attempt') != attempt
            or intent.get('producer_commit') != run['head_sha']
            or intent.get('target') != day or intent.get('namespace') != sha or intent.get('artifact_name') != artifact['name']):
        return None
    return intent


def _verify_early_publication_payload(raw, intent, run, base, token):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = {entry.filename: archive.read(entry) for entry in archive.infolist() if not entry.is_dir()}
    if ({name: hashlib.sha256(data).hexdigest() for name, data in files.items()} != intent.get('files')
            or {name: len(data) for name, data in files.items()} != intent.get('sizes')):
        raise ValueError('Early checkpoint differs from its current-attempt publication intent')
    # A concurrent rerun could invalidate a formerly current attempt.
    current = checkpoint_json(api_request(f"{base}/runs/{run['id']}", token))
    if (current.get('status') not in ('in_progress', 'completed')
            or any(current.get(key) != run.get(key) for key in ('id', 'run_attempt', 'head_sha', 'head_branch', 'path', 'event', 'display_title'))):
        raise ValueError('Early checkpoint run attempt changed while reading publication')


def fetch_latest(repository: str, token: str, sha: str, not_after_date=None, *, current_on=None):
    if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
        raise ValueError("Member checkpoint requires exact strategy SHA")
    ceiling=date.fromisoformat(not_after_date).isoformat() if not_after_date else None
    if current_on is not None and (date.fromisoformat(current_on).isoformat() != current_on or current_on != ceiling):
        raise ValueError('A current checkpoint lookup requires one exact permitted session')
    base=f"https://api.github.com/repos/{repository}/actions"
    v2=re.compile(re.escape(V2_PREFIX+sha)+r"-(\d{4}-\d{2}-\d{2})-(current|awaiting_handoff)-([0-9a-f]{12})$")
    old_name="microcap-member-checkpoint-v1-"+sha
    modern=[];legacy=[]
    for page in range(1,101):
        items=checkpoint_json(api_request(f"{base}/artifacts?per_page=100&page={page}",token))["artifacts"]
        for item in items:
            if item.get('expired'):continue
            match=v2.fullmatch(item.get('name',''))
            if match:
                session,phase,period=match.groups()
                date.fromisoformat(session)
                if ceiling and session>ceiling:continue
                if current_on is not None and (session != current_on or phase != 'current'):continue
                item['_declared']=dict(as_of_date=session,period_status=phase,period_short=period)
                modern.append(item)
            elif current_on is None and item.get('name')==old_name:legacy.append(item)
        if len(items)<100:break
    else:raise RuntimeError('Member artifact pagination exceeded safety limit')
    modern.sort(key=lambda a:(a['_declared']['as_of_date'],a['_declared']['period_status']=='current',int(a['id'])),reverse=True)
    if not modern and len(legacy)>MAX_LEGACY_READS:
        raise RuntimeError('Legacy checkpoint order is ambiguous; publish dated v2 checkpoints rather than guessing from upload order')
    candidates=modern+(legacy if len(legacy)<=MAX_LEGACY_READS else [])
    accepted=[];rejected=[]
    best_key=None
    for artifact in candidates:
        declared=artifact.get('_declared')
        if best_key is not None and declared is None and modern:break
        key=(declared['as_of_date'],declared['period_status']=='current') if declared else None
        if best_key is not None and key is not None and key<best_key:break
        run_id=artifact['workflow_run']['id']
        run=checkpoint_json(api_request(f"{base}/runs/{run_id}",token))
        if run.get('head_branch')!='main' or run.get('path','').split('@',1)[0] not in WORKFLOWS:continue
        strict_reconciliation=(declared is not None
            and run.get('path','').split('@',1)[0]==SCOPED_WORKFLOW
            and run.get('event')=='workflow_dispatch'
            and run.get('repository',{}).get('full_name')==repository
            and run.get('head_repository',{}).get('full_name')==repository
            and re.fullmatch('[0-9a-f]{40}',str(run.get('head_sha',''))) is not None
            and artifact.get('workflow_run',{}).get('head_sha')==run['head_sha']
            and artifact.get('workflow_run',{}).get('head_branch')=='main'
            and re.fullmatch('sha256:[0-9a-f]{64}',str(artifact.get('digest',''))) is not None
            and type(artifact.get('size_in_bytes')) is int and 0<artifact['size_in_bytes']<=MAX_BYTES)
        intent = None
        if run.get('status') == 'completed':
            jobs=checkpoint_json(api_request(f"{base}/runs/{run_id}/jobs?per_page=100",token))['jobs']
            publication=publication_accepted(jobs,allow_reconciliation=strict_reconciliation)
        elif run.get('status') == 'in_progress' and strict_reconciliation:
            intent = _early_publication_intent(base, token, repository, sha, ceiling, run, artifact)
            publication = 'current_attempt_scoped_checkpoint_published' if intent is not None else None
        else:
            continue
        if publication is None:continue
        if artifact.get('archive_download_url')!=f"{base}/artifacts/{artifact['id']}/zip":
            raise ValueError('Unexpected member checkpoint download URL')
        # Exhausted transport failures propagate; they never downgrade state.
        # Only a malformed payload is rejected in favour of a verified one.
        raw=retry_checkpoint_read(lambda: download(artifact,token), 'checkpoint archive request')
        if publication=='server_object_reconciled_after_upload_response_loss':
            if len(raw)!=artifact['size_in_bytes'] or hashlib.sha256(raw).hexdigest()!=artifact['digest'][7:]:
                raise ValueError('Reconciled server checkpoint original size/digest differs')
            artifact=dict(artifact,_publication_acceptance=publication)
        if intent is not None and (len(raw) != artifact['size_in_bytes']
                                   or hashlib.sha256(raw).hexdigest() != artifact['digest'][7:]):
            raise ValueError('Early checkpoint original size/digest differs')
        try:
            identity=checkpoint_identity(raw,namespace=sha)
            if ceiling and identity['as_of_date']>ceiling:raise ValueError('Checkpoint is later than permitted market session')
            if declared and (any(identity[k]!=declared[k] for k in ('as_of_date','period_status')) or not identity['period_sha'].startswith(declared['period_short'])):
                raise ValueError('Artifact date/phase/period name differs from verified payload')
        except (ValueError,KeyError,TypeError,DecimalException,zipfile.BadZipFile) as exc:
            rejected.append(dict(artifact_id=artifact['id'],reason=str(exc)))
            print('Rejected malformed checkpoint: '+json.dumps(rejected[-1]),file=sys.stderr)
            continue
        if intent is not None:
            _verify_early_publication_payload(raw, intent, run, base, token)
            artifact = dict(artifact, _publication_acceptance=publication)
        semantic_key=(identity['as_of_date'],identity['period_status']=='current')
        if best_key is None or semantic_key>best_key:
            accepted=[];best_key=semantic_key
        if semantic_key==best_key:
            accepted.append((artifact,identity,raw))
    if accepted:
        if len({x[1]['fingerprint'] for x in accepted})!=1:
            raise RuntimeError('Conflicting published checkpoint states share the same date and handoff phase; explicit reconciliation required')
        artifact,identity,raw=max(accepted,key=lambda x:int(x[0]['id']))
        return dict(artifact,_payload=raw,_selection=identity,_rejected=rejected)
    if len(legacy)>MAX_LEGACY_READS:raise RuntimeError('Legacy checkpoint order is ambiguous; publish dated v2 checkpoints rather than guessing from upload order')
    if rejected:raise RuntimeError('No valid published checkpoint remains after explicit payload rejection: '+json.dumps(rejected))
    raise NoPublishedCheckpoint('No published member checkpoint: run the explicit one-time bootstrap; whole-state fallback is disabled')


def seed_download(path: Path, sha: str) -> bytes:
    config = json.loads(path.read_bytes())
    url = config.get("url", "")
    expected = config.get("sha256", "")
    if (config.get("schema") != "member_daily_seed_v1" or config.get("strategy_sha") != sha
            or not url.startswith("https://github.com/liuruojiang/microcap/releases/download/")
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None):
        raise ValueError("Member seed config identity is not approved")
    bundled = config.get('bundled_path')
    if bundled is not None:
        if not isinstance(bundled, str) or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*\.zip', bundled) is None:
            raise ValueError('Invalid bundled seed path')
        source = path.resolve().parent / bundled
        if source.resolve().parent != path.resolve().parent:
            raise ValueError('Invalid bundled seed path')
        # The reviewed bytes travel with the exact configuration/checkout. A
        # missing or corrupt bundle is an integrity failure, not a reason to
        # silently replace it with an unrelated checkpoint or remote response.
        with source.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
    else:
        opener = urllib.request.build_opener(StripCrossOriginAuthRedirectHandler())
        for attempt in range(3):
            try:
                with opener.open(url, timeout=60) as response:
                    raw = response.read(MAX_BYTES + 1)
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead):
                if attempt == 2:
                    raise
            print(f'Retrying reviewed seed download after transient transport failure ({attempt + 1}/2)', file=sys.stderr)
            sleep(2 ** attempt)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Member seed archive size/SHA mismatch")
    return raw


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path)
    p.add_argument("--strategy-sha", required=True)
    p.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    p.add_argument("--seed-config", type=Path)
    p.add_argument("--not-after-date")
    p.add_argument("--expected-date", help="Require this exact completed session; a ceiling alone is insufficient for local preparation")
    p.add_argument("--current-only", action="store_true",
                   help="Look for a published current v2 checkpoint on the exact session; report a confirmed miss without a seed")
    p.add_argument("--checkpoint-read-policy", type=Path,
                   help="Exact reviewed local execution/producer relationship; does not relabel a checkpoint")
    p.add_argument("--describe-checkpoint", type=Path)
    args = p.parse_args()
    policy = load_read_policy(args.checkpoint_read_policy, args.strategy_sha) if args.checkpoint_read_policy else None
    namespace = policy['checkpoint_strategy_sha'] if policy else args.strategy_sha
    if args.expected_date:
        expected = date.fromisoformat(args.expected_date).isoformat()
        if args.not_after_date and expected > date.fromisoformat(args.not_after_date).isoformat():
            raise ValueError('Expected checkpoint session exceeds the permitted ceiling')
        ceiling = args.not_after_date or expected
    else:
        expected, ceiling = None, args.not_after_date
    if args.describe_checkpoint:
        if policy is not None:
            p.error('--checkpoint-read-policy is read-only and cannot name a published checkpoint')
        print(checkpoint_artifact_name(args.describe_checkpoint,args.strategy_sha))
        return
    if args.out is None:
        p.error('--out is required for checkpoint restoration')
    if args.current_only and (expected is None or ceiling != expected or args.seed_config is not None):
        p.error('--current-only requires one exact --expected-date and no seed fallback')
    token = os.environ["GITHUB_TOKEN"]
    try:
        if args.current_only:
            artifact = fetch_latest(args.repository, token, namespace, ceiling, current_on=expected)
        else:
            artifact = fetch_latest(args.repository, token, namespace, ceiling)
    except RuntimeError as exc:
        if args.current_only and isinstance(exc, NoPublishedCheckpoint):
            print(json.dumps({"status": "no_current_published_for_session", "selection": {"as_of_date": expected}}))
            return
        if not str(exc).startswith("No published member checkpoint:") or args.seed_config is None:
            raise
        raw=seed_download(args.seed_config,namespace)
        identity=checkpoint_identity(raw,namespace=namespace)
        validate_checkpoint_core(raw, policy)
        if expected is not None and identity['as_of_date'] != expected:
            raise ValueError('Approved seed does not cover the expected completed session')
        if args.not_after_date and identity['as_of_date']>date.fromisoformat(args.not_after_date).isoformat():
            raise ValueError('Approved seed is later than the permitted market session')
        unpack(raw, args.out)
        config = json.loads(args.seed_config.read_bytes())
        print(json.dumps({"source": "exact_small_bootstrap_seed", "strategy_sha": args.strategy_sha,
                          "checkpoint_strategy_sha": namespace,
                          "checkpoint_read_policy": policy['policy'] if policy else None,
                          "archive_url": config["url"], "archive_sha256": hashlib.sha256(raw).hexdigest(),
                          "selection": identity}))
    else:
        validate_checkpoint_core(artifact["_payload"], policy)
        if expected is not None and artifact['_selection']['as_of_date'] != expected:
            raise ValueError('Published checkpoint does not cover the expected completed session')
        if args.current_only and artifact['_selection']['period_status'] != 'current':
            raise ValueError('Publication lookup did not return a current checkpoint')
        unpack(artifact["_payload"], args.out)
        receipt={"source": "published_checkpoint_artifact",
                          "artifact_id": artifact["id"], "artifact_name": artifact["name"],
                          "archive_sha256": hashlib.sha256(artifact["_payload"]).hexdigest(),
                          "run_id": artifact["workflow_run"]["id"],
                          "strategy_sha": args.strategy_sha, "checkpoint_strategy_sha": namespace,
                          "checkpoint_read_policy": policy['policy'] if policy else None,
                          "selection": artifact["_selection"], "rejected": artifact["_rejected"]}
        if artifact.get('_publication_acceptance'):
            receipt['publication_acceptance']=artifact['_publication_acceptance']
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
