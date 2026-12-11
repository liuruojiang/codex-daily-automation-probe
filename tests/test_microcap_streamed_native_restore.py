from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import microcap_streamed_native_restore as streamed


REVIEW = 'data/reviewed.pdf'
ADDITIONAL = 'data/reviewed.json'
DELIVERY = 'outputs/top100_delivery_manifest.json'
MANIFEST = 'native-integrity.json'
PAYLOAD = '.microcap_index_cache/000001.csv'


@pytest.fixture
def archive_case(tmp_path):
    authority = b'reviewed source\r\n'
    additional = b'{"approved":true}\n'
    sources = {REVIEW: authority, ADDITIONAL: additional}
    delivery = {'inputs': {name: sha256(raw.replace(b'\r\n', b'\n')).hexdigest()
                           for name, raw in sources.items()}}
    receiver, stage = tmp_path / 'receiver', tmp_path / 'stage'
    (receiver / 'data').mkdir(parents=True)
    for name, raw in sources.items():
        (receiver / name).write_bytes(raw)
    subprocess.run(['git', 'init', '-q', str(receiver)], check=True)
    subprocess.run(['git', '-C', str(receiver), '-c', 'core.autocrlf=false', 'add', '--', *sources], check=True)
    subprocess.run(['git', '-C', str(receiver), '-c', 'user.name=Test', '-c',
                    'user.email=test@example.invalid', 'commit', '-qm', 'Approved sources'], check=True)
    (receiver / ADDITIONAL).write_bytes(additional.replace(b'\n', b'\r\n'))
    stage.mkdir()
    archive = tmp_path / 'original.zip'
    files = {**sources, DELIVERY: json.dumps(delivery).encode(), PAYLOAD: b'date,close\n2026-11-26,11\n'}

    def create(changes=None):
        expected = {'files': [{'path': name, 'sha256': sha256(raw).hexdigest()} for name, raw in files.items()]}
        with ZipFile(archive, 'w') as writer:
            for name, raw in {**files, **(changes or {})}.items():
                writer.writestr(name, raw)
            writer.writestr(MANIFEST, json.dumps(expected))

    def verify(zipfile):
        manifest = json.loads(zipfile.read(MANIFEST))
        for entry in manifest['files']:
            with zipfile.open(zipfile.getinfo(entry['path']), 'r') as stream:
                digest = sha256()
                for chunk in iter(lambda: stream.read(7), b''):
                    digest.update(chunk)
            if digest.hexdigest() != entry['sha256']:
                raise ValueError('native digest mismatch')
        assert json.loads(zipfile.read(DELIVERY)) == delivery
        return manifest

    native = SimpleNamespace(SOURCE_FILES=[REVIEW, ADDITIONAL], delivery=SimpleNamespace(MANIFEST=DELIVERY),
                             state=SimpleNamespace(MANIFEST_NAME=MANIFEST, _repo_path=Path,
                                                   _verify_bundle_manifest=verify))
    receipt = {}
    return create, files, receipt, (native, archive, stage, receiver, receipt)


def test_zip_payload_is_decoded_once_and_source_remains_external(archive_case, monkeypatch):
    create, files, receipt, args = archive_case
    create()
    opened = Counter()
    original = ZipFile.open

    def count(self, name, *args, **kwargs):
        opened[getattr(name, 'filename', name)] += 1
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, 'open', count)
    staged, _, _ = streamed.stage_payload(*args)
    stage, receiver = args[2:4]
    assert set(staged) == {DELIVERY, PAYLOAD}
    assert opened[DELIVERY] == opened[PAYLOAD] == 1
    assert (stage / PAYLOAD).read_bytes() == files[PAYLOAD]
    assert not (stage / REVIEW).exists() and (receiver / REVIEW).read_bytes() == files[REVIEW]
    assert not (stage / ADDITIONAL).exists()
    assert (receiver / ADDITIONAL).read_bytes() == files[ADDITIONAL].replace(b'\n', b'\r\n')
    assert set(receipt['sources']) == {REVIEW, ADDITIONAL}
    assert receipt['original_archive_preserved'] is True


def test_native_zip_with_long_nested_payload(archive_case):
    create, files, receipt, args = archive_case
    name = 'outputs/' + '/'.join(['compatibility_generation_' + 'a' * 48] * 4) + '/costed.csv'
    raw = b'date,return_net\n2026-11-26,0\n'
    files[name] = raw
    create()

    with streamed.staging_directory(args[2].parent) as scratch:
        stage = scratch / 'workspace'
        stage.mkdir()
        staged, _, _ = streamed.stage_payload(*args[:2], stage, *args[3:])
        target = stage / name
        assert len(str(target)) > 260
        assert staged[name] == sha256(raw).hexdigest()
        assert streamed.file_path(target).read_bytes() == raw
    assert not scratch.exists()


@pytest.mark.parametrize(('changes', 'reason'), [
    ({REVIEW: b'unreviewed'}, 'exact release authority'),
    ({PAYLOAD: b'changed data'}, 'native digest mismatch'),
    ({'data/unapproved.txt': b'not a data member'}, 'Unexpected delivery payload path'),
])
def test_bad_archive_preserves_receiver(archive_case, changes, reason):
    create, files, receipt, args = archive_case
    create(changes)
    with pytest.raises(ValueError, match=reason):
        streamed.stage_payload(*args)
    assert (args[3] / REVIEW).read_bytes() == files[REVIEW]
    assert not (args[3] / PAYLOAD).exists() and not receipt


def test_staged_ancestry_hides_receiver_cache(tmp_path, monkeypatch):
    receiver = tmp_path / 'receiver'
    (receiver / '.microcap_index_cache').mkdir(parents=True)
    native = SimpleNamespace(delivery=SimpleNamespace(LOCK='outputs/top100_delivery.lock'),
                             _validate_no_date_rollback=lambda *args: None)

    def inspect_layout(native, bundle, stage, installed, *args):
        assert installed == receiver
        assert stage.parent.parent == receiver.parent
        assert stage.parent != receiver.parent and list(stage.parent.iterdir()) == [stage]
        raise ValueError('stop after checking staged isolation')

    monkeypatch.setattr(streamed, 'stage_payload', inspect_layout)
    with pytest.raises(ValueError, match='staged isolation'):
        streamed.restore(native, receiver, tmp_path / 'archive.zip', '2026-11-26', {})
    assert not (receiver / native.delivery.LOCK).exists()


def test_installed_readback_checks_archive_and_trusted_source(tmp_path):
    receiver = tmp_path.resolve()
    contents = {PAYLOAD: b'installed archive body', REVIEW: b'checked-out release authority'}
    for name, raw in contents.items():
        path = receiver / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    state = SimpleNamespace(_sha256=lambda path: sha256(path.read_bytes()).hexdigest())
    expected = {name: sha256(raw).hexdigest() for name, raw in contents.items()}
    streamed.verify_installed_bytes(state, receiver, expected)
    for name, raw in contents.items():
        path = receiver / name
        path.write_bytes(raw + b' late change')
        with pytest.raises(ValueError, match='Installed payload hash mismatch'):
            streamed.verify_installed_bytes(state, receiver, expected)
        path.write_bytes(raw)
    (receiver / PAYLOAD).unlink()
    with pytest.raises(ValueError, match='Installed payload hash mismatch'):
        streamed.verify_installed_bytes(state, receiver, expected)


def test_receiver_must_still_match_its_approved_git_bytes(archive_case):
    create, _, _, args = archive_case
    create()
    (args[3] / REVIEW).write_bytes(b'foreign checkout source')
    with pytest.raises(ValueError, match='Checked-out source differs'):
        streamed.stage_payload(*args)
