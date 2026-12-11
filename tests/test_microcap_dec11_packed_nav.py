import sys
from pathlib import Path
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import microcap_dec11_packed_nav as packed
from microcap_scoped_settings import select_scoped_settings


BASE = ROOT / 'config' / 'microcap_scoped_rebalance.json'
DATED = ROOT / 'config' / 'microcap_dec10_recovery_runtime.json'


def select(**overrides):
    args = dict(task='scoped_acceptance', dispatch_key=packed.DISPATCH_KEY,
                requested_date='', readback_runtime='', artifact_id='',
                bundle_sha256='', archive_date='')
    args.update(overrides)
    return select_scoped_settings(BASE, DATED, **args)


def test_packed_acceptance_keeps_existing_route_isolation():
    path, config, is_rebalance_recovery = select()
    assert path == DATED
    assert (config['runtime_sha'], config['producer_sha']) == (packed.CONSUMER, packed.PRODUCER)
    assert is_rebalance_recovery is False
    assert select(dispatch_key='ordinary-scoped-acceptance')[0] == BASE


@pytest.mark.parametrize('overrides', [
    {'task': 'scoped_readback'},
    {'archive_date': packed.DATE},
    {'artifact_id': str(packed.ARTIFACT_ID)},
    {'bundle_sha256': packed.ARCHIVE_SHA},
])
def test_packed_acceptance_cannot_expand_its_inputs(overrides):
    with pytest.raises(ValueError, match='Packed NAV acceptance requires'):
        select(**overrides)


def test_unbound_manifest_cannot_write_an_inner_archive(tmp_path):
    outer = tmp_path / 'untrusted.zip'
    destination = tmp_path / 'candidate.zip'
    with zipfile.ZipFile(outer, 'w') as archive:
        archive.writestr(packed.MANIFEST, '{}')
    with pytest.raises(ValueError, match='seal manifest SHA differs'):
        packed.unpack(outer, destination)
    assert not destination.exists()
