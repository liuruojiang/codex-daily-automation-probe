"""Exact local reader contract; execution and publication are distinct pins."""
import json
import re
from pathlib import Path


LOCAL_READ_POLICY = {
    'schema': 'member_daily_local_runtime_v1',
    'policy': 'ab214_reads_477_member_checkpoint_v2',
    'execution_strategy_sha': 'ab214c20d92ca9bbda1dde7e447bb153e7f59028',
    'checkpoint_strategy_sha': '4774966da38f0b5af18617f73cc67c39c9e41a8e',
    'core_strategy_sha': 'ad4de441d35442616f91aa613146ffdf8cd479f3',
    'rebalance_producer_shas': [
        '1634a27c5a609a46ab35fc29ca2c65b94182671b',
        '14e9a9fa6f0487f1d5547598435089c43f2f9fd1',
        'a7c1b9ac33454be4367880a0989dfc1466640503',
        '95d896fe58cc7cb84c0fcb7bd76534f62c9430f4',
        '906eca8a5dfede7fa1674fb17cd3c6ce12205e6d','074a40d762df73a09a00369d1cc841645212cf37','8467393b197b91d527395fe2024f6f1988afaced','c16c59411ca8efa86728ed0cc136235be4e60170','712485bd14b5a7d860ccb4ab302a032b0d541e50','df384741530a6fcd27c7526057b552c5ce138d53','ede05731de7c78c9bcf2ebfd8ad5c58ee960a200','b60ebfbc2a821e0fbf08fcd110da1360cfc21400',
    ],
}


MIGRATION_READ_POLICY = {
    'schema': 'member_daily_local_runtime_v1',
    'policy': 'approved_688511_migration_member_checkpoint_v1',
    'execution_strategy_sha': '4608a82dd7a4b3828440523a28e19e0b8e4cbbca',
    'checkpoint_strategy_sha': '4608a82dd7a4b3828440523a28e19e0b8e4cbbca',
    'core_strategy_sha': '4608a82dd7a4b3828440523a28e19e0b8e4cbbca',
    'rebalance_producer_shas': [],
}


RETURN_GUARD_READ_POLICY = {
    **MIGRATION_READ_POLICY,
    'policy': 'approved_688511_published_return_guard_checkpoint_v1',
    'execution_strategy_sha': 'e1e014b9af50eadaa9b52d6f881e3e0855ac4846',
    'checkpoint_strategy_sha': 'e1e014b9af50eadaa9b52d6f881e3e0855ac4846',
    'core_strategy_sha': 'e1e014b9af50eadaa9b52d6f881e3e0855ac4846',
}


NOTICE_RECEIVER_READ_POLICY = {
    **RETURN_GUARD_READ_POLICY,
    'policy': 'published_return_guard_reads_reviewed_notice_receiver_v1',
    'rebalance_producer_shas': ['c169efff1fc266d0b86e26e01a3257cbde382bb4'],
}


DEC01_RECEIVER_READ_POLICY = {
    **NOTICE_RECEIVER_READ_POLICY,
    'policy': 'published_return_guard_reads_dec01_share_receiver_v1',
    'rebalance_producer_shas': [*NOTICE_RECEIVER_READ_POLICY['rebalance_producer_shas'],
                               'f0debc2fd3c9d36cdd25a0677b6b753bba6fae6c'],
}

DEC01_ARCHIVE_READ_POLICY = {
    **DEC01_RECEIVER_READ_POLICY,
    'policy': 'published_return_guard_reads_dec01_archive_receiver_v1',
    'rebalance_producer_shas': [*DEC01_RECEIVER_READ_POLICY['rebalance_producer_shas'],
                               '1af499bbcce60eba035a4b932f74cd7c501d350a'],
}

DEC10_FORMAL_READ_POLICY = {
    **DEC01_ARCHIVE_READ_POLICY,
    'policy': 'published_return_guard_reads_dec10_formal_recovery_v1',
    'rebalance_producer_shas': [*DEC01_ARCHIVE_READ_POLICY['rebalance_producer_shas'],
                               '5264e467ff211d1d09e177bf57a79d67ac5ea5d9'],
}


def validate_read_policy(value, execution_sha=None):
    # Only an exact reviewed reader contract may resolve a namespace.
    if value not in (LOCAL_READ_POLICY, MIGRATION_READ_POLICY, RETURN_GUARD_READ_POLICY, NOTICE_RECEIVER_READ_POLICY,
                     DEC01_RECEIVER_READ_POLICY, DEC01_ARCHIVE_READ_POLICY, DEC10_FORMAL_READ_POLICY) or (execution_sha is not None
            and execution_sha != value['execution_strategy_sha']):
        raise ValueError('Unreviewed member checkpoint reader relationship')
    return dict(value)


def load_read_policy(path, execution_sha=None):
    return validate_read_policy(json.loads(Path(path).read_bytes()), execution_sha)


def local_runtime(automation_root):
    """Keep cloud publication config intact while selecting the local reader."""
    root = Path(automation_root)
    cloud = json.loads((root / 'config/microcap_member_runtime.json').read_bytes())
    path = root / 'config/microcap_member_local_runtime.json'
    if not path.exists():
        return cloud['strategy_sha'], None
    policy = load_read_policy(path)
    if (cloud.get('strategy_sha') != policy['checkpoint_strategy_sha']
            or cloud.get('core_strategy_sha') != policy['core_strategy_sha']):
        raise ValueError('Local checkpoint reader differs from the exact cloud runtime contract')
    return policy['execution_strategy_sha'], path


def validate_checkpoint_payload(checkpoint, policy):
    from microcap_recovery_handoff import DEC10_FORMAL_PRODUCER,M8,M9,M10,M11,M12,M13,M15,M16,M17,MODE
    marker = checkpoint.get('strategy_sha')
    if marker in (M8,M9,M10,M11,M12,M13,M15,M16,M17) and checkpoint.get('handoff_mode')!=MODE:
        raise ValueError('The reviewed M8/M9/M10 producer requires its formal recovery proof route')
    if marker==DEC10_FORMAL_PRODUCER and checkpoint.get('handoff_mode')!=MODE:
        raise ValueError('B703 requires its dated formal recovery proof route')
    if policy is None:
        return
    if marker == policy['core_strategy_sha']:
        return
    if marker not in policy['rebalance_producer_shas']:
        raise ValueError('Checkpoint core identity or reviewed producer differs from the local reader contract')
    # Native R handoff records the exact full-state producer, not the older
    # model-core marker. The 477 daily reader preserves this original lineage.
    if (checkpoint.get('handoff_mode') not in ('native_close_extends_previous', 'same_close_period_switch', 'native_formal_gap_recovery_v1')
            or not isinstance(checkpoint.get('handoff_from'), str)
            or re.fullmatch('[0-9a-f]{64}', checkpoint['handoff_from']) is None):
        raise ValueError('Reviewed rebalance checkpoint lacks its original handoff lineage')
    if checkpoint.get('handoff_mode')=='native_formal_gap_recovery_v1':
        from microcap_recovery_handoff import reviewed_controller_identity
        reviewed_controller_identity(checkpoint)


def validate_checkpoint_core(raw, policy):
    """Authenticate the original payload identity; never rewrite checkpoint bytes."""
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        checkpoint = json.loads(archive.read('checkpoint.json'))
    validate_checkpoint_payload(checkpoint, policy)
    from microcap_recovery_handoff import validate_recovery_payload
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        payload={key:archive.read(checkpoint[key]['path']) for key in ('period','history','turnover','version_state','prices')}
    validate_payload(checkpoint,payload)


def validate_checkpoint_directory(path, policy):
    """Apply the recovery proof gate to cached and freshly restored packages."""
    path = Path(path).resolve()
    checkpoint = json.loads(path.read_bytes())
    validate_checkpoint_payload(checkpoint, policy)
    from microcap_recovery_handoff import validate_recovery_payload
    payload = {}
    for role in ('period', 'history', 'turnover', 'version_state', 'prices'):
        name = checkpoint[role]['path']
        relative = Path(name)
        if (relative.is_absolute() or relative.drive or '..' in relative.parts
                or '\\' in name or ':' in name):
            raise ValueError('Cached recovery payload path escapes its package')
        target = path.parent / relative
        if (not target.resolve().is_relative_to(path.parent)
                or any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction())
                       for p in (target, *target.parents) if p.is_relative_to(path.parent))):
            raise ValueError('Cached recovery payload contains a link or escapes its package')
        payload[role] = target.read_bytes()
    validate_payload(checkpoint, payload)

def validate_payload(checkpoint,payload):
    if checkpoint.get("handoff_mode")=="free_biweekly_open_v1":
        import hashlib
        from microcap_open import verify
        if any(hashlib.sha256(raw).hexdigest()!=checkpoint[k]["sha256"] for k,raw in payload.items()):
            raise ValueError("Corrupt member dependency")
        verify(checkpoint,payload)
    else:
        from microcap_recovery_handoff import validate_recovery_payload
        validate_recovery_payload(checkpoint,payload)
