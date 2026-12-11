"""Prepare scoped close sources, then separately earn a formal member handoff.

Requires an explicit verified weekly roster and restored independent checkouts.
No publication, SMTP, orders, runtime activation or full-universe collection.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

from prepare_microcap_local import atomic, encode, fetch_snapshot, sha, writer_lock
from microcap_dec10_recovery_contract import CONSUMER as DEC10_CONSUMER, PRODUCER as DEC10_PRODUCER
from microcap_dec10_recovery_contract import DATE as DEC10_R, NEXT_SESSION as DEC10_NEXT_SESSION
from microcap_dec10_recovery_contract import require_plan as require_dec10_plan, require_request as require_dec10_request
from maintain_microcap_local import bound, load_pool, validate_runtime, hashes, observation_floor
from microcap_scoped_inputs import read_bundle
from microcap_local_due import completed
from microcap_handoff_witness import build as build_precision_witness

SCRIPTS = Path(__file__).resolve().parent

# Each native call runs in its own interpreter: producer/native script modules
# from different exact Git checkouts must never share Python's import cache.
PREFLIGHT = r'''
import json,sys,subprocess
from pathlib import Path
from datetime import date
root=Path(sys.argv[1]).resolve();sys.path.insert(0,str(root))
from scripts.top100_delivery import verify_release
from scripts.exchange_calendar import latest_completed_session
from scripts.member_period_handoff import schedule
from scripts.st_history_scope import resolve_archive_reference
import pandas as pd
import microcap_top100_mom16_biweekly_live_v2_0 as v2
target=sys.argv[2];actual=subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip()
if actual!=sys.argv[3]:raise ValueError('Consumer checkout differs from exact requested runtime')
release=verify_release(root)
if latest_completed_session().isoformat()!=target:raise ValueError('Rebalance target is not the latest completed exchange close')
s=schedule(root,target)
if not s['is_trading_day']:raise ValueError('Not an original native trading session')
recovery=None
if len(sys.argv)>5:
    from scripts.member_period_handoff import verify,read_bound,digest
    recovery_path=Path(sys.argv[5]).resolve()
    recovery=json.loads(recovery_path.read_bytes())
    if (recovery.get('schema')!='microcap_scoped_recovery_plan_v1'
            or recovery.get('target')!=target or recovery.get('delivery_date')!=target
            or recovery.get('consumer_sha')!=actual or recovery.get('run') is not True):
        raise ValueError('Recovery plan differs from the real completed session/runtime')
    cp_path=Path(recovery['latest_checkpoint_path']).resolve()
    if digest(cp_path.read_bytes())!=recovery['latest_checkpoint_sha256']:
        raise ValueError('Recovery planning checkpoint changed')
    cp=verify(cp_path);period=json.loads(read_bound(cp,'period'))
    from scripts.exchange_calendar import sessions_for_day
    from microcap_top100_mom16_biweekly_live_v2_0 import base_mod
    calendar=pd.DatetimeIndex(sessions_for_day(date.fromisoformat(target))).normalize()
    missing=[str(d.date()) for d in base_mod.build_biweekly_rebalance_dates(calendar)
             if pd.Timestamp(period['anchor_day'])<d<=pd.Timestamp(target)]
    if missing!=recovery.get('required_rebalance_dates'):
        raise ValueError('Recovery plan omits or invents an original rebalance')
    if (cp['as_of_date']>target or recovery.get('latest_checkpoint_as_of_date')!=cp['as_of_date']
            or recovery.get('latest_checkpoint_period_status')!=cp.get('period_status','current')):
        raise ValueError('Recovery plan checkpoint date/phase differs')
    if not missing and not (recovery.get('action')=='daily_catchup'
                           and recovery.get('needs_checkpoint_advance') is True
                           and cp['as_of_date']<target and cp.get('period_status','current')=='current'):
        raise ValueError('Recovery has no uncompleted rebalance or confirmed checkpoint gap')
    if missing:
        earlier=calendar[calendar<pd.Timestamp(missing[0])]
        if (not len(earlier) or recovery.get('parent_not_after_date')!=str(earlier[-1].date())
                or recovery.get('recovery_R')!=missing[0] or recovery.get('last_required_R')!=missing[-1]):
            raise ValueError('Recovery plan changed an original rebalance/parent clock')
elif not s['is_rebalance']:
    raise ValueError('Not an original native rebalance session')
m=json.loads((root/'outputs/top100_delivery_manifest.json').read_bytes())
if m.get('ok') is not True or m.get('status')!='complete' or m.get('scope')!='whole_workspace_delivery':
    raise ValueError('Restored consumer has no completed formal baseline manifest')
bridge=v2.base_mod.read_csv_last_date(root/'outputs/wind_microcap_top_100_biweekly_thursday_16y_cached.csv')
from scripts.exchange_calendar import sessions_for_day
from datetime import date
sessions=pd.DatetimeIndex(sessions_for_day(date.fromisoformat(target))).normalize()
dates=v2.base_mod.build_biweekly_rebalance_dates(sessions)
boundaries=[str(d.date()) for d in dates if pd.Timestamp(bridge)<d<=pd.Timestamp(target)]
result=dict(target=target,next_session=s['next_session'],consumer_sha=actual,release_sha=release,
            previous_authority=list(resolve_archive_reference(root)),rebalance_dates=boundaries)
if recovery is not None:
    result['recovery_plan_sha256']=digest(recovery_path.read_bytes())
    result['recovery_rebalance_dates']=missing
Path(sys.argv[4]).write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
'''

BOUNDARY_READBACK = r'''
import sys,json
from pathlib import Path
root=Path(sys.argv[1]).resolve();sys.path.insert(0,str(root))
from scripts.scoped_cap_boundary import read_snapshot
spec=json.loads(Path(sys.argv[3]).read_bytes())
rows,files=read_snapshot(Path(spec['source_root']),spec,sys.argv[2])
print(json.dumps(dict(date=sys.argv[2],rows=len(rows),source_files=files)))
'''

CAPITAL_OBSERVATION_READBACK = r'''
import json,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
from scripts.share_change_source import verify_share_cache
print(json.dumps(verify_share_cache(root=root,symbol='605177',as_of=sys.argv[2])))
'''
DEC11_NOTICE_READBACK = r'''
import json,sys
from datetime import datetime
from pathlib import Path
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
from scripts.st_notice_refresh import FRESHNESS, freshness_source_files
from scripts.stock_input_contract import source_fingerprint
proof=json.loads((root/FRESHNESS).read_bytes())
if proof['target']!=sys.argv[2] or datetime.fromisoformat(proof['required_asof'])<datetime.fromisoformat(sys.argv[3]):
    raise ValueError('Restored notice proof belongs to a different observation window')
print(json.dumps(dict(files=freshness_source_files(root),native_sources=source_fingerprint(root))))
'''
DEC11_CAPITAL_RECEIPT = 'receipts/dec11-605177-capital-ancestry.json'
DEC10_CAPITAL_ANCESTOR = '4cd340d7216dc2e25333f1f7c80a405ccdf08fc109efd84ce9fabb00f3dac201'
DEC11_CHECKED_WHOLE_RESUME_SHA = '70d9bd3eca75a990a84ab7a002b97adb03b5f9a04af28d696b10d9a5e364a52f'


class Commands:
    def __init__(self, out):
        self.out = Path(out)
        self.logs = self.out / 'commands'
        self.logs.mkdir(parents=True, exist_ok=True)

    def __call__(self, label, argv):
        attempt = self.logs / (label + '-' + uuid.uuid4().hex)
        attempt.mkdir()
        record = dict(command=[str(a) for a in argv], started_at=datetime.now(timezone.utc).isoformat())
        environment = os.environ.copy()
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        try:
            with (attempt/'stdout.log').open('w',encoding='utf-8') as stdout, (attempt/'stderr.log').open('w',encoding='utf-8') as stderr:
                process = subprocess.run(record['command'], stdout=stdout, stderr=stderr, env=environment)
        except BaseException as exc:
            record.update(exit_code=None,completed_at=datetime.now(timezone.utc).isoformat(),
                          error_type=type(exc).__name__,error=str(exc),completion_unconfirmed=True)
            atomic(attempt/'process.json',encode(record))
            raise
        record.update(exit_code=process.returncode, completed_at=datetime.now(timezone.utc).isoformat())
        atomic(attempt/'process.json',encode(record))
        if process.returncode:
            raise RuntimeError(f'Scoped rebalance stage {label} failed; retained evidence: {attempt}')
        return dict(stdout=attempt/'stdout.log',stderr=attempt/'stderr.log',process=attempt/'process.json')


def save_once(path, raw):
    path = Path(path)
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError('Preserved preparation object differs; use a new output directory: ' + str(path))
    else:
        atomic(path, raw)


def validate_paths(consumer, producer, state, out):
    consumer, producer, state, out = map(lambda p: Path(p).resolve(), (consumer, producer, state, out))
    if consumer == producer or consumer.is_relative_to(producer) or producer.is_relative_to(consumer):
        raise ValueError('Consumer and producer must be independent checkouts')
    if producer == state or not producer.is_relative_to(state):
        raise ValueError('Producer must live below its dedicated state root')
    if state == consumer or state.is_relative_to(consumer) or consumer.is_relative_to(state):
        raise ValueError('Producer state must be independent of the full consumer')
    if out == consumer or out.is_relative_to(consumer) or out == producer or out.is_relative_to(producer):
        raise ValueError('Runner evidence must be outside both strategy checkouts')
    if consumer.is_relative_to(out) or producer.is_relative_to(out):
        raise ValueError('Runner evidence cannot contain a strategy checkout')
    return consumer, producer, state, out


def preflight(consumer, target, consumer_sha, out, run, recovery_plan=None):
    date.fromisoformat(target)
    if len(consumer_sha) != 40 or any(c not in '0123456789abcdef' for c in consumer_sha):
        raise ValueError('Exact consumer commit required')
    temporary = out / ('preflight-' + uuid.uuid4().hex + '.json')
    argv=[sys.executable,'-B','-c',PREFLIGHT,consumer,target,consumer_sha,temporary]
    if recovery_plan is not None:
        argv.append(Path(recovery_plan).resolve())
    run('preflight', argv)
    result = json.loads(temporary.read_bytes())
    if result['target'] != target or result['consumer_sha'] != consumer_sha:
        raise ValueError('Native preflight returned another source/date')
    return result


def boundary_spec(out, day):
    directory = out / 'boundaries' / day
    fetch_snapshot(directory, day)
    files = {p.name:sha(p.read_bytes()) for p in directory.iterdir() if p.name.startswith('page-') and p.suffix=='.json'}
    spec = dict(source_root=str(out), directory=directory.relative_to(out).as_posix(), files=files)
    spec_path = out / ('boundary-' + day + '.json')
    if spec_path.exists() and spec_path.read_bytes()!=encode(spec):
        original=json.loads(spec_path.read_bytes())
        if original.get('directory')!=spec['directory'] or original.get('files')!=spec['files']:
            raise ValueError('Preserved original boundary differs from the admitted source pages')
        # Relocation creates a separately bound path instruction; it never
        # changes the original boundary object or observation receipts.
        spec_path=out/('boundary-'+day+'-admitted-'+sha(encode(spec))[:16]+'.json')
    save_once(spec_path, encode(spec))
    return spec, spec_path


def collect_boundaries(consumer, target, out, native, run):
    result = {}
    dates = sorted(set(native['rebalance_dates']) | set(native.get('recovery_rebalance_dates', [])))
    for day in dates:
        spec, spec_path = boundary_spec(out, day)
        run('boundary-' + day, [sys.executable, '-B', '-c', BOUNDARY_READBACK, consumer, day, spec_path])
        result[day] = spec
    receipt = dict(schema='microcap_scoped_early_boundaries_v1', target=target,
                   consumer_sha=native['consumer_sha'], dates=dates, boundaries=result,
                   source_only=True, formal_delivery=False, email_sent=False, orders_placed=False)
    path=Path(out)/'early-boundaries.json'
    if path.exists() and path.read_bytes()!=encode(receipt):
        previous=json.loads(path.read_bytes())
        if previous.get('target')!=target or previous.get('dates')!=dates:
            raise ValueError('Early boundary target changed inside a preserved preparation')
        path=Path(out)/('early-boundaries-admitted-'+sha(encode(receipt))[:16]+'.json')
    save_once(path, encode(receipt))
    return result


def dec10_source_workspace(archive, dispatch_key, consumer, producer, state, out, target, consumer_sha, recovery_plan):
    if archive is None and dispatch_key is None and consumer_sha!=DEC10_CONSUMER:
        return None
    if archive is None or producer is None or state is None:
        raise ValueError('Dec 10 source recovery requires its pinned archive and isolated source roles')
    require_dec10_request(task='rebalance_recovery',dispatch_key=dispatch_key,target=target,
                          consumer=consumer_sha,producer=validate_runtime(producer,consumer))
    require_dec10_plan(recovery_plan,target)
    workspace=out.parent
    if (out!=workspace/'scoped-prepare' or Path(state).resolve()!=workspace/'scoped-source-state'
            or Path(producer).resolve()!=workspace/'scoped-source-state'/'runtime'):
        raise ValueError('Dec 10 source recovery workspace has different isolated paths')
    return workspace


def validate_dec10_source_report(report,step):
    from microcap_dec10_sealed_stage_inputs import SOURCE_RUN, DATE
    if (report.get('step')!=step or report.get('source_run')!=SOURCE_RUN or report.get('target')!=DATE
            or report.get('successful_stage_inputs')!=898 or report.get('original_boundary_pages')!=4
            or report.get('stock_objects')!=77027 or report.get('archived_quote_objects')!=8
            or report.get('requires_native_readback') is not True):
        raise ValueError('Dec 10 sealed warm input proof differs')
    return report


def warm_dec10_sources(step, archive, workspace, run):
    evidence=run('warm-sealed-'+step,[sys.executable,'-B',SCRIPTS/'microcap_dec10_sealed_stage_inputs.py',
                                    step,Path(archive).resolve(),'--workspace',workspace])
    report=json.loads(Path(evidence['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
    return validate_dec10_source_report(report,step)


def warm_dec11_sources(archive,workspace,out,run):
    name='receipts/dec11-sealed-stock-admission.json'
    cmd=run('warm-sealed-dec11-stock-inputs',[sys.executable,'-B',SCRIPTS/'microcap_dec11_sealed_stock_inputs.py',
                                             Path(archive).resolve(),'--workspace',workspace])
    report=json.loads(Path(cmd['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
    if (Path(report['receipt']).resolve()!=out/name or report.get('stages')!=897 or report.get('objects')!=77821
            or report.get('recovered_observations')!=28
            or report.get('requires_native_readback') is not True or sha((out/name).read_bytes())!=report.get('sha256')):
        raise ValueError('Dec 11 sealed stock evidence admission receipt differs')
    return {name:report['sha256']}


def dec10_resume_for_delivery(manifest,target):
    if manifest is None or target!=DEC10_NEXT_SESSION:
        return manifest
    original=json.loads(Path(manifest).read_bytes()).get('target')
    if original==target:
        return manifest
    if original==DEC10_R:
        # Fresh bootstrap must precede installing the bounded old inputs.
        # Putting the entire prior producer into the bootstrap would overwrite
        # or conflict with its distinct approved baseline.
        return None
    raise ValueError('Dec 11 recovery resume has neither the current delivery nor the original Dec 10 session')


def exact_dec11_checked_resume(manifest, target, consumer_sha):
    return ((target, consumer_sha) == (DEC10_NEXT_SESSION, DEC10_CONSUMER) and manifest is not None
            and sha(Path(manifest).read_bytes()) == DEC11_CHECKED_WHOLE_RESUME_SHA)


def require_dec10_capital_observation(producer,target=DEC10_R,run=None):
    state=json.loads(bound(producer,'.microcap_index_cache/share_sources/605177.json').read_bytes())
    if target==DEC10_R:
        if state.get('kind')!='reviewed_605177_dated_publication_20261210_v1' or state.get('query_end')!=DEC10_R:
            raise ValueError('Dec 10 formal preparation requires the reviewed 605177 public capital observation')
        return
    if target!=DEC10_NEXT_SESSION or run is None or state.get('query_end')!=target:
        raise ValueError('Dec 11 formal preparation requires independently refreshed 605177 capital through its close')
    evidence=run('readback-605177-current-close',[sys.executable,'-B','-c',CAPITAL_OBSERVATION_READBACK,producer,target])
    proof=json.loads(Path(evidence['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
    if (proof.get('symbol')!='605177' or proof.get('query_end')!=target
            or proof.get('candidate_sha256')!=sha(bound(producer,'.microcap_index_cache/share_change/605177.csv').read_bytes())
            or proof.get('source_files',{}).get('observations/20261210-605177/proof.json')!=DEC10_CAPITAL_ANCESTOR):
        raise ValueError('Dec 11 605177 native readback lacks the exact reviewed Dec 10 capital ancestor')
    return proof


def install_dec10_capital_observation(producer,out,run):
    sources=SCRIPTS.parent/'data/microcap_reviewed_public_sources/2026-12-10/605177'
    installer=SCRIPTS/'recover_microcap_605177_publication.py'
    raw=(sources/'provenance.json').read_bytes().replace(b'\r\n',b'\n')
    provenance_sha=sha(raw)
    installer_sha=sha(installer.read_bytes().replace(b'\r\n',b'\n'))
    if (provenance_sha!='94b393384fb8eaae28c86386101a8db490cd0070be30d759d75f48960bf06fdf'
            or installer_sha!='5bf7cecc6fb0c79411c64abd21a29fd16e4184427bc40c471895c90d7040d81c'):
        raise ValueError('Dec 10 public 605177 evidence or reviewed installer identity differs')
    provenance=json.loads(raw)
    native_objects={}
    for name, identity in provenance['files'].items():
        body=bound(sources,name).read_bytes()
        if len(body)!=identity['bytes'] or sha(body)!=identity['sha256']:
            raise ValueError('Dec 10 public 605177 source bytes differ: '+name)
        local_name='issuer-2026-054.raw' if name.endswith('.pdf') else name
        native_objects['observations/20261210-605177/'+local_name]=identity['sha256']
    evidence=run('install-reviewed-605177',[sys.executable,'-B',installer,producer,sources])
    proof=json.loads(Path(evidence['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
    if (proof.get('symbol')!='605177' or proof.get('query_end')!='2026-12-10'
            or proof.get('candidate_sha256')!=sha(bound(producer,'.microcap_index_cache/share_change/605177.csv').read_bytes())
            or any(proof.get('source_files',{}).get(name)!=digest for name,digest in native_objects.items())):
        raise ValueError('Dec 10 605177 native readback differs from its reviewed public sources')
    require_dec10_capital_observation(producer)
    name='receipts/dec10-reviewed-605177.json'
    report=encode(dict(schema='microcap_reviewed_605177_source_receipt_v1',source_inputs_only=True,
                       provenance_sha256=provenance_sha,installer_sha256=installer_sha,native_readback=proof))
    save_once(out/name,report)
    return {name:sha(report)}


def boundary(*, consumer, target, consumer_sha, out, recovery_plan=None, resume_state=None,
             producer=None,state=None,delivery_out=None,run=None,dec10_source_archive=None,dec10_dispatch_key=None):
    consumer, out = Path(consumer).resolve(), Path(out).resolve()
    if out == consumer or out.is_relative_to(consumer) or consumer.is_relative_to(out):
        raise ValueError('Boundary evidence must be separate from its consumer')
    workspace=dec10_source_workspace(dec10_source_archive,dec10_dispatch_key,consumer,producer,state,out,
                                     target,consumer_sha,recovery_plan)
    if workspace is not None:
        resume_state=dec10_resume_for_delivery(resume_state,target)
    out.mkdir(parents=True, exist_ok=True)
    run = run or Commands(out)
    with writer_lock(out / 'runner.lock'):
        if not exact_dec11_checked_resume(resume_state, target, consumer_sha):
            native = preflight(consumer, target, consumer_sha, out, run, recovery_plan)
        if resume_state is not None:
            if producer is None or state is None:
                raise ValueError('Boundary recovery admission needs its dedicated source runtime/state')
            admit_sources(resume_state,consumer,producer,state,out,
                          Path(delivery_out) if delivery_out else out.parent/'scoped-delivery',target,consumer_sha,run)
            native=preflight(consumer,target,consumer_sha,out,run,recovery_plan)
        if workspace is not None and not (out/'early-boundaries.json').is_file():
            warm_dec10_sources('boundaries',dec10_source_archive,workspace,run)
        collect_boundaries(consumer, target, out, native, run)
    return json.loads((out / 'early-boundaries.json').read_bytes())


def mapped_path(value, admission=None):
    text=str(value).replace('\\','/')
    for old,new in sorted((admission or {}).get('path_admission',{}).items(),key=lambda p:-len(p[0])):
        old=old.replace('\\','/').rstrip('/')
        if text==old or text.startswith(old+'/'):
            root=Path(new).resolve();path=(root/text[len(old):].lstrip('/')).resolve()
            if not path.is_relative_to(root):
                raise ValueError('Original path escapes its declared recovery admission')
            return path
    return Path(value).resolve()


def admission_record(out, target):
    path=Path(out)/'resume-admission.json'
    if not path.exists():
        return None
    value=json.loads(path.read_bytes())
    if (value.get('schema')!='microcap_scoped_resume_admission_v1' or value.get('target')!=target
            or value.get('original_json_and_clocks_rewritten') is not False):
        raise ValueError('Recovery path admission has another target or altered original clocks')
    return value


def admit_sources(manifest,consumer,producer,state,prepare_out,delivery_out,target,consumer_sha,run):
    from restore_microcap_rebalance_recovery import admit_resume
    producer_sha=json.loads((SCRIPTS.parent/'config/microcap_local_producer_runtime.json').read_bytes())['runtime_sha']
    if consumer_sha==DEC10_CONSUMER:
        producer_sha=DEC10_PRODUCER
    return admit_resume(manifest,consumer=consumer,producer=producer,state=state,prepare_out=prepare_out,
                        delivery_out=delivery_out,target=target,consumer_sha=consumer_sha,producer_sha=producer_sha,run=run)


def validate_prepared(receipt, consumer, target, consumer_sha, admission=None):
    receipt = Path(receipt).resolve()
    value = json.loads(receipt.read_bytes())
    if (value.get('schema') != 'microcap_scoped_rebalance_prepared_v1'
            or value.get('status') != 'prepared_sources_only' or value.get('target') != target
            or mapped_path(value['consumer_root'],admission) != consumer):
        raise ValueError('Prepared rebalance belongs to another date/runtime/consumer')
    for name, digest in value['files'].items():
        path = (receipt.parent / name).resolve()
        if not path.is_relative_to(receipt.parent) or sha(path.read_bytes()) != digest:
            raise ValueError('Prepared rebalance object changed: ' + name)
    config = (receipt.parent / value['consumer_config']).resolve()
    if not config.is_relative_to(receipt.parent) or config.relative_to(receipt.parent).as_posix() not in value['files']:
        raise ValueError('Prepared consumer config is unbound')
    if value.get('consumer_sha') != consumer_sha:
        from microcap_completed_prepare_recovery import validate_prepared_reader_admission
        validate_prepared_reader_admission(admission,prepared=receipt,config=config,
            consumer=consumer,producer=mapped_path(value['producer_root'],admission),
            target=target,consumer_sha=consumer_sha)
    if admission is not None:
        original=json.loads(config.read_bytes());current=json.loads(config.read_bytes())
        for field in ('source_root','bundle','producer_metadata_receipt'):
            current[field]=str(mapped_path(original[field],admission))
        for day,spec in current.get('boundary_snapshots',{}).items():
            spec['source_root']=str(mapped_path(original['boundary_snapshots'][day]['source_root'],admission))
        if current!=original:
            active=receipt.parent/('consumer-config-admitted-'+sha(encode(current))[:16]+'.json')
            save_once(active,encode(current))
            save_once(receipt.parent/('prepared-path-admission-'+sha(encode(current))[:16]+'.json'),encode(dict(
                schema='microcap_scoped_prepared_path_admission_v1',original_prepared_sha256=sha(receipt.read_bytes()),
                original_config_sha256=sha(config.read_bytes()),admitted_config_sha256=sha(active.read_bytes()),
                original_json_rewritten=False,source_observation_clocks_rewritten=False,
                resume_manifest_sha256=admission['manifest_sha256'],path_admission=admission['path_admission'])))
            config=active
    return value, config


def ensure_resumed_receiver_stage(consumer,target,out,value,symbols,run):
    # A failed refresh is not a successful consumer snapshot.  Its authenticated
    # producer/preparation may be reused while the freshly restored consumer
    # still needs its own original source bundle staged, without collection.
    bundle=out/'sources.zip'
    manifest,_,identity=read_bundle(bundle,target,value['files']['sources.zip'])
    if manifest['target']!=target or manifest['symbols']!=symbols:
        raise ValueError('Resumed source staging differs from the prepared date/roster')
    directory=bound(consumer,'.microcap_index_cache/local_input_imports/'+identity)
    receipt=directory/'receipt.json'
    if not receipt.exists():
        run('stage-resumed-sources',[sys.executable,'-B',SCRIPTS/'microcap_scoped_inputs.py','import',
            '--root',consumer,'--date',target,'--bundle',bundle,'--sha256',identity])
    if hashes(directory/'root',manifest['files'])!=manifest['files']:
        raise ValueError('Resumed consumer has no unchanged native source staging closure')
    return manifest, identity


def reuse_completed_dated_sources(admission, producer, state, out, target, runtime, symbols, scope_sha,
                                  notice_archive, run):
    if (not admission or admission.get('same_target') is not True
            or admission.get('producer_sources_admitted') is not True
            or target != DEC10_NEXT_SESSION or runtime != DEC10_PRODUCER):
        return None
    directory = state/'runs'/target
    result_path = directory/'result.json'
    if not result_path.is_file():
        return None
    result_raw = result_path.read_bytes()
    result = json.loads(result_raw)
    if result.get('status') != 'complete':
        return None

    from microcap_dec11_sealed_stock_inputs import NOTICE_ARCHIVE_SHA
    sealed = {item['original']:item['sha256'] for item in admission['objects']}
    run_prefix = f'scoped-source-state/runs/{target}/'
    floor = observation_floor()
    context = result['context']
    if (floor.date().isoformat() != target or context.get('observation_floor') != floor.isoformat()
            or context.get('observation_owner_date') != target or context.get('runtime_sha') != runtime
            or result['symbols'] != symbols or sealed.get(run_prefix+'result.json') != sha(result_raw)
            or not completed(directory, producer, target, required_asof=floor,
                             expected_symbols=symbols, expected_scope=scope_sha)):
        raise ValueError('Admitted dated source result does not close the current stock and observation scope')

    receipt_prefix = 'scoped-prepare/receipts/'
    receipt_names = {key.removeprefix('scoped-prepare/') for key in sealed if key.startswith(receipt_prefix)}
    carried = {
        'receipts/dec10-reviewed-605177.json', 'receipts/dec10-sealed-stock-inputs.json',
        'receipts/dec11-sealed-stock-admission.json', 'receipts/dec11-reviewed-notice-source.json',
    }
    for prefix in ('receipts/notice-prefix-', 'receipts/notice-forward-'):
        matches = {name for name in receipt_names if name.startswith(prefix)}
        if not matches:
            raise ValueError('Admitted dated source result lacks its historical notice preparation receipts')
        carried.update(matches)
    files = hashes(out, carried)
    if any(sealed.get('scoped-prepare/'+name) != digest for name,digest in files.items()):
        raise ValueError('Admitted dated source preparation receipt changed')
    notice = json.loads((out/'receipts/dec11-reviewed-notice-source.json').read_bytes())
    if (notice_archive is None or sha(Path(notice_archive).read_bytes()) != NOTICE_ARCHIVE_SHA
            or notice['archive_sha256'] != NOTICE_ARCHIVE_SHA or notice['target'] != target):
        raise ValueError('Admitted dated sources do not bind the requested reviewed notice generation')

    recorded_notice = (directory/'notice.json').read_bytes()
    if sealed.get(run_prefix+'notice.json') != sha(recorded_notice):
        raise ValueError('Admitted dated native notice receipt changed')
    evidence = run('readback-resumed-notice',[sys.executable,'-B','-c',DEC11_NOTICE_READBACK,producer,target,floor.isoformat()])
    verification = json.loads(Path(evidence['stdout']).read_bytes())
    notice_files = verification['files']
    generation = f'.microcap_index_cache/st_notice_sources/refresh_dec11_reviewed_{NOTICE_ARCHIVE_SHA[:16]}/'
    if (notice_files != json.loads(recorded_notice)['files']
            or verification['native_sources'] != context['native_sources']
            or not notice['files']
            or any(notice_files.get(generation+name) != digest for name,digest in notice['files'].items())):
        raise ValueError('Native readback differs from the admitted dated notice and producer')
    for key in ('stdout','process'):
        path = Path(evidence[key]).resolve()
        files[path.relative_to(out).as_posix()] = sha(path.read_bytes())
    return files


def register_consumer_config(consumer, target, manifest, bundle_sha, config_raw):
    """Publish a routing hint only for this independently staged bundle."""
    if (len(bundle_sha) != 64 or any(ch not in '0123456789abcdef' for ch in bundle_sha)
            or json.loads(config_raw)['bundle_sha256'] != bundle_sha or manifest['target'] != target):
        raise ValueError('Prepared consumer configuration does not identify the staged source bundle')
    cache = bound(consumer, '.microcap_index_cache')
    directory = cache / 'local_input_imports' / bundle_sha
    destination = directory / 'consumer-config.json'
    with writer_lock(cache / 'local_input_import.lock'):
        for path in (destination, directory / 'receipt.json', directory / 'manifest.json'):
            if path.resolve() != path:
                raise ValueError('Linked scoped source staging path: ' + str(path))
        staged = json.loads((directory / 'receipt.json').read_bytes())
        if (json.loads((directory / 'manifest.json').read_bytes()) != manifest
                or staged.get('status') != 'native_sources_staged' or staged.get('target') != target
                or staged.get('source_bundle_sha256') != bundle_sha or staged.get('files') != manifest['files']
                or staged.get('production_pointers_changed') is not False
                or staged.get('native_late_adoption_required') is not True
                or staged.get('final_strategy_delivery') is not False):
            raise ValueError('Consumer has no unchanged native source staging closure for configuration')
        save_once(destination, config_raw)


def register_staged(consumer, target, config_path, expected_sha):
    """Bind existing same-session native sources without running rebalance preparation."""
    from microcap_scoped_context import load_reader
    consumer = Path(consumer).resolve()
    raw = Path(config_path).read_bytes()
    config = json.loads(raw)
    source = Path(config['source_root']).resolve()
    if (source == consumer or config.get('schema') != 'microcap_native_scoped_consumer_v1'
            or config.get('bundle_sha256') != expected_sha):
        raise ValueError('Independent native source configuration and original bundle SHA are required')
    manifest, _, identity = read_bundle(config['bundle'],target,expected_sha)
    if manifest['target'] != target:
        raise ValueError('Registration requires the exact requested source session')
    native = load_reader(consumer)
    native.sources.validate_source_contract(consumer, manifest)
    native.checked_producer(source, config, manifest)
    stage = bound(consumer, '.microcap_index_cache/local_input_imports/' + identity)
    if hashes(stage / 'root',manifest['files']) != manifest['files']:
        raise ValueError('Existing receiver source staging closure differs from the bundle')
    register_consumer_config(consumer,target,manifest,identity,raw)
    return dict(status='registered_staged_consumer_config',target=target,bundle_sha256=identity,
                config_sha256=sha(raw),final_strategy_delivery=False)


def prepare(*, consumer, producer, state, out, pool, target, consumer_sha, resume_notice_generation=None, warm_source_config=None, warm_notice_prefix_config=None, recovery_plan=None, resume_state=None, run=None,dec10_source_archive=None,dec10_dispatch_key=None,dec11_source_archive=None,dec11_notice_archive=None):
    consumer, producer, state, out = validate_paths(consumer, producer, state, out)
    workspace=dec10_source_workspace(dec10_source_archive,dec10_dispatch_key,consumer,producer,state,out,
                                     target,consumer_sha,recovery_plan)
    if (dec11_source_archive is not None)!=(workspace is not None and target==DEC10_NEXT_SESSION):
        raise ValueError('Dec 11 dated preparation requires its exact source-only warm archive')
    if dec11_notice_archive is not None and (dec11_source_archive is None or resume_notice_generation is not None):
        raise ValueError('Dec 11 reviewed notice input requires the dated recovery and one generation')
    if workspace is not None:
        resume_state=dec10_resume_for_delivery(resume_state,target)
    out.mkdir(parents=True, exist_ok=True)
    run = run or Commands(out)
    with writer_lock(out/'runner.lock'):
        native = preflight(consumer,target,consumer_sha,out,run,recovery_plan)
        delivery_out=out.parent/'scoped-delivery'
        if resume_state is not None:
            admit_sources(resume_state,consumer,producer,state,out,delivery_out,target,consumer_sha,run)
            native=preflight(consumer,target,consumer_sha,out,run,recovery_plan)
        admission=admission_record(delivery_out,target)
        roster, symbols, scope_sha = load_pool(pool,target)
        runtime = validate_runtime(producer,consumer)
        if runtime==DEC10_PRODUCER and workspace is None:
            raise ValueError('Dec 10 producer is restricted to its exact dated source recovery')
        def warm_notice_prefix():
            if warm_notice_prefix_config is None:
                return {}
            command=run('warm-approved-notice-prefix',[sys.executable,'-B',SCRIPTS/'microcap_notice_prefix.py','warm',
                '--root',producer,'--protected-root',consumer,'--state',state,'--pool',Path(pool).resolve(),
                '--date',target,'--config',Path(warm_notice_prefix_config).resolve(),'--out',out/'notice-prefix'])
            if not isinstance(command,dict):raise ValueError('Notice prefix intake returned no command evidence')
            report=json.loads(Path(command['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
            if report.get('status')!='no_notice_prefix_configured':
                if (report.get('schema')!='microcap_notice_prefix_admission_v1'
                        or report.get('status') not in ('approved_notice_prefix_imported_source_only','skipped_notice_prefix_already_covered')
                        or report.get('profile')!='approved_d10_d11_notice_prefix_20261112_v1'
                        or report.get('target')!='2026-11-11' or report.get('requested_not_after')!=target
                        or report.get('source_inputs_only') is not True or report.get('original_clocks_retained') is not True
                        or report.get('actual_consumer_anchor_and_bootstrap_unchanged') is not True
                        or report.get('fresh_for_requested_date') is not False or report.get('current_signal_ready') is not False
                        or report.get('final_strategy_delivery') is not False or report.get('email_sent') is not False
                        or report.get('orders_placed') is not False):
                    raise ValueError('Notice prefix intake escaped its authenticated source-only role')
            raw=encode(report);name='receipts/notice-prefix-'+sha(raw)+'.json';save_once(out/name,raw)
            result={name:sha(raw)}
            for path in (Path(command['stdout']).resolve(),Path(command['process']).resolve()):
                if not path.is_relative_to(out):raise ValueError('Notice prefix command evidence escaped preparation')
                result[path.relative_to(out).as_posix()]=sha(path.read_bytes())
            return result
        def select_notice_forward_checkpoint():
            if warm_notice_prefix_config is None:
                return {}
            command=run('select-original-notice-forward-checkpoint',[sys.executable,'-B',SCRIPTS/'microcap_notice_prefix.py',
                'select-forward','--root',producer,'--protected-root',consumer,'--state',state,
                '--pool',Path(pool).resolve(),'--date',target,'--out',out/'notice-forward-selection'])
            if not isinstance(command,dict):raise ValueError('Notice forward selection returned no command evidence')
            report=json.loads(Path(command['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
            if (report.get('schema')!='microcap_notice_forward_selection_v1'
                    or report.get('status') not in ('original_notice_forward_checkpoint_selected','notice_forward_checkpoint_not_needed')
                    or report.get('requested_target')!=target or report.get('source_inputs_only') is not True
                    or report.get('authority_pointer_unchanged') is not True
                    or report.get('original_receipt_bytes_and_clocks_preserved') is not True
                    or report.get('actual_consumer_anchor_and_bootstrap_unchanged') is not True
                    or report.get('target_freshness_granted') is not False or report.get('current_signal_ready') is not False
                    or report.get('final_strategy_delivery') is not False or report.get('email_sent') is not False
                    or report.get('orders_placed') is not False):
                raise ValueError('Notice forward checkpoint selection escaped its source-only role')
            raw=encode(report);name='receipts/notice-forward-'+sha(raw)+'.json';save_once(out/name,raw)
            result={name:sha(raw)}
            for path in (Path(command['stdout']).resolve(),Path(command['process']).resolve()):
                if not path.is_relative_to(out):raise ValueError('Notice forward command evidence escaped preparation')
                result[path.relative_to(out).as_posix()]=sha(path.read_bytes())
            return result
        reused = reuse_completed_dated_sources(admission,producer,state,out,target,runtime,symbols,scope_sha,
                                               dec11_notice_archive,run)
        saved = out/'prepared.json'
        if saved.exists():
            value, config_path = validate_prepared(saved,consumer,target,consumer_sha,admission)
            if value['scope_sha256'] != scope_sha or mapped_path(value['producer_root'],admission) != producer:
                raise ValueError('Preserved preparation has another roster/producer')
            if workspace is not None:
                require_dec10_capital_observation(producer,target,run)
            manifest, bundle_sha = ensure_resumed_receiver_stage(consumer,target,out,value,symbols,run)
            if reused is None:
                warm_notice_prefix()
                select_notice_forward_checkpoint()
            register_consumer_config(consumer,target,manifest,bundle_sha,config_path.read_bytes())
            return value
        if workspace is not None and not (out/'early-boundaries.json').is_file():
            warm_dec10_sources('boundaries',dec10_source_archive,workspace,run)
        # Boundary pages are real dated historical queries. Preserve them before
        # any expensive stock request, retaining their original observation time.
        boundaries = collect_boundaries(consumer,target,out,native,run)
        common = ['--root',producer,'--protected-root',consumer,'--state-root',state,'--pool',Path(pool).resolve(),'--as-of',target]
        if workspace is not None:
            common.extend(['--dec10-dispatch-key',dec10_dispatch_key])
        if reused is None:
            run('bootstrap',[sys.executable,'-B',SCRIPTS/'maintain_microcap_local.py','bootstrap',*common])
        warm=dict(status='no_local_source_bundle_configured');warm_files={}
        if warm_source_config is not None and workspace is None:
            from microcap_scoped_settings import download_sources
            downloaded=out/'local-source-warm.zip'
            warm=download_sources(warm_source_config,downloaded,target)
            save_once(out/'local-source-download.json',encode(warm))
            warm_files['local-source-download.json']=sha((out/'local-source-download.json').read_bytes())
            if warm['status']=='verified_local_source_bundle_downloaded':
                receipt=run('warm-local-source-inputs',[sys.executable,'-B',SCRIPTS/'import_microcap_producer_inputs.py',
                    '--root',producer,'--protected-root',consumer,'--state',state,'--pool',Path(pool).resolve(),
                    '--bundle',downloaded,'--sha256',warm['sha256'],'--not-after-date',target])
                if not isinstance(receipt,dict):raise ValueError('Producer import did not return its command evidence')
                report=json.loads(Path(receipt['stdout']).read_text(encoding='utf-8').strip().splitlines()[-1])
                if (report.get('status') not in ('producer_source_inputs_imported','skipped_same_verified_producer_inputs','skipped_newer_producer_baseline','skipped_source_covered_by_formal_baseline')
                        or report.get('source_target')!=warm['target'] or report.get('bundle_sha256')!=warm['sha256']
                        or report.get('issuer_count')!=300 or report.get('source_preparation_only') is not True
                        or report.get('production_pointers_changed') is not False or report.get('native_consumer_gate_required') is not True
                        or report.get('final_strategy_delivery') is not False or report.get('email_sent') is not False or report.get('orders_placed') is not False):
                    raise ValueError('Producer import result differs from the verified local source package')
                raw=encode(report);name='receipts/local-source-import-'+sha(raw)+'.json';save_once(out/name,raw)
                warm=dict(warm,producer_import=report,import_receipt=dict(path=name,sha256=sha(raw)))
                if sha(downloaded.read_bytes())!=warm['sha256']:raise ValueError('Local warm source package changed after verified import')
                warm_files.update({name:sha(raw),'local-source-warm.zip':warm['sha256']})
                for path in (Path(receipt['stdout']).resolve(),Path(receipt['process']).resolve()):
                    if not path.is_relative_to(out):raise ValueError('Producer import command evidence escaped preparation')
                    warm_files[path.relative_to(out).as_posix()]=sha(path.read_bytes())
        # Warming stocks alone never proves notice freshness. Only a read back
        # of the sealed same-session result permits skipping old notice setup.
        if reused is not None:
            warm_files.update(reused)
        else:
            warm_files.update(warm_notice_prefix())
            warm_files.update(select_notice_forward_checkpoint())
        if workspace is not None and reused is None:
            name='receipts/dec10-sealed-stock-inputs.json'
            marker=out/name
            with ExitStack() as locks:
                for lock in ('writer.lock','worker-slot-0.lock','worker-slot-1.lock','price-worker.lock'):
                    locks.enter_context(writer_lock(state/lock))
                if not marker.exists():
                    if (state/'runs'/target/'worker-context.json').exists():
                        raise ValueError('Refuse to warm old public stock objects over a native worker context')
                    proof=warm_dec10_sources('hydrate',dec10_source_archive,workspace,run)
                    save_once(marker,encode(proof))
                raw=marker.read_bytes()
                validate_dec10_source_report(json.loads(raw),'hydrate')
                warm_files[name]=sha(raw)
                share_state=json.loads(bound(producer,'.microcap_index_cache/share_sources/605177.json').read_bytes())
                if target==DEC10_NEXT_SESSION and share_state.get('query_end')==target:
                    require_dec10_capital_observation(producer,target,run)
                else:
                    warm_files.update(install_dec10_capital_observation(producer,out,run))
                if dec11_source_archive is not None:
                    warm_files.update(warm_dec11_sources(dec11_source_archive,workspace,out,run))
                if dec11_notice_archive is not None:
                    from microcap_dec11_sealed_stock_inputs import admit_notice_generation
                    resume_notice_generation,notice=admit_notice_generation(dec11_notice_archive,producer)
                    name='receipts/dec11-reviewed-notice-source.json'
                    raw=encode(notice)
                    save_once(out/name,raw)
                    warm_files[name]=sha(raw)
        resume = ['--resume-notice-generation',Path(resume_notice_generation).resolve()] if resume_notice_generation else []
        if reused is None:
            run('maintain',[sys.executable,'-B',SCRIPTS/'refresh_microcap_notice_retry.py','scoped-maintain',
                            SCRIPTS/'maintain_microcap_local.py','run',*common,*resume])
        directory = state/'runs'/target
        if not completed(directory,producer,target):
            raise ValueError('Native source maintenance has no complete verified receipt')
        if workspace is not None:
            proof=require_dec10_capital_observation(producer,target,run)
            if proof is not None:
                raw=encode(proof)
                save_once(out/DEC11_CAPITAL_RECEIPT,raw)
                warm_files[DEC11_CAPITAL_RECEIPT]=sha(raw)
        result = json.loads((directory/'result.json').read_bytes())
        if result['symbols'] != symbols or result['scope_sha256'] != scope_sha:
            raise ValueError('Source maintenance escaped the verified 300-stock roster')
        bundle = out/'sources.zip'
        if not bundle.exists():
            run('export',[sys.executable,'-B',SCRIPTS/'microcap_scoped_inputs.py','export','--root',producer,
                          '--protected-root',consumer,'--state-root',state,'--date',target,'--bundle',bundle])
        manifest, _, bundle_sha = read_bundle(bundle,target)
        if manifest['target'] != target or manifest['symbols'] != symbols or manifest['producer_context'] != result['context']:
            raise ValueError('Preserved source ZIP belongs to another run/roster')
        if hashes(producer,manifest['files']) != manifest['files']:
            raise ValueError('Source ZIP differs from current complete native source bytes')
        run('stage',[sys.executable,'-B',SCRIPTS/'microcap_scoped_inputs.py','import','--root',consumer,
                     '--date',target,'--bundle',bundle,'--sha256',bundle_sha])
        metadata_raw = (directory/'metadata.json').read_bytes()
        metadata = out/'receipts'/('metadata-'+sha(metadata_raw)+'.json')
        save_once(metadata,metadata_raw)
        config = dict(schema='microcap_native_scoped_consumer_v1',source_root=str(producer),
                      bundle=str(bundle),bundle_sha256=bundle_sha,producer_metadata_receipt=str(metadata),
                      producer_metadata_receipt_sha256=sha(metadata_raw),boundary_snapshots=boundaries)
        config_path = out/'consumer-config.json'
        save_once(config_path,encode(config))
        files = {p.relative_to(out).as_posix():sha(p.read_bytes()) for p in [bundle,metadata,config_path]}
        files.update(warm_files)
        for spec in boundaries.values():
            files.update({spec['directory']+'/'+name:digest for name,digest in spec['files'].items()})
        value = dict(schema='microcap_scoped_rebalance_prepared_v1',status='prepared_sources_only',target=target,
                     consumer_root=str(consumer),producer_root=str(producer),consumer_sha=consumer_sha,
                     scope_sha256=scope_sha,issuer_count=300,consumer_config='consumer-config.json',files=files,
                     local_source_warm=warm,
                     original_preflight=native,formal_release_verified=False,email_sent=False,orders_placed=False)
        if recovery_plan is not None:
            value['recovery_plan_sha256']=sha(Path(recovery_plan).read_bytes())
        register_consumer_config(consumer,target,manifest,bundle_sha,encode(config))
        save_once(saved,encode(value))
        return value


def deliver(*, consumer, target, consumer_sha, prepared, current_checkpoint, out, recovery_plan=None,
            resume_state=None, handoff_only=False, pack_only=False, exact_dec11_prefix_review=False, run=None):
    if handoff_only and pack_only:
        raise ValueError('Choose one scoped recovery delivery phase')
    if (handoff_only or pack_only) and recovery_plan is None:
        raise ValueError('Split delivery requires a dated recovery plan')
    consumer, out = Path(consumer).resolve(), Path(out).resolve()
    if recovery_plan is None and out.exists() and any(out.iterdir()):
        raise ValueError('Delivery output must be new; prior evidence is preserved')
    if out == consumer or out.is_relative_to(consumer) or consumer.is_relative_to(out):
        raise ValueError('Delivery evidence must be separate from the consumer')
    if consumer_sha==DEC10_CONSUMER and recovery_plan is not None:
        resume_state=dec10_resume_for_delivery(resume_state,target)
        if target==DEC10_NEXT_SESSION:
            require_dec10_plan(recovery_plan,target)
    if exact_dec11_prefix_review and not exact_dec11_checked_resume(resume_state, target, consumer_sha):
        raise ValueError('Exact Dec 11 prefix review requires the preserved checked whole-state transaction')
    out.mkdir(parents=True,exist_ok=True)
    run = run or Commands(out)
    with writer_lock(out/'runner.lock'):
        if resume_state is not None:
            admitted=admission_record(out,target)
            if admitted is None or admitted.get('manifest_sha256')!=sha(Path(resume_state).read_bytes()):
                raise ValueError('Delivery resume requires prior verified boundary/prepare admission of these exact originals')
            if exact_dec11_prefix_review and admitted.get('formal_archive_is_current_target') is not True:
                raise ValueError('Dec 11 prefix review needs the original checked native archive restored')
        schedule=preflight(consumer,target,consumer_sha,out,run,recovery_plan)
        preparation, config = validate_prepared(prepared,consumer,target,consumer_sha,admission_record(out,target))
        if consumer_sha==DEC10_CONSUMER and target==DEC10_NEXT_SESSION and DEC11_CAPITAL_RECEIPT not in preparation['files']:
            raise ValueError('Dec 11 delivery requires its own native 605177 capital and ancestry receipt')
        native = consumer/'scripts'
        run('verify-current',[sys.executable,'-B',native/'member_period_handoff.py','verify','--checkpoint',Path(current_checkpoint).resolve()])
        if recovery_plan is not None:
            return deliver_recovery(consumer=consumer,target=target,consumer_sha=consumer_sha,
                    preparation=preparation,config=config,current_checkpoint=current_checkpoint,
                    out=out,recovery_plan=recovery_plan,run=run,
                    handoff_only=handoff_only,pack_only=pack_only,exact_dec11_prefix_review=exact_dec11_prefix_review)
        refreshed=run('refresh',[sys.executable,'-B',native/'top100_delivery.py','refresh-all','--scoped-config',config])
        run('check',[sys.executable,'-B',native/'top100_delivery.py','check'])
        # Only both original formal gates can authorize exporting a new period.
        run('bootstrap-period',[sys.executable,'-B',native/'member_period_handoff.py','bootstrap','--root',consumer,'--out',out/'candidate'])
        logs=[refreshed[k] for k in ('stdout','stderr') if refreshed and k in refreshed]
        witness=build_precision_witness(consumer,Path(current_checkpoint).resolve(),out/'candidate/checkpoint.json',out/'precision-witness',logs)
        options=['--hedge-precision-witness',witness] if witness else []
        run('handoff',[sys.executable,'-B',native/'member_period_handoff.py','handoff','--current',Path(current_checkpoint).resolve(),
                       '--candidate',out/'candidate/checkpoint.json','--session',target,'--next-session',schedule['next_session'],*options,'--out',out/'handoff'])
        run('verify-handoff',[sys.executable,'-B',native/'member_period_handoff.py','verify','--checkpoint',out/'handoff/checkpoint.json'])
        value = dict(schema='microcap_scoped_rebalance_handoff_v1',status='native_formal_handoff_verified_not_published',
                     target=target,consumer_sha=consumer_sha,checkpoint=str(out/'handoff/checkpoint.json'),
                     checkpoint_sha256=sha((out/'handoff/checkpoint.json').read_bytes()),email_sent=False,orders_placed=False)
        save_once(out/'result.json',encode(value))
        return value


def deliver_recovery(*,consumer,target,consumer_sha,preparation,config,current_checkpoint,out,recovery_plan,run,
                     handoff_only=False,pack_only=False,exact_dec11_prefix_review=False):
    from microcap_scoped_stage_resume import StageResume, formal_objects, checkpoint_objects
    current_checkpoint=Path(current_checkpoint).resolve()
    current=json.loads(current_checkpoint.read_bytes())
    plan=json.loads(Path(recovery_plan).read_bytes())
    if (current.get('period_status','current')!='current'
            or current['as_of_date']>plan['parent_not_after_date']):
        raise ValueError('Recovery needs the confirmed parent before the first missing rebalance')
    checkpoint_objects(current_checkpoint)
    context=dict(schema='microcap_scoped_recovery_transaction_v1',target=target,consumer_sha=consumer_sha,
                 source_bundle_sha256=preparation['files'][preparation.get('bundle','sources.zip')],
                 scope_sha256=preparation['scope_sha256'],parent_checkpoint_sha256=sha(current_checkpoint.read_bytes()),
                 missing_rebalances=plan['required_rebalance_dates'],
                 input_object_bindings=dict(parent_checkpoint=sha(current_checkpoint.read_bytes()),
                     consumer_config=preparation['files'][preparation['consumer_config']]),
                 controller_sources={name:sha((SCRIPTS/name).read_bytes().replace(b'\r\n',b'\n')) for name in (
                     'run_microcap_scoped_rebalance.py','microcap_scoped_stage_resume.py',
                     'microcap_recovery_handoff.py','microcap_handoff_witness.py')})
    member_receipt=out/'member-result.json'
    if pack_only and (not member_receipt.is_file() or member_receipt.is_symlink()):
        raise ValueError('Pack-only requires the original completed scoped member handoff')

    def pack_only_run(label, argv):
        if label != 'pack-formal':
            raise ValueError('Pack-only requires the original successful scoped stage: '+label)
        return run(label, argv)

    stages=StageResume(out,consumer,context,pack_only_run if pack_only else run,
                       input_roles=dict(parent_checkpoint=current_checkpoint,consumer_config=config))
    native=consumer/'scripts'
    refreshed=stages.call('refresh',[sys.executable,'-B',native/'top100_delivery.py','refresh-all','--scoped-config',config],
                          lambda:formal_objects(consumer,target))
    stages.call('check',[sys.executable,'-B',native/'top100_delivery.py','check'],lambda:formal_objects(consumer,target))
    # Native pack creates its own archive manifest. Preserve the original
    # refresh/check manifest separately and bind both identities on resume.
    original_manifest=out/'formal-manifest-original.json'
    manifest_bytes=(consumer/'outputs/top100_delivery_manifest.json').read_bytes()
    if pack_only:
        if not original_manifest.is_file() or original_manifest.is_symlink() or original_manifest.read_bytes()!=manifest_bytes:
            raise ValueError('Pack-only requires the original unchanged native delivery manifest')
    else:
        save_once(original_manifest,manifest_bytes)
    formal_archive=out/'formal-state.zip'

    def pack_formal():
        stages.call('pack-formal',[sys.executable,'-B',native/'top100_cloud_delivery.py','pack',
                    '--root',consumer,'--v23-root',consumer,'--v25-root',consumer,
                    '--bundle',formal_archive,'--expected-date',target],[formal_archive,original_manifest])

    if not (handoff_only or pack_only):
        pack_formal()
    candidate=out/'candidate/checkpoint.json'
    stages.call('bootstrap-period',[sys.executable,'-B',SCRIPTS/'microcap_recovery_handoff.py','bootstrap',
                '--root',consumer,'--target',target,'--out',candidate.parent],lambda:checkpoint_objects(candidate))
    witness_directory=out/'precision-witness'
    if exact_dec11_prefix_review:
        witness = None
    elif pack_only:
        original_witness=witness_directory/'witness.json'
        if original_witness.is_symlink():
            raise ValueError('Pack-only requires the original precision witness file')
        witness=original_witness if original_witness.is_file() else None
    else:
        logs=[refreshed[k] for k in ('stdout','stderr')]
        witness=build_precision_witness(consumer,current_checkpoint,candidate,witness_directory,logs,allow_gap=True)
    if exact_dec11_prefix_review:
        options = ['--exact-dec11-prefix-review']
    else:
        options = ['--hedge-precision-witness',witness] if witness else []
    handoff=out/'handoff/checkpoint.json'
    stages.call('handoff',[sys.executable,'-B',SCRIPTS/'microcap_recovery_handoff.py','recover',
                '--root',consumer,'--current-checkpoint',current_checkpoint,'--candidate',candidate,
                '--target',target,'--out',handoff.parent,*options],lambda:checkpoint_objects(handoff))
    stages.call('verify-handoff',[sys.executable,'-B',native/'member_period_handoff.py','verify',
                '--checkpoint',handoff],lambda:checkpoint_objects(handoff))
    checkpoint_sha=sha(handoff.read_bytes())
    if handoff_only or pack_only:
        labels=('refresh','check','bootstrap-period','handoff','verify-handoff')
        member_value=dict(schema='microcap_scoped_member_handoff_v1',status='native_formal_member_handoff_verified_not_published',
                          target=target,consumer_sha=consumer_sha,checkpoint='handoff/checkpoint.json',
                          checkpoint_sha256=checkpoint_sha,recovery_rebalances=plan['required_rebalance_dates'],
                          paths_relative_to_result_directory=True,email_sent=False,orders_placed=False,
                          formal_manifest_sha256=sha(manifest_bytes),
                          stage_receipts={label:sha((out/'stage-receipts'/(label+'.json')).read_bytes()) for label in labels},
                          precision_witness_sha256=sha(witness.read_bytes()) if witness else None)
        if handoff_only:
            save_once(member_receipt,encode(member_value))
            return member_value
        if member_receipt.read_bytes()!=encode(member_value):
            raise ValueError('Pack-only member handoff differs from the original earned artifacts')
        pack_formal()

    value=dict(schema='microcap_scoped_rebalance_handoff_v1',status='native_formal_handoff_verified_not_published',
               target=target,consumer_sha=consumer_sha,checkpoint='handoff/checkpoint.json',checkpoint_sha256=checkpoint_sha,
               recovery_rebalances=plan['required_rebalance_dates'],formal_archive='formal-state.zip',paths_relative_to_result_directory=True,
               formal_archive_sha256=sha(formal_archive.read_bytes()),email_sent=False,orders_placed=False)
    save_once(out/'result.json',encode(value))
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('boundary','prepare','deliver','register'))
    parser.add_argument('--consumer',type=Path,required=True)
    parser.add_argument('--date',required=True)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--consumer-sha')
    parser.add_argument('--config',type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--dec10-source-archive',type=Path)
    parser.add_argument('--dec10-dispatch-key')
    parser.add_argument('--dec11-source-archive',type=Path)
    parser.add_argument('--dec11-notice-archive',type=Path)
    delivery_mode=parser.add_mutually_exclusive_group()
    delivery_mode.add_argument('--handoff-only',action='store_true',help='Earn the small member handoff without packing whole state')
    delivery_mode.add_argument('--pack-only',action='store_true',help='Pack an already earned dated member handoff')
    parser.add_argument('--exact-dec11-prefix-review',action='store_true',help='Use the checked Dec 11 history pair with its unchanged earned history')
    for name in ('producer','state','pool','prepared','current-checkpoint','resume-notice-generation','warm-source-config','warm-notice-prefix-config','recovery-plan','resume-state','delivery-out'):
        parser.add_argument('--'+name,type=Path)
    args=parser.parse_args()
    if (args.handoff_only or args.pack_only or args.exact_dec11_prefix_review) and (args.action!='deliver' or args.recovery_plan is None):
        parser.error('The split delivery and exact Dec 11 review require dated delivery with --recovery-plan')
    if args.action not in ('boundary','prepare') and (args.dec10_source_archive is not None or args.dec10_dispatch_key is not None):
        parser.error('Dec 10 source-only arguments belong to boundary or prepare')
    if (args.dec11_source_archive is not None or args.dec11_notice_archive is not None) and args.action!='prepare':
        parser.error('Dec 11 source-only archive belongs to prepare')
    if args.action=='register':
        if args.config is None or not args.sha256:parser.error('register requires --config --sha256')
        print(json.dumps(register_staged(args.consumer,args.date,args.config,args.sha256)))
        return
    if args.out is None or not args.consumer_sha:parser.error(args.action+' requires --out --consumer-sha')
    common=dict(consumer=args.consumer,target=args.date,consumer_sha=args.consumer_sha,out=args.out,recovery_plan=args.recovery_plan)
    dec10=dict(dec10_source_archive=args.dec10_source_archive,dec10_dispatch_key=args.dec10_dispatch_key)
    if args.action=='boundary':
        result=boundary(**common,resume_state=args.resume_state,producer=args.producer,state=args.state,delivery_out=args.delivery_out,**dec10)
    elif args.action=='prepare':
        if any(getattr(args,n) is None for n in ('producer','state','pool')):parser.error('prepare requires --producer --state --pool')
        result=prepare(**common,producer=args.producer,state=args.state,pool=args.pool,resume_notice_generation=args.resume_notice_generation,
            warm_source_config=args.warm_source_config,warm_notice_prefix_config=args.warm_notice_prefix_config,resume_state=args.resume_state,
            dec11_source_archive=args.dec11_source_archive,dec11_notice_archive=args.dec11_notice_archive,**dec10)
    else:
        if args.prepared is None or args.current_checkpoint is None:parser.error('deliver requires --prepared --current-checkpoint')
        result=deliver(**common,prepared=args.prepared,current_checkpoint=args.current_checkpoint,resume_state=args.resume_state,
                       handoff_only=args.handoff_only,pack_only=args.pack_only,
                       exact_dec11_prefix_review=args.exact_dec11_prefix_review)
    print(json.dumps(result))


if __name__=='__main__':main()
