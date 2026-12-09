"""Pre-open dispatch window and recoverable original close inputs."""
import hashlib
import io
import json
import re
import shutil
import subprocess
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import types
import zipfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from icim_pending_fear_artifact import extract_checkpoint, eligible_producer, UPLOAD
from plan_icim_preopen import plan, verify_uploaded_ledger
import restore_ic_im_v1_4_ledger as ledger
import icim_pending_fear_artifact as pending
from verify_icim_preopen_recovery import submitted_observation


def test_changed_workflow_shell_blocks_preserve_heredoc_delimiters():
    bash = shutil.which("bash")
    assert bash
    for filename, job_name, selected in (
        ("ic-im-v1-4-delivery-readiness.yml", "readiness", {"Validate the normal digest and dated marker without publishing"}),
        ("ic-im-v1-4-daily-digest.yml", "send", {"Run IC/IM signal", "Verify complete chain and original pending checkpoint"}),
        ("ic-im-v1-4-preopen.yml", "confirm", {"Check GitHub recorded the official ledger before the opening",
                                               "Check GitHub recorded the expired ledger during the session"}),
    ):
        jobs = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))["jobs"]
        scripts = [step["run"] for step in jobs[job_name]["steps"] if step.get("name") in selected]
        assert len(scripts) == len(selected)
        for script in scripts:
            source = re.sub(r"\$\{\{.*?\}\}", "fixture", script)
            result = subprocess.run([bash, "-n"], input=source, capture_output=True, text=True)
            assert result.returncode == 0 and not result.stderr, result.stderr


def test_friday_pending_on_monday_and_expired_cron():
    now = datetime.fromisoformat("2026-12-07T09:00:03+08:00")
    key = "icim-preopen-2026-12-07"
    assert plan("workflow_dispatch", "", key, now, now)["target_day"] == "2026-12-04"
    assert plan("workflow_dispatch", "", key, now, now.replace(minute=30))["eligible"] == "false"
    assert plan("schedule", "45 0 * * 1-5", "", now, now + timedelta(days=1))["eligible"] == "false"
    with pytest.raises(ValueError):
        plan("workflow_dispatch", "", "icim-preopen-2026-12-04", now, now)


def test_expiry_window_is_separate_from_preopen():
    now = datetime.fromisoformat("2026-12-07T09:35:00+08:00")
    assert plan("schedule", "35 1 * * 1-5", "", now, now, expiry=True) == {
        "eligible": "true", "execution_day": "2026-12-07", "target_day": "2026-12-04", "expiry": "true"}
    assert plan("workflow_dispatch", "", "icim-expiry-2026-12-07", now, now, expiry=True)["eligible"] == "true"
    with pytest.raises(ValueError):
        plan("workflow_dispatch", "", "icim-preopen-2026-12-07", now, now, expiry=True)
    with pytest.raises(ValueError):
        plan("schedule", "35 1 * * 1-5", "", now, now)
    assert plan("schedule", "35 1 * * 1-5", "", now, now.replace(hour=15), expiry=True)["eligible"] == "false"


def test_original_expiry_attempt_and_upload_time():
    run = dict(id=123, run_attempt=1, head_sha="a" * 40, created_at="2026-12-03T01:35:00Z")
    stamp = "2026-12-03T01:36:00Z"
    artifact = dict(workflow_run=dict(id=123, head_sha=run["head_sha"]), created_at=stamp)
    steps = ["Verify the same immutable execution source as the close", "Expire unconfirmed grid after opening",
             "Preserve recovery receipt and source identity", "Upload verified expired-grid ledger",
             "Check GitHub recorded the expired ledger during the session"]
    job = dict(name="preopen / confirm", run_id=123, run_attempt=1, head_sha=run["head_sha"],
               status="completed", steps=[dict(name=name, conclusion="success", started_at=stamp, completed_at=stamp)
                                          for name in steps])
    assert ledger.verify_original_morning_upload(run, artifact, [job])
    assert not ledger.verify_original_morning_upload(run, artifact, [{**job, "run_attempt": 2}])
    assert not ledger.verify_original_morning_upload(run, artifact, [{**job, "steps": job["steps"][:-1]}])
    assert not ledger.verify_original_morning_upload(run, {**artifact, "created_at": "2026-12-03T01:29:59Z"}, [job])


def test_registered_local_observation_fails_closed_on_wrong_actor_clock_and_pin(monkeypatch):
    stamps = ["2026-12-03T09:01:00+08:00","2026-12-03T09:01:01+08:00",
              "2026-12-03T09:01:02+08:00","2026-12-03T09:01:03+08:00"]
    note = {"schema": "icim_preopen_observation_v1", "strategy_sha": "a"*40,
            "execution_day": "2026-12-03", "signal_date": "2026-12-02", "started_at": stamps[0],
            "finished_at": stamps[3], "observation": {"fear_fetch_started_at": stamps[1],
                "fear_retrieved_at": stamps[2], "fear_data_date": "2026-12-02",
                "fear_fallback_applied": False, "fear_greed_index": 22.1}}
    validated = []
    monkeypatch.setitem(sys.modules, "ic_im_fear_grid_v1", types.SimpleNamespace(
        validate_source_evidence=lambda *a, **kw: validated.append(a[0])))
    day = date(2026, 12, 3)
    deadline = datetime.fromisoformat("2026-12-03T09:30:00+08:00")
    accepted = datetime.fromisoformat("2026-12-03T09:02:00+08:00")
    checked = datetime.fromisoformat("2026-12-03T09:03:00+08:00")
    def verify(payload, *, actor="liuruojiang", finish=checked, receive=accepted):
        return submitted_observation(json.dumps(payload), day, "2026-12-02", deadline,
                                     "a"*40, receive, finish, actor, "liuruojiang")
    assert verify(note) == note["observation"]
    assert validated[0]["signal_generation_timing"] == "retrospective_replay"
    # Formal feed and GitHub accepted clock use precision of one second.
    precision = {**note, "started_at": "2026-12-03T09:01:01.019120+08:00",
                 "finished_at": "2026-12-03T09:02:00.430006+08:00"}
    assert verify(precision) == note["observation"]
    with pytest.raises(ValueError):
        verify({**precision, "started_at": "2026-12-03T09:01:02.019120+08:00"})
    for bad in ({**note, "strategy_sha": "b"*40}, {**note, "signal_date": "2026-12-01"},
                {**note, "finished_at": "2026-12-03T09:02:01+08:00"}):
        with pytest.raises(ValueError):
            verify(bad)
    with pytest.raises(ValueError):
        verify(note, actor="someone-else")
    with pytest.raises(ValueError):
        verify(note, finish=deadline)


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


def test_composite_pending_archive_contains_exact_original_parent_chain():
    day = "2026-12-02"
    raw = json.dumps(dict(schema="icim_pending_fear_v1", signal_date=day,
                          parent_digest="a" * 64, digest="b" * 64)).encode()
    chain = {"latest.json": b"head", "migration_record.json": b"migration",
             "journal/000000-2026-12-01.json": b"original"}
    def archive(entries):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as packed:
            for k, v in entries.items():
                packed.writestr(k, v)
        return output.getvalue()
    files = {f"pending_fear/{day}.json": raw, **chain}
    blob = archive(files)
    art = dict(size_in_bytes=len(blob), digest="sha256:" + hashlib.sha256(blob).hexdigest())
    assert pending.extract_checkpoint_bundle(blob, art, day) == (raw, chain)
    corrupt = archive({**files, "../anything": b"bad"})
    with pytest.raises(ValueError):
        pending.extract_checkpoint_bundle(corrupt, dict(size_in_bytes=len(corrupt),
            digest="sha256:" + hashlib.sha256(corrupt).hexdigest()), day)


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
                       created_at="2026-12-03T01:12:00Z" if rid == 200 else "2026-12-01T12:00:00Z",
                       repository={"full_name": repo}, head_repository={"full_name": repo}, event="schedule")
            if rid == 200:
                names = ("Verify the same immutable execution source as the close",
                         "Confirm only the pending session before its next opening",
                         "Preserve recovery receipt and source identity",
                         "Verify that the confirmation receipt was published before the open",
                         "Upload verified pre-open ledger",
                         "Check GitHub recorded the official ledger before the opening")
                steps = [dict(name=name, conclusion=("failure" if conclusion == "failure" and name == names[-1] else "success"),
                              started_at=created, completed_at=created) for name in names]
                job = dict(name="preopen / confirm", run_id=rid, run_attempt=1, head_sha=origin["head_sha"],
                           status="completed", conclusion=conclusion, steps=steps)
                urls[f"{base}/runs/{rid}/attempts/1"] = run
                urls[f"{base}/runs/{rid}/attempts/1/jobs?per_page=100"] = {"jobs": [job], "total_count": 1}
                # The whole run was retried after 09:30 and all eligible
                # jobs skip. A late artifact must not inherit that green run.
                if conclusion == "failure":
                    run = dict(run, run_attempt=2, conclusion="success")
                    urls[f"{base}/runs/{rid}/attempts/2/jobs?per_page=100"] = {"jobs": [], "total_count": 0}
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

@pytest.mark.parametrize("owner, submitted, eligible", [
    ("local", True, "true"), ("local", False, "false"),
    ("cloud", False, "true"), ("cloud", True, "false"),
])
def test_formal_preopen_admits_observation_only_from_selected_owner(monkeypatch, owner, submitted, eligible):
    import plan_icim_preopen as gate
    accepted = datetime.fromisoformat("2026-12-09T09:00:07+08:00")
    now = datetime.fromisoformat("2026-12-09T09:05:00+08:00")
    monkeypatch.setattr(gate, "trading_morning", lambda _payload, day: day.replace(day=8))
    assert gate.plan("workflow_dispatch", "", "icim-preopen-2026-12-09", accepted, now,
                     owner=owner, submitted_observation=submitted)["eligible"] == eligible
    assert gate.plan("schedule", "45 0 * * 1-5", "", accepted, now,
                     owner=owner)["eligible"] == "false"
    expiry = datetime.fromisoformat("2026-12-09T09:36:00+08:00")
    assert gate.plan("schedule", gate.EXPIRY_CRON, "", expiry, expiry,
                     owner=owner, expiry=True)["eligible"] == "true"
