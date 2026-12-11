"""Keep actual checked consumer bytes before the larger delivery archive."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from microcap_scoped_stage_resume import formal_objects, receipt_context
from prepare_microcap_local import atomic, encode, sha
from restore_microcap_rebalance_recovery import relative


def checked_object(root, name):
    path = root.joinpath(*relative(name).parts)
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError('Checked consumer evidence escaped its original role: ' + name)
    return path.read_bytes()


def tracked_blobs(root, runtime):
    git = ['git', '-C', str(root)]
    if subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() != runtime:
        raise ValueError('Checked consumer Git runtime differs from its receipt')
    object_format = subprocess.check_output([*git, 'rev-parse', '--show-object-format'], text=True).strip()
    entries = subprocess.check_output([*git, 'ls-tree', '-rz', runtime]).split(b'\0')
    blobs = {}
    for entry in filter(None, entries):
        metadata, raw_name = entry.split(b'\t', 1)
        mode, kind, identity = metadata.split(b' ')
        if kind == b'blob' and mode in (b'100644', b'100755'):
            blobs[raw_name.decode('utf-8')] = identity.decode('ascii')
    return object_format, blobs


def stage(consumer, delivery, out, target, runtime):
    consumer, delivery, out = map(lambda path: Path(path).resolve(), (consumer, delivery, out))
    receipts = delivery/'stage-receipts'
    original_context = checked_object(receipts, 'context.json')
    expected = {path.relative_to(consumer).as_posix() for path in formal_objects(consumer, target)}
    originals = {'delivery/stage-receipts/context.json': original_context}
    consumer_hashes = None
    for label, command in (('refresh', 'refresh-all'), ('check', 'check')):
        name = label+'.json'
        receipt_raw = checked_object(receipts, name)
        receipt = json.loads(receipt_raw)
        if (receipt.get('schema') != 'microcap_scoped_successful_stage_v1'
                or receipt.get('exit_code') != 0 or command not in receipt.get('command', [])):
            raise ValueError('Checked consumer needs its original successful ' + label)

        def read_context(name):
            raw = checked_object(receipts, name)
            originals['delivery/stage-receipts/'+name] = raw
            return raw

        context = json.loads(receipt_context(original_context, receipt['context_sha256'], read_context))
        if (context.get('schema') != 'microcap_scoped_recovery_transaction_v1'
                or (context.get('target'), context.get('consumer_sha')) != (target, runtime)):
            raise ValueError('Checked consumer belongs to a different session or runtime')
        inventory = {}
        output_hashes = {}
        for item in receipt['objects']:
            if item['role'] == 'consumer':
                inventory[item['path']] = item['sha256']
            elif item['role'] == 'out':
                output_hashes[item['path']] = item['sha256']
            else:
                raise ValueError('Unsupported checked consumer object role')
        if set(inventory) != expected or (consumer_hashes is not None and inventory != consumer_hashes):
            raise ValueError('The original refresh and independent check do not cover the same consumer bytes')
        consumer_hashes = inventory
        originals['delivery/stage-receipts/'+name] = receipt_raw
        for kind in ('process', 'stdout', 'stderr'):
            item = receipt['command_evidence'][kind]
            if item['role'] != 'out':
                raise ValueError('Checked consumer command evidence has the wrong role')
            raw = checked_object(delivery, item['path'])
            if sha(raw) != output_hashes.get(item['path']):
                raise ValueError('Checked consumer command evidence changed: ' + item['path'])
            originals['delivery/'+item['path']] = raw

    object_format, git_blobs = tracked_blobs(consumer, runtime)
    saved, from_git = {}, {}
    out.mkdir(parents=True, exist_ok=False)
    for name, expected_sha in consumer_hashes.items():
        raw = checked_object(consumer, name)
        if sha(raw) != expected_sha:
            raise ValueError('Checked consumer bytes changed: ' + name)
        if name in git_blobs:
            digest = hashlib.new(object_format)
            digest.update(f'blob {len(raw)}\0'.encode('ascii'))
            digest.update(raw)
            if digest.hexdigest() == git_blobs[name]:
                from_git[name] = expected_sha
                continue
        atomic(out/'consumer'/name, raw)
        saved[name] = expected_sha
    for name, raw in originals.items():
        atomic(out/name, raw)
    result = dict(schema='microcap_checked_consumer_v1', target=target, runtime_sha=runtime,
                  consumer_files_saved=saved, consumer_files_from_exact_git=from_git,
                  evidence_files={name:sha(raw) for name,raw in originals.items()},
                  final_archive_published=False, acceptance_scope='native_refresh_and_independent_check')
    atomic(out/'manifest.json', encode(result))
    return dict(target=target, runtime_sha=runtime, files_saved=len(saved), files_from_exact_git=len(from_git))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--consumer', required=True, type=Path)
    parser.add_argument('--delivery', required=True, type=Path)
    parser.add_argument('--target', required=True)
    parser.add_argument('--runtime', required=True)
    parser.add_argument('--out', required=True, type=Path)
    print(json.dumps(stage(**vars(parser.parse_args()))))


if __name__ == '__main__':
    main()
