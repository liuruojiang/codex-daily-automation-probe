"""Rebuild the Dec 11 small handoff from its certified, unchanged formal archive."""

import argparse
import csv
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import microcap_dec11_packed_nav as packed
from microcap_recovery_handoff import ROLES, build
from microcap_scoped_whole_recovery import api_json, stream_download
from prepare_microcap_local import atomic, encode, sha
from restore_microcap_rebalance_recovery import relative, sha_file
from restore_microcap_verified_state import api_request


CERT_RUN = 48814077105
CERT_ARTIFACT = 16544130032
CERT_HEAD = '77576deff7d9e93e094f72d4c86b689b65ab0885'
CERT_SHA = '49297bcd8410609f4afec7256d8760e1660a771be72456adcce689f771ed2fa6'
CERT_BYTES = 2090147
PARENT_ARTIFACT = 16262010081
PARENT_SHA = 'cd4250b5b90386f6569ebb14ac2c6ca904ef69ed05190238c0e30ec4af9404ab'
FORMAL = 'outputs/top100_delivery_manifest.json'
SOURCE_CACHE = 'scoped-source-state/runtime/.microcap_index_cache/'
STAGES = ('refresh', 'check', 'pack-formal', 'bootstrap-period')
FORMAL_FIELDS = ('ok', 'status', 'scope', 'expected_date', 'release_sha', 'inputs', 'artifacts', 'streams')


def certified_archive(path, token):
    base = f'https://api.github.com/repos/{packed.REPOSITORY}/actions'
    run = api_json(f'{base}/runs/{CERT_RUN}', token)
    artifact = api_json(f'{base}/artifacts/{CERT_ARTIFACT}', token)
    url = f'{base}/artifacts/{CERT_ARTIFACT}/zip'
    if (run['id'] != CERT_RUN or run['head_sha'] != CERT_HEAD or run['head_branch'] != 'main'
            or run['path'] != packed.WORKFLOW or run['status'] != 'completed' or run['conclusion'] != 'success'
            or artifact['id'] != CERT_ARTIFACT or artifact['name'] != 'a-share-microcap-certified-nav'
            or artifact['expired'] is not False or artifact['archive_download_url'] != url
            or artifact['digest'] != f'sha256:{CERT_SHA}' or artifact['size_in_bytes'] != CERT_BYTES
            or artifact['workflow_run']['id'] != CERT_RUN or artifact['workflow_run']['head_sha'] != CERT_HEAD):
        raise ValueError('The independently certified Dec 11 archive artifact changed')
    stream_download(api_request(url, token), path, expected_sha=CERT_SHA, expected_bytes=CERT_BYTES)
    with zipfile.ZipFile(path) as certificate:
        restored = json.loads(certificate.read('scoped-restore.json'))
        accepted = json.loads(certificate.read('scoped-archive-acceptance.json'))
        manifest = certificate.read('top100_delivery_manifest.json')
    if (restored['status'] != 'scoped_whole_restore_verified' or restored['seed_date'] != packed.DATE
            or restored['restored'] is not True or restored['runtime_sha'] != packed.CONSUMER
            or restored['artifact_id'] != packed.ARTIFACT_ID or restored['bundle_sha256'] != packed.ARCHIVE_SHA
            or restored['seal_manifest_sha256'] != packed.MANIFEST_SHA
            or restored['native_restore']['installed_file_readback']['verified_count'] != 234530
            or restored['source_manifest_sha256'] != sha(manifest) or accepted['ok'] is not True
            or accepted['archive_date'] != packed.DATE or accepted['reader_runtime'] != packed.CONSUMER
            or accepted['scope'] != 'whole_workspace_archive_recovery_acceptance'):
        raise ValueError('Dec 11 archive certificate does not bind the original native restore')
    return manifest


def root_file(root, name):
    target = root.joinpath(*relative(name).parts)
    if target.resolve() != target:
        raise ValueError('Unexpected recovery file alias: ' + name)
    return target


def continue_handoff(consumer, manifest, parent, parent_receipt, output, token):
    consumer, manifest, parent, output = (p.resolve() for p in (consumer, manifest, parent, output))
    raw = manifest.read_bytes()
    sealed = json.loads(raw)
    receipt = json.loads(parent_receipt.read_bytes())
    if (sha(raw) != packed.MANIFEST_SHA
            or subprocess.check_output(['git', '-C', str(consumer), 'rev-parse', 'HEAD'], text=True).strip() != packed.CONSUMER
            or receipt['artifact_id'] != PARENT_ARTIFACT or sha_file(parent) != PARENT_SHA):
        raise ValueError('Dec 11 sealed archive, strategy checkout or original E1 parent differs')
    saved = manifest.parent

    def original(name):
        data = root_file(saved, name).read_bytes()
        if sha(data) != sealed['files'][name]:
            raise ValueError('Original checked object differs: ' + name)
        return data

    for stage in STAGES:
        proof = json.loads(original(f'scoped-delivery/stage-receipts/{stage}.json'))
        if proof['exit_code'] != 0 or proof['context_sha256'] != packed.CONTEXT_SHA:
            raise ValueError('Original native stage was not complete: ' + stage)
    output.mkdir(parents=True, exist_ok=False)
    certified = certified_archive(output / 'dec11-archive-certificate.zip', token)
    manifest_raw = original('scoped-delivery/formal-manifest-original.json')
    formal, packed_formal = json.loads(manifest_raw), json.loads(certified)
    if any(formal[key] != packed_formal[key] for key in FORMAL_FIELDS):
        raise ValueError('Certified archive and original checked manifest differ')
    candidate_dir = output / 'candidate'
    candidate_dir.mkdir()
    prefix = 'scoped-delivery/candidate/'
    raw_candidate = original(prefix + 'checkpoint.json')
    candidate = json.loads(raw_candidate)
    atomic(candidate_dir / 'checkpoint.json', raw_candidate)
    for role in ROLES:
        name = candidate[role]['path']
        atomic(root_file(candidate_dir, name), original(prefix + name))
    period = json.loads(root_file(candidate_dir, candidate['period']['path']).read_bytes())
    freshness = json.loads(original(SOURCE_CACHE + 'st_notice_sources/freshness.json'))
    risk_rows = csv.DictReader(io.StringIO(original(SOURCE_CACHE + 'current_st.csv').decode('utf-8-sig')))
    risk_codes = {row['code'] for row in risk_rows}
    if freshness['target'] != packed.DATE or len(risk_codes) != 194:
        raise ValueError('Dec 11 original dated ST risk evidence differs')
    for role in ('effective_members', 'target_members'):
        symbols = {row['symbol'] for row in period[role]}
        if len(symbols) != 100 or len(period[role]) != 100 or symbols & risk_codes:
            raise ValueError('Dec 11 original 100-member roster failed the dated ST exclusion')
    period_files = period['source_files']
    source = root_file(saved, packed.ARCHIVE_PATH)
    if source.stat().st_size != packed.ARCHIVE_BYTES or sha_file(source) != packed.ARCHIVE_SHA:
        raise ValueError('Certified native archive bytes changed before member readback')
    files = {**formal['inputs'], **formal['artifacts'], **period_files}
    with zipfile.ZipFile(source) as archive:
        archived = set(archive.namelist())
        if archive.read(FORMAL) != certified:
            raise ValueError('Packed native manifest differs from the independent cloud readback')
        for name, digest in files.items():
            path = root_file(consumer, name)
            install = name in archived or not path.is_file()
            if name in archived:
                data = archive.read(name)
            elif install:
                data = subprocess.check_output(['git', '-C', str(consumer), 'show', f'{packed.CONSUMER}:{name}'])
            else:
                data = path.read_bytes()
            checks = {sha(data)}
            if name not in period_files and not name.startswith('data/st_notice_evidence/'):
                checks.add(sha(data.replace(b'\r\n', b'\n')))
            if digest not in checks:
                raise ValueError('Dated native member input differs: ' + name)
            if install:
                atomic(path, data)
    atomic(root_file(consumer, FORMAL), manifest_raw)
    result = build(consumer, parent, candidate_dir / 'checkpoint.json', packed.DATE,
                   output / 'handoff', exact_dec11_prefix_review=True)
    shutil.copyfile(source, output / 'formal-state.zip')
    if sha_file(output / 'formal-state.zip') != packed.ARCHIVE_SHA:
        raise ValueError('Publishable native archive differs from the independently certified archive')
    atomic(output / 'sealed-member-continuation.json', encode(dict(
        status='native_member_handoff_verified_pending_independent_e1', date=packed.DATE,
        strategy_sha=packed.CONSUMER, checkpoint_sha256=sha_file(output / 'handoff/checkpoint.json'),
        recovery_checkpoint_date=result['as_of_date'], source_seal_artifact_id=packed.ARTIFACT_ID,
        certified_nav_run_id=CERT_RUN, certified_nav_artifact_id=CERT_ARTIFACT,
        formal_archive_sha256=packed.ARCHIVE_SHA, original_successful_stages=list(STAGES),
        current_risk_codes=len(risk_codes), current_risk_overlap=0)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('consumer', 'manifest', 'parent', 'parent-receipt', 'output'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    continue_handoff(args.consumer, args.manifest, args.parent, args.parent_receipt, args.output,
                     os.environ['GITHUB_TOKEN'])
