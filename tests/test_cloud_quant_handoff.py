"""Check that incomplete or stale cloud handoffs cannot close the current slot."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import microcap_morning_producer_notice as notice
import run_microcap_morning_cloud as morning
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

@pytest.mark.parametrize("checkpoint_status, reason, retried", [
    ("interrupted_after_symbol", None, True),
    ("incomplete", "ReadTimeout", True),
    ("incomplete", "ValueError", False),
])
def test_cloud_source_resumes_only_recoverable_native_checkpoint(monkeypatch, tmp_path,
                                                                checkpoint_status, reason, retried):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 10, 9, 45, tzinfo=tz)

    monkeypatch.setattr(morning, "datetime", Clock)
    target, scope = "2026-12-09", "scope"
    command, receipt, calls = ["one original native command"], {}, []
    checkpoint = dict(target=target, scope_sha256=scope, status=checkpoint_status,
                      notice_status="complete", current_names_status="complete",
                      metadata_status="complete",
                      failures={"301272": {"share": {"error_type": reason}}} if reason else {})

    def execute(stage, native_command, out, *, timeout):
        assert (native_command, out) == (command, tmp_path)
        calls.append(stage)
        if len(calls) == 1:
            (tmp_path / "progress.json").write_text(json.dumps(checkpoint))
            raise subprocess.CalledProcessError(1, command)
        (tmp_path / "result.json").write_text(json.dumps(dict(checkpoint, reused_stages=902)))

    if retried:
        morning.native_maintenance(command, tmp_path, tmp_path, target, scope, receipt, native=execute)
        assert calls == ["maintain", "maintain-resume"]
        assert receipt["maintenance_attempts"][1]["reused_stages"] == 902
    else:
        with pytest.raises(subprocess.CalledProcessError):
            morning.native_maintenance(command, tmp_path, tmp_path, target, scope, receipt, native=execute)
        assert calls == ["maintain"]
        assert receipt["maintenance_attempts"][0]["gaps"] == {"301272": {"share": "ValueError"}}

def test_new_approved_notice_pair_does_not_depend_on_previous_binding(monkeypatch, tmp_path):
    import microcap_scoped_inputs

    target = "2026-12-09"
    pin = dict(target=target, runtime_sha="b"*40, producer_commit="c"*40, sha256="d"*64)
    manifest = dict(target=target, runtime_sha=pin["runtime_sha"], producer_commit=pin["producer_commit"],
                    scope_sha256="a"*64, producer_context=dict(runtime_sha=pin["runtime_sha"], scope_sha256="a"*64))
    bundle = tmp_path / "approved-source.zip"
    with ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    monkeypatch.setattr(microcap_scoped_inputs, "read_bundle", lambda *args: (manifest, {}, pin["sha256"]))
    monkeypatch.setattr(notice, "notice_snapshot", lambda *args: (["notice", "f"*64], {"notice": "f"*64}))
    monkeypatch.setattr(notice, "whole_coverage", lambda *args: "e"*64)
    bound = notice.bind_approved_pair(tmp_path, target, bundle, pin, "whole.zip", "1"*64)
    assert bound["status"] == "bound_exact_approved_pair"
    assert bound["target"] == target and bound["notice_objects"] == 1
    with pytest.raises(ValueError, match="differs from its formal pointer"):
        notice.bind_approved_pair(tmp_path, target, bundle, dict(pin, producer_commit="0"*40),
                                  "whole.zip", "1"*64)
