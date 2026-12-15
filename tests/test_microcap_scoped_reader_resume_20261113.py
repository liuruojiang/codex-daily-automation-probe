"""Exact reader repair reuses original successful stages without re-signing them."""
import copy
import json
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import microcap_scoped_stage_resume as m
from prepare_microcap_local import encode, sha


def setup_case(tmp_path):
    out, consumer = tmp_path / 'delivery', tmp_path / 'consumer'
    out.mkdir(parents=True)
    consumer.mkdir()
    original = dict(schema='microcap_scoped_recovery_transaction_v1', target='2026-11-12',
                    consumer_sha=m.REVIEWED_NATIVE, source_bundle_sha256='1' * 64,
                    scope_sha256='2' * 64, parent_checkpoint_sha256='3' * 64,
                    missing_rebalances=['2026-11-12'], input_object_bindings={},
                    controller_sources=dict(m.LEGACY_CONTROLLER_SOURCES))
    current = copy.deepcopy(original)
    current['controller_sources'] = {name: sha((Path(m.__file__).parent / name).read_bytes().replace(b'\r\n', b'\n'))
                                     for name in original['controller_sources']}
    calls = []
    def run(label, argv):
        calls.append(label)
        command = out / 'commands' / label
        command.mkdir(parents=True)
        paths = {key: command / name for key, name in
                 [('stdout', 'stdout.log'), ('stderr', 'stderr.log'), ('process', 'process.json')]}
        paths['stdout'].write_bytes(b'software closed stage\n')
        paths['stderr'].write_bytes(b'')
        paths['process'].write_bytes(encode(dict(exit_code=0, command=list(map(str, argv)))))
        return paths
    return out, consumer, original, current, calls, run


def test_post_pack_failure_reuses_three_stages_then_binds_new_work_to_new_reader(tmp_path):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    data = consumer / 'formal.csv'
    data.write_bytes(b'software fixture,unchanged\n')
    stage = m.StageResume(out, consumer, original, run)
    for label in ('refresh', 'check', 'pack-formal'):
        stage.call(label, [label, consumer, out], [data])
    protected = {path: path.read_bytes() for path in (out / 'stage-receipts').glob('*.json')}
    fresh = tmp_path / 'cold'
    shutil.copytree(out, fresh / 'delivery')
    shutil.copytree(consumer, fresh / 'consumer')
    out2, consumer2 = fresh / 'delivery', fresh / 'consumer'
    def never_repeat(*args):
        raise AssertionError('A completed Native stage was repeated')
    resumed = m.StageResume(out2, consumer2, current, never_repeat)
    for label in ('refresh', 'check', 'pack-formal'):
        assert resumed.call(label, [label, consumer2, out2], [consumer2 / 'formal.csv'])['stage_reused']
    assert calls == ['refresh', 'check', 'pack-formal']
    for path, raw in protected.items():
        assert (out2 / path.relative_to(out)).read_bytes() == raw
    # Only the previously uncompleted successor executes, under current identity.
    new_work = m.StageResume(out, consumer, current, run)
    new_work.call('bootstrap-period', ['bootstrap', consumer, out], [data])
    old_receipt = json.loads((out / 'stage-receipts/refresh.json').read_bytes())
    new_receipt = json.loads((out / 'stage-receipts/bootstrap-period.json').read_bytes())
    assert old_receipt['context_sha256'] == sha(encode(original))
    assert new_receipt['context_sha256'] == sha(encode(current))
    assert (out / 'stage-receipts/context.json').read_bytes() == protected[out / 'stage-receipts/context.json']
    assert m.StageResume(out, consumer, current, never_repeat).call(
        'bootstrap-period', ['bootstrap', consumer, out], [data])['stage_reused']


@pytest.mark.parametrize('fault', ['target', 'parent', 'source', 'native', 'unknown_old_reader', 'unknown_new_reader'])
def test_reader_admission_does_not_authorize_changed_input_or_unknown_code(tmp_path, fault):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    if fault == 'unknown_old_reader':
        original['controller_sources']['microcap_recovery_handoff.py'] = 'a' * 64
    m.StageResume(out, consumer, original, run)
    if fault == 'target': current['target'] = '2026-11-13'
    if fault == 'parent': current['parent_checkpoint_sha256'] = 'b' * 64
    if fault == 'source': current['source_bundle_sha256'] = 'b' * 64
    if fault == 'native': current['consumer_sha'] = 'b' * 40
    if fault == 'unknown_new_reader': current['controller_sources']['microcap_recovery_handoff.py'] = 'b' * 64
    with pytest.raises(ValueError, match='transaction changed'):
        m.StageResume(out, consumer, current, run)
    assert not calls


@pytest.mark.parametrize('fault', ['output', 'stdout', 'admission', 'context_after_admission'])
def test_bridge_keeps_original_object_and_admission_integrity(tmp_path, fault):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    data = consumer / 'formal.csv'
    data.write_bytes(b'original fixture')
    m.StageResume(out, consumer, original, run).call('refresh', ['refresh', consumer], [data])
    resumed = m.StageResume(out, consumer, current, run)
    if fault == 'output': data.write_bytes(b'changed')
    if fault == 'stdout': (out / 'commands/refresh/stdout.log').write_bytes(b'changed')
    if fault == 'admission':
        next((out / 'stage-receipts').glob('reader-admission-*.json')).write_bytes(b'{}')
        with pytest.raises(ValueError, match='original scoped reader'):
            m.StageResume(out, consumer, current, run)
        return
    if fault == 'context_after_admission': (out / 'stage-receipts/context.json').write_bytes(b'{}')
    with pytest.raises(ValueError, match='changed'):
        resumed.call('refresh', ['refresh', consumer], [data])
    assert calls == ['refresh']


def test_rebound_legacy_handoff_is_rechecked_by_the_new_proof_reader(tmp_path):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    handoff = out / 'handoff'
    handoff.mkdir()
    cp = dict(strategy_sha=m.REVIEWED_NATIVE, handoff_mode='same_close_period_switch')
    paths = []
    for role in ('period', 'history', 'turnover', 'version_state', 'prices'):
        path = handoff / (role + '.json')
        path.write_bytes(b'{}')
        cp[role] = dict(path=path.name, sha256=sha(path.read_bytes()))
        paths.append(path)
    checkpoint = handoff / 'checkpoint.json'
    checkpoint.write_bytes(encode(cp))
    m.StageResume(out, consumer, original, run).call('handoff', ['handoff', consumer], [checkpoint, *paths])
    resumed = m.StageResume(out, consumer, current, run)
    with pytest.raises(ValueError, match='proof route'):
        resumed.call('handoff', ['handoff', consumer], [checkpoint, *paths])
    assert calls == ['handoff']


def test_first_new_refresh_keeps_its_own_closed_context_across_a_second_cold_admission(tmp_path):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    m.StageResume(out, consumer, original, run)
    data = consumer / 'formal.csv'
    data.write_bytes(b'new software refresh,original source\n')
    resumed = m.StageResume(out, consumer, current, run)
    resumed.call('refresh', ['refresh-all', consumer, out], [data])
    receipt = json.loads((out / 'stage-receipts/refresh.json').read_bytes())
    closed = {p.name: p.read_bytes() for p in (out / 'stage-receipts').glob('*.json')}
    selected = m.receipt_context(encode(original), receipt['context_sha256'], closed.__getitem__)
    assert selected == encode(current)
    assert closed['context.json'] == encode(original)
    assert receipt['context_sha256'] == sha(selected) != sha(closed['context.json'])
    assert m.receipt_context(encode(original), sha(encode(original)),
        lambda name: pytest.fail('Original receipt does not require a reader sidecar')) == encode(original)
    assert calls == ['refresh']


@pytest.mark.parametrize('fault', ['missing_context', 'missing_admission', 'context_hash', 'admission', 'changed_parent'])
def test_second_cold_admission_cannot_select_an_unproved_or_changed_reader_context(tmp_path, fault):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    m.StageResume(out, consumer, original, run)
    resumed = m.StageResume(out, consumer, current, run)
    digest = sha(encode(current))
    context_name, admission_name = 'context-reader-' + digest + '.json', 'reader-admission-' + digest + '.json'
    closed = {p.name: p.read_bytes() for p in (out / 'stage-receipts').glob('*.json')}
    if fault == 'missing_context': closed.pop(context_name)
    if fault == 'missing_admission': closed.pop(admission_name)
    if fault == 'context_hash': closed[context_name] = b'{}'
    if fault == 'admission': closed[admission_name] = b'{}'
    if fault == 'changed_parent':
        current['parent_checkpoint_sha256'] = 'f' * 64
        digest = sha(encode(current))
        closed['context-reader-' + digest + '.json'] = encode(current)
    with pytest.raises((ValueError, KeyError)):
        m.receipt_context(encode(original), digest, closed.__getitem__)
    assert not calls


def test_exact_old_reader_admission_is_still_readable_by_current_code(tmp_path):
    out,consumer,original,current,calls,run=setup_case(tmp_path)
    old=copy.deepcopy(current)
    old['controller_sources']['run_microcap_scoped_rebalance.py']=m.LEGACY_CONTROLLER_SOURCES['run_microcap_scoped_rebalance.py']
    old['controller_sources']['microcap_scoped_stage_resume.py']=m.LEGACY_REVIEWED_STAGE_READER
    old['controller_sources']['microcap_recovery_handoff.py']=m.LEGACY_REVIEWED_PROOF_READER
    admission=m.reviewed_reader_context(encode(original),encode(old))
    assert admission['reader_controller_sources']==old['controller_sources']
    assert admission['original_context_and_receipts_rewritten'] is False
    rebound=copy.deepcopy(old)
    rebound['controller_sources']['microcap_recovery_handoff.py']=m.REVIEWED_PROOF_READER
    with pytest.raises(ValueError,match='transaction changed'):
        m.reviewed_reader_context(encode(original),encode(rebound))


def test_exact_pre_m12_closed_reader_pair_remains_readable(tmp_path):
    _, _, original, current, _, _ = setup_case(tmp_path)
    predecessor = copy.deepcopy(current)
    predecessor['controller_sources']['run_microcap_scoped_rebalance.py'] = m.LEGACY_CONTROLLER_SOURCES['run_microcap_scoped_rebalance.py']
    predecessor['controller_sources']['microcap_scoped_stage_resume.py'] = m.PRE_M12_STAGE_READER
    predecessor['controller_sources']['microcap_recovery_handoff.py'] = m.PRE_M12_PROOF_READER
    admitted = m.reviewed_reader_context(encode(original), encode(predecessor))
    assert admitted['reader_controller_sources'] == predecessor['controller_sources']
    assert admitted['original_context_and_receipts_rewritten'] is False
    predecessor['controller_sources']['microcap_recovery_handoff.py'] = m.REVIEWED_PROOF_READER
    with pytest.raises(ValueError, match='transaction changed'):
        m.reviewed_reader_context(encode(original), encode(predecessor))


def test_pre_registration_receipt_rejects_mixing_old_and_new_runners(tmp_path):
    _, _, original, current, _, _ = setup_case(tmp_path)
    old = copy.deepcopy(current)
    old['controller_sources']['run_microcap_scoped_rebalance.py'] = original['controller_sources']['run_microcap_scoped_rebalance.py']
    # This receipt predates registration, including its original proof reader.
    old['controller_sources']['microcap_recovery_handoff.py'] = m.REVIEWED_PROOF_READER
    old['controller_sources']['microcap_scoped_stage_resume.py'] = m.PRE_REGISTRATION_STAGE_READER
    assert m.reviewed_reader_context(encode(original), encode(old))['reader_controller_sources'] == old['controller_sources']
    for changed in ('run_microcap_scoped_rebalance.py', 'microcap_scoped_stage_resume.py'):
        mixed = copy.deepcopy(old)
        mixed['controller_sources'][changed] = current['controller_sources'][changed]
        with pytest.raises(ValueError, match='transaction changed'):
            m.reviewed_reader_context(encode(original), encode(mixed))


def registration_context(original):
    # Complete controller set that signed stage receipts at 9834a8d.
    context = copy.deepcopy(original)
    context['controller_sources'].update({
        'run_microcap_scoped_rebalance.py': m.SCOPED_REGISTRATION_RUNNER,
        'microcap_scoped_stage_resume.py': m.REGISTRATION_STAGE_READER,
        'microcap_recovery_handoff.py': m.REVIEWED_PROOF_READER,
    })
    return context


def test_reopen_original_registration_receipt_without_reissuing_it(tmp_path):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    data = consumer / 'formal.csv'
    data.write_bytes(b'unchanged software fixture')
    registered = registration_context(original)
    # Construct the closed files as written at the registration release.
    stage = m.StageResume(out, consumer, registered, run)
    stage.call('refresh', ['refresh', consumer], [data])
    closed = out / 'stage-receipts'
    digest = sha(encode(registered))
    stage.context_path.rename(closed / ('context-reader-' + digest + '.json'))
    stage.context_path.write_bytes(encode(original))
    admission = closed / ('reader-admission-' + digest + '.json')
    admission.write_bytes(encode(dict(schema='microcap_scoped_proof_reader_admission_v1',
        original_context_sha256=sha(encode(original)), reader_context_sha256=digest,
        original_controller_sources=original['controller_sources'],
        reader_controller_sources=registered['controller_sources'],
        original_context_and_receipts_rewritten=False, native_outputs_recomputed=False)))
    before = {p: p.read_bytes() for p in closed.glob('*.json')}
    resumed = m.StageResume(out, consumer, current, run)
    assert resumed.call('refresh', ['refresh', consumer], [data])['stage_reused']
    assert all(p.read_bytes() == raw for p, raw in before.items())
    with pytest.raises(ValueError, match='read-only'):
        m.StageResume(out, consumer, registered, run)
    admission.write_bytes(b'{}')
    with pytest.raises(ValueError, match='original reader admission'):
        resumed.call('refresh', ['refresh', consumer], [data])
    assert calls == ['refresh']


@pytest.mark.parametrize('script', ['run_microcap_scoped_rebalance.py',
                                    'microcap_recovery_handoff.py',
                                    'microcap_scoped_stage_resume.py'])
def test_no_mixing_registration_and_installed_sources(tmp_path, script):
    _, _, original, current, _, _ = setup_case(tmp_path)
    mixed = registration_context(original)
    mixed['controller_sources'][script] = current['controller_sources'][script]
    with pytest.raises(ValueError, match='transaction changed'):
        m.reviewed_reader_context(encode(original), encode(mixed))


def test_changed_active_admission_cannot_earn_new_receipt(tmp_path):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    m.StageResume(out, consumer, original, run)
    resumed = m.StageResume(out, consumer, current, run)
    next((out / 'stage-receipts').glob('reader-admission-*.json')).write_bytes(b'{}')
    with pytest.raises(ValueError, match='changed'):
        resumed.call('check', ['check'], [])
    assert not calls


def test_historical_receipt_does_not_excuse_changed_installed_files(tmp_path, monkeypatch):
    _, _, original, _, _, _ = setup_case(tmp_path)
    read = Path.read_bytes
    def changed(path):
        raw = read(path)
        return raw + b'# changed' if path.name == 'microcap_recovery_handoff.py' else raw
    monkeypatch.setattr(Path, 'read_bytes', changed)
    with pytest.raises(ValueError, match='source differs'):
        m.reviewed_reader_context(encode(original), encode(registration_context(original)))


@pytest.mark.parametrize('missing', ['context-reader-', 'reader-admission-'])
def test_reopen_never_recreates_missing_proof_for_completed_stage(tmp_path, missing):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    m.StageResume(out, consumer, original, run)
    data = consumer / 'formal.csv'
    data.write_bytes(b'software fixture')
    resumed = m.StageResume(out, consumer, current, run)
    resumed.call('refresh', ['refresh', consumer], [data])
    missing_path = out / 'stage-receipts' / (missing + sha(encode(current)) + '.json')
    missing_path.unlink()
    with pytest.raises(ValueError, match='Missing original reader evidence'):
        m.StageResume(out, consumer, current, run)
    assert calls == ['refresh'] and not missing_path.exists()


@pytest.mark.parametrize('previous', [m._DEC11_READER, m._DEC15_READER])
def test_previous_ordinary_root_resumes_only_with_unchanged_inputs(tmp_path, previous):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    native = json.loads((Path(m.__file__).parents[1] / 'config/microcap_scoped_rebalance.json').read_bytes())['runtime_sha']
    root = dict(original, consumer_sha=native, target='2026-12-15', controller_sources=previous)
    live = dict(current, consumer_sha=native, target='2026-12-15')
    data = consumer / 'formal.csv'
    data.write_bytes(b'software fixture')
    m.StageResume(out, consumer, root, run).call('refresh', ['refresh', consumer], [data])
    before = {p:p.read_bytes() for p in (out / 'stage-receipts').glob('*.json')}
    with pytest.raises(ValueError, match='transaction changed'):
        m.StageResume(out, consumer, dict(live, parent_checkpoint_sha256='9'*64), run)
    mixed = dict(previous, **{'run_microcap_scoped_rebalance.py': m.SCOPED_REGISTRATION_RUNNER})
    with pytest.raises(ValueError, match='transaction changed'):
        m.reviewed_reader_context(encode(dict(root, controller_sources=mixed)), encode(live))
    special = json.loads((Path(m.__file__).parents[1] / 'config/microcap_dec10_recovery_runtime.json').read_bytes())['runtime_sha']
    with pytest.raises(ValueError, match='transaction changed'):
        m.reviewed_reader_context(encode(dict(root, consumer_sha=special)), encode(dict(live, consumer_sha=special)))
    resumed = m.StageResume(out, consumer, live, run)
    assert resumed.call('refresh', ['refresh', consumer], [data])['stage_reused']
    assert calls == ['refresh'] and all(p.read_bytes() == raw for p, raw in before.items())


def test_dec15_closed_reader_is_proof_only(tmp_path):
    out, consumer, original, _, calls, run = setup_case(tmp_path)
    prior = dict(original, controller_sources=m._DEC15_READER)
    digest = sha(encode(prior))
    proof = m.reviewed_reader_context(encode(original), encode(prior))
    files = {'context-reader-' + digest + '.json':encode(prior),
             'reader-admission-' + digest + '.json':encode(proof)}
    assert m.receipt_context(encode(original), digest, files.__getitem__) == encode(prior)
    m.StageResume(out, consumer, original, run)
    with pytest.raises(ValueError, match='read-only'):
        m.StageResume(out, consumer, prior, run)
    assert not calls


@pytest.mark.parametrize('remove_sidecars', [True, False])
def test_missing_root_cannot_reclassify_a_bridged_stage_as_native(tmp_path, remove_sidecars):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    data = consumer / 'formal.csv'
    data.write_bytes(b'original fixture')
    m.StageResume(out, consumer, original, run)
    m.StageResume(out, consumer, current, run).call('refresh', ['refresh', consumer], [data])
    receipts = out / 'stage-receipts'
    (receipts / 'context.json').unlink()
    if remove_sidecars:
        for path in receipts.glob('*-*.json'):
            path.unlink()
    with pytest.raises(ValueError, match='Missing original'):
        m.StageResume(out, consumer, current, run)
    assert not (receipts / 'context.json').exists() and calls == ['refresh']


@pytest.mark.parametrize('fault', ['dropped_output', 'changed_required', 'dropped_log', 'swapped_logs'])
def test_receipt_must_cover_current_expected_outputs_and_original_logs(tmp_path, fault):
    out, consumer, original, current, calls, run = setup_case(tmp_path)
    data = consumer / 'formal.csv'
    data.write_bytes(b'unchanged fixture')
    m.StageResume(out, consumer, original, run).call('check', ['check', consumer], [data])
    receipt = out / 'stage-receipts/check.json'
    row = json.loads(receipt.read_bytes())
    required = [data]
    if fault == 'dropped_output':
        row['objects'] = [item for item in row['objects'] if item['role'] != 'consumer']
    elif fault == 'changed_required':
        additional = consumer / 'extra.csv'
        additional.write_bytes(b'new required output')
        required.append(additional)
    elif fault == 'dropped_log':
        row['objects'] = [item for item in row['objects'] if not item['path'].endswith('stdout.log')]
    else:
        row['command_evidence']['stdout'] = row['command_evidence']['stderr']
    receipt.write_bytes(encode(row))
    resumed = m.StageResume(out, consumer, current, run)
    with pytest.raises(ValueError):
        resumed.call('check', ['check', consumer], lambda: required)
    assert calls == ['check']


@pytest.mark.parametrize('status', ['success', 'interrupted', 'incomplete', 'unconfirmed', 'failed'])
def test_uuid_attempt_without_receipt_only_allows_confirmed_failure_retry(tmp_path, status):
    from run_microcap_scoped_rebalance import Commands
    out, consumer, _, current, _, _ = setup_case(tmp_path)
    stage = m.StageResume(out, consumer, current, Commands(out))
    count = consumer / 'attempt-count.txt'
    command = [sys.executable, '-B', '-c',
               "import sys; open(sys.argv[1], 'ab').write(b'1')", str(count)]
    stage.call('check', command, [count])
    (out / 'stage-receipts/check.json').unlink()
    process = next((out / 'commands').glob('check-*/process.json'))
    record = json.loads(process.read_bytes())
    if status == 'interrupted':
        process.unlink()
    elif status != 'success':
        record.update(exit_code=None if status == 'incomplete' else 1, completion_unconfirmed=status == 'unconfirmed')
        process.write_bytes(encode(record))
    reopened = m.StageResume(out, consumer, current, Commands(out))
    if status == 'failed':
        reopened.call('check', command, [count])
        assert reopened.call('check', command, [count])['stage_reused']
        assert count.read_bytes() == b'11'
    else:
        with pytest.raises(ValueError, match='completion'):
            reopened.call('check', command, [count])
        assert count.read_bytes() == b'1'


@pytest.mark.parametrize('fault', ['exit_only', 'missing_log', 'changed_argv', 'missing_time'])
def test_failed_attempt_needs_full_evidence_before_retry(tmp_path, fault):
    from run_microcap_scoped_rebalance import Commands
    out, consumer, _, current, _, _ = setup_case(tmp_path)
    stage = m.StageResume(out, consumer, current, Commands(out))
    command = [sys.executable, '-B', '-c', 'import sys; sys.exit(1)']
    with pytest.raises(RuntimeError):
        stage.call('check', command, [consumer/'data.csv'])
    path = next((out/'commands').glob('check-*/process.json'))
    row = json.loads(path.read_bytes())
    if fault == 'exit_only':
        row = {'exit_code':1}
    elif fault == 'missing_log':
        path.with_name('stderr.log').unlink()
    elif fault == 'changed_argv':
        row['command'][-1] = 'different process'
    else:
        del row['started_at']
    path.write_bytes(encode(row))
    with pytest.raises(ValueError):
        stage.call('check', command, [consumer/'data.csv'])
    assert len(list((out/'commands').iterdir())) == 1


@pytest.mark.parametrize('change', ['append', 'replace'])
def test_command_receipt_cannot_disagree_with_original_process(tmp_path, change):
    out, consumer, _, current, calls, run = setup_case(tmp_path)
    data = consumer/'data.csv'
    data.write_bytes(b'fixture')
    stage = m.StageResume(out, consumer, current, run)
    command = ['check', consumer, '--old']
    stage.call('check', command, [data])
    if change == 'append':
        command.append('--unexpected')
    else:
        command[-1] = '--new'
    path = out/'stage-receipts/check.json'
    row = json.loads(path.read_bytes())
    row['command'] = stage._argv(command)
    path.write_bytes(encode(row))
    with pytest.raises(ValueError, match='process command'):
        stage.call('check', command, [data])
    assert calls == ['check']
