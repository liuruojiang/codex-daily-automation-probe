"""Pre-open dispatch window and recoverable original close inputs."""
import hashlib
import io
import json
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from icim_pending_fear_artifact import extract_checkpoint, eligible_producer, UPLOAD
from plan_icim_preopen import plan, verify_uploaded_ledger
import restore_ic_im_v1_4_ledger as ledger
import icim_pending_fear_artifact as pending


def test_friday_pending_on_monday_and_expired_cron():
    now = datetime.fromisoformat("2026-12-07T09:00:03+08:00")
    key = "icim-preopen-2026-12-07"
    assert plan("workflow_dispatch", "", key, now, now)["target_day"] == "2026-12-04"
    assert plan("workflow_dispatch", "", key, now, now.replace(minute=30))["eligible"] == "false"
    assert plan("schedule", "45 0 * * 1-5", "", now, now + timedelta(days=1))["eligible"] == "false"
    with pytest.raises(ValueError):
        plan("workflow_dispatch", "", "icim-preopen-2026-12-04", now, now)


def test_eligible_producer_requires_completed_upload_on_original_main_run():
    rid = 123; repository = "owner/project"; sha = "a" * 40
    stamp = "2026-12-02T12:00:02Z"
    run = dict(id=rid, run_attempt=1, head_sha=sha, head_branch="main",
               path=".github/workflows/ic-im-v1-4-daily-digest.yml", repository={"full_name": repository},
               head_repository={"full_name": repository}, event="workflow_dispatch", status="completed", conclusion="failure")
    art = dict(workflow_run={"id": rid, "head_sha": sha}, created_at=stamp)
    job = dict(name="send", run_id=rid, run_attempt=1, head_sha=sha,
        steps=[{"name": n, "conclusion": "success", "started_at": stamp, "completed_at": stamp}
               for n in ["Verify audited execution source inventory",
                         "Verify v1.4 ledger chain and migration proof before runner import", UPLOAD]])
    assert eligible_producer(run, art, [job], repository)
    assert not eligible_producer({**run, "head_branch": "unreviewed"}, art, [job], repository)
    assert not eligible_producer(run, art, [{**job, "steps": job["steps"][:-1]}], repository)
    assert not eligible_producer(run, {**art, "created_at": "2026-12-02T13:00:00Z"}, [job], repository)


def test_recover_date_and_bytes_preserved_and_digest_required():
    day = "2026-12-02"
    raw = json.dumps({"signal_date": day, "schema": "icim_pending_fear_v1",
                      "parent_digest": "a" * 64, "digest": "b" * 64}).encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(day + ".json", raw)
    blob = stream.getvalue()
    metadata = {"digest": "sha256:" + hashlib.sha256(blob).hexdigest(), "size_in_bytes": len(blob)}
    assert extract_checkpoint(blob, metadata, day) == raw
    with pytest.raises(ValueError):
        extract_checkpoint(blob, {**metadata, "digest": "sha256:" + "0" * 64}, day)
    with pytest.raises(ValueError):
        extract_checkpoint(blob, metadata, "2026-12-03")


def test_original_failed_close_survives_a_rerun_without_another_upload(tmp_path, monkeypatch):
    day, repo, api = "2026-12-02", "owner/repo", "https://api.invalid"
    raw = json.dumps(dict(schema="icim_pending_fear_v1", signal_date=day,
                          parent_digest="a" * 64, digest="b" * 64)).encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(day + ".json", raw)
    blob = stream.getvalue()
    stamp = "2026-12-02T12:00:30Z"
    run = dict(id=55, head_sha="a"*40, head_branch="main", status="completed", conclusion="failure",
               event="schedule", path=ledger.WORKFLOW, repository={"full_name": repo},
               head_repository={"full_name": repo})
    base = f"{api}/repos/{repo}/actions"
    artifact = dict(id=70, name=pending.PREFIX + day, size_in_bytes=len(blob),
                    digest="sha256:" + hashlib.sha256(blob).hexdigest(), expired=False,
                    workflow_run={"id": 55, "head_sha": run["head_sha"]}, created_at=stamp,
                    archive_download_url=base + "/artifacts/70/zip")
    job = dict(name="send", run_id=55, head_sha=run["head_sha"], run_attempt=1,
               steps=[dict(name=name, conclusion="success", started_at=stamp, completed_at=stamp) for name in
                      ("Verify audited execution source inventory",
                       "Verify v1.4 ledger chain and migration proof before runner import", pending.UPLOAD)])
    endpoints = {
        f"{base}/artifacts?name={pending.PREFIX}{day}&per_page=100": dict(total_count=1, artifacts=[artifact]),
        f"{base}/runs/55": dict(run, run_attempt=2),
        f"{base}/runs/55/attempts/2/jobs?per_page=100": dict(total_count=0, jobs=[]),
        f"{base}/runs/55/attempts/1": dict(run, run_attempt=1),
        f"{base}/runs/55/attempts/1/jobs?per_page=100": dict(total_count=1, jobs=[job]),
    }
    monkeypatch.setattr(pending, "read_actions_json", lambda url, _token, **_kw: endpoints[url])
    monkeypatch.setattr(pending, "download", lambda item, _: blob if item == artifact else None)
    target = tmp_path / "pending_fear" / (day + ".json")
    pending.recover(day, target, repo, api, "fixture")
    assert target.read_bytes() == raw


@pytest.mark.parametrize("upload_time, expected_day", [
    ("2026-12-03T01:29:59.999999Z", "2026-12-02"),
    ("2026-12-03T01:30:00Z", "2026-12-01"),
])
def test_normal_evening_restorer_uses_only_on_time_preopen_run(
        tmp_path, monkeypatch, upload_time, expected_day):
    normal = (ROOT / ledger.WORKFLOW).read_text(encoding="utf-8")
    morning = (ROOT / ".github/workflows/ic-im-v1-4-preopen.yml").read_text(encoding="utf-8")
    assert "group: ic-im-v1-4-r1-post-close-digest" in normal and "cancel-in-progress: false" in normal
    assert "uses: ./.github/workflows/ic-im-v1-4-preopen.yml" in normal and "concurrency:" not in morning
    assert "name: " + ledger.ARTIFACT_NAME + "\n" in morning
    assert "verify_uploaded_ledger(" in morning
    repo = "owner/repo"
    urls = {}
    seen = []

    class API(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            seen.append(self.path)
            payload = urls.get(self.path)
            if payload is None:
                self.send_error(404)
                return
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), API) as server:
        api = f"http://127.0.0.1:{server.server_port}"
        base = f"/repos/{repo}/actions"
        candidates = []
        for rid, aid, day, created in [(100, 101, "2026-12-01", "2026-12-01T12:03:00Z"),
                                       (200, 201, "2026-12-02", upload_time)]:
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as packed:
                packed.writestr("latest.json", json.dumps({"verified_day": day}))
                packed.writestr("journal/" + day + ".json", day)
                packed.writestr("migration_record.json", "{}")
            data = archive.getvalue()
            zip_path = f"{base}/artifacts/{aid}/zip"
            origin = {"id": rid, "head_branch": "main", "head_sha": "a" * 40}
            artifact = dict(id=aid, name=ledger.ARTIFACT_NAME, created_at=created, workflow_run=origin,
                            expired=False, size_in_bytes=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest(),
                            archive_download_url=api + zip_path)
            conclusion = "success"
            if rid == 200 and expected_day == "2026-12-01":
                with pytest.raises(RuntimeError, match="not published"):
                    verify_uploaded_ledger(artifact, aid, rid, date(2026, 12, 3))
                conclusion = "failure"
            elif rid == 200:
                verify_uploaded_ledger(artifact, aid, rid, date(2026, 12, 3))
            run = dict(**origin, run_attempt=1, path=ledger.WORKFLOW, status="completed", conclusion=conclusion,
                       repository={"full_name": repo}, head_repository={"full_name": repo}, event="schedule")
            urls[f"{base}/runs/{rid}"] = run
            urls[f"{base}/runs/{rid}/jobs?filter=all&per_page=100"] = {
                "jobs": [{"name": "preopen / confirm", "conclusion": conclusion}], "total_count": 1}
            urls[zip_path] = data
            candidates.append(artifact)
        urls[f"{base}/artifacts?name={ledger.ARTIFACT_NAME}&per_page=100&page=1"] = {"artifacts": candidates}
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        directory = tmp_path / "restored-state"
        monkeypatch.setattr(sys, "argv", ["restore_ic_im_v1_4_ledger.py", "--state-dir", str(directory),
                                         "--required", "--repository", repo, "--token", "test-token",
                                         "--artifact-name", ledger.ARTIFACT_NAME, "--api-url", api])
        try:
            assert ledger.main() == 0
        finally:
            server.shutdown()
            worker.join(5)
    assert json.loads((directory / "latest.json").read_bytes())["verified_day"] == expected_day
    assert (directory / "journal" / (expected_day + ".json")).read_text() == expected_day
    assert sum(url.endswith("/zip") for url in seen) == 1
