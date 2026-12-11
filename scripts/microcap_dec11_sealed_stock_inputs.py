"""Admit authenticated Dec 11 stock objects into the reviewed private producer."""
import argparse
from collections import Counter
from hashlib import file_digest, sha256
import json
from pathlib import Path
import subprocess
import zipfile

from maintain_microcap_local import validate_runtime
from microcap_dec10_recovery_contract import CONSUMER, PRODUCER, NEXT_SESSION, require_plan
from microcap_dec10_sealed_stage_inputs import MASTER, SHARE_SOURCES, STAGE_PATTERN, STOCK_PATHS, STOCK_PREFIX, hydrate
from prepare_microcap_local import atomic, encode
from restore_microcap_rebalance_recovery import relative, verify_manifest, verify_plan_binding

SOURCE_RUN = 48734215339
SOURCE_ARTIFACT = 16499771827
SOURCE_AUTOMATION = '4a5af420cd3beaa3cbffac3e0a5d407adee79984'
SOURCE_CONSUMER = 'ac8d7f4ec2748b09037d05889086deffda36f064'
SOURCE_PRODUCER = 'b842c091458f2f6faa16243046366f07028bc9a3'
ARCHIVE_SHA = '3615f7c973d0461a6d1c195a076924d6c6a8729ee3ed2f10bd50b6ab37ead35c'
MANIFEST_SHA = 'f7e7506e445890af07dc4257e5cef0ae9ccf2178d1411f62164c91b0ad3a6c3a'
SCOPE_SHA = 'b924d2b4e7507ebdda5640d9f0667164a86d975bf3c32e158e8594d08be0a74f'
MASTER_SHA = '82995456dc5744ceb3923f3d55a986c0a3eaf97434e76dfc0faf87429dc0e427'
RUN_PREFIX = f'scoped-source-state/runs/{NEXT_SESSION}/'
RECOVERY_CAPTURES = {
    '300995': 'ccdd7ba4091e8fe7149919df2b3f14efe720353d586a359fa1fc457a68a428ba',
    '301429': '895a24f366e991edff9b8b22d776033f00123126a23263bd916e367f3061dc2a',
}
RECOVERY_COLLECTION_SHA = 'd5a6c404c99741d46695577533490468b76dc28e05576b0d2941b75d65ba643a'
NOTICE_ARCHIVE_SHA = '92c092fcf043bab7b1320cf6974c5b2bab540dd24f96a7b2453462529ba84085'
NOTICE_DAYS = {'2026-12-08': 20, '2026-12-09': 19, '2026-12-10': 18, NEXT_SESSION: 13}


def read_original(archive, manifest, name, prefix):
    info = archive.getinfo(prefix + name)
    if info.is_dir() or info.file_size != manifest['sizes'][name]:
        raise ValueError('Dec 11 sealed object size differs: ' + name)
    raw = archive.read(info)
    if sha256(raw).hexdigest() != manifest['files'][name]:
        raise ValueError('Dec 11 sealed object digest differs: ' + name)
    return raw


def recovery_observations(archive, manifest, prefix):
    """Reuse original captured bytes for the two failed share validations."""
    recovered = {}

    def original(name, expected=None):
        archived = SHARE_SOURCES + relative(name).as_posix()
        digest = manifest['files'][archived]
        if expected is not None and digest != expected:
            raise ValueError('Dec 11 failed-stage observation digest differs: ' + archived)
        return archived.removeprefix(STOCK_PREFIX), digest, read_original(archive, manifest, archived, prefix)

    def add(name, expected=None):
        path, digest, raw = original(name, expected)
        recovered[path] = digest
        return raw

    for symbol, identity in RECOVERY_CAPTURES.items():
        directory = f'providers/dual_source_dated_window_v1/{symbol}/{identity}/'
        for purpose in ('bounded_1', 'dated_window', 'unfiltered_1'):
            for extension in ('.raw', '.receipt.json'):
                add(directory + purpose + extension)
    directory = f"providers/dual_source_dated_window_v1/301429/{RECOVERY_CAPTURES['301429']}/"
    collection = json.loads(original(directory + 'collection.json', RECOVERY_COLLECTION_SHA)[2])
    if (collection.get('symbol'), collection.get('previous_day'), collection.get('query_end')) != (
        '301429', '2026-12-08', NEXT_SESSION,
    ):
        raise ValueError('Dec 11 original failed 301429 collection differs')
    for purpose in ('sina', 'later_structure_AN202611091831558999'):
        for extension in ('.raw', '.receipt.json'):
            add(directory + purpose + extension)
    for kind in ('tencent_quote', 'sina_quote'):
        entry = collection['files'][kind]['attempt_budget']
        path = relative(entry['path']).as_posix()
        folder = path.rsplit('/', 1)[0] + '/'
        if not path.startswith(f'quote_failover/backup/{NEXT_SESSION}/{kind}-') or not path.endswith('/success.json'):
            raise ValueError('Dec 11 original backup quote escaped its expected scope')
        budget = json.loads(add(path, entry['sha256']))
        if (budget.get('target'), budget.get('purpose')) != (NEXT_SESSION, kind):
            raise ValueError('Dec 11 original backup quote budget differs')
        for path, digest in budget['files'].items():
            if not relative(path).as_posix().startswith(folder):
                raise ValueError('Dec 11 original backup quote object escaped its budget')
            add(path, digest)
    failure = collection['quote_primary_failure']
    if failure['path'] != f'quote_failover/301429/{NEXT_SESSION}/primary_failure.json':
        raise ValueError('Dec 11 original primary quote identity differs')
    primary = json.loads(add(failure['path'], failure['sha256']))['original_failure']
    if primary['path'] != f'quote_failover/001260/{NEXT_SESSION}/primary_failure.json':
        raise ValueError('Dec 11 original shared quote outage identity differs')
    outage = json.loads(add(primary['path'], primary['sha256']))
    if (outage['symbol'], outage['target']) != ('001260', NEXT_SESSION):
        raise ValueError('Dec 11 original shared quote outage belongs to another session')
    for attempt in outage['attempts']:
        for reference in attempt.values():
            if not relative(reference['path']).as_posix().startswith(outage['observation_directory'] + '/'):
                raise ValueError('Dec 11 original primary quote attempt escaped its capture')
            add(reference['path'], reference['sha256'])
    if len(recovered) != 28:
        raise ValueError('Dec 11 failed-stage raw observation inventory differs')
    return recovered


def inspect(archive, *, prefix=''):
    raw = archive.read(prefix + 'scoped-recovery-manifest.json')
    if sha256(raw).hexdigest() != MANIFEST_SHA:
        raise ValueError('Dec 11 original state manifest digest differs')
    manifest = verify_manifest(json.loads(raw), SOURCE_CONSUMER, SOURCE_PRODUCER, NEXT_SESSION)
    if (manifest['target'] != NEXT_SESSION or manifest['source_run_id'] != SOURCE_RUN
            or manifest['source_run_attempt'] != 1 or manifest['producer_commit'] != SOURCE_AUTOMATION
            or manifest['phase'] != 'state' or manifest['required_rebalance_dates'] != ['2026-12-10']
            or manifest['formal_state_archive'] is not None):
        raise ValueError('Dec 11 original source transaction differs')
    verify_plan_binding(manifest, read_original(archive, manifest, 'scoped-recovery-plan.json', prefix))
    result = json.loads(read_original(archive, manifest, RUN_PREFIX + 'result.json', prefix))
    context = result['context']
    if (context['target'], context['runtime_sha'], context['scope_sha256'], context['master_sha256']) != (
        NEXT_SESSION, SOURCE_PRODUCER, SCOPE_SHA, MASTER_SHA,
    ):
        raise ValueError('Dec 11 original roster, master or producer differs')
    stage_counts = Counter()
    objects, stages, excluded = {}, {}, {}
    for name, digest in manifest['files'].items():
        if not name.startswith(RUN_PREFIX):
            continue
        match = STAGE_PATTERN.fullmatch(name.removeprefix(RUN_PREFIX))
        if match is None:
            continue
        symbol, stage = match.groups()
        key = f'{symbol}-{stage}'
        receipt = json.loads(read_original(archive, manifest, name, prefix))
        status = receipt.get('status')
        if receipt.get('key') != key or receipt.get('context') != context or status not in ('complete','failed'):
            raise ValueError('Dec 11 original stage identity differs: ' + key)
        stage_counts[(stage,status)] += 1
        if status != 'complete' or key == '605177-share':
            excluded[key] = dict(path=name,sha256=digest,status=status)
            continue
        inputs = receipt['files']
        for obj, expected in inputs.items():
            relative(obj)
            if obj != MASTER and not obj.startswith(STOCK_PATHS):
                raise ValueError('Dec 11 completed stage escapes its stock source role: ' + obj)
            if manifest['files'].get(STOCK_PREFIX+obj) != expected or objects.setdefault(obj,expected)!=expected:
                raise ValueError('Dec 11 stage and sealed stock object differ: ' + obj)
        stages[key] = dict(path=name,sha256=digest,objects=sorted(inputs))
    if (stage_counts != {('price','complete'):300,('ratio','complete'):300,
                         ('share','complete'):298,('share','failed'):2}
            or set(excluded) != {'300995-share','301429-share','605177-share'}
            or len(stages)!=897 or len(objects)!=77821 or len(result.get('symbols',[]))!=300
            or len(set(result['symbols']))!=300
            or {key.split('-')[0] for key in set(stages)|set(excluded)}!=set(result['symbols'])):
        raise ValueError('Dec 11 original 300-stock stage closure differs')
    return manifest,dict(schema='microcap_dec11_sealed_stock_inputs_v1',target=NEXT_SESSION,source_run=SOURCE_RUN,
        source_artifact=SOURCE_ARTIFACT,archive_sha256=ARCHIVE_SHA,original_manifest_sha256=MANIFEST_SHA,
        original_consumer_sha=SOURCE_CONSUMER,original_producer_sha=SOURCE_PRODUCER,
        consumer_sha=CONSUMER,producer_sha=PRODUCER,scope_sha256=SCOPE_SHA,master_sha256=MASTER_SHA,
        stages=stages,objects=objects,excluded=excluded,
        recovered_observations=recovery_observations(archive,manifest,prefix),requires_native_readback=True,
        old_stage_state_or_production_metadata_installed=False,formal_delivery=False)


def admitted_receipt(archive_path, workspace):
    workspace = Path(workspace).resolve()
    prepare = workspace/'scoped-prepare'
    producer = workspace/'scoped-source-state/runtime'
    consumer = workspace/'scoped-consumer'
    require_plan(workspace/'scoped-recovery-plan.json',NEXT_SESSION)
    reader = subprocess.check_output(['git','-C',str(consumer),'rev-parse','HEAD'],encoding='utf-8').strip()
    if reader != CONSUMER or validate_runtime(producer,consumer) != PRODUCER:
        raise ValueError('Dec 11 stock warm intake requires the exact reviewed consumer and producer')
    receipt_path = prepare/'receipts/dec11-sealed-stock-admission.json'
    with Path(archive_path).open('rb') as handle:
        if file_digest(handle,'sha256').hexdigest()!=ARCHIVE_SHA:
            raise ValueError('Dec 11 original state ZIP digest differs')
        with zipfile.ZipFile(handle) as archive:
            manifest, report=inspect(archive)
            bootstrap=json.loads((producer.parent/'bootstrap.json').read_bytes())
            roster={key.split('-')[0] for key in set(report['stages'])|set(report['excluded'])}
            if (bootstrap.get('status')!='complete' or bootstrap.get('runtime_sha')!=PRODUCER
                    or Path(bootstrap.get('source_root','')).resolve()!=consumer
                    or set(bootstrap.get('symbols',[]))!=roster
                    or sha256((producer/MASTER).read_bytes()).hexdigest()!=MASTER_SHA):
                raise ValueError('Dec 11 stock warm intake needs the unchanged exact 300-stock bootstrap')
            raw=encode(report)
            if receipt_path.exists():
                if receipt_path.read_bytes()!=raw:
                    raise ValueError('Dec 11 source-only receipt already exists with another binding')
            else:
                active=producer.parent/'runs'/NEXT_SESSION/'worker-context.json'
                if active.exists():
                    raise ValueError('Dec 11 stock warm intake cannot overwrite a native worker context')
                inputs = dict(report['objects'])
                for name, digest in report['recovered_observations'].items():
                    if inputs.setdefault(name, digest) != digest:
                        raise ValueError('Dec 11 retained source observations disagree: ' + name)
                hydrate(archive,manifest,inputs,producer)
                atomic(receipt_path,raw)
    return dict(receipt=str(receipt_path),sha256=sha256(raw).hexdigest(),
                stages=len(report['stages']),objects=len(report['objects']),
                recovered_observations=len(report['recovered_observations']),requires_native_readback=True)


def admit_notice_generation(archive_path, producer):
    """Stage the reviewed public pages for the original notice validator."""
    producer = Path(producer).resolve()
    root = producer/'.microcap_index_cache/st_notice_sources'/f'refresh_dec11_reviewed_{NOTICE_ARCHIVE_SHA[:16]}'
    expected = {
        f'{day}/{name}'
        for day, count in NOTICE_DAYS.items()
        for name in ('manifest.json', *(
            f'page_{number:04}{suffix}'
            for number in range(1, count + 1) for suffix in ('.json', '.receipt.json')
        ))
    }
    with Path(archive_path).open('rb') as handle:
        if file_digest(handle, 'sha256').hexdigest() != NOTICE_ARCHIVE_SHA:
            raise ValueError('Dec 11 reviewed notice ZIP digest differs')
        with zipfile.ZipFile(handle) as archive:
            if len(archive.namelist()) != len(expected) or set(archive.namelist()) != expected:
                raise ValueError('Dec 11 reviewed notice inventory differs')
            files = {}
            for name in sorted(expected):
                target = root.joinpath(*relative(name).parts)
                if (not target.resolve().is_relative_to(producer)
                        or any(path.is_symlink() or getattr(path, 'is_junction', lambda: False)()
                               for path in (target, target.parent, root, root.parent, root.parent.parent))):
                    raise ValueError('Dec 11 reviewed notice path escapes the isolated producer')
                raw = archive.read(name)
                if target.exists():
                    if target.read_bytes() != raw:
                        raise ValueError('Existing notice generation contains different source bytes')
                else:
                    atomic(target, raw)
                files[name] = sha256(raw).hexdigest()
    return root, dict(target=NEXT_SESSION, archive_sha256=NOTICE_ARCHIVE_SHA,
                      files=files, requires_native_readback=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('--workspace',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(admitted_receipt(args.archive,args.workspace)))
