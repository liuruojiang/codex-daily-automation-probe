import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import stage_microcap_checked_consumer as capture
from prepare_microcap_local import atomic, encode, sha


def test_checked_consumer_retains_original_bytes_and_rejects_changed_evidence(tmp_path, monkeypatch):
    consumer, delivery = tmp_path/'consumer', tmp_path/'delivery'
    target, runtime = '2026-12-11', 'a'*40
    nav, manifest = 'outputs/verified_nav.csv', 'outputs/top100_delivery_manifest.json'
    authority = 'data/verified_source.json'
    files = {nav: b'date,return_net\n2026-12-11,0.01\n', authority:b'{"fixture":true}\n'}
    files[manifest] = encode(dict(ok=True, status='complete', scope='whole_workspace_delivery',
                                  expected_date=target, inputs={authority:sha(files[authority])}, artifacts={nav:sha(files[nav])}))
    def blob_id(raw):
        return hashlib.sha1(f'blob {len(raw)}\0'.encode('ascii') + raw).hexdigest()
    monkeypatch.setattr(capture, 'tracked_blobs', lambda *args: ('sha1', {
        authority:blob_id(files[authority]), nav:blob_id(b'previous day fixture'),
    }))
    for name, raw in files.items():
        atomic(consumer/name, raw)
    context = encode(dict(schema='microcap_scoped_recovery_transaction_v1', target=target, consumer_sha=runtime))
    atomic(delivery/'stage-receipts/context.json', context)
    for label, command in (('refresh','refresh-all'), ('check','check')):
        objects = [dict(role='consumer',path=name,sha256=sha(raw)) for name,raw in files.items()]
        evidence = {}
        for kind, raw in (('process',encode({'exit_code':0})), ('stdout',b'accepted\n'), ('stderr',b'')):
            name = f'commands/{label}/{kind}'
            evidence[kind] = dict(role='out', path=name)
            objects.append(dict(**evidence[kind], sha256=sha(raw)))
            atomic(delivery/name, raw)
        receipt = dict(schema='microcap_scoped_successful_stage_v1',exit_code=0,context_sha256=sha(context),
                       command=['top100_delivery.py',command],objects=objects,command_evidence=evidence)
        atomic(delivery/f'stage-receipts/{label}.json', encode(receipt))

    out = tmp_path/'checked'
    receipt = capture.stage(consumer, delivery, out, target, runtime)
    assert (receipt['files_saved'], receipt['files_from_exact_git']) == (2, 1)
    assert (out/'consumer'/nav).read_bytes() == files[nav]
    assert not (out/'consumer'/authority).exists()
    assert (out/'delivery/stage-receipts/check.json').read_bytes() == (delivery/'stage-receipts/check.json').read_bytes()
    result = json.loads((out/'manifest.json').read_bytes())
    assert result['final_archive_published'] is False
    assert result['consumer_files_saved'] == {name:sha(files[name]) for name in (manifest,nav)}
    assert result['consumer_files_from_exact_git'] == {authority:sha(files[authority])}

    (delivery/'commands/check/stdout').write_bytes(b'other bytes')
    rejected = tmp_path/'rejected'
    with pytest.raises(ValueError,match='command evidence changed'):
        capture.stage(consumer, delivery, rejected, target, runtime)
    assert not rejected.exists()
