"""Cross-task regressions for the original Microcap portfolio follow-up."""
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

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
    return {"status": "PARTIAL", "performance": {"asof": OLD},
            "return_streams": {leg: {DAY: 0.02, NEXT: -0.01} for leg in handoff.VERSIONS},
            "return_source_proofs": {version: {
        "validation_artifact_id": meta["artifact_id"], "artifact_digest": meta["digest"],
        "manifest_sha256": meta["manifest_sha256"], "data_date": meta["archive_date"],
        "sha256": meta["archive_sha256"], "verification_sha256": meta["verification_sha256"],
    } for version in handoff.VERSIONS}}


def projected_returns():
    return {day: {leg: value for leg in handoff.VERSIONS}
            for day, value in ((DAY, 0.02), (NEXT, -0.01))}


def test_rollover_checks_all_three_streams_and_actual_consumer():
    item = snapshot()
    wrong = report_proof(item)
    wrong["return_source_proofs"]["v25"]["artifact_digest"] = "different"
    found = [(item, projected_returns())]
    assert handoff.readback_target(DAY, found, [(NEXT, 7, 8, wrong)])["status"] == "awaiting_portfolio_readback"
    assert handoff.readback_target("2026-12-05", found, [])["status"] == "waiting_for_formal_nav"
    actual = handoff.readback_target(DAY, found, [(NEXT, 7, 8, report_proof(item))])
    assert actual["status"] == "closed"
    assert actual["consumer"] == {"report_date": NEXT, "report_artifact_id": 7,
                                  "report_run_id": 8, "producer_artifact_id": 15,
                                  "portfolio_status": "PARTIAL", "portfolio_performance_asof": OLD,
                                  "portfolio_performance_covers_target": False}


@pytest.mark.parametrize("bad", [None, False, -0.01, float("nan"), float("inf")])
def test_rollover_blocks_missing_or_wrong_target_return(bad):
    item = snapshot()
    report = report_proof(item)
    report["return_streams"]["v25"][DAY] = bad
    actual = handoff.readback_target(DAY, [(item, projected_returns())], [(NEXT, 7, 8, report)])
    assert actual["status"] == "awaiting_portfolio_readback"


def test_later_increment_keeps_whole_archive_identity_for_prior_day():
    item = snapshot()
    report = report_proof(item)
    for proof in report["return_source_proofs"].values():
        proof.update(data_date="2026-12-08", source_data_date=NEXT)
    reports = [("2026-12-08", 7, 8, report)]
    found = [(item, projected_returns())]
    assert handoff.readback_target(DAY, found, reports)["status"] == "closed"
    report["return_source_proofs"]["v20"]["source_data_date"] = DAY
    assert handoff.readback_target(DAY, found, reports)["status"] == "awaiting_portfolio_readback"


def test_conflict_in_one_component_is_not_global_consumption():
    item = snapshot()
    report = report_proof(item)
    report.update(performance={"asof": DAY}, performance_status="CONFLICT_REFERENCE",
                  return_conflicts={"handoff_ICIM": "conflicting"})
    reports = [(DAY, 7, 8, report)]
    found = [(item, projected_returns())]
    current = handoff.readback_target(DAY, found, reports)
    assert current["status"] == "closed"
    assert not current["consumer"]["portfolio_performance_covers_target"]
    report["return_conflicts"]["published_v25"] = "conflicting"
    assert handoff.readback_target(DAY, found, reports)["status"] == "awaiting_portfolio_readback"
    report["return_conflicts"].clear()
    report["return_source_proofs"]["v20"] = None
    assert handoff.readback_target(DAY, found, reports)["status"] == "awaiting_portfolio_readback"


def state_gateway(monkeypatch, raw, *, flat=False):
    class State:
        def artifacts(self, *_):
            return [{"id": 7, "workflow_run": {"id": 8}}]

        def run(self, *_):
            return {"id": 8, "event": "workflow_dispatch"}

        def archive(self, *_):
            return raw if flat else {"portfolio-state.zip": raw}

    monkeypatch.setattr(handoff, "portfolio_authority", lambda *_: True)
    return State()


def test_real_state_envelope_layout_and_receipt_integrity(monkeypatch):
    report = json.dumps(dict(date=DAY, **report_proof(snapshot()))).encode()
    generation = "generations/report-fixture"
    receipt = json.dumps(dict(date=DAY, generation=generation, hashes={"report.json": handoff.hash_bytes(report)})).encode()
    prefix = f"{DAY}/portfolio/"
    files = {prefix + "report.receipt.json": receipt, prefix + generation + "/receipt.json": receipt,
             prefix + generation + "/report.json": report}
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    expected = [(DAY, 7, 8, json.loads(report))]
    assert handoff.consumer_reports(state_gateway(monkeypatch, inner.getvalue()), DAY) == expected
    assert handoff.consumer_reports(state_gateway(monkeypatch, files, flat=True), DAY) == expected
    assert handoff.consumer_reports(state_gateway(monkeypatch, inner.getvalue()), OLD) == []
    files[prefix + generation + "/report.json"] = report + b" "
    with pytest.raises(ValueError, match="report receipt differs"):
        handoff.consumer_reports(state_gateway(monkeypatch, files, flat=True), DAY)
    with pytest.raises(ValueError, match="no formal report receipts"):
        handoff.consumer_reports(state_gateway(monkeypatch, {"other": b""}, flat=True), DAY)
    monkeypatch.setattr(handoff, "PORTFOLIO_EXPANDED_LIMIT", 1)
    with pytest.raises(ValueError, match="oversized"):
        handoff.consumer_reports(state_gateway(monkeypatch, inner.getvalue()), DAY)


@pytest.mark.parametrize("asof", [None, "未确认", "2099-02-30", "20261204", "2026-W49-5"])
def test_consumer_coverage_requires_canonical_trade_date(asof):
    report = {"performance": {"asof": asof}, "status": "PARTIAL"}
    assert not handoff.consumption(DAY, 7, 8, report, 9, DAY)["portfolio_performance_covers_target"]


def test_formal_upload_is_distinct_from_later_delivery_failure():
    run = {"repository": {"full_name": handoff.PORTFOLIO, "id": 6},
           "head_repository": {"full_name": handoff.PORTFOLIO, "id": 6},
           "event": "workflow_dispatch", "path": ".github/workflows/" + handoff.PORTFOLIO_WORKFLOW,
           "display_title": "A-share portfolio delivery " + DAY, "actor": {"login": "liuruojiang"},
           "status": "completed", "conclusion": "failure", "head_branch": "main",
           "id": 8, "run_attempt": 2, "head_sha": "2" * 40}
    item = {"expired": False, "digest": "sha256:" + "4" * 64,
            "created_at": DAY + "T12:00:30Z",
            "workflow_run": {"head_branch": "main", "id": 8, "head_sha": run["head_sha"],
                             "repository_id": 6, "head_repository_id": 6}}
    upload = {"name": "Archive portfolio state", "conclusion": "success", "status": "completed",
              "started_at": DAY + "T12:00:00Z", "completed_at": DAY + "T12:01:00Z"}
    jobs = [{"name": "hosted-report", "run_id": 8, "run_attempt": 2,
             "head_sha": run["head_sha"], "steps": [upload]}]

    class GitHub:
        def items(self, path, field, **kwargs):
            assert path.endswith("/8/jobs") and field == "jobs" and kwargs == {"filter": "all"}
            return jobs

    assert handoff.portfolio_authority(GitHub(), run, item)
    upload["conclusion"] = "skipped"
    assert not handoff.portfolio_authority(GitHub(), run, item)
    upload["conclusion"] = "success"
    upload["completed_at"] = DAY + "T12:00:25Z"
    assert not handoff.portfolio_authority(GitHub(), run, item)


def test_pending_date_is_rechecked_and_closed_by_original_task(monkeypatch, tmp_path):
    gateway = Gateway()
    found = []
    reports = []
    monkeypatch.setattr(handoff, "projections", lambda *_: (found, []))
    monkeypatch.setattr(handoff, "consumer_reports", lambda *_: reports)
    monkeypatch.setattr(handoff, "ready_records", lambda *_: {})
    monkeypatch.setattr(handoff, "daily_projection", lambda *_: [])
    monkeypatch.setattr(handoff, "follow_daily", lambda *_: {"status": "waiting_for_formal_nav"})
    first = handoff.reconcile(gateway, DAY, tmp_path, True)
    assert first["current"]["status"] == "waiting_for_formal_nav" and not gateway.calls
    item = snapshot()
    found.append((item, projected_returns()))
    reports.append((NEXT, 7, 8, report_proof(item)))
    last = handoff.reconcile(gateway, NEXT, tmp_path, True)
    assert last["current"]["status"] == "awaiting_portfolio_performance"
    assert last["current"]["microcap_status"] == "closed"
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


def original_ready_gateway(ready, *, foreign_whole=False):
    gateway = Gateway()
    repo = {"id": 7, "full_name": handoff.MICROCAP}
    run = {"id": 180, "head_sha": "a" * 40, "head_branch": "main", "repository": repo,
           "head_repository": repo, "status": "completed", "conclusion": "success",
           "path": ".github/workflows/" + handoff.MAINTENANCE}
    source = {"id": run["id"], "head_sha": run["head_sha"], "head_branch": run["head_branch"],
              "repository_id": repo["id"], "head_repository_id": repo["id"]}
    ready = {**ready, "schema": "microcap_portfolio_whole_ready_v1", "run_id": run["id"]}
    artifact = {"id": 190, "expired": False, "digest": "sha256:" + "1" * 64,
                "name": handoff.READY, "workflow_run": source}
    whole = {**artifact, "id": ready["whole_artifact_id"], "digest": "sha256:" + "2" * 64,
             "name": "microcap-scoped-whole-v1-" + ready["runtime_sha"]}
    if foreign_whole:
        whole["workflow_run"] = {**source, "head_repository_id": 8}
    content = base64.b64encode(json.dumps({"runtime_sha": handoff.DEC11_BASE_RUNTIME}).encode())
    gateway.artifacts = lambda *_: [artifact]
    gateway.run = lambda *_: run
    gateway.archive = lambda *_: {"microcap-portfolio-whole-ready.json": json.dumps(ready).encode()}
    gateway.json = lambda path: whole if path.endswith(f"/artifacts/{whole['id']}") else {"content": content}
    gateway.dispatch = handoff.Github().dispatch
    return gateway


@pytest.mark.parametrize("runtime, expected_pin",
                         [(handoff.DEC11_READBACK_RUNTIME, True), (handoff.DEC11_BASE_RUNTIME, False)])
def test_formal_ready_dispatch_pins_only_the_reviewed_dec11_archive(monkeypatch, tmp_path, runtime, expected_pin):
    day = "2026-12-11"
    gateway = original_ready_gateway({**READY, "date": day, "runtime_sha": runtime})
    commands = []
    monkeypatch.setattr(handoff.subprocess, "run", lambda command, **_: commands.append(command))
    ready = handoff.ready_records(gateway, {day})[day]
    first = handoff.follow_projection(gateway, tmp_path, ready)
    assert first["status"] == "readback_dispatched"
    assert handoff.follow_projection(gateway, tmp_path, ready)["status"] == "original_dispatch_unconfirmed"
    assert len(commands) == 1
    assert {"task=scoped_readback", "artifact_id=101", "archive_date=2026-12-11",
            "bundle_sha256=" + READY["bundle_sha256"]} <= set(commands[0])
    assert ("readback_runtime_sha=" + handoff.DEC11_READBACK_RUNTIME in commands[0]) is expected_pin
    assert json.loads(Path(first["journal"]).read_bytes())["whole"] == ready


@pytest.mark.parametrize("day, runtime, foreign_whole", [
    ("2026-12-11", handoff.DEC11_READBACK_RUNTIME, True),
    ("2026-12-10", handoff.DEC11_READBACK_RUNTIME, False),
    ("2026-12-14", handoff.DEC11_READBACK_RUNTIME, False),
    ("2026-12-11", "e" * 40, False),
])
def test_dated_readback_rejects_unproven_or_wrong_archives(monkeypatch, tmp_path, day, runtime, foreign_whole):
    gateway = original_ready_gateway({**READY, "date": day, "runtime_sha": runtime}, foreign_whole=foreign_whole)
    monkeypatch.setattr(handoff.subprocess, "run", lambda *_a, **_k: pytest.fail("Dispatched unverifiable archive"))
    if foreign_whole:
        with pytest.raises(ValueError, match="original repository and commit"):
            handoff.ready_records(gateway, {day})
    else:
        ready = handoff.ready_records(gateway, {day})[day]
        assert handoff.follow_projection(gateway, tmp_path, ready)["status"] == "original_runtime_changed"
    assert not list(tmp_path.iterdir())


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


class DailyGateway:
    def __init__(self, *, rebalance=NEXT, state="completed"):
        self.calls = []
        self.history = f"date,price\n{OLD},123\n{DAY},127\n".encode()
        self.period = json.dumps({"effective_from": OLD, "next_rebalance_date": rebalance}).encode()
        period_hash = handoff.hash_bytes(self.period)
        self.strategy = "e" * 40
        self.checkpoint_payload = json.dumps(dict(
            schema="member_daily_checkpoint_v1", as_of_date=DAY, period_status="current",
            strategy_sha=self.strategy, period={"sha256": period_hash},
            history={"sha256": handoff.hash_bytes(self.history)})).encode()
        self.delta = dict(
            schema="microcap_daily_net_v1", date=DAY, previous_date=OLD, validation=False,
            strategy_sha=self.strategy, period_sha256=period_hash, previous_checkpoint_sha256="a" * 64,
            checkpoint_sha256=handoff.hash_bytes(self.checkpoint_payload), checkpoint_artifact_id=17, checkpoint_run_id=8,
            returns={leg: 0.01 for leg in handoff.VERSIONS}, previous_returns={leg: 0.0 for leg in handoff.VERSIONS})
        self.run_value = dict(id=8, run_attempt=1, path=".github/workflows/" + handoff.MEMBER_DAILY, head_branch="main",
                              head_sha="a" * 40, display_title=handoff.scheduled_title(DAY) + "02000Z",
                              repository={"id": 1, "full_name": handoff.MICROCAP, "owner": {"login": "owner"}},
                              head_repository={"id": 1, "full_name": handoff.MICROCAP},
                              event="workflow_dispatch", actor={"login": "owner"}, status=state, conclusion="success")
        workflow_run = {"id": 8, "head_branch": "main", "head_sha": "a" * 40, "repository_id": 1, "head_repository_id": 1}
        self.artifact = dict(id=16, name=handoff.DAILY_NAV + DAY, expired=False, digest="sha256:" + "a" * 64,
                             workflow_run=workflow_run, created_at="2026-12-04T08:01:04Z")
        self.checkpoint = dict(self.artifact, id=17, name=handoff.checkpoint_name(DAY, self.strategy, period_hash))
        self.published = [self.artifact]
        self.original_runs = [self.run_value]
        self.lose_response = False
        self.failed_step = None

    def artifacts(self, _, name):
        assert name == handoff.DAILY_NAV + DAY
        return self.published

    def json(self, path):
        if path.endswith("/artifacts/16"):
            return self.artifact
        if path.endswith("/artifacts/17"):
            return self.checkpoint
        import base64
        return {"content": base64.b64encode(json.dumps({"strategy_sha": self.strategy}).encode())}

    def archive(self, _, item, limit):
        if item["id"] == 17:
            return {"checkpoint.json": self.checkpoint_payload, "period.json": self.period, "history.csv": self.history}
        assert limit == 16_384
        return {"daily-nav.json": json.dumps(self.delta).encode()}

    def run(self, _, run_id):
        return next(run for run in self.original_runs if run["id"] == run_id)

    def items(self, path, *_args, **_kwargs):
        if path.endswith("/jobs"):
            steps = ["Verify close checkpoint candidate", "Publish verified member checkpoint",
                     "Verify original portfolio daily net returns", "Publish original portfolio daily net returns"]
            return [dict(run_id=8, run_attempt=1, head_sha="a" * 40, status="completed",
                         conclusion=self.run_value["conclusion"], steps=[
                dict(name=name, conclusion="failure" if name == self.failed_step else "success",
                     started_at=f"2026-12-04T08:01:0{index}Z",
                     completed_at=f"2026-12-04T08:01:0{index + 1}Z") for index, name in enumerate(steps)])]
        return [self.checkpoint] if path.endswith("/artifacts") else self.original_runs

    def replay_daily(self, key, target):
        self.calls.append((key, target))
        if self.lose_response:
            raise subprocess.TimeoutExpired("replay", 30)


def test_current_scheduled_original_can_read_back_exact_uploaded_bytes(monkeypatch):
    gateway = DailyGateway(state="in_progress")
    monkeypatch.setenv("GITHUB_RUN_ID", "8")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    raw = json.dumps(gateway.delta).encode()
    result = handoff.reconcile(gateway, DAY, current_artifact=16, current_receipt=raw)
    assert result["current"]["status"] == "producer_ready"
    with pytest.raises(ValueError, match="current original receipt"):
        handoff.reconcile(gateway, DAY, current_artifact=16, current_receipt=raw + b" ")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    with pytest.raises(ValueError, match="original producing workflow"):
        handoff.reconcile(gateway, DAY, current_artifact=16, current_receipt=raw)


def test_daily_close_requires_exact_receipt_and_actual_portfolio_coverage(monkeypatch):
    gateway = DailyGateway()
    data, identity = handoff.daily_projection(gateway, DAY)[0]
    report = {
        "performance": {"asof": OLD},
        "return_source_proofs": {leg: {"classification": "verified_member_daily_net_extension_v1",
                                      "daily_nav_sources": [identity]} for leg in handoff.VERSIONS},
        "return_streams": {leg: {DAY: data["returns"][leg]} for leg in handoff.VERSIONS},
    }
    monkeypatch.setattr(handoff, "projections", lambda *_: ([], []))
    monkeypatch.setattr(handoff, "consumer_reports", lambda *_: [(DAY, 9, 10, report)])
    current = handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]
    assert current["status"] == "awaiting_portfolio_performance"
    assert current["microcap_status"] == "closed"
    assert not current["consumer"]["portfolio_performance_covers_target"]
    report["return_conflicts"] = {"cloud_Microcap_returns": "conflicting"}
    assert handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]["status"] == "awaiting_portfolio_readback"
    report["return_conflicts"] = {"handoff_A": "conflicting"}
    proof = report["return_source_proofs"]["v25"]["daily_nav_sources"]
    for key in ("period_sha256", "strategy_sha"):
        proof[0] = dict(identity, **{key: "f" * len(identity[key])})
        assert handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]["status"] == "awaiting_portfolio_readback"
    proof[0] = {key: value for key, value in identity.items() if key not in ("period_sha256", "strategy_sha")}
    assert handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]["status"] == "awaiting_portfolio_readback"
    proof[0] = dict(identity, extra_metadata="allowed")
    report["performance"]["asof"] = DAY
    report["return_streams"]["v25"][DAY] = 0.02
    assert handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]["status"] == "awaiting_portfolio_readback"
    report["return_streams"]["v25"][DAY] = data["returns"]["v25"]
    result = handoff.reconcile(gateway, DAY, inspect_consumer=True)["current"]
    assert result["status"] == "awaiting_portfolio_performance"
    assert result["consumer"]["producer_artifact_id"] == 16


def test_missing_increment_replays_original_checkpoint_only_once(tmp_path):
    gateway = DailyGateway()
    gateway.lose_response = True
    with pytest.raises(subprocess.TimeoutExpired):
        handoff.follow_daily(gateway, tmp_path, DAY)
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "original_dispatch_unconfirmed"
    assert gateway.calls == [("microcap-nav-replay-" + DAY, DAY)]
    receipt = json.loads((tmp_path / ("microcap-nav-replay-" + DAY + ".json")).read_bytes())
    assert receipt["checkpoint_artifact_id"] == 17


def test_daily_replay_is_not_used_on_rebalance_or_with_unconfirmed_checkpoint(tmp_path):
    gateway = DailyGateway(rebalance=DAY)
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "waiting_for_formal_nav"
    gateway = DailyGateway()
    gateway.checkpoint["expired"] = True
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "waiting_for_formal_nav"
    assert not gateway.calls and not list(tmp_path.iterdir())


def test_failed_original_mail_does_not_hide_fully_published_checkpoint_and_net_returns(tmp_path):
    gateway = DailyGateway()
    gateway.run_value["conclusion"] = "failure"
    assert handoff.daily_projection(gateway, DAY)[0][1]["artifact_id"] == 16
    gateway.failed_step = "Verify close checkpoint candidate"
    with pytest.raises(ValueError, match="credible verification and upload"):
        handoff.daily_projection(gateway, DAY)
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "waiting_for_formal_nav"
    assert not gateway.calls
    gateway.failed_step = None
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "readback_dispatched"
    assert gateway.calls == [("microcap-nav-replay-" + DAY, DAY)]


def test_cancelled_originals_do_not_supply_daily_values_or_start_replay(tmp_path):
    gateway = DailyGateway()
    gateway.run_value["conclusion"] = "cancelled"
    with pytest.raises(ValueError, match="not finished"):
        handoff.daily_projection(gateway, DAY)
    assert handoff.follow_daily(gateway, tmp_path, DAY)["status"] == "waiting_for_formal_nav"
    assert not gateway.calls
