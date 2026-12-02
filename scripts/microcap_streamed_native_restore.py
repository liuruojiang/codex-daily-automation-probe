"""Stage a native-verified ZIP once, then install the verified files."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from datetime import datetime, timezone
from time import perf_counter
from zipfile import ZipFile


def file_path(path):
    """Keep the checked path identity while allowing long Windows I/O paths."""
    if os.name != 'nt' or str(path).startswith('\\\\?\\') or len(str(path)) < 248:
        return path
    return Path('\\\\?\\' + str(path.absolute()))


@contextmanager
def staging_directory(parent):
    directory = Path(mkdtemp(prefix='top100-streamed-', dir=parent))
    try:
        yield directory
    finally:
        walk_root = Path('\\\\?\\' + str(directory)) if os.name == 'nt' else directory
        rmtree(walk_root)


class StagingArchive:
    """Tee the native ZIP validator's member reads into a private directory."""

    def __init__(self, archive, stage, trusted_source):
        self.archive = archive
        self.stage = stage
        self.trusted_source = trusted_source

    def namelist(self):
        return self.archive.namelist()

    def getinfo(self, name):
        return self.archive.getinfo(name)

    def read(self, name):
        if name == 'outputs/top100_delivery_manifest.json' and (self.stage / name).is_file():
            return (self.stage / name).read_bytes()
        return self.archive.read(name)

    @contextmanager
    def open(self, info, mode):
        with self.archive.open(info, mode) as source:
            if info.filename == self.trusted_source:
                yield source
            else:
                target = file_path(self.stage / info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as output:
                    yield StagedMember(source, output)


class StagedMember:
    def __init__(self, source, output):
        self.source = source
        self.output = output

    def read(self, size):
        block = self.source.read(size)
        self.output.write(block)
        return block


def stage_payload(native, bundle, stage, receiver, reviewed_name, reviewed_sha, receipt):
    state = native.state
    with ZipFile(bundle) as archive:
        archived = set(archive.namelist())
        reviewed = reviewed_name if reviewed_name in native.SOURCE_FILES and reviewed_name in archived else None
        for info in archive.infolist():
            name = info.filename
            if info.is_dir() or name in (state.MANIFEST_NAME, reviewed):
                continue
            native_path = state._repo_path(name)
            if (name in native.SOURCE_FILES or native_path.as_posix() != name
                    or native_path.parts[0] not in ('outputs', '.microcap_index_cache')
                    or ':' in name or '\\' in name or name.startswith('/')):
                raise ValueError(f'Unexpected delivery payload path: {name}')
        if reviewed:
            authority = file_path(receiver / reviewed).read_bytes()
            digest = hashlib.sha256(authority).hexdigest()
            if digest != reviewed_sha or archive.read(reviewed) != authority:
                raise ValueError('Embedded reviewed issuer notice differs from the exact release authority')
        # Native checks the original inventory, ZIP CRC and SHA-256 for every
        # member. Each data stream reaches its staged file during that check.
        manifest = state._verify_bundle_manifest(StagingArchive(archive, stage, reviewed))
    incoming = json.loads((stage / native.delivery.MANIFEST).read_bytes())
    if reviewed:
        if incoming.get('inputs', {}).get(reviewed) != hashlib.sha256(authority.replace(b'\r\n', b'\n')).hexdigest():
            raise ValueError('Original delivery does not bind the reviewed issuer notice')
        receipt.update(source_path=reviewed, source_sha256=digest,
                       original_archive_preserved=True, delivered_data_manifest_unchanged=True)
    files = {entry['path']: entry['sha256'] for entry in manifest['files'] if entry['path'] != reviewed}
    return files, incoming, manifest.get('validation')


def check_receiver_anchors(native, receiver, validation):
    current = native.state.validate_state(receiver, max_anchor_age_days=None,
                                          require_current_refresh_proof=False)
    if current.get('ok') and isinstance(validation, dict) and validation.get('ok'):
        roles = ('proxy_index', 'costed_nav')
        local = {key: native.state._parse_date(str(current.get('anchor_dates', {}).get(key) or '')) for key in roles}
        packed = {key: native.state._parse_date(str(validation.get('anchor_dates', {}).get(key) or '')) for key in roles}
        if (all(local[key] and packed[key] and local[key] >= packed[key] for key in roles)
                and any(local[key] > packed[key] for key in roles)):
            raise ValueError('Refusing to roll back newer local state')


def verify_installed_bytes(state, receiver, expected):
    for name, digest in expected.items():
        installed = receiver / name
        if (installed.resolve() != installed or not file_path(installed).is_file()
                or state._sha256(file_path(installed)) != digest):
            raise ValueError(f'Installed payload hash mismatch: {name}')


def restore(native, receiver, bundle, expected, reviewed_name, reviewed_sha, receipt, *,
            verify_installed_files=False):
    delivery = native.delivery
    native._validate_no_date_rollback(receiver, expected)
    lock = receiver / delivery.LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('x', encoding='utf8') as marker:
        marker.write(str(os.getpid()))
    backed_up = False
    try:
        native._validate_no_date_rollback(receiver, expected)
        with staging_directory(receiver.parent) as scratch:
            # The native strategy discovers caches in siblings. Give the
            # staged checkout its own parent while keeping it on this volume.
            stage = Path(scratch) / 'workspace'
            stage.mkdir()
            files, incoming, validation = stage_payload(
                native, bundle, stage, receiver, reviewed_name, reviewed_sha, receipt)
            local = delivery.inspect_outputs(receiver, expected)
            try:
                saved_local = json.loads((receiver / delivery.MANIFEST).read_bytes())
            except (OSError, ValueError):
                saved_local = {}
            keys = ('expected_date', 'inputs', 'artifacts')
            if (local['ok'] and saved_local.get('status') == 'complete'
                    and all(saved_local.get(key) == local.get(key) for key in keys)):
                if any(incoming.get(key) != local.get(key) for key in keys):
                    raise ValueError('Refusing to replace a different complete same-session local delivery')
                current = native.state.validate_state(receiver, max_anchor_age_days=None,
                                                      require_current_refresh_proof=False)
                if current.get('ok'):
                    return dict(ok=True, expected_date=expected, restore_source='existing_whole_delivery',
                                signal_ready=False)
            for name in native.SOURCE_FILES:
                native.copy_file(file_path(receiver / name), file_path(stage / name))
            native.require_ok(delivery.validate_manifest(stage, delivery.inspect_outputs(stage, expected)))
            native.require_ok(native.state.validate_state(stage, max_anchor_age_days=None,
                                                          require_current_refresh_proof=False))
            installed_sources = {
                name: native.state._sha256(file_path(stage / name)) for name in native.SOURCE_FILES
            } if verify_installed_files else {}
            check_receiver_anchors(native, receiver, validation)
            for name, expected_sha in files.items():
                obj = stage / name
                if obj.resolve() != obj or native.state._sha256(file_path(obj)) != expected_sha:
                    raise ValueError(f'Staged payload changed during native validation: {name}')
            backup = receiver / '.codex_backups' / (
                'cloud_restore_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f'))
            backup.mkdir(parents=True)
            changes = []
            for name in files:
                target = receiver / name
                if target.resolve() != target:
                    raise ValueError(f'Unexpected restore destination alias: {name}')
                target = file_path(target)
                existed = target.exists()
                if existed:
                    native.copy_file(target, file_path(backup / name))
                changes.append(dict(path=name, existed=existed,
                                    before_sha256=native.state._sha256(target) if existed else None))
            (backup / 'manifest.json').write_text(
                json.dumps(dict(bundle=str(bundle), expected_date=expected, files=changes), indent=2), encoding='utf8')
            backed_up = True
            for name in files:
                target = file_path(receiver / name)
                target.parent.mkdir(parents=True, exist_ok=True)
                file_path(stage / name).replace(target)
            installed_readback = {}
            if verify_installed_files:
                start_readback = perf_counter()
                expected_files = {**installed_sources, **files}
                verify_installed_bytes(native.state, receiver, expected_files)
                installed_readback['installed_file_readback'] = dict(
                    method='sha256', verified_count=len(expected_files), archive_files=len(files),
                    source_files=len(installed_sources), seconds=perf_counter()-start_readback,
                    requires_independent_archive_check=True)
            else:
                native.require_ok(native.state.validate_state(receiver, max_anchor_age_days=None,
                                                              require_current_refresh_proof=False))
            report = delivery.inspect_outputs(receiver, expected)
            native.require_ok(report)
            saved = json.loads((receiver / delivery.MANIFEST).read_bytes())
            for key in keys:
                if saved.get(key) != report.get(key):
                    raise RuntimeError(f'Restored delivery read-back mismatch: {key}')
            return dict(ok=True, expected_date=expected, backup=str(backup), signal_ready=False,
                        restore_source='verified_cloud_delivery', streamed_archive_files=len(files),
                        **installed_readback,
                        next='same-day preflight then whole-delivery check')
    except BaseException as error:
        if backed_up:
            delivery.write_manifest(receiver, dict(status='blocked', errors=[str(error)]))
        raise
    finally:
        lock.unlink()
