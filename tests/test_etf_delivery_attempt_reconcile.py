"""Attempt-specific ETF reconciliation using the live GitHub API response shapes."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("etf_attempt_gate", ROOT / "scripts/check_daily_digest_delivery.py")
gate = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gate
spec.loader.exec_module(gate)

REPO = "liuruojiang/codex-daily-automation-probe"
REPO_ID = 1236131103
WORKFLOW = "etf-allocation-digest.yml"
LEGACY_ARTIFACT = "us-etf-allocation-digest"
SUBJECT = "美股 ETF 与资产配置日报 - "
HEAD = "c" * 40
DAY = "2026-12-05"
ORIGINAL_DAY = "2026-11-16"
ORIGINAL_START = datetime(2026, 11, 16, 1, tzinfo=timezone.utc)
TARGET_START = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)


def stamp(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def metadata(day=DAY):
    return {"subject": SUBJECT + day, "body": f"纯文本 {day}", "html_body": f"<p>{day}</p>", "attachment": None}


class GitHubFixture:
    run_id = 741

    def __init__(self, *, old_conclusion="success"):
        self.attempts = {}
        self.artifacts = []
        self.archives = {}
        self.requests = []
        self.add_attempt(1, ORIGINAL_START, ORIGINAL_DAY, old_conclusion, receipt=old_conclusion == "success")

    def add_attempt(
        self, attempt, start, day, conclusion, *, intent=True, final=False,
        receipt=False, modern=False, jobs_visible=True, recovery_plan=False, receipt_seconds=46,
    ):
        self.attempts[attempt] = (start, conclusion, jobs_visible)
        message = metadata(day)
        intent_data = {
            "schema_version": 1, "status": "send_intent", "family": "etf", "report_date": day,
            "run_id": str(self.run_id), "run_attempt": str(attempt), "head_sha": HEAD, "workflow": WORKFLOW,
            "metadata_sha256": sha(json_bytes(message)),
            "created_at": stamp(start + timedelta(seconds=41)),
        }
        plan = {}
        if recovery_plan:
            plan = {
                "collection_manifest.json": {"schema_version": 2, "run_id": str(self.run_id)},
                "history_before.json": {"phase": "before_build", "items": []},
            }
            intent_data.update(
                collection_manifest_sha256=sha(json_bytes(plan["collection_manifest.json"])),
                history_before_sha256=sha(json_bytes(plan["history_before.json"])),
            )
        if intent:
            self.add_artifact(attempt, f"etf-send-intent-{self.run_id}-{attempt}",
                              {"metadata.json": message, "send_intent.json": intent_data, **plan}, 44)
        if final or receipt:
            values = {"metadata.json": message, **plan}
            if intent:
                values["send_intent.json"] = intent_data
            if receipt:
                values["delivery_receipt.json"] = {
                    "schema_version": 1, "status": "smtp_accepted", "message_id": f"<accepted-{attempt}@example.org>",
                    "accepted_at": stamp(start + timedelta(seconds=receipt_seconds)),
                    "metadata_sha256": sha(json_bytes(message)),
                    "subject_sha256": sha(message["subject"].encode()), "body_sha256": sha(message["body"].encode()),
                }
                if modern:
                    values["delivery_receipt.json"].update(
                        run_id=str(self.run_id), run_attempt=str(attempt), head_sha=HEAD,
                        report_date=day, send_intent_sha256=sha(json_bytes(intent_data)),
                    )
            name = f"etf-delivery-{self.run_id}-{attempt}" if modern else LEGACY_ARTIFACT
            self.add_artifact(attempt, name, values, 55)

    def add_artifact(self, attempt, name, values, seconds):
        artifact_id = 2000 + len(self.artifacts)
        start = self.attempts[attempt][0]
        created = stamp(start + timedelta(seconds=seconds))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as handle:
            for filename, value in values.items():
                handle.writestr(filename, json_bytes(value))
        archive = buffer.getvalue()
        self.artifacts.append({
            "id": artifact_id, "name": name, "created_at": created, "updated_at": created, "expired": False,
            "digest": "sha256:" + sha(archive), "size_in_bytes": len(archive),
            "workflow_run": {"id": self.run_id, "head_sha": HEAD, "head_branch": "main",
                             "repository_id": REPO_ID, "head_repository_id": REPO_ID},
        })
        self.archives[artifact_id] = archive

    def run(self, attempt=None):
        attempt = max(self.attempts) if attempt is None else attempt
        start, conclusion, _ = self.attempts[attempt]
        return {
            "id": self.run_id, "path": f".github/workflows/{WORKFLOW}", "event": "workflow_dispatch",
            "repository": {"full_name": REPO, "id": REPO_ID},
            "head_repository": {"full_name": REPO, "id": REPO_ID},
            "head_branch": "main", "head_sha": HEAD, "workflow_id": 275028279,
            "created_at": stamp(self.attempts[1][0]), "run_started_at": stamp(start),
            "updated_at": stamp(start + timedelta(seconds=60)),
            "run_attempt": attempt, "status": "completed",
            "conclusion": "success" if conclusion in ("success", "skipped") else "failure",
        }

    def jobs(self, attempt):
        start, send_conclusion, visible = self.attempts[attempt]
        if not visible:
            return []

        def step(name, first, last, conclusion="success"):
            return {"name": name, "started_at": stamp(start + timedelta(seconds=first)),
                    "completed_at": stamp(start + timedelta(seconds=last)),
                    "conclusion": conclusion, "status": "completed"}

        return [{
            "id": self.run_id * 10 + attempt, "run_id": self.run_id, "run_attempt": attempt,
            "name": "send", "head_sha": HEAD, "head_branch": "main", "status": "completed",
            "started_at": stamp(start), "completed_at": stamp(start + timedelta(seconds=59)),
            "steps": [
                step("Build US ETF and asset allocation digest", 3, 40),
                step("Check daily delivery evidence", 41, 42),
                step("Preserve send intent before SMTP", 43, 44, "skipped" if send_conclusion == "skipped" else "success"),
                step("Send Gmail", 45, 49, send_conclusion),
                step("Persist digest history", 50, 52, "success" if send_conclusion == "success" else "skipped"),
            ],
        }]

    def pages(self, raw_path, key):
        self.requests.append((raw_path, key))
        path = urlsplit(raw_path)
        if key == "workflow_runs":
            query = parse_qs(path.query).get("created", [""])[0]
            lower = query.removeprefix(">=").split("..")[0]
            return iter([self.run()] if not lower or self.run()["created_at"][:10] >= lower[:10] else [])
        if key == "artifacts":
            return iter(self.artifacts)
        if key == "jobs":
            if match := re.search(r"/attempts/(\d+)/jobs$", path.path):
                return iter(self.jobs(int(match[1])))
            if parse_qs(path.query).get("filter") == ["latest"]:
                return iter(self.jobs(max(self.attempts)))
            return (job for attempt in self.attempts for job in self.jobs(attempt))
        raise AssertionError(f"Unhandled list {raw_path} ({key})")

    def get(self, raw_path, *, raw=False):
        self.requests.append((raw_path, "raw" if raw else "json"))
        path = urlsplit(raw_path)
        if match := re.search(r"/artifacts/(\d+)/zip$", path.path):
            assert raw
            return self.archives[int(match[1])]
        if match := re.search(r"/attempts/(\d+)$", path.path):
            return self.run(int(match[1]))
        if path.path == f"/runs/{self.run_id}":
            return self.run()
        if path.path.endswith("/runs"):
            values = list(self.pages(raw_path, "workflow_runs"))
            return {"total_count": len(values), "workflow_runs": values}
        raise AssertionError(f"Unhandled data {raw_path}")


def test_new_dispatch_detects_todays_successful_rerun_of_old_run():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "success")  # Final upload can fail if the old artifact name already exists.
    result = gate.reconcile_etf(api, REPO, metadata())
    assert result["should_send"] == "false"
    assert result["delivery_state"] == "sent_confirmed"
    assert any("/attempts/2/jobs" in path for path, _ in api.requests)


def test_latest_skipped_attempt_does_not_hide_earlier_accepted_attempt():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", modern=True, receipt=True)
    api.add_attempt(3, TARGET_START + timedelta(minutes=10), DAY, "skipped", intent=False)
    result = gate.reconcile_etf(api, REPO, metadata())
    assert result["should_send"] == "false"
    assert result["delivery_state"] == "sent_confirmed"


def test_history_recovery_keeps_original_attempt_clock_after_later_rerun(tmp_path):
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", modern=True, receipt=True, recovery_plan=True)
    api.add_attempt(3, TARGET_START + timedelta(minutes=10), DAY, "skipped", intent=False)
    assert gate.collect_etf_recovery(api, REPO, date.fromisoformat(DAY), tmp_path) == 1
    recovered = json.loads((tmp_path / "741-2" / "run.json").read_bytes())
    assert recovered["run_attempt"] == 2
    assert recovered["run_started_at"] == stamp(TARGET_START)


def test_complete_acceptance_archive_survives_incomplete_final_diagnostic(tmp_path):
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", modern=True, receipt=True, recovery_plan=True)
    accepted = next(artifact for artifact in api.artifacts if artifact["name"] == f"etf-delivery-{api.run_id}-2")
    with zipfile.ZipFile(io.BytesIO(api.archives[accepted["id"]])) as archive:
        diagnostic = {name: json.loads(archive.read(name)) for name in
                      ("metadata.json", "send_intent.json", "delivery_receipt.json")}
    api.add_artifact(2, f"{LEGACY_ARTIFACT}-{api.run_id}-2", diagnostic, 56)
    assert gate.collect_etf_recovery(api, REPO, date.fromisoformat(DAY), tmp_path) == 1
    recovered = tmp_path / "741-2"
    assert (recovered / "history_before.json").is_file()
    assert (recovered / "collection_manifest.json").is_file()


def test_legacy_rerun_receipt_blocks_duplicates_without_recovering_unbound_history(tmp_path):
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", receipt=True, recovery_plan=True)
    assert gate.reconcile_etf(api, REPO, metadata())["delivery_state"] == "sent_confirmed"
    assert gate.collect_etf_recovery(api, REPO, date.fromisoformat(DAY), tmp_path) == 0


@pytest.mark.parametrize("old_conclusion", ["success", "failure"])
def test_old_other_day_evidence_and_todays_skipped_attempt_allow_send(old_conclusion):
    api = GitHubFixture(old_conclusion=old_conclusion)
    api.add_attempt(2, TARGET_START, DAY, "skipped", intent=False)
    result = gate.reconcile_etf(api, REPO, metadata())
    assert result["should_send"] == "true"
    assert result["delivery_state"] == "not_sent"


def test_old_attempt_without_retained_jobs_or_artifacts_does_not_block_today():
    api = GitHubFixture()
    api.attempts[1] = (ORIGINAL_START, "success", False)
    api.artifacts.clear()
    api.add_attempt(2, TARGET_START, DAY, "skipped", intent=False)
    assert gate.reconcile_etf(api, REPO, metadata())["should_send"] == "true"


def test_skip_current_attempt_only_not_an_older_acceptance_for_today():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "success")
    api.add_attempt(3, TARGET_START + timedelta(minutes=10), DAY, "failure", jobs_visible=False)
    result = gate.reconcile_etf(api, REPO, metadata(), current=(api.run_id, 3))
    assert result["delivery_state"] == "sent_confirmed"
    assert not any("/attempts/3/jobs" in path for path, _ in api.requests)


@pytest.mark.parametrize("diagnostic", [{}, {"metadata.json": metadata()}])
def test_named_diagnostic_artifact_from_skipped_send_does_not_block_retry(diagnostic, tmp_path):
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "skipped", intent=False)
    api.add_artifact(2, f"{LEGACY_ARTIFACT}-{api.run_id}-2", diagnostic, 55)
    assert gate.reconcile_etf(api, REPO, metadata())["should_send"] == "true"
    assert gate.collect_etf_recovery(api, REPO, date.fromisoformat(DAY), tmp_path) == 0


def test_old_receipt_cannot_resolve_todays_uncertain_smtp_attempt():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure")
    with pytest.raises(RuntimeError, match="delivery_unknown"):
        gate.reconcile_etf(api, REPO, metadata())


@pytest.mark.parametrize("http_status", [None, 404, 410])
def test_attempt_specific_accepted_receipt_survives_missing_jobs_index(http_status):
    class MissingJobs(GitHubFixture):
        def pages(self, raw_path, key):
            if http_status and key == "jobs" and "/attempts/2/jobs" in raw_path:
                raise HTTPError(raw_path, http_status, "Jobs index unavailable", None, None)
            return super().pages(raw_path, key)

    api = MissingJobs()
    api.add_attempt(2, TARGET_START, DAY, "failure", modern=True, receipt=True, jobs_visible=False)
    result = gate.reconcile_etf(api, REPO, metadata())
    assert result["should_send"] == "false"
    assert result["delivery_state"] == "sent_confirmed"


def test_intent_without_receipt_or_jobs_index_is_unknown():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", jobs_visible=False)
    with pytest.raises(RuntimeError, match="delivery_unknown"):
        gate.reconcile_etf(api, REPO, metadata())


def test_receipt_cannot_predate_its_own_attempt_even_without_jobs_index():
    api = GitHubFixture()
    api.add_attempt(2, TARGET_START, DAY, "failure", modern=True, receipt=True, jobs_visible=False,
                    receipt_seconds=-10)
    with pytest.raises(RuntimeError, match="delivery_unknown"):
        gate.reconcile_etf(api, REPO, metadata())


@pytest.mark.parametrize("seconds_before_midnight, allowed", [(43, True), (20, False)])
def test_send_after_midnight_uses_finished_build_date_when_available(seconds_before_midnight, allowed):
    api = GitHubFixture()
    midnight_utc = datetime(2026, 12, 4, 16, tzinfo=timezone.utc)
    api.add_attempt(2, midnight_utc - timedelta(seconds=seconds_before_midnight), ORIGINAL_DAY,
                    "failure", intent=False)
    if allowed:
        assert gate.reconcile_etf(api, REPO, metadata())["should_send"] == "true"
    else:
        with pytest.raises(RuntimeError, match="delivery_unknown"):
            gate.reconcile_etf(api, REPO, metadata())


def test_github_filtered_results_cap_is_not_evidence_of_non_delivery():
    class CappedGitHub(GitHubFixture):
        def get(self, raw_path, *, raw=False):
            path = urlsplit(raw_path)
            if path.path.endswith("/runs") and "/workflows/" in path.path:
                page = int(parse_qs(path.query).get("page", [1])[0])
                old_run = {**self.run(), "updated_at": self.run()["created_at"]}
                rows = [{**old_run, "id": 10000 + index} for index in range((page - 1) * 100, page * 100)]
                return {"total_count": 1000, "workflow_runs": rows if page <= 10 else []}
            return super().get(raw_path, raw=raw)

    with pytest.raises(RuntimeError, match="(?i)(?:cap|limit|truncat|incomplete|pagination|enumerated completely)"):
        gate.reconcile_etf(CappedGitHub(), REPO, metadata())


@pytest.mark.parametrize(("edition", "clock", "allowed"), [
    ("2026-12-05", "2026-12-05T07:29:59+08:00", False),
    ("2026-12-05", "2026-12-04T23:30:00+00:00", True),
    ("2026-12-05", "2026-12-05T00:01:00+08:00", False),
    ("2026-12-04", "2026-12-05T08:15:00+08:00", False),
    ("2026-12-05", "2026-12-06T07:30:00+08:00", False),
], ids=["before-window", "opening-in-utc", "last-night-queue", "yesterdays-report", "next-day-window"])
def test_etf_delivery_uses_current_beijing_edition_and_window(edition, clock, allowed):
    day, now = date.fromisoformat(edition), datetime.fromisoformat(clock)
    if allowed:
        gate.verify_etf_delivery_window(day, now=now)
    else:
        with pytest.raises(ValueError, match="today's Beijing report date at or after 07:30"):
            gate.verify_etf_delivery_window(day, now=now)
