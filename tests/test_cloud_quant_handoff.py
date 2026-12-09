"""Check that incomplete or stale cloud handoffs cannot close the current slot."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import microcap_morning_producer_notice as notice
from run_icim_intraday_cloud import report_readback


def test_notice_binding_cannot_close_another_source_or_day(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / 'config' / 'microcap_morning_producer_notice.json'
    raw = path.read_bytes()
    original = json.loads(raw)
    monkeypatch.setattr(notice, 'notice_snapshot',
                        lambda *args: pytest.fail('Wrong source or date reached the native receiver'))
    common = (path, sha256(raw).hexdigest())
    with pytest.raises(ValueError, match='different date or original asset'):
        notice.verify(tmp_path, '2026-12-09', *common,
                      original['source_bundle_sha256'], original['whole_bundle_sha256'])
    with pytest.raises(ValueError, match='different date or original asset'):
        notice.verify(tmp_path, original['target'], *common, '0' * 64, original['whole_bundle_sha256'])


def test_icim_partial_readback_uses_native_product_identity(tmp_path):
    report = tmp_path / 'ic_im_v1_4_realtime_signal.md'
    report.write_bytes(b'partial report')
    anchor = '2026-12-08'
    day = '2026-12-09'
    instant = datetime(2026, 12, 9, 14, 16, tzinfo=ZoneInfo('Asia/Shanghai'))
    ledger = {'verified_day': anchor, 'digest': '1' * 64}
    result = dict(publication_mode='realtime', market_date=day, verified_day=anchor, completed_day=anchor,
                  digest=ledger['digest'], advanced_sessions=0, report_file=report.name, status='partial',
                  incomplete_components=['IC.grid', 'IC.total_futures'], signals={'IC': {}, 'IM': {}},
                  report_sha256=sha256(report.read_bytes()).hexdigest())
    proof = report_readback(tmp_path, result, day, ledger, instant)
    assert proof['status'] == 'partial'
    assert proof['products'] == {'IC': 'partial', 'IM': 'verified'}
    with pytest.raises(ValueError, match='opened ledger'):
        report_readback(tmp_path, dict(result, digest='2' * 64), day, ledger, instant)
    with pytest.raises(ValueError, match='intraday session'):
        report_readback(tmp_path, result, day, ledger, instant.replace(hour=15))
