from __future__ import annotations

import base64
import hashlib
import json
import sys
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import recover_etf_delivery_history as recovery


DAY = date(2026, 12, 5)
HEAD = "a" * 40


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def history_row(number, day=DAY):
    return {"sent_date": day.isoformat(), "source": "ETF forum", "title": f"ETF research {number}",
            "url": f"https://example.org/{number}"}


def history_doc(*rows):
    return encoded({"items": list(rows), "kept_field": True})


def evidence(directory, *, attempt=1, bound=False):
    run = {"id": 5, "run_attempt": attempt, "head_sha": HEAD, "created_at": "2026-12-05T01:44:00Z",
           "updated_at": "2026-12-05T01:47:00Z", "send_started_at": "2026-12-05T01:46:00Z",
           "send_completed_at": "2026-12-05T01:46:02Z"}
    items = [{key: value for key, value in history_row(number).items() if key != "sent_date"} for number in (1, 2)]
    for item in items:
        item.update(published="2026-12-04T23:00:00Z", summary="A forum entry for this delivery contract.")
    text = "\n".join(f"- 链接：{item['url']}" for item in items)
    html = "<ul>" + "".join(f'<li>链接：<a href="{item["url"]}">{item["title"]}</a></li>' for item in items) + "</ul>"
    metadata = {"subject": f"美股 ETF 与资产配置日报 - {DAY.isoformat()}", "body": text,
                "html_body": html, "attachment": None}
    source = "forum|fixture|https://example.org/forum"
    manifest = {"schema_version": 2, "decision_policy": "etf-candidates-v1", "capture_mode": "build_snapshot",
                "run_id": str(run["id"]), "head_sha": HEAD, "cutoff_utc": "2026-12-05T01:44:10Z",
                "captured_at_utc": "2026-12-05T01:45:00Z", "body_sha256": digest(text.encode()),
                "configured_sources": [source], "selected_items": items, "history_added_items": items,
                "source_audit": [{"source_id": source, "coverage": "complete", "evidence": {"captured_count": 2}}],
                "candidates": [{**item, "source_id": source, "pipeline_decision": {"reason": "rendered"}} for item in items]}
    before = {"phase": "before_build", "head_sha": HEAD, "items": []}
    intent = {"schema_version": 1, "status": "send_intent", "family": "etf", "report_date": DAY.isoformat(),
              "run_id": str(run["id"]), "run_attempt": str(attempt), "head_sha": HEAD,
              "workflow": "etf-allocation-digest.yml", "metadata_sha256": digest(encoded(metadata)),
              "created_at": "2026-12-05T01:46:00.200Z"}
    receipt = {"schema_version": 1, "status": "smtp_accepted", "message_id": "<test@example.org>",
               "accepted_at": "2026-12-05T01:46:00Z", "metadata_sha256": digest(encoded(metadata)),
               "subject_sha256": digest(metadata["subject"].encode()), "body_sha256": digest(text.encode())}
    if bound:
        manifest.update(run_attempt=str(attempt), html_body_sha256=digest(html.encode()))
        intent.update(collection_manifest_sha256=digest(encoded(manifest)), history_before_sha256=digest(encoded(before)))
        receipt.update(run_id=str(run["id"]), run_attempt=str(attempt), head_sha=HEAD,
                       report_date=DAY.isoformat(), send_intent_sha256=digest(encoded(intent)), recipient_count=1)
    documents = {"run.json": run, "metadata.json": metadata, "collection_manifest.json": manifest,
                 "history_before.json": before, "send_intent.json": intent, "delivery_receipt.json": receipt}
    for name, value in documents.items():
        (directory / name).write_bytes(encoded(value))
    return run


@pytest.mark.parametrize("attempt,bound", [(1, False), (1, True), (2, True)])
def test_receipt_derives_exact_delivery_rows_in_original_order(tmp_path, attempt, bound):
    run = evidence(tmp_path, attempt=attempt, bound=bound)
    assert recovery.verify_delivery(tmp_path, run) == recovery.DeliveredReport(DAY, [history_row(1), history_row(2)])


@pytest.mark.parametrize(("name", "key", "replacement"), [
    ("metadata.json", "body", "Different build"),
    ("delivery_receipt.json", "run_attempt", "1"),
    ("send_intent.json", "created_at", "2026-12-05T01:45:00Z"),
    ("collection_manifest.json", "history_added_items", []),
    ("history_before.json", "items", [{"sent_date": "2026-12-03"}]),
])
def test_cannot_recover_mismatched_delivery_documents(tmp_path, name, key, replacement):
    run = evidence(tmp_path, attempt=2, bound=True)
    document = tmp_path / name
    fields = json.loads(document.read_bytes())
    document.write_bytes(encoded({**fields, key: replacement}))
    with pytest.raises((ValueError, RuntimeError)):
        recovery.verify_delivery(tmp_path, run)


def test_missing_or_unbound_repeat_receipt_cannot_authorize_recovery(tmp_path):
    run = evidence(tmp_path, attempt=2)
    with pytest.raises((ValueError, RuntimeError)):
        recovery.verify_delivery(tmp_path, run)
    (tmp_path / "delivery_receipt.json").unlink()
    with pytest.raises(FileNotFoundError):
        recovery.verify_delivery(tmp_path, run)


def test_recovery_refuses_receipt_outside_actual_send_step(tmp_path):
    run = evidence(tmp_path, bound=True)
    with pytest.raises(ValueError, match="timestamps disagree"):
        recovery.verify_delivery(tmp_path, {**run, "send_started_at": "2026-12-05T01:46:05Z"})


def test_partial_history_is_repaired_in_sent_order_and_remains_idempotent():
    other_date = history_row(9, date(2026, 12, 6))
    old_row = history_row(1, date(2025, 11, 15))
    report = recovery.DeliveredReport(DAY, [history_row(n) for n in range(1, 6)])
    base = history_doc(old_row, history_row(2), history_row(4), other_date)
    merged, new_rows = recovery.merge_history(base, [report, report], None)
    document = json.loads(merged)
    assert document["items"] == [old_row, *report.rows, other_date]
    assert new_rows == 3
    assert document["kept_field"] is True
    assert recovery.merge_history(merged, [report], None) == (merged, 0)


@pytest.mark.parametrize("current", [
    [{**history_row(1), "title": "Unexpected title"}],
    [history_row(2), history_row(1)],
    [history_row(1), history_row(1)],
])
def test_conflicting_committed_rows_are_not_rewritten(current):
    report = recovery.DeliveredReport(DAY, [history_row(1), history_row(2)])
    with pytest.raises(ValueError, match="history conflict"):
        recovery.merge_history(history_doc(*current), [report], None)


def test_old_records_are_preserved_in_recovery_but_can_expire_on_current_delivery():
    old = history_row(4, date(2023, 1, 1))
    base = history_doc(old)
    report = recovery.DeliveredReport(DAY, [history_row(1)])
    assert json.loads(recovery.merge_history(base, [report], None)[0])["items"] == [old, *report.rows]
    assert json.loads(recovery.merge_history(base, [report], date(2024, 1, 1))[0])["items"] == report.rows


class Remote:
    def __init__(self, events):
        self.data = history_doc()
        self.revision = 0
        self.events = list(events)
        self.writes = 0
        self.reads = 0

    def read(self):
        self.reads += 1
        return str(self.revision), self.data

    def replace(self, sha, content):
        self.writes += 1
        assert sha == str(self.revision)
        outcome = self.events.pop(0) if self.events else "success"
        if outcome == "conflict":
            self.data = history_doc(history_row(81, date(2026, 12, 3)))
            self.revision += 1
            raise urllib.error.HTTPError("https://api.github.com/fixture", 409, "conflict", {}, None)
        if outcome == "validation_error":
            raise urllib.error.HTTPError("https://api.github.com/fixture", 422, "invalid", {}, None)
        self.data = content
        self.revision += 1
        if outcome == "lost_response":
            raise TimeoutError("response lost")


@pytest.mark.parametrize("events,writes", [(["conflict", "lost_response"], 2), (["lost_response"], 1)])
def test_cas_rereads_after_conflict_or_lost_success(events, writes):
    remote = Remote(events)
    report = recovery.DeliveredReport(DAY, [history_row(1), history_row(2)])
    content, count = recovery.sync_history(remote, [report], None)
    assert count == 2
    assert remote.writes == writes
    assert remote.reads == writes + 1
    other = [history_row(81, date(2026, 12, 3))] if writes == 2 else []
    assert json.loads(content)["items"] == [*other, *report.rows]
    assert recovery.sync_history(remote, [report], None) == (content, 0)


def test_same_sha_validation_failure_is_not_retried():
    remote = Remote(["validation_error"])
    with pytest.raises(urllib.error.HTTPError, match="422"):
        recovery.sync_history(remote, [recovery.DeliveredReport(DAY, [history_row(1)])], None)
    assert remote.writes == 1 and remote.reads == 2


def test_read_only_sync_never_applies_proposed_remote_rows(tmp_path, monkeypatch):
    root = tmp_path / "staged"
    directory = root / "5-1"
    directory.mkdir(parents=True)
    evidence(directory, bound=True)
    local = tmp_path / "digest_history" / "etf.json"
    remote = Remote([])
    monkeypatch.setattr(recovery, "MainHistory", lambda _token: remote)
    monkeypatch.setenv("GITHUB_REPOSITORY", recovery.REPOSITORY)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/test")
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    monkeypatch.setattr(sys, "argv", ["recover", "--evidence-dir", str(root), "--history", str(local), "--read-only"])
    assert recovery.main() == 0
    assert local.read_bytes() == remote.data and remote.writes == 0


def test_github_contents_read_verifies_blob_response_and_falls_back(monkeypatch):
    github = recovery.MainHistory("test-only")
    raw = history_doc(history_row(1))
    sha = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    identity = {"type": "file", "path": recovery.HISTORY_PATH, "sha": sha, "encoding": "none"}
    blob = {"sha": sha, "encoding": "base64", "content": base64.b64encode(raw).decode()}
    requests = []

    def service(path):
        requests.append(path)
        return blob if path.startswith("/git/blobs/") else identity

    monkeypatch.setattr(github, "_request", service)
    assert github.read() == (sha, raw)
    assert requests == [f"/contents/{recovery.HISTORY_PATH}?ref=main", f"/git/blobs/{sha}"]
    blob["content"] = base64.b64encode(b"mismatched").decode()
    with pytest.raises(ValueError, match="blob hash mismatch"):
        github.read()


def test_current_attempt_uses_fixed_api_identity_and_live_upper_bound(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_SHA", HEAD)

    class GitHub:
        def get(self, path):
            assert path == "/runs/5/attempts/2"
            return {"id": 5, "run_attempt": 2, "head_sha": HEAD, "head_branch": "main", "event": "workflow_dispatch",
                    "path": recovery.WORKFLOW_PATH, "updated_at": "2026-12-05T01:45:00Z",
                    "repository": {"full_name": recovery.REPOSITORY}, "head_repository": {"full_name": recovery.REPOSITORY}}

    now = datetime(2026, 12, 5, 1, 47, tzinfo=timezone.utc)
    assert recovery._current_run(GitHub(), now)["updated_at"] == now.isoformat()
