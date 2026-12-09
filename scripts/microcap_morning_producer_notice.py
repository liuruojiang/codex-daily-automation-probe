"""Bind a producer's notice state to its stock bundle and an accepted whole archive."""
from __future__ import annotations

import argparse
from datetime import date
from hashlib import file_digest
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from maintain_microcap_local import bound
from microcap_local_due import completed
from prepare_microcap_local import atomic, encode, sha, writer_lock


SCHEMA = 'microcap_morning_producer_notice_v1'
WHOLE_MANIFEST = 'top100_realtime_state_manifest.json'
MAX_MANIFEST_BYTES = 128 * 2**20


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def checked_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('Invalid original artifact SHA-256')
    return value


def notice_snapshot(root, target):
    from scripts.st_history_scope import resolve_archive_reference, source_closure
    from scripts.st_notice_refresh import FRESHNESS, freshness_source_files

    files = source_closure(root)
    fresh = freshness_source_files(root)
    proof = json.loads(bound(root, FRESHNESS).read_bytes())
    if not files or not fresh or proof['target'] != target:
        raise ValueError('Producer notice proof differs from the original completed session')
    if any(files[name] != fresh[name] for name in files.keys() & fresh.keys()):
        raise ValueError('Conflicting descriptors for an original notice object')
    files.update(fresh)
    return list(resolve_archive_reference(root)), files


def archive_manifest(archive, name):
    members = [item for item in archive.infolist() if item.filename == name]
    if len(members) != 1 or not 0 < members[0].file_size <= MAX_MANIFEST_BYTES:
        raise ValueError('Archive has no unique bounded original manifest')
    raw = archive.read(members[0])
    return json.loads(raw), sha(raw)


def stock_identity(bundle, target, result):
    with ZipFile(bundle) as archive:
        manifest, _ = archive_manifest(archive, 'manifest.json')
    if (manifest['schema'] != 'microcap_scoped_source_inputs_v1'
            or manifest['target'] != target or manifest['producer_context'] != result['context']
            or manifest['symbols'] != result['symbols'] or manifest['scope_sha256'] != result['scope_sha256']):
        raise ValueError('Stock bundle differs from the original completed source run')
    return digest(bundle)


def whole_coverage(bundle, expected_sha, objects):
    if digest(bundle) != checked_digest(expected_sha):
        raise ValueError('Whole archive differs from the exact accepted asset')
    with ZipFile(bundle) as archive:
        value, manifest_sha = archive_manifest(archive, WHOLE_MANIFEST)
        rows = value['files']
        manifests = {entry['path']: entry for entry in rows}
        if len(rows) != len(manifests):
            raise ValueError('Whole archive has ambiguous declared paths')
        entries = [item for item in archive.infolist() if item.filename in objects]
        if (len(entries) != len(objects) or len({entry.filename for entry in entries}) != len(objects)
                or any(manifests.get(entry.filename, {}).get('sha256') != objects[entry.filename]
                       or manifests[entry.filename]['bytes'] != entry.file_size for entry in entries)):
            raise ValueError('The accepted whole archive lacks the exact producer notice closure')
    return manifest_sha


def closure_hash(objects):
    return sha(encode(dict(sorted(objects.items()))))


def bind(root, state, target, stock_bundle, whole_bundle, whole_sha):
    if not root.is_relative_to(state):
        raise ValueError('Producer is outside the dedicated source state')
    run = state / 'runs' / target
    with writer_lock(state / 'writer.lock'):
        if not completed(run, root, target):
            raise ValueError('Producer checkpoint requires all 903 native source stages')
        raw = (run / 'result.json').read_bytes()
        result = json.loads(raw)
        authority, objects = notice_snapshot(root, target)
        stock_sha = stock_identity(stock_bundle, target, result)
        manifest_sha = whole_coverage(whole_bundle, whole_sha, objects)
    return dict(schema=SCHEMA, status='bound_exact_originals', target=target,
                producer_runtime=result['context']['runtime_sha'],
                scope_sha256=result['scope_sha256'], source_result_sha256=sha(raw),
                source_bundle_sha256=stock_sha, whole_bundle_sha256=whole_sha,
                whole_manifest_sha256=manifest_sha, notice_authority=authority,
                notice_objects=len(objects), notice_closure_sha256=closure_hash(objects))


def bind_approved_pair(root, target, stock_bundle, stock_pin, whole_bundle, whole_sha):
    from microcap_scoped_inputs import read_bundle

    manifest, _, stock_sha = read_bundle(stock_bundle, target, stock_pin['sha256'])
    context = manifest['producer_context']
    if (manifest['target'] != target or stock_pin['target'] != target
            or manifest['runtime_sha'] != stock_pin['runtime_sha']
            or context['runtime_sha'] != stock_pin['runtime_sha']
            or manifest['producer_commit'] != stock_pin['producer_commit']
            or manifest['scope_sha256'] != context['scope_sha256']):
        raise ValueError('Approved stock archive identity differs from its formal pointer')
    authority, objects = notice_snapshot(root, target)
    manifest_sha = whole_coverage(whole_bundle, whole_sha, objects)
    with ZipFile(stock_bundle) as archive:
        _, stock_manifest_sha = archive_manifest(archive, 'manifest.json')
    return dict(schema=SCHEMA, status='bound_exact_approved_pair', target=target,
                producer_runtime=manifest['runtime_sha'], scope_sha256=manifest['scope_sha256'],
                stock_manifest_sha256=stock_manifest_sha, source_bundle_sha256=stock_sha,
                whole_bundle_sha256=whole_sha, whole_manifest_sha256=manifest_sha,
                notice_authority=authority, notice_objects=len(objects),
                notice_closure_sha256=closure_hash(objects))


def verify(root, target, binding_file, binding_sha, stock_sha, whole_sha):
    raw = Path(binding_file).read_bytes()
    if sha(raw) != checked_digest(binding_sha):
        raise ValueError('Producer notice binding SHA-256 differs')
    value = json.loads(raw)
    if (value['schema'] != SCHEMA or value['status'] not in ('bound_exact_originals', 'bound_exact_approved_pair')
            or value['target'] != target or value['source_bundle_sha256'] != checked_digest(stock_sha)
            or value['whole_bundle_sha256'] != checked_digest(whole_sha)):
        raise ValueError('Producer notice binding refers to a different date or original asset')
    authority, objects = notice_snapshot(root, target)
    if (authority != value['notice_authority'] or len(objects) != value['notice_objects']
            or closure_hash(objects) != value['notice_closure_sha256']):
        raise ValueError('Native receiver found a different producer notice closure')
    return dict(value, status='verified_producer_notice', binding_sha256=binding_sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('bind', 'verify'))
    parser.add_argument('--native-root', type=Path, required=True)
    parser.add_argument('--date', required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--stock-bundle', type=Path)
    parser.add_argument('--stock-sha256')
    parser.add_argument('--whole-bundle', type=Path)
    parser.add_argument('--whole-sha256', required=True)
    parser.add_argument('--binding', type=Path)
    parser.add_argument('--binding-sha256')
    args = parser.parse_args()
    root = args.native_root.resolve()
    if date.fromisoformat(args.date).isoformat() != args.date or args.out.exists():
        parser.error('An exact trading date and a new evidence path are required')
    sys.path.insert(0, str(root))
    if args.action == 'bind':
        if args.state is None or args.stock_bundle is None or args.whole_bundle is None:
            parser.error('bind requires --state, --stock-bundle and --whole-bundle')
        value = bind(root, args.state.resolve(), args.date, args.stock_bundle, args.whole_bundle,
                     args.whole_sha256)
    else:
        if args.binding is None or not args.binding_sha256 or not args.stock_sha256:
            parser.error('verify requires --binding, --binding-sha256 and --stock-sha256')
        value = verify(root, args.date, args.binding, args.binding_sha256, args.stock_sha256, args.whole_sha256)
    atomic(args.out, encode(value))
    print(json.dumps(value))


if __name__ == '__main__':
    main()
