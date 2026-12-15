"""Reuse only an unchanged successful scoped stage and its original objects.

Receipts are private recovery inputs. They never authorize publication or replace
the independent native delivery check. Failed/unknown commands are never cached.
"""
from datetime import datetime
from pathlib import Path
import json
import re
from prepare_microcap_local import atomic, encode, sha


# The Nov 13 patch changes only the recovery-proof reader and this receipt
# reader. Earned Native outputs keep their original producer context.
LEGACY_CONTROLLER_SOURCES = {
    'run_microcap_scoped_rebalance.py': '4c73d0866355b38fb5ed5ef03cad1cab0a9be70f1b315f2100e1b14e1bddcc8e',
    'microcap_scoped_stage_resume.py': 'beaa60ed7865231132ab2f4501b965b7ec12c30365ca8aaa157474ee14bba24d',
    'microcap_recovery_handoff.py': '6056bbc4a25bacefb74d554c3aec02eaae64ab7f824cb7768c9a08936ae8f958',
    'microcap_handoff_witness.py': '91d57913553e45ad2ac9e791dbb419f4c759df368e9f9a7c20e53decb12c80c1',
}
REVIEWED_PROOF_READER = 'e57d5497e28374edf9ae262e4945974026553942758497a0bc5b40f0b55566cc'
SCOPED_REGISTRATION_RUNNER = 'a7e5d531e41f7a43bd593632158e0d122dc4e32cebb0c418c1a61fb97a5aab55'
# Exact registration release (9834a8d) and the reader shipped in b80c204.
REGISTRATION_STAGE_READER = 'c8305c4e0800c1fbe7de25fb64230add78545af1252f58ef0ffc994c9e5bf9e5'
DEC11_STAGE_READER = '6e2e4b972ed26b772a8a84d28341d0a9e7a78f099f2779c20205ab8d952f8ef8'
# The two ordinary controller releases immediately preceding this repair.
DEC15_STAGE_READER = '874013b1c066f394d6ca7dec5ef5e864c7652985d725b8891022f0ed5fe5a584'
ORDINARY_NATIVE = 'ac8d7f4ec2748b09037d05889086deffda36f064'
PRE_REGISTRATION_STAGE_READER = '53ded507f6d24cef0965d14b08e6463ce6fa438a0483d9f5925afd4e331b0b5f'
DEC01_PROOF_READER = 'e59e59861a4f583da19af5f93ff1b88e4840be89f2b5c407eea8fb568376c60a'
DEC01_STAGE_READER = '6bddf2a7d433151c7b532ef22ffaed1fc118fcf1386320f0c128d9fe4e782421'
PRE_DEC01_PROOF_READER = '64fe6fd0bdf8c40f66be1a09fb4adc452fe876311818b8dfaf190fc6d62e6896'
PRE_DEC01_STAGE_READER = '18199bf3d306f44c5315fa9476806affee2d751b8b80e42473ba6f147ace7e95'
PRE_NOTICE_RECEIVER_PROOF_READER = '4a5ff597449813f3416517bc60ef579bfa1db214e513d739f18aab0a1fd53fd0'
PRE_NOTICE_RECEIVER_STAGE_READER = '2ff32fdeb08cda485c516de08370147718ddcf64826c47f3f077ae4ec172f8e8'
PRE_RETURN_GUARD_STAGE_READER = '0c2fc1f700c6ae1292930d25c42ea39d931da76f99464739c16cd9560a2116b6'
PRE_RETURN_GUARD_PROOF_READER = '987aaeed007b170e28fda8ee0550107c8b72b242e84995608c59d74e0cba72ce'
PRE_MIGRATION_STAGE_READER = '1c55c5869e2756f9f1c401c03afe8cc5fc91ceef3d639defdad5cd3589e6b75b'
PRE_MIGRATION_PROOF_READER = 'de4e0fc68e6dab35de2ba948c6a3e4abc7b3100956776ef56cb517def80897bf'
PRE_M17_STAGE_READER = '87543c840cb3edf02603b4bcf8d8c028649a43828e5ff7f1a0066ea0503d6a0d'
PRE_M17_PROOF_READER = 'fa7053a0f9e4ac4cd92bcd526fc09a161b3b6ae61a3220bdf9d3cc3ffbc9c885'
PRE_M16_STAGE_READER = 'f20c1fe184b210477f1993bc313cf84ba29888656da33d350450444b4539172c'
PRE_M16_PROOF_READER = '397ba6e1f4fca4fb53b4047d83ec8e78cfdf12b5e86d57c8128225c9393dae0c'
PRE_M15_STAGE_READER = '3b900e3f733216cd2bdac3d2c68dca29ed6f8c267850d42594ef2b8309cad7f9'
PRE_M15_PROOF_READER = 'ab7ea66bfca0d12bbbd8313c9b2148120d0cdd865addba026b99aa053749e753'
PRE_M13_STAGE_READER = '7f3966289ba0c1b14283ea895e3cc5c178801331ca0835a1e1fee7aae3a6eb78'
PRE_M13_PROOF_READER = '878b3181744357409a26ea56f3a3801f7a128bd63cddb2e99497fb2ae9c79786'
PRE_M12_STAGE_READER = '8b1ae81be73ca8e904a5ec0218a4702e92c4a0b00e21ed3f8cd7c39e5c28de78'
PRE_M12_PROOF_READER = '462b523923adfd83085e1f829d6fba66a886f04a530bf8ce8010c7dcef6c92c1'
LEGACY_REVIEWED_STAGE_READER = 'c00cf9fd864fccdf975b244bcba7928a240286efe550b10fa76a96e0ea3efd82'
LEGACY_REVIEWED_PROOF_READER = '8558a05482f6054a06e5832933fd53287a80554fe42bc60ae4101fef9015ceb7'
REVIEWED_NATIVE = '906eca8a5dfede7fa1674fb17cd3c6ce12205e6d'
DEC11_EARNED_CONTEXT_SHA = '5b0feb0564e144fea21dc3bb8e5896e5bc35b18054c063a4c910df18cc89e289'
DEC11_PREFIX_REVIEW_PROOF_READER = '5b3eac89e38ae6ee05f2160d20e6d3c6cc223fec8513bdb286d8b34e883c5e09'
DEC11_PREFIX_REVIEW_RUNNER = '9b22977740ec2404aea8ae126778f0dca3f947f894a043dac80af97dcd242120'


def _save_original(path, raw):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.read_bytes() != raw)):
        raise ValueError('Preserve the original scoped reader admission')
    if not path.exists():
        atomic(path, raw)


def _sources(stage_reader, proof_reader, runner=LEGACY_CONTROLLER_SOURCES['run_microcap_scoped_rebalance.py']):
    return dict(LEGACY_CONTROLLER_SOURCES, **{
        'run_microcap_scoped_rebalance.py': runner,
        'microcap_scoped_stage_resume.py': stage_reader,
        'microcap_recovery_handoff.py': proof_reader})


# These are whole historical sets, never independent lists of permitted files.
# They may prove completed work but cannot authorize a new stage.
_LEGACY_READERS = (
    _sources(LEGACY_REVIEWED_STAGE_READER, LEGACY_REVIEWED_PROOF_READER),
    _sources(PRE_M12_STAGE_READER, PRE_M12_PROOF_READER),
    _sources(PRE_M13_STAGE_READER, PRE_M13_PROOF_READER),
    _sources(PRE_M15_STAGE_READER, PRE_M15_PROOF_READER),
    _sources(PRE_M16_STAGE_READER, PRE_M16_PROOF_READER),
    _sources(PRE_M17_STAGE_READER, PRE_M17_PROOF_READER),
    _sources(PRE_MIGRATION_STAGE_READER, PRE_MIGRATION_PROOF_READER),
    _sources(PRE_RETURN_GUARD_STAGE_READER, PRE_RETURN_GUARD_PROOF_READER),
    _sources(PRE_NOTICE_RECEIVER_STAGE_READER, PRE_NOTICE_RECEIVER_PROOF_READER),
    _sources(PRE_DEC01_STAGE_READER, PRE_DEC01_PROOF_READER),
    _sources(DEC01_STAGE_READER, DEC01_PROOF_READER),
    _sources(PRE_REGISTRATION_STAGE_READER, REVIEWED_PROOF_READER),
    _sources(REGISTRATION_STAGE_READER, REVIEWED_PROOF_READER, SCOPED_REGISTRATION_RUNNER),
)
_DEC11_READER = _sources(DEC11_STAGE_READER, DEC11_PREFIX_REVIEW_PROOF_READER, DEC11_PREFIX_REVIEW_RUNNER)


_DEC15_READER = _sources(DEC15_STAGE_READER, DEC11_PREFIX_REVIEW_PROOF_READER, DEC11_PREFIX_REVIEW_RUNNER)


def _installed_sources():
    return _sources(sha(Path(__file__).read_bytes().replace(b'\r\n', b'\n')),
                    DEC11_PREFIX_REVIEW_PROOF_READER, DEC11_PREFIX_REVIEW_RUNNER)


def reviewed_reader_context(original_raw, current_raw):
    original, current = json.loads(original_raw), json.loads(current_raw)
    installed = _installed_sources()
    supplied = current.get('controller_sources')
    original_sha = sha(original_raw)
    if original_sha == DEC11_EARNED_CONTEXT_SHA:
        # Only this sealed transaction may use the dated continuation reader.
        allowed = (installed, _DEC11_READER, _DEC15_READER)
    elif (original.get('schema') == 'microcap_scoped_recovery_transaction_v1'
          and original.get('consumer_sha') == ORDINARY_NATIVE
          and original.get('controller_sources') in (_DEC11_READER, _DEC15_READER)):
        # Ordinary jobs started directly on either release. Neither release
        # admitted the other as a sidecar for these ordinary jobs.
        allowed = (installed,)
    elif (original.get('schema') == 'microcap_scoped_recovery_transaction_v1'
          and original.get('consumer_sha') == REVIEWED_NATIVE
          and original.get('controller_sources') == LEGACY_CONTROLLER_SOURCES):
        allowed = (installed, _DEC15_READER, *_LEGACY_READERS)
    else:
        allowed = ()
    if supplied not in allowed or dict(original, controller_sources=supplied) != current:
        raise ValueError('Scoped recovery transaction changed; preserve it and use a new target directory')
    # Supplied historical hashes cannot substitute for the code running today.
    for name, digest in installed.items():
        if sha((Path(__file__).parent / name).read_bytes().replace(b'\r\n', b'\n')) != digest:
            raise ValueError('Scoped recovery reader source differs from its reviewed relationship')
    return dict(schema='microcap_scoped_proof_reader_admission_v1',
        original_context_sha256=original_sha, reader_context_sha256=sha(current_raw),
        original_controller_sources=original['controller_sources'], reader_controller_sources=supplied,
        original_context_and_receipts_rewritten=False, native_outputs_recomputed=False)


def receipt_context(original_raw, receipt_sha, read_closed):
    """Select only the exact closed context that earned a successful receipt."""
    if receipt_sha == sha(original_raw):
        return original_raw
    if not isinstance(receipt_sha, str) or re.fullmatch('[0-9a-f]{64}', receipt_sha) is None:
        raise ValueError('Scoped receipt context is not a closed source identity')
    current_raw = read_closed('context-reader-' + receipt_sha + '.json')
    if sha(current_raw) != receipt_sha:
        raise ValueError('Scoped receipt reader context hash differs')
    admission = reviewed_reader_context(original_raw, current_raw)
    if json.loads(read_closed('reader-admission-' + receipt_sha + '.json')) != admission:
        raise ValueError('Scoped receipt lacks its exact original reader admission')
    return current_raw


def _admit_proof_reader(directory, original_raw, current_raw):
    admission = reviewed_reader_context(original_raw, current_raw)
    if admission['reader_controller_sources'] != _installed_sources():
        raise ValueError('Scoped recovery transaction changed; historical reader is read-only')
    current_sha = admission['reader_context_sha256']
    path = directory / ('context-reader-' + current_sha + '.json')
    proof = directory / ('reader-admission-' + current_sha + '.json')
    # A completed stage must keep the evidence it earned. Never manufacture
    # missing evidence during a later admission of the same reader.
    if not path.exists() or not proof.exists():
        for receipt in directory.glob('*.json'):
            if receipt.is_symlink() or not receipt.is_file():
                raise ValueError('Missing or linked scoped reader evidence')
            if json.loads(receipt.read_bytes()).get('context_sha256') == current_sha:
                raise ValueError('Missing original reader evidence for a completed stage')
    _save_original(path, current_raw)
    _save_original(proof, encode(admission))
    return path


_LOG_NAMES = {'process': 'process.json', 'stdout': 'stdout.log', 'stderr': 'stderr.log'}
_STAGES = ('refresh', 'check', 'pack-formal', 'bootstrap-period', 'handoff', 'verify-handoff')


def _attempt_name(label, name):
    # The native runner uses a fresh UUID per attempt. Older logs use the label.
    return name == label or re.fullmatch(re.escape(label) + r'-[0-9a-f]{32}', name) is not None


class StageResume:
    def __init__(self, out, consumer, context, run, input_roles=None):
        self.out, self.consumer = Path(out).resolve(), Path(consumer).resolve()
        self.context, self.run = context, run
        self.input_roles={name:str(Path(path).resolve()) for name,path in (input_roles or {}).items()}
        if any(name not in context.get('input_object_bindings',{}) for name in self.input_roles):
            raise ValueError('Relocatable stage input lacks its exact source-object binding')
        self.directory = self.out / 'stage-receipts'
        if self.directory.is_symlink() or (self.out / 'commands').is_symlink():
            raise ValueError('Linked scoped recovery directory')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.context_path = self.directory / 'context.json'
        self.write_context_path = self.context_path
        raw = encode(context)
        if self.context_path.is_symlink():
            raise ValueError('Linked scoped recovery context')
        if self.context_path.exists():
            original = self.context_path.read_bytes()
            if original != raw:
                self.write_context_path = _admit_proof_reader(self.directory, original, raw)
        else:
            # Only a genuinely new stage directory may create a root. Earlier
            # delivery checks such as verify-current use the same commands root.
            if any(self.directory.iterdir()) or any(self._attempts(label) for label in _STAGES):
                raise ValueError('Missing original scoped recovery context')
            atomic(self.context_path, raw)
        protected = {self.context_path, self.write_context_path}
        if self.context_path != self.write_context_path:
            protected.add(self.directory / ('reader-admission-' + sha(raw) + '.json'))
        self.context_objects = {path: path.read_bytes() for path in protected}

    def _verify_context(self):
        for path, original in self.context_objects.items():
            if path.is_symlink() or not path.is_file() or path.read_bytes() != original:
                raise ValueError('Scoped recovery context changed after reader admission')

    def _verify_receipt_context(self, digest):
        self._verify_context()
        if digest == sha(self.context_objects[self.context_path]):
            return
        if self.write_context_path == self.context_path:
            raise ValueError('Successful scoped stage has another command or source context')

        # A closed receipt from an earlier reader requires both original sidecars.
        def read_closed(name):
            path = self.directory / name
            if path.is_symlink() or not path.is_file():
                raise ValueError('Missing or linked scoped reader evidence')
            return path.read_bytes()

        receipt_context(self.context_objects[self.context_path], digest, read_closed)

    def _attempts(self, label):
        root = self.out / 'commands'
        if root.is_symlink():
            raise ValueError('Linked scoped commands directory')
        return [p for p in root.iterdir() if _attempt_name(label, p.name)] if root.exists() else []

    def _check_process(self, attempt, process, command, *, fresh=False):
        # Older log sets have explicit completion but no timestamps. Native
        # UUID attempts record both timestamps, including on command failure.
        if any((attempt/name).is_symlink() or not (attempt/name).is_file() for name in _LOG_NAMES.values()):
            raise ValueError('Missing scoped stage completion evidence')
        if 'started_at' in process or 'completed_at' in process:
            start = datetime.fromisoformat(str(process.get('started_at')))
            end = datetime.fromisoformat(str(process.get('completed_at')))
            if start.tzinfo is None or end.tzinfo is None or end < start:
                raise ValueError('Invalid scoped stage completion times')
        elif re.search(r'-[0-9a-f]{32}$', attempt.name) and process.get('completion_unconfirmed') is not False:
            raise ValueError('Missing scoped stage completion times')
        raw = process.get('command')
        if (not isinstance(raw, list) or not raw or not all(isinstance(v, str) for v in raw)
                or len(raw) != len(command)):
            raise ValueError('Missing or changed scoped process command')
        if self._argv(raw) == command:
            return
        # Only completed evidence can come from a different private root.
        # Keep the executable, flags, relative suffixes and repeated roots exact.
        roots = {}
        for source, expected in zip(raw, command):
            source = source.replace('\\', '/')
            match = re.fullmatch(r'\{(out|consumer|input:[^}]+)\}(/.*)?', expected)
            if not match or fresh:
                if source != expected:
                    raise ValueError('Changed scoped process command')
                continue
            role, suffix = match[1], match[2] or ''
            prefix = source.removesuffix(suffix)
            if (not source.endswith(suffix) or not re.match(r'^(?:[A-Za-z]:)?/', prefix)
                    or '..' in prefix.split('/') or roots.setdefault(role, prefix) != prefix):
                raise ValueError('Changed scoped process command root')
            if role.startswith('input:'):
                bound = self.input_roles.get(role[6:])
                if not bound or Path(source).name != Path(bound).name:
                    raise ValueError('Changed scoped process input role')

    def _require_retryable(self, label, command):
        # A failed command can be retried. Success without a stage receipt,
        # interrupted commands and partial logs need explicit reconciliation.
        for attempt in self._attempts(label):
            path = attempt / 'process.json'
            if attempt.is_symlink() or path.is_symlink() or not path.is_file():
                raise ValueError('Missing scoped stage completion evidence')
            process = json.loads(path.read_bytes())
            if (not isinstance(process, dict) or type(process.get('exit_code')) is not int
                    or process['exit_code'] <= 0 or process.get('completion_unconfirmed', False) is not False):
                raise ValueError('Missing completion receipt. Check for the original successful scoped stage: ' + label)
            self._check_process(attempt, process, command)

    def _location(self, path):
        path = Path(path).resolve()
        for role, root in (('out', self.out), ('consumer', self.consumer)):
            if path.is_relative_to(root):
                return dict(role=role, path=path.relative_to(root).as_posix())
        raise ValueError('Scoped stage evidence escapes its private roots')

    def _path(self, item):
        root = {'out': self.out, 'consumer': self.consumer}[item['role']]
        path = (root / item['path']).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Scoped stage object escapes its role')
        return path

    def _objects(self, paths):
        result = []
        for path in sorted(set(map(lambda p: Path(p).resolve(), paths)), key=str):
            if not path.is_file() or path.is_symlink():
                raise ValueError('Successful stage object missing or linked: ' + str(path))
            result.append(dict(**self._location(path), sha256=sha(path.read_bytes())))
        if not result:
            raise ValueError('A successful stage needs an actual output closure')
        return result

    def _argv(self, argv):
        # Only declared private-root relocation is ignored; flags and values are
        # exact. Original command/process records retain the real paths.
        result = []
        roots = sorted(((str(self.out), '{out}'), (str(self.consumer), '{consumer}')), key=lambda x: -len(x[0]))
        for value in argv:
            value = str(value)
            role=next((name for name,path in self.input_roles.items() if value==path),None)
            if role is not None:
                result.append('{input:'+role+'}')
                continue
            for root, token in roots:
                if value == root or value.startswith(root + '/') or value.startswith(root + '\\'):
                    value = token + value[len(root):]
                    break
            result.append(value.replace('\\', '/'))
        return result

    def _stage_objects(self, label, output_paths, logs, command, *, fresh=False):
        if set(logs) != set(_LOG_NAMES):
            raise ValueError('Incomplete scoped stage command evidence')
        attempt = logs['process'].parent
        if (attempt.parent != self.out / 'commands' or not _attempt_name(label, attempt.name)
                or attempt.is_symlink() or attempt.parent.is_symlink()
                or any(logs[k] != attempt / name or logs[k].is_symlink() for k, name in _LOG_NAMES.items())):
            raise ValueError('Scoped stage logs do not belong to one original command')
        process = json.loads(logs['process'].read_bytes())
        if (type(process.get('exit_code')) is not int or process['exit_code'] != 0
                or process.get('completion_unconfirmed', False) is not False):
            raise ValueError('Unknown or unsuccessful stage cannot earn a reuse receipt')
        self._check_process(attempt, process, command, fresh=fresh)
        outputs = list(output_paths() if callable(output_paths) else output_paths)
        if not outputs or any(Path(path).is_symlink() for path in outputs):
            raise ValueError('Missing or linked scoped stage outputs')
        return self._objects(outputs + list(logs.values()))

    def call(self, label, argv, output_paths):
        receipt_path = self.directory / (label + '.json')
        command = self._argv(argv)
        if receipt_path.is_symlink():
            raise ValueError('Linked scoped stage receipt')
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_bytes())
            if (receipt.get('schema') != 'microcap_scoped_successful_stage_v1'
                    or receipt.get('command') != command
                    or type(receipt.get('exit_code')) is not int or receipt.get('exit_code') != 0):
                raise ValueError('Successful scoped stage has another command or source context')
            self._verify_receipt_context(receipt.get('context_sha256'))
            result = {k: self._path(item) for k, item in receipt['command_evidence'].items()}
            if any(self._location(path) != receipt['command_evidence'][k] for k, path in result.items()):
                raise ValueError('Scoped command evidence has a different path')
            # Recompute the expected output inventory, not just the subset
            # that survived in the receipt. Relocation may change sort order.
            expected = self._stage_objects(label, output_paths, result, command)
            key = lambda item: (item['role'], item['path'])
            if sorted(receipt['objects'], key=key) != sorted(expected, key=key):
                raise ValueError('Successful scoped stage output changed; restore its original objects')
            if self.write_context_path != self.context_path and label in ('handoff', 'verify-handoff'):
                checkpoints = [self._path(item) for item in receipt['objects']
                               if item.get('role') == 'out' and item.get('path') == 'handoff/checkpoint.json']
                if len(checkpoints) != 1:
                    raise ValueError('Reused recovery handoff lacks its original checkpoint closure')
                from member_checkpoint_policy import validate_checkpoint_directory
                validate_checkpoint_directory(checkpoints[0], None)
            result['stage_reused'] = True
            return result
        self._verify_context()
        self._require_retryable(label, command)
        result = self.run(label, argv)
        if not isinstance(result, dict) or not all(key in result for key in ('process', 'stdout', 'stderr')):
            raise ValueError('Scoped recovery commands must retain original process/log receipts')
        logs = {k: Path(result[k]) for k in _LOG_NAMES}
        objects = self._stage_objects(label, output_paths, logs, command, fresh=True)
        self._verify_context()
        receipt = dict(schema='microcap_scoped_successful_stage_v1', exit_code=0,
                       context_sha256=sha(self.write_context_path.read_bytes()), command=command,
                       objects=objects, command_evidence={k: self._location(path) for k, path in logs.items()})
        atomic(receipt_path, encode(receipt))
        return result


def formal_objects(consumer, target):
    root = Path(consumer).resolve()
    manifest = root / 'outputs/top100_delivery_manifest.json'
    value = json.loads(manifest.read_bytes())
    if (value.get('ok') is not True or value.get('status') != 'complete'
            or value.get('scope') != 'whole_workspace_delivery' or value.get('expected_date') != target):
        raise ValueError('Scoped stage has not earned a complete native target manifest')
    files = {**value['inputs'], **value['artifacts']}
    paths = [manifest]
    for name, expected in files.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Successful scoped stage output changed (native file closure changed): ' + name)
        raw=path.read_bytes()
        # Native manifests normalize text line endings; original issuer/ST
        # evidence remains byte-bound. Reuse receipts below still bind raw bytes.
        actual=sha(raw) if name.startswith('data/st_notice_evidence/') else sha(raw.replace(b'\r\n',b'\n'))
        if actual!=expected:
            raise ValueError('Successful scoped stage output changed (native file closure changed): ' + name)
        paths.append(path)
    return paths


def checkpoint_objects(path):
    path = Path(path).resolve()
    value = json.loads(path.read_bytes())
    paths = [path]
    for key in ('period', 'history', 'turnover', 'version_state', 'prices'):
        spec = value[key]
        item = (path.parent / spec['path']).resolve()
        if not item.is_relative_to(path.parent) or sha(item.read_bytes()) != spec['sha256']:
            raise ValueError('Native checkpoint stage closure changed: ' + key)
        paths.append(item)
    return paths
