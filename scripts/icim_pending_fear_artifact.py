"""Recover the original same-day pending close from the production workflow."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import ic_im_v1_4_delivery_contract as calendar
from resolve_ic_im_v1_4_scheduled_slot import read_actions_json, run_matches
from restore_ic_im_v1_4_ledger import download, MAX_FILES

PREFIX = "ic-im-v1-4-r1-pending-fear-"
UPLOAD = "Save original pending fear checkpoint"
MAX_SIZE = 50 * 1024 * 1024


def extract_checkpoint(blob, artifact, day):
    content, _ = extract_checkpoint_bundle(blob, artifact, day)
    return content


def extract_checkpoint_bundle(blob, artifact, day):
    if (len(blob) != artifact.get("size_in_bytes") or len(blob) > MAX_SIZE
            or artifact.get("digest") != "sha256:" + hashlib.sha256(blob).hexdigest()):
        raise ValueError("pending artifact transport digest or size mismatch")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        items = archive.infolist()
        if len(items) > MAX_FILES or sum(i.file_size for i in items) > MAX_SIZE:
            raise ValueError("unexpected pending artifact contents")
        names = [i.filename for i in items if not i.is_dir()]
        if len(names) != len(set(names)):
            raise ValueError("duplicate pending artifact member")
        if names == [f"{day}.json"]:
            content = archive.read(names[0])
            chain = {}
        else:
            pending_name = f"pending_fear/{day}.json"
            required = {"latest.json", "migration_record.json", pending_name}
            if not required <= set(names) or any(
                name not in required and re.fullmatch(r"journal/[0-9]{6}-\d{4}-\d{2}-\d{2}\.json", name) is None
                for name in names
            ):
                raise ValueError("unexpected composite pending artifact contents")
            content = archive.read(pending_name)
            chain = {name: archive.read(name) for name in names if name != pending_name}
    value = json.loads(content)
    if (value.get("schema") != "icim_pending_fear_v1" or value.get("signal_date") != day
            or not re.fullmatch("[0-9a-f]{64}", str(value.get("parent_digest", "")))
            or not re.fullmatch("[0-9a-f]{64}", str(value.get("digest", "")))):
        raise ValueError("pending artifact embedded date, type or identity mismatch")
    return content, chain


def verify_original_chain(store, target):
    import poe_ic_im_v1_4_state as state
    latest = store.load_latest()
    state.anchors_from_record(latest)
    migration = json.loads((store.root / "migration_record.json").read_bytes())["new_ledger"]
    if migration["strategy_revision"] != "r1" or migration["digest"] != store.load_sequence(0)["digest"]:
        raise ValueError("pending checkpoint migration identity differs")
    if len(list(store.journal_dir.glob("*.json"))) != latest["sequence"] + 1:
        raise ValueError("pending checkpoint contains uncommitted journal entries")
    return store.load_pending_fear(latest, target)


def adopt_checkpoint(state_dir, day, content, chain):
    """Restore the immutable prefix that the new pending close actually used."""
    import poe_ic_im_v1_4_state as state
    incumbent = state.StateStore(state_dir)
    prior = incumbent.load_latest()
    with tempfile.TemporaryDirectory(prefix="icim-pending-", dir=state_dir.parent) as scratch:
        candidate = state.StateStore(Path(scratch))
        for name, raw in chain.items():
            path = candidate.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        pending_path = candidate.pending_fear_path(day)
        pending_path.parent.mkdir(parents=True)
        pending_path.write_bytes(content)
        verify_original_chain(candidate, day)
        latest = candidate.load_latest()
        if latest["sequence"] < prior["sequence"]:
            raise ValueError("pending checkpoint rewinds the verified chain")
        frozen = [*incumbent.journal_dir.glob("*.json"), incumbent.root / "migration_record.json"]
        for path in frozen:
            if chain.get(path.relative_to(state_dir).as_posix()) != path.read_bytes():
                raise ValueError("pending checkpoint disagrees with verified ledger prefix")
        # This destination is an isolated restore directory under the single
        # workflow writer. All identity checks complete before any adoption.
        for name, raw in chain.items():
            path = state_dir / name
            if name != "latest.json" and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        incumbent._atomic_write(incumbent.latest_path, latest)
        if incumbent.load_latest()["digest"] != latest["digest"]:
            raise ValueError("pending checkpoint head was not restored")


def eligible_producer(run, artifact, jobs, repo, *, composite=False):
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
        if composite:
            required += ("Verify complete chain and original pending checkpoint",)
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
        verified = extract_checkpoint_bundle(download(art, token), art, day)
        if verified[1] and not eligible_producer(producer, art, job_list["jobs"], repo, composite=True):
            raise ValueError("composite checkpoint lacks the original verification stage")
        if original is not None and verified != original:
            raise ValueError("multiple conflicting original pending fear checkpoints")
        print(f"Verified original close {day} from run {rid}, attempt {number}, artifact {art['id']}, {art['digest']}")
        original = verified
    if original is None:
        print(f"No saved pending checkpoint for {day}")
        return
    content, chain = original
    if destination.exists() and destination.read_bytes() != content:
        raise ValueError("pending restoration conflicts with existing original checkpoint")
    if chain:
        adopt_checkpoint(destination.parent.parent, date.fromisoformat(day), content, chain)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        with destination.open("xb") as stream:
            stream.write(content)


@calendar.with_calendar_policy()
def restore_range(payload, state_dir, target_day):
    latest = json.loads((state_dir / "latest.json").read_text(encoding="utf-8"))
    start = max(date.fromisoformat(latest["verified_day"]) + timedelta(days=1), date(2026, 12, 2))
    if (target_day - start).days > 40:
        raise ValueError("pending recovery exceeds the existing bounded close catch-up window")
    while start <= target_day and start < calendar.VALUATION_ONLY_FROM:
        if calendar.is_session(start):
            key = start.isoformat()
            recover(key, state_dir / "pending_fear" / (key + ".json"), os.environ["GITHUB_REPOSITORY"],
                    os.environ["GITHUB_API_URL"], os.environ["GITHUB_TOKEN"])
        start += timedelta(days=1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--target-day", required=True, type=date.fromisoformat)
    parser.add_argument("--strategy-root", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--before", type=Path)
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    if args.strategy_root:
        sys.path.insert(0, str(args.strategy_root.resolve()))
    if args.verify_only:
        from poe_ic_im_v1_4_state import StateStore
        store = StateStore(args.state_dir)
        pending = verify_original_chain(store, args.target_day)
        if args.before:
            before = json.loads(args.before.read_bytes())
            if any(hashlib.sha256((args.state_dir / name).read_bytes()).hexdigest() != digest
                   for name, digest in before.items() if name != "latest.json"):
                raise ValueError("original ledger prefix changed while producing pending checkpoint")
        if args.result and args.result.exists():
            result = json.loads(args.result.read_bytes())
            if result.get("pending_fear_digest") is not None:
                import poe_ic_im_v1_4_state as state
                from ic_im_fear_grid_v1 import publication_view
                if (not calendar.pending_close_payload(result) or result["pending_fear_digest"] != pending["digest"]
                        or result["pending_fear_parent_digest"] != pending["parent_digest"]
                        or result["sequence"] != store.load_latest()["sequence"]
                        or result["signals"] != state._jsonable({
                            product: publication_view(signal)
                            for product, signal in pending["signals"].items()})):
                    raise ValueError("partial publication differs from original verified checkpoint")
    else:
        restore_range({"market_date": args.target_day.isoformat()}, args.state_dir, args.target_day)
