import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import microcap_dec10_recovery_contract as contract
import microcap_recovery_handoff as handoff
import microcap_scoped_settings as settings
import restore_microcap_member_checkpoint as restore
import restore_microcap_rebalance_recovery as publication
import run_microcap_scoped_rebalance as scoped
import verify_microcap_e1_recovery_bridge as bridge
from microcap_dispatch_dates import recovery_target
from member_checkpoint_policy import DEC10_FORMAL_READ_POLICY, validate_read_policy


def test_completed_dated_resume_requires_native_notice_readback(tmp_path, monkeypatch):
    import microcap_dec11_sealed_stock_inputs as sealed_notice

    target = contract.NEXT_SESSION
    floor = datetime.fromisoformat(target+'T09:00:00+08:00')
    state, out = tmp_path/'state', tmp_path/'prepare'
    producer, run_dir = state/'runtime', state/'runs'/target
    symbols = ['000001']
    scope = 'a'*64
    archive = tmp_path/'reviewed.zip'
    archive.write_bytes(b'notice fixture')
    archive_sha = scoped.sha(archive.read_bytes())
    monkeypatch.setattr(sealed_notice, 'NOTICE_ARCHIVE_SHA', archive_sha)
    generation = f'.microcap_index_cache/st_notice_sources/refresh_dec11_reviewed_{archive_sha[:16]}/'
    notice_files = {generation+'page.json': scoped.sha(b'page')}
    native_sources = {'scripts/stock_input_contract.py': 'b'*64}
    result = dict(status='complete', symbols=symbols, context=dict(
        observation_floor=floor.isoformat(), observation_owner_date=target,
        runtime_sha=contract.PRODUCER, native_sources=native_sources))
    files = {
        'scoped-prepare/receipts/dec10-reviewed-605177.json': {},
        'scoped-prepare/receipts/dec10-sealed-stock-inputs.json': {},
        'scoped-prepare/receipts/dec11-sealed-stock-admission.json': {},
        'scoped-prepare/receipts/dec11-reviewed-notice-source.json': dict(
            files={'page.json': notice_files[generation+'page.json']}, archive_sha256=archive_sha, target=target),
        'scoped-prepare/receipts/notice-prefix-fixture.json': {},
        'scoped-prepare/receipts/notice-forward-fixture.json': {},
        f'scoped-source-state/runs/{target}/result.json': result,
        f'scoped-source-state/runs/{target}/notice.json': {'files': notice_files},
    }
    originals = []
    for name, value in files.items():
        raw = scoped.encode(value)
        root = out if name.startswith('scoped-prepare/') else run_dir
        path = root/name.removeprefix('scoped-prepare/') if root == out else root/Path(name).name
        scoped.atomic(path, raw)
        originals.append(dict(original=name, sha256=scoped.sha(raw)))
    admission = dict(same_target=True, producer_sources_admitted=True, objects=originals)
    monkeypatch.setattr(scoped, 'observation_floor', lambda: floor)

    def checked(directory, root, date, *, required_asof, expected_symbols, expected_scope):
        assert (directory,root,date,required_asof,expected_symbols,expected_scope) == (
            run_dir,producer,target,floor,symbols,scope)
        return True

    monkeypatch.setattr(scoped, 'completed', checked)
    reported_files = notice_files

    def readback(label, argv):
        assert (label,argv[-3:]) == ('readback-resumed-notice',[producer,target,floor.isoformat()])
        stdout, process = out/'readback.stdout', out/'readback.process'
        scoped.atomic(stdout, scoped.encode(dict(files=reported_files,native_sources=native_sources)))
        scoped.atomic(process, scoped.encode({'exit_code':0}))
        return dict(stdout=stdout, process=process)

    args = producer,state,out,target,contract.PRODUCER,symbols,scope,archive,readback
    assert scoped.reuse_completed_dated_sources(dict(admission,same_target=False), *args) is None
    assert 'readback.stdout' in scoped.reuse_completed_dated_sources(admission, *args)
    reported_files = {}
    with pytest.raises(ValueError, match='Native readback differs'):
        scoped.reuse_completed_dated_sources(admission, *args)


@pytest.mark.parametrize('field,wrong', [
    ('task', 'rebalance'),
    ('dispatch_key', 'microcap-recovery-v1-2026-12-11'),
    ('target', '2026-12-11'),
    ('consumer', '0'*40),
    ('producer', '0'*40),
])
def test_dec10_source_route_requires_every_exact_request_field(field, wrong):
    value = dict(task='rebalance_recovery', dispatch_key=contract.DISPATCH_KEY, target=contract.DATE,
                 consumer=contract.CONSUMER, producer=contract.PRODUCER)
    contract.require_request(**value)
    with pytest.raises(ValueError, match='exact task, date, key and native roles'):
        contract.require_request(**{**value, field: wrong})


def native_plan(target):
    return dict(schema='microcap_scoped_recovery_plan_v1', run=True, action='rebalance_forward',
                scheduled_task='rebalance_recovery', target=target, delivery_date=target,
                latest_completed_session=target, consumer_sha=contract.CONSUMER, recovery_R=contract.DATE,
                required_rebalance_dates=[contract.DATE], parent_not_after_date='2026-12-09',
                recovery_next_session=contract.NEXT_SESSION)


@pytest.mark.parametrize('target', [contract.DATE, contract.NEXT_SESSION])
def test_source_only_workspace_binds_approved_plan_and_isolates_producer(tmp_path, monkeypatch,target):
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps(native_plan(target)))
    out = tmp_path / 'scoped-prepare'
    state = tmp_path / 'scoped-source-state'
    producer = state / 'runtime'
    monkeypatch.setattr(scoped, 'validate_runtime', lambda *_: contract.PRODUCER)
    args = [tmp_path/'archive.zip', contract.KEY_PREFIX+target, tmp_path/'consumer',
            producer, state, out, target, contract.CONSUMER, plan]
    assert scoped.dec10_source_workspace(*args) == tmp_path
    args[3] = tmp_path / 'unrelated-producer'
    with pytest.raises(ValueError, match='different isolated paths'):
        scoped.dec10_source_workspace(*args)


def test_delivery_date_cannot_advance_before_actual_close_or_change_original_rebalance(tmp_path):
    next_key=contract.KEY_PREFIX+contract.NEXT_SESSION
    with pytest.raises(ValueError, match='outside its collection window'):
        recovery_target('rebalance_recovery',next_key,contract.NEXT_SESSION,contract.DATE)
    with pytest.raises(ValueError, match='outside its collection window'):
        recovery_target('rebalance_recovery',contract.DISPATCH_KEY,contract.DATE,contract.NEXT_SESSION)
    assert recovery_target('rebalance_recovery',next_key,contract.NEXT_SESSION,contract.NEXT_SESSION)==contract.NEXT_SESSION
    plan=tmp_path/'plan.json'
    plan.write_text(json.dumps(dict(native_plan(contract.NEXT_SESSION),recovery_R=contract.NEXT_SESSION)))
    with pytest.raises(ValueError, match='differs from the original native date'):
        contract.require_plan(plan,contract.NEXT_SESSION)


def test_prior_resume_and_prepared_cannot_become_next_session_qualification(tmp_path):
    resume=tmp_path/'resume.json'
    resume.write_text(json.dumps(dict(target=contract.DATE)))
    assert scoped.dec10_resume_for_delivery(resume,contract.NEXT_SESSION) is None
    assert scoped.dec10_resume_for_delivery(resume,contract.DATE)==resume
    resume.write_text(json.dumps(dict(target=contract.NEXT_SESSION)))
    assert scoped.dec10_resume_for_delivery(resume,contract.NEXT_SESSION)==resume
    prepared=tmp_path/'prepared.json'
    prepared.write_text(json.dumps(dict(schema='microcap_scoped_rebalance_prepared_v1',
        status='prepared_sources_only',target=contract.DATE)))
    with pytest.raises(ValueError,match='another date'):
        scoped.validate_prepared(prepared,tmp_path,contract.NEXT_SESSION,contract.CONSUMER)


def test_default_production_profile_and_new_exact_source_only_profile_stay_distinct():
    config = settings.load(SCRIPTS.parent/'config/microcap_scoped_rebalance.json')
    updated = dict(config, runtime_sha=contract.CONSUMER, producer_sha=contract.PRODUCER)
    settings.validate_settings(updated)
    for value in (dict(config, runtime_sha=contract.CONSUMER), dict(config, producer_sha=contract.PRODUCER)):
        with pytest.raises(ValueError, match='runtime configuration differs'):
            settings.validate_settings(value)
    profile = (SCRIPTS.parent/'config/microcap_local_producer_dec10_20261211.json').read_bytes()
    assert sha256(profile.replace(b'\r\n',b'\n')).hexdigest() == contract.PRODUCER_PROFILE_SHA
    assert json.loads(profile)['formal_deployment_or_seed_activation'] is False


def test_dated_dispatch_and_explicit_pinned_readback_are_separate_from_the_base_config():
    config=SCRIPTS.parent/'config'
    base=config/'microcap_scoped_rebalance.json'
    dated=config/'microcap_dec10_recovery_runtime.json'
    ordinary=dict(base=base,dated=dated,task='rebalance',dispatch_key='',requested_date='',
                   readback_runtime='',artifact_id='',bundle_sha256='',archive_date='')
    assert settings.select_scoped_settings(**ordinary)==(base,settings.load(base),False)
    for target in (contract.DATE,contract.NEXT_SESSION):
        dated_task=dict(ordinary,task='rebalance_recovery',dispatch_key=contract.KEY_PREFIX+target)
        assert settings.select_scoped_settings(**dated_task)==(dated,settings.load(dated),True)
    with pytest.raises(ValueError,match='differs from the dispatch key'):
        settings.select_scoped_settings(**dict(dated_task,requested_date=contract.DATE))
    readback=dict(ordinary,task='scoped_readback',readback_runtime=contract.CONSUMER,artifact_id='123',
                  bundle_sha256='a'*64,archive_date=contract.NEXT_SESSION)
    assert settings.select_scoped_settings(**readback)==(dated,settings.load(dated),False)
    for fields in (dict(artifact_id=''),dict(bundle_sha256=''),dict(archive_date='2026-12-12'),dict(task='rebalance')):
        with pytest.raises(ValueError,match='Exact dated archive readback'):
            settings.select_scoped_settings(**{**readback,**fields})


def test_b703_requires_new_proof_and_e1_namespace_without_invalidating_old_controller(tmp_path):
    current=sha256(Path(handoff.__file__).read_bytes().replace(b'\r\n',b'\n')).hexdigest()
    value=dict(strategy_sha=contract.CONSUMER,handoff_mode=handoff.MODE,as_of_date=contract.NEXT_SESSION,
               period=dict(sha256='a'*64),recovery_controller=dict(revision=handoff.CONTROLLER,source_sha256=current))
    assert handoff.reviewed_controller_identity(value)['source_sha256']==current
    previous=dict(revision=handoff.CONTROLLER,source_sha256=handoff.PRE_DEC10_CONTROLLER)
    for producer in (handoff.RETURN_GUARD_RUNTIME,handoff.DEC01_ARCHIVE_RUNTIME,handoff.NATIVE):
        assert handoff.reviewed_controller_identity(dict(value,strategy_sha=producer,recovery_controller=previous))==previous
    with pytest.raises(ValueError,match='Unreviewed recovery controller'):
        handoff.reviewed_controller_identity(dict(value,recovery_controller=previous))
    with pytest.raises(ValueError,match='lacks its proof'):
        handoff.validate_recovery_payload(dict(value,handoff_mode='native_close_extends_previous'),dict(period=b'{}'))
    p=tmp_path/'checkpoint.json'
    p.write_text(json.dumps(value))
    assert restore.checkpoint_artifact_name(p,handoff.RETURN_GUARD_RUNTIME).startswith(
        'microcap-member-checkpoint-v2-'+handoff.RETURN_GUARD_RUNTIME+'-')
    with pytest.raises(ValueError,match='existing E1 daily namespace'):
        restore.checkpoint_artifact_name(p,contract.CONSUMER)
    assert validate_read_policy(DEC10_FORMAL_READ_POLICY,handoff.RETURN_GUARD_RUNTIME)==DEC10_FORMAL_READ_POLICY


def test_e1_bridge_replays_all_three_states_and_blocks_a_different_reader_result(tmp_path,monkeypatch):
    reader=tmp_path/'exact-reader'
    checkpoint=tmp_path/'checkpoint.json'
    checkpoint.write_text(json.dumps(dict(strategy_sha=contract.CONSUMER)))
    config=tmp_path/'daily.json'
    config.write_text(json.dumps(dict(schema='member_daily_runtime_v1',strategy_sha=handoff.RETURN_GUARD_RUNTIME,
                                      core_strategy_sha=handoff.RETURN_GUARD_RUNTIME)))
    monkeypatch.setattr(bridge.subprocess,'check_output',lambda *a,**kw: handoff.RETURN_GUARD_RUNTIME)
    witnessed=[]
    monkeypatch.setattr(bridge,'validate_checkpoint_directory',lambda path,policy:witnessed.append((path,policy)))
    state=dict(strategy_revision='existing-exact',current_holding='cash',next_holding='cash')
    versions=('v2.0','v2.3','v2.5')
    def calculate(version,module,history,turnover):
        return SimpleNamespace(iloc=[dict(state)]),None
    daily=SimpleNamespace(__file__=reader/'scripts/member_daily_signal.py', VERSIONS=versions,
        load_checkpoint=lambda p:(dict(as_of_date=contract.NEXT_SESSION),None,None,None,None,None,
                                 dict(versions={version:dict(state) for version in versions})),
        native_modules=lambda:{version:None for version in versions}, calculate_native=calculate)
    native=SimpleNamespace(__file__=reader/'scripts/member_period_handoff.py', verify=lambda p:None)
    monkeypatch.setitem(sys.modules,'scripts',SimpleNamespace(member_daily_signal=daily,member_period_handoff=native))
    monkeypatch.setattr(sys,'path',list(sys.path))
    proof=bridge.verify(reader,checkpoint,config)
    assert proof['status']=='exact_e1_reader_verified' and proof['versions']==list(versions)
    assert witnessed==[(checkpoint,DEC10_FORMAL_READ_POLICY)]
    daily.calculate_native=lambda *_:(SimpleNamespace(iloc=[dict(state,next_holding='mismatch')]),None)
    with pytest.raises(ValueError,match='E1 reader native model state differs'):
        bridge.verify(reader,checkpoint,config)


def test_b703_publication_can_only_reuse_receipt_for_its_own_e1_verified_checkpoint(tmp_path):
    checkpoint=tmp_path/'handoff/checkpoint.json'
    checkpoint.parent.mkdir()
    checkpoint.write_bytes(b'exact package checkpoint')
    with pytest.raises(publication.RecoveryError,match='requires_the_verified_e1_checkpoint_receipt'):
        publication.require_b703_e1_publication_receipt(tmp_path,contract.NEXT_SESSION)
    (tmp_path/'e1-reader-verification.json').write_text(json.dumps(dict(status='exact_e1_reader_verified',
        reader_sha=handoff.RETURN_GUARD_RUNTIME,producer_sha=contract.CONSUMER,session=contract.NEXT_SESSION,
        versions=list(handoff.VERSIONS),checkpoint_sha256=sha256(checkpoint.read_bytes()).hexdigest())))
    publication.require_b703_e1_publication_receipt(tmp_path,contract.NEXT_SESSION)
    checkpoint.write_bytes(b'another checkpoint')
    with pytest.raises(publication.RecoveryError,match='differs_from_the_exact_checkpoint'):
        publication.require_b703_e1_publication_receipt(tmp_path,contract.NEXT_SESSION)


def test_old_empty_605177_receipt_does_not_qualify_as_current_source(tmp_path):
    path = tmp_path/'.microcap_index_cache/share_sources/605177.json'
    path.parent.mkdir(parents=True)
    state = dict(schema_version=1, query_end=contract.DATE)
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match='reviewed 605177'):
        scoped.require_dec10_capital_observation(tmp_path)


def test_cross_session_605177_requires_current_native_proof_with_exact_ancestor(tmp_path):
    path=tmp_path/'.microcap_index_cache/share_sources/605177.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(query_end=contract.DATE)))
    with pytest.raises(ValueError,match='independently refreshed'):
        scoped.require_dec10_capital_observation(tmp_path,contract.NEXT_SESSION,
                                                lambda *_: pytest.fail('stale state must fail before readback'))
    path.write_text(json.dumps(dict(query_end=contract.NEXT_SESSION)))
    csv=tmp_path/'.microcap_index_cache/share_change/605177.csv'
    csv.parent.mkdir()
    csv.write_bytes(b'fixture only')
    stdout=tmp_path/'native.json'
    proof=dict(symbol='605177',query_end=contract.NEXT_SESSION,candidate_sha256=sha256(csv.read_bytes()).hexdigest(),
               source_files={})
    def run(label,argv):
        assert label=='readback-605177-current-close' and argv[-1]==contract.NEXT_SESSION
        stdout.write_text(json.dumps(proof))
        return dict(stdout=stdout)
    with pytest.raises(ValueError,match='lacks the exact reviewed Dec 10 capital ancestor'):
        scoped.require_dec10_capital_observation(tmp_path,contract.NEXT_SESSION,run)
    proof['source_files']['observations/20261210-605177/proof.json']='4cd340d7216dc2e25333f1f7c80a405ccdf08fc109efd84ce9fabb00f3dac201'
    assert scoped.require_dec10_capital_observation(tmp_path,contract.NEXT_SESSION,run)==proof


def test_dec11_delivery_stops_before_refresh_without_bound_current_ancestry(tmp_path,monkeypatch):
    plan=tmp_path/'plan.json'
    plan.write_text(json.dumps(native_plan(contract.NEXT_SESSION)))
    monkeypatch.setattr(scoped,'preflight',lambda *_: {})
    monkeypatch.setattr(scoped,'validate_prepared',lambda *_: (dict(files={}),tmp_path/'config.json'))
    with pytest.raises(ValueError,match='requires its own native 605177'):
        scoped.deliver(consumer=tmp_path/'consumer',target=contract.NEXT_SESSION,consumer_sha=contract.CONSUMER,
                       prepared=tmp_path/'prepared',current_checkpoint=tmp_path/'parent',out=tmp_path/'delivery',
                       recovery_plan=plan,run=lambda *_:pytest.fail('delivery reached native refresh'))


def test_warm_receipt_identifies_exact_source_and_still_requires_native_readback():
    proof = dict(step='hydrate', source_run=48593456319, target=contract.DATE,
                 successful_stage_inputs=898, original_boundary_pages=4,
                 stock_objects=77027, archived_quote_objects=8, requires_native_readback=True)
    assert scoped.validate_dec10_source_report(proof, 'hydrate') == proof
    for altered in (dict(proof, requires_native_readback=False), dict(proof, stock_objects=77026)):
        with pytest.raises(ValueError, match='warm input proof differs'):
            scoped.validate_dec10_source_report(altered, 'hydrate')
