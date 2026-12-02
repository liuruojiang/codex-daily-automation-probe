"""Recover the original same-day pending close from the production workflow."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import ic_im_v1_4_delivery_contract as calendar
from resolve_ic_im_v1_4_scheduled_slot import read_actions_json, run_matches
from restore_ic_im_v1_4_ledger import download

PREFIX = "ic-im-v1-4-r1-pending-fear-"
UPLOAD = "Save original pending fear checkpoint"
MAX_SIZE = 8 * 1024 * 1024


def extract_checkpoint(blob, artifact, day):
    if (len(blob) != artifact.get("size_in_bytes") or len(blob) > MAX_SIZE
            or artifact.get("digest") != "sha256:" + hashlib.sha256(blob).hexdigest()):
        raise ValueError("pending artifact transport digest or size mismatch")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        items = archive.infolist()
        if len(items) != 1 or items[0].filename != f"{day}.json" or items[0].file_size > MAX_SIZE:
            raise ValueError("unexpected pending artifact contents")
        content = archive.read(items[0])
    value = json.loads(content)
    if (value.get("schema") != "icim_pending_fear_v1" or value.get("signal_date") != day
            or not re.fullmatch("[0-9a-f]{64}", str(value.get("parent_digest", "")))
            or not re.fullmatch("[0-9a-f]{64}", str(value.get("digest", "")))):
        raise ValueError("pending artifact embedded date, type or identity mismatch")
    return content


def eligible_producer(run, artifact, jobs, repo):
    origin = artifact.get("workflow_run") or {}
    if not (run_matches(run, repo) and run.get("id") == origin.get("id")
            and run.get("head_sha") == origin.get("head_sha")
            and run.get("head_repository", {}).get("full_name") == repo
            and run.get("status") == "completed" and run.get("conclusion") in {"success", "failure"}
            and run.get("event") in {"workflow_dispatch", "schedule"}):
        return False
    for job in jobs:
        if job.get("name") != "send" or job.get("head_sha") != run["head_sha"] or job.get("run_id") != run["id"]:
            continue
        if job.get("run_attempt") != run.get("run_attempt"):
            continue
        stages = {step["name"]: step for step in job.get("steps", [])}
        required = ("Verify audited execution source inventory",
                    "Verify v1.4 ledger chain and migration proof before runner import", UPLOAD)
        if not all(stages.get(name, {}).get("conclusion") == "success" for name in required):
            continue
        upload = stages[UPLOAD]
        def utc_second(raw):
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(microsecond=0)
        return utc_second(upload["started_at"]) <= utc_second(artifact["created_at"]) <= utc_second(upload["completed_at"])
    return False


def recover(day, destination, repo, api, token):
    base = f"{api}/repos/{repo}/actions"
    name = PREFIX + day
    listing = read_actions_json(base + "/artifacts?" + urlencode({"name": name, "per_page": 100}), token)
    if len(listing["artifacts"]) < listing["total_count"]:
        raise RuntimeError("pending artifact list exceeded verification bound")
    original = None
    for art in listing["artifacts"]:
        if art.get("expired") or art.get("name") != name:
            continue
        rid = (art.get("workflow_run") or {}).get("id")
        if (type(rid) is not int or type(art.get("id")) is not int or not 0 < art["size_in_bytes"] <= MAX_SIZE
                or art.get("archive_download_url") != f"{base}/artifacts/{art['id']}/zip"):
            raise ValueError("invalid pending artifact origin")
        run = read_actions_json(f"{base}/runs/{rid}", token)
        if not run_matches(run, repo):
            continue
        attempt = run.get("run_attempt")
        if type(attempt) is not int or not 1 <= attempt <= 100:
            raise ValueError("invalid workflow attempt history")
        # Re-running the original failed job increments run_attempt; the first
        # immutable upload continues to belong to the attempt which created it.
        for number in range(attempt, 0, -1):
            attempt_url = f"{base}/runs/{rid}/attempts/{number}"
            producer = run if number == attempt else read_actions_json(attempt_url, token)
            if producer.get("run_attempt") != number:
                raise ValueError("GitHub returned a different workflow attempt")
            job_list = read_actions_json(attempt_url + "/jobs?per_page=100", token, max_bytes=2_000_000)
            if len(job_list["jobs"]) != job_list["total_count"]:
                raise ValueError("incomplete original-run job evidence")
            if eligible_producer(producer, art, job_list["jobs"], repo):
                break
        else:
            continue
        verified = extract_checkpoint(download(art, token), art, day)
        if original is not None and verified != original:
            raise ValueError("multiple conflicting original pending fear checkpoints")
        print(f"Verified original close {day} from run {rid}, attempt {number}, artifact {art['id']}, {art['digest']}")
        original = verified
    if original is None:
        print(f"No saved pending checkpoint for {day}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as stream:
        stream.write(original)


@calendar.with_calendar_policy()
def restore_range(payload, state_dir, target_day):
    latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
    start = max(date.fromisoformat(latest["verified_day"]) + timedelta(days=1), date(2026, 12, 2))
    if (target_day - start).days > 40:
        raise ValueError("pending recovery exceeds the existing bounded close catch-up window")
    while start <= target_day:
        if calendar.is_session(start):
            key = start.isoformat()
            recover(key, state_dir / "pending_fear" / (key + ".json"), os.environ["GITHUB_REPOSITORY"],
                    os.environ["GITHUB_API_URL"], os.environ["GITHUB_TOKEN"])
        start += timedelta(days=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--target-day", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    restore_range({"market_date": args.target_day.isoformat()}, args.state_dir, args.target_day)
