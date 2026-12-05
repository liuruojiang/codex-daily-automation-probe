"""Persist only ETF history backed by an accepted, attempt-bound delivery."""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from check_daily_digest_delivery import BJ, GitHub, SafeArtifactRedirect, accepted_receipt, verified_intent_day
from daily_reports import ETF_HISTORY_DAYS
from etf_candidate_audit import is_usable_article_url
from etf_preflight import canonical, utc
from validate_etf_delivery import validate


REPOSITORY = "liuruojiang/codex-daily-automation-probe"
HISTORY_PATH = "digest_history/etf.json"
WORKFLOW_PATH = ".github/workflows/etf-allocation-digest.yml"
WINDOW = timedelta(seconds=1)  # GitHub and SMTP receipt times are second-granular.
EVIDENCE_NAMES = (
    "metadata.json", "collection_manifest.json", "history_before.json",
    "delivery_receipt.json", "send_intent.json",
)


@dataclass(frozen=True)
class DeliveredReport:
    day: date
    rows: list[dict[str, str]]


def _document(path: Path) -> tuple[bytes, dict]:
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"Invalid ETF delivery evidence document: {path.name}")
    return raw, value


def _identity(run: dict) -> tuple[str, str, str]:
    run_id, attempt, head = str(run["id"]), str(run["run_attempt"]), run["head_sha"]
    if (not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[1-9][0-9]*", attempt)
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)):
        raise ValueError("Invalid ETF recovery run identity")
    return run_id, attempt, head


def verify_delivery(directory: Path, run: dict) -> DeliveredReport:
    run_id, attempt, head = _identity(run)
    values = {name: _document(directory / name) for name in EVIDENCE_NAMES}
    _, metadata = values["metadata.json"]
    raw_manifest, manifest = values["collection_manifest.json"]
    raw_before, before = values["history_before.json"]
    raw_intent, intent = values["send_intent.json"]
    _, receipt = values["delivery_receipt.json"]
    day = verified_intent_day(values, run, "etf")
    if not accepted_receipt(values, run):
        raise ValueError(f"ETF run {run_id}/{attempt} lacks verified SMTP acceptance")
    if (manifest.get("schema_version") != 2 or manifest.get("capture_mode") != "build_snapshot"
            or str(manifest.get("run_id")) != run_id or manifest.get("head_sha") != head
            or str(manifest.get("run_attempt", attempt)) != attempt
            or before.get("phase") != "before_build" or before.get("head_sha") != head
            or str(before.get("run_id", run_id)) != run_id
            or str(before.get("run_attempt", attempt)) != attempt):
        raise ValueError(f"ETF run {run_id}/{attempt} history plan identity mismatch")

    digest_fields = {"collection_manifest_sha256": raw_manifest, "history_before_sha256": raw_before}
    has_plan_binding = any(key in intent for key in digest_fields)
    if (has_plan_binding or attempt != "1") and any(
            intent.get(key) != hashlib.sha256(raw).hexdigest() for key, raw in digest_fields.items()):
        raise ValueError(f"ETF run {run_id}/{attempt} history plan hash mismatch")
    receipt_fields = {"run_id": run_id, "run_attempt": attempt, "head_sha": head,
                      "report_date": day.isoformat(), "send_intent_sha256": hashlib.sha256(raw_intent).hexdigest()}
    if (any(key in receipt for key in receipt_fields) or attempt != "1") and any(
            str(receipt.get(key)) != value for key, value in receipt_fields.items()):
        raise ValueError(f"ETF run {run_id}/{attempt} SMTP receipt identity/hash mismatch")

    started, ended = utc(run.get("run_started_at") or run["created_at"]), utc(run["updated_at"])
    cutoff, captured = utc(manifest["cutoff_utc"]), utc(manifest["captured_at_utc"])
    intended, accepted = utc(intent["created_at"]), utc(receipt["accepted_at"])
    send_started = utc(run["send_started_at"]) if run.get("send_started_at") else started
    send_finished = utc(run["send_completed_at"]) if run.get("send_completed_at") else ended
    if (cutoff.astimezone(BJ).date() != day or not (started <= cutoff <= captured <= intended)
            or not (intended - WINDOW <= accepted <= ended and send_started - WINDOW <= accepted <= send_finished + WINDOW)):
        raise ValueError(f"ETF run {run_id}/{attempt} history plan timestamps disagree")
    errors = validate(metadata, manifest, before, require_candidate_audit=True,
                      require_html_integrity=has_plan_binding)
    if errors:
        raise ValueError(f"ETF run {run_id}/{attempt} history plan fails delivery validation: {errors}")
    rows = []
    for item in manifest["history_added_items"]:
        if (not is_usable_article_url(item["url"]) or any(
                not isinstance(item.get(key), str) or not item[key].strip() for key in ("source", "title"))):
            raise ValueError(f"ETF run {run_id}/{attempt} contains an invalid history row")
        rows.append({"sent_date": day.isoformat(), "source": item["source"],
                     "title": item["title"], "url": item["url"]})
    return DeliveredReport(day, rows)


def _current_run(api: GitHub, now: datetime) -> dict:
    run_id, attempt, head = _identity({"id": os.environ["GITHUB_RUN_ID"], "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
                                      "head_sha": os.environ["GITHUB_SHA"]})
    run = api.get(f"/runs/{run_id}/attempts/{attempt}")
    if (_identity(run) != (run_id, attempt, head) or run.get("head_branch") != "main"
            or run.get("path") != WORKFLOW_PATH or run.get("event") not in ("workflow_dispatch", "schedule")
            or run.get("repository", {}).get("full_name") != REPOSITORY
            or run.get("head_repository", {}).get("full_name") != REPOSITORY):
        raise ValueError("Current ETF recovery attempt does not match trusted GitHub workflow")
    # The current run is still active, so GitHub's updated_at can lag the send step.
    return {**run, "updated_at": now.isoformat()}


def merge_history(current: bytes, reports: list[DeliveredReport], retained_since: date | None) -> tuple[bytes, int]:
    history = json.loads(current)
    if not isinstance(history, dict) or not isinstance(history.get("items"), list):
        raise ValueError("Cannot merge ETF history into an invalid main-branch file")
    items = history["items"].copy()
    original_size = len(items)
    if retained_since is not None:
        cutoff = retained_since.isoformat()
        items = [row for row in items if not isinstance(row, dict) or not isinstance(row.get("sent_date"), str)
                 or row["sent_date"] == "" or row["sent_date"] >= cutoff]
    added = 0
    for report in sorted(reports, key=lambda entry: entry.day):
        day = report.day.isoformat()
        if retained_since is not None and report.day < retained_since:
            continue
        matching = {}
        for index, row in enumerate(items):
            if (isinstance(row, dict) and row.get("sent_date") == day and is_usable_article_url(row.get("url"))):
                matching.setdefault(canonical(row["url"]), []).append(index)
        missing = []
        last_match = -1
        for row in report.rows:
            same_url = matching.get(canonical(row["url"]), [])
            if same_url:
                if (len(same_url) != 1 or same_url[0] < last_match
                        or any(items[same_url[0]].get(key) != value for key, value in row.items())):
                    raise ValueError(f"ETF delivery history conflict on {day} for {row['url']}")
                last_match = same_url[0]
            missing.append((same_url[0] if same_url else None, row))
        # Keep existing rows in place and fill gaps around that day's proven rows.
        insert_at = last_match + 1 if last_match >= 0 else len(items)
        for index, row in reversed(missing):
            if index is not None:
                insert_at = index
            else:
                items.insert(insert_at, row)
                added += 1
    if not added and len(items) == original_size:
        return current, 0
    return json.dumps({**history, "items": items}, ensure_ascii=False, indent=2).encode("utf-8"), added


class MainHistory:
    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.github.com/repos/{REPOSITORY}"
        self.opener = urllib.request.build_opener(SafeArtifactRedirect())

    def _request(self, path: str, body: dict | None = None) -> dict:
        media_type = "application/vnd.github.object+json" if path.startswith("/contents/") and body is None else "application/vnd.github+json"
        request = urllib.request.Request(self.base + path, headers={
            "Authorization": f"Bearer {self.token}", "Accept": media_type,
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "etf-delivery-history",
            "Cache-Control": "no-cache",
        }, method="GET" if body is None else "PUT", data=None if body is None else json.dumps(body).encode())
        if body is not None:
            request.add_header("Content-Type", "application/json")
        with self.opener.open(request, timeout=30) as response:
            data = response.read(32 * 1024 * 1024 + 1)
        if len(data) > 32 * 1024 * 1024:
            raise ValueError("ETF history response exceeds size limit")
        return json.loads(data)

    def read(self) -> tuple[str, bytes]:
        result = self._request(f"/contents/{HISTORY_PATH}?ref=main")
        if result.get("type") != "file" or result.get("path") != HISTORY_PATH or not re.fullmatch(r"[0-9a-f]{40}", result.get("sha", "")):
            raise ValueError("GitHub returned invalid ETF main history identity")
        sha = result["sha"]
        # Contents omits inline Base64 for files over 1 MB. Read the exact blob in that case.
        blob = self._request(f"/git/blobs/{sha}") if result.get("encoding") == "none" else result
        if blob.get("sha") != sha or blob.get("encoding") != "base64" or not isinstance(blob.get("content"), str):
            raise ValueError("GitHub returned invalid ETF history blob")
        raw = base64.b64decode("".join(blob["content"].split()), validate=True)
        expected = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        if expected != sha:
            raise ValueError("GitHub ETF history blob hash mismatch")
        return sha, raw

    def replace(self, expected_sha: str, content: bytes) -> None:
        self._request(f"/contents/{HISTORY_PATH}", {
            "message": "Update verified US ETF digest history [skip ci]",
            "content": base64.b64encode(content).decode("ascii"), "sha": expected_sha, "branch": "main",
        })


def sync_history(remote: MainHistory, reports: list[DeliveredReport], retained_since: date | None,
                 *, read_only: bool = False) -> tuple[bytes, int]:
    initial_missing = None
    previous_failure: urllib.error.HTTPError | None = None
    previous_sha = ""
    for attempt_index in range(4):
        sha, current = remote.read()
        merged, added = merge_history(current, reports, retained_since)
        if initial_missing is None:
            initial_missing = added
        if read_only:
            return current, added
        if merged == current:
            return current, initial_missing
        if previous_failure is not None and previous_failure.code == 422 and sha == previous_sha:
            raise previous_failure
        if attempt_index == 3:
            break
        try:
            remote.replace(sha, merged)
        except urllib.error.HTTPError as exc:
            if exc.code not in (409, 422, 429, 500, 502, 503, 504):
                raise
            previous_failure = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, json.JSONDecodeError):
            previous_failure = None
        else:
            previous_failure = None
        previous_sha = sha
        # A failed response can hide a success. Read back before every further write.
    raise RuntimeError("ETF history write could not be confirmed after three compare-and-swap attempts")


def _sync_local(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as temp:
            stage = Path(temp.name)
            temp.write(raw)
        os.replace(stage, path)
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path)
    parser.add_argument("--current-artifacts", type=Path)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--read-only", action="store_true")
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    if repository != REPOSITORY or (not args.read_only and os.environ.get("GITHUB_REF") != "refs/heads/main"):
        raise RuntimeError("ETF history writes require trusted repository main")
    token = os.environ["GITHUB_TOKEN"]
    reports = []
    if args.evidence_dir is not None:
        for directory in sorted(entry for entry in args.evidence_dir.iterdir() if entry.is_dir()):
            _, run = _document(directory / "run.json")
            reports.append(verify_delivery(directory, run))
    retained_since = None
    if args.current_artifacts is not None:
        run = _current_run(GitHub(repository, token), datetime.now(timezone.utc))
        report = verify_delivery(args.current_artifacts, run)
        reports.append(report)
        retained_since = report.day - timedelta(days=ETF_HISTORY_DAYS)
    history, rows = sync_history(MainHistory(token), reports, retained_since, read_only=args.read_only)
    _sync_local(args.history, history)
    print(f"ETF history synced from trusted main. {'Rows needing recovery' if args.read_only else 'New rows reconciled'}: {rows}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
