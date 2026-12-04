"""Cross-task regressions for the original Microcap portfolio follow-up."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_microcap_portfolio_handoff as handoff


DAY = "2026-12-04"
NEXT = "2026-12-07"
OLD = "2026-12-03"
READY = {"date": DAY, "whole_artifact_id": 101, "bundle_sha256": "c" * 64, "runtime_sha": "b" * 40}


class Gateway:
    def __init__(self):
        self.runs = []
        self.calls = []
        self.artifacts = []
        self.dispatch_lost = False

    def items(self, path, *_args, **_kwargs):
        return self.artifacts if path.endswith("/artifacts") else self.runs

    def json(self, _):
        import base64
        return {"content": base64.b64encode(json.dumps({"runtime_sha": READY["runtime_sha"]}).encode())}

    def dispatch(self, key, ready):
        self.calls.append(("dispatch", key, ready))
        if self.dispatch_lost:
            raise subprocess.TimeoutExpired("dispatch", 10)

    def rerun(self, number):
        self.calls.append(("rerun", number))


def snapshot():
    return {"artifact_id": 15, "archive_date": NEXT, "archive_sha256": "c" * 64,
            "digest": "sha256:" + "b" * 64, "manifest_sha256": "a" * 64, "verification_sha256": "f" * 64}


def report_proof(meta):
    return {"return_source_proofs": {version: {
        "validation_artifact_id": meta["artifact_id"], "artifact_digest": meta["digest"],
        "manifest_sha256": meta["manifest_sha256"], "data_date": meta["archive_date"],
        "sha256": meta["archive_sha256"], "verification_sha256": meta["verification_sha256"],
    } for version in handoff.VERSIONS}}


def test_rollover_checks_all_three_streams_and_actual_consumer():
    item = snapshot()
    wrong = report_proof(item)
    wrong["return_source_proofs"]["v25"]["artifact_digest"] = "different"
    found = [(item, {DAY, NEXT})]
    assert handoff.readback_target(DAY, found, [(NEXT, 7, 8, wrong)])["status"] == "awaiting_portfolio_readback"
    assert handoff.readback_target("2026-12-05", found, [])["status"] == "waiting_for_formal_nav"
    actual = handoff.readback_target(DAY, found, [(NEXT, 7, 8, report_proof(item))])
    assert actual["status"] == "closed"
    assert actual["consumer"] == {"report_date": NEXT, "report_artifact_id": 7,
                                  "report_run_id": 8, "producer_artifact_id": 15}


def test_pending_date_is_rechecked_and_closed_by_original_task(monkeypatch, tmp_path):
    gateway = Gateway()
    found = []
    reports = []
    monkeypatch.setattr(handoff, "projections", lambda *_: (found, []))
    monkeypatch.setattr(handoff, "consumer_reports", lambda *_: reports)
    monkeypatch.setattr(handoff, "ready_records", lambda *_: {})
    first = handoff.reconcile(gateway, DAY, tmp_path, True)
    assert first["current"]["status"] == "waiting_for_formal_nav" and not gateway.calls
    item = snapshot()
    found.append((item, {DAY, NEXT}))
    reports.append((NEXT, 7, 8, report_proof(item)))
    last = handoff.reconcile(gateway, NEXT, tmp_path, True)
    assert last["current"]["status"] == "closed"
    original = json.loads((tmp_path / (DAY + ".json")).read_bytes())
    assert original["consumer"]["report_date"] == NEXT and not gateway.calls


def test_december_3_remains_with_original_backfill_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(handoff, "projections", lambda *_: ([], []))
    monkeypatch.setattr(handoff, "ready_records", lambda *_: pytest.fail("Competing with original backfill"))
    gateway = Gateway()
    result = handoff.reconcile(gateway, OLD, tmp_path, True)
    assert result["current"]["status"] == "waiting_for_formal_nav"
    assert not list(tmp_path.glob("*.json")) and not gateway.calls


def test_network_lost_after_one_dispatch_does_not_send_another(tmp_path):
    gateway = Gateway()
    gateway.dispatch_lost = True
    with pytest.raises(subprocess.TimeoutExpired):
        handoff.follow_projection(gateway, tmp_path, READY)
    assert handoff.follow_projection(gateway, tmp_path, READY)["status"] == "original_dispatch_unconfirmed"
    assert len(gateway.calls) == 1


def test_missing_projection_retries_original_run_only_once(tmp_path):
    gateway = Gateway()
    gateway.runs = [{"id": 123, "display_title": "microcap-dispatch:portfolio-nav-readback-101",
                     "status": "completed", "conclusion": "failure", "run_attempt": 1}]
    assert handoff.follow_projection(gateway, tmp_path, READY)["status"] == "original_readback_retry_dispatched"
    assert handoff.follow_projection(gateway, tmp_path, READY)["status"] == "readback_needs_review"
    assert gateway.calls == [("rerun", 123)]


def test_ambiguous_or_already_published_readback_never_retries(tmp_path):
    gateway = Gateway()
    active = {"id": 123, "display_title": "microcap-dispatch:portfolio-nav-readback-101",
              "status": "in_progress", "run_attempt": 1}
    gateway.runs = [active]
    assert handoff.follow_projection(gateway, tmp_path, READY)["status"] == "readback_pending"
    gateway.runs.append(dict(active, id=124))
    with pytest.raises(ValueError, match="Multiple"):
        handoff.follow_projection(gateway, tmp_path, READY)
    gateway.runs = [dict(active, status="completed", conclusion="success")]
    gateway.artifacts = [{"name": handoff.NAV, "expired": False}]
    assert handoff.follow_projection(gateway, tmp_path, READY)["status"] == "readback_projection_requires_verification"
    assert gateway.calls == []


def test_cloud_entries_keep_nav_check_out_of_original_send_and_refresh():
    import yaml
    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    daily = yaml.load((workflows / "microcap-member-daily.yml").read_bytes(), Loader=yaml.BaseLoader)
    steps = daily["jobs"]["send"]["steps"]
    names = [step["name"] for step in steps if "name" in step]
    assert names.index("Mark digest delivered") < names.index("Check the portfolio NAV handoff at the original close")
    check = next(step for step in steps if step.get("id") == "portfolio_nav_handoff")
    assert "--state" not in check["run"] and "refresh-all" not in check["run"]
    assert "inputs.external_schedule" in check["if"] and "steps.session.outputs.trading" in check["if"]
