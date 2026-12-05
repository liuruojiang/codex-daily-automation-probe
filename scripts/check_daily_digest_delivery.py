"""Serialize in the workflow; reconcile prior delivery before either scheduler sends.

A failed/cancelled send is deliberately not retried automatically. SMTP acceptance
can precede a runner failure, so absence of a receipt is not evidence of non-send.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

FAMILIES = {
    "etf": ("etf-allocation-digest.yml", "us-etf-allocation-digest", "美股 ETF 与资产配置日报 - "),
    "ai-hot": ("ai-hot-digest.yml", "ai-hot-digest", "AI HOT 日报 - "),
}
BJ = ZoneInfo("Asia/Shanghai")


class SafeArtifactRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            redirected.remove_header("Authorization")
        return redirected


class GitHub:
    def __init__(self, repository: str, token: str):
        self.base = f"https://api.github.com/repos/{repository}/actions"
        self.token = token

    def get(self, path: str, *, raw: bool = False):
        # Cached API redirects can contain expired signed storage URLs.
        if raw:
            path += ("&" if "?" in path else "?") + f"nonce={time.time_ns()}"
        req = urllib.request.Request(self.base + path, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "daily-digest-delivery-gate",
        })
        opener = urllib.request.build_opener(SafeArtifactRedirect())
        with opener.open(req, timeout=60) as response:
            data = response.read(32 * 1024 * 1024 + 1)
        if len(data) > 32 * 1024 * 1024:
            raise RuntimeError("BLOCKED: GitHub evidence response exceeds size limit")
        return data if raw else json.loads(data)

    def pages(self, path: str, key: str):
        separator = "&" if "?" in path else "?"
        for page in range(1, 101):
            payload = self.get(f"{path}{separator}per_page=100&page={page}")
            rows = payload.get(key)
            if not isinstance(rows, list):
                raise RuntimeError(f"Invalid GitHub {key} response")
            yield from rows
            if len(rows) < 100:
                return
        raise RuntimeError("BLOCKED: delivery history pagination limit reached")


def report_day(metadata: dict, family: str) -> date:
    prefix = FAMILIES[family][2]
    subject = metadata.get("subject", "")
    if not isinstance(subject, str) or not subject.startswith(prefix):
        raise ValueError("Unexpected daily report subject")
    value = subject[len(prefix):]
    day = date.fromisoformat(value)
    if value != day.isoformat() or not isinstance(metadata.get("body"), str) or not metadata["body"].strip():
        raise ValueError("Invalid daily report date/body")
    if metadata.get("attachment") is not None:
        raise ValueError("Daily digest must not have an attachment")
    return day


def read_artifact(api: GitHub, artifact: dict) -> dict:
    raw = api.get(f"/artifacts/{int(artifact['id'])}/zip", raw=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        result = {}
        for name in ("metadata.json", "delivery_receipt.json", "send_intent.json",
                     "collection_manifest.json", "history_before.json"):
            matches = [entry for entry in archive.infolist()
                       if entry.filename in (name, "artifacts/" + name)]
            if len(matches) > 1 or any(entry.file_size > 16 * 1024 * 1024 for entry in matches):
                raise RuntimeError("BLOCKED: ambiguous or oversized delivery evidence")
            if matches:
                data = archive.read(matches[0])
                result[name] = (data, json.loads(data))
        return result


def accepted_receipt(values: dict, run: dict) -> bool:
    if "metadata.json" not in values or "delivery_receipt.json" not in values:
        return False
    raw, meta = values["metadata.json"]
    _, receipt = values["delivery_receipt.json"]
    try:
        stamp = datetime.fromisoformat(receipt["accepted_at"])
        started = datetime.fromisoformat((run.get("run_started_at") or run["created_at"]).replace("Z", "+00:00"))
        updated = datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
        return (receipt.get("schema_version") == 1 and receipt.get("status") == "smtp_accepted"
                and stamp.tzinfo is not None and started <= stamp <= updated
                and re.fullmatch(r"<[^<>\s]+@[^<>\s]+>", receipt.get("message_id", "")) is not None
                and receipt.get("metadata_sha256") == hashlib.sha256(raw).hexdigest()
                and receipt.get("subject_sha256") == hashlib.sha256(meta["subject"].encode()).hexdigest()
                and receipt.get("body_sha256") == hashlib.sha256(meta["body"].encode()).hexdigest())
    except (KeyError, ValueError, TypeError):
        return False


def verified_intent_day(values: dict, run: dict, family: str) -> date:
    if "metadata.json" not in values or "send_intent.json" not in values:
        raise RuntimeError("BLOCKED: send intent lacks metadata or intent document")
    raw, metadata = values["metadata.json"]
    _, intent = values["send_intent.json"]
    day = report_day(metadata, family)
    if (intent.get("schema_version") != 1 or intent.get("status") != "send_intent"
            or intent.get("family") != family or intent.get("report_date") != day.isoformat()
            or str(intent.get("run_id")) != str(run["id"])
            or str(intent.get("run_attempt")) != str(run.get("run_attempt", 1))
            or intent.get("head_sha") != run["head_sha"]
            or intent.get("workflow") != FAMILIES[family][0]
            or intent.get("metadata_sha256") != hashlib.sha256(raw).hexdigest()):
        raise RuntimeError("BLOCKED: send intent identity/hash mismatch")
    return day


def reconcile(api: GitHub, repository: str, family: str, metadata: dict) -> dict:
    workflow, artifact_name, _ = FAMILIES[family]
    day = report_day(metadata, family)
    since = (day - timedelta(days=1)).isoformat()
    runs = api.pages(f"/workflows/{workflow}/runs?branch=main&created={urllib.parse.quote('>=' + since)}", "workflow_runs")
    uncertain = []
    confirmed = []
    for run in runs:
        if (run.get("path") != f".github/workflows/{workflow}" or run.get("head_branch") != "main"
                or run.get("event") not in ("schedule", "workflow_dispatch")
                or run.get("repository", {}).get("full_name") != repository
                or run.get("head_repository", {}).get("full_name") != repository
                or not re.fullmatch(r"[0-9a-f]{40}", run.get("head_sha", ""))):
            raise RuntimeError("BLOCKED: unexpected production run identity")
        jobs = list(api.pages(f"/runs/{run['id']}/jobs?filter=all", "jobs"))
        sends = [step for job in jobs if job.get("name") == "send"
                 for step in job.get("steps", []) if step.get("name") == "Send Gmail"
                 and step.get("started_at") and step.get("conclusion") != "skipped"]
        if not sends:
            continue
        # GitHub run artifacts can outlive their attempt while jobs?filter=all
        # mixes attempts. Do not pair an earlier successful send with a newer
        # body's evidence or exclude a newer uncertain send using an older body.
        if run.get("run_attempt", 1) != 1:
            raise RuntimeError(f"BLOCKED: delivery_unknown for rerun {run['id']}; mixed-attempt send evidence requires reconciliation")
        intent_name = f"{family}-send-intent-{run['id']}-{run.get('run_attempt', 1)}"
        artifacts = [item for item in api.pages(f"/runs/{run['id']}/artifacts", "artifacts")
                     if item.get("name") in (artifact_name, intent_name) and item.get("expired") is not True]
        matches = []
        canonical_days = []
        intent_days = []
        missing_metadata = False
        for artifact in artifacts:
            identity = artifact.get("workflow_run", {})
            if (identity.get("id") != run["id"] or identity.get("head_sha") != run["head_sha"]
                    or identity.get("head_branch") != "main"):
                raise RuntimeError("BLOCKED: report artifact/run identity mismatch")
            values = read_artifact(api, artifact)
            if artifact.get("name") == intent_name:
                intent_days.append(verified_intent_day(values, run, family))
            elif "metadata.json" in values:
                _, prior = values["metadata.json"]
                prior_day = report_day(prior, family)
                canonical_days.append(prior_day)
                if prior_day == day:
                    matches.append(values)
            else:
                missing_metadata = True
        evidence_days = set(canonical_days + intent_days)
        if len(evidence_days) > 1:
            raise RuntimeError(f"BLOCKED: delivery_unknown for run {run['id']}; conflicting report dates")
        if not matches:
            # A bound intent can exclude an older report even when the final
            # report upload failed. It cannot establish SMTP acceptance.
            if not evidence_days or day in evidence_days or missing_metadata:
                uncertain.append(run["id"])
            continue
        if any(step.get("conclusion") == "success" for step in sends) or any(accepted_receipt(v, run) for v in matches):
            confirmed.append(run["id"])
        else:
            uncertain.append(run["id"])
    if confirmed:
        return {"should_send": "false", "delivery_state": "sent_confirmed", "prior_run_id": str(confirmed[0])}
    if uncertain:
        raise RuntimeError(f"BLOCKED: delivery_unknown for prior runs {uncertain}; reconcile delivery, do not resend")
    return {"should_send": "true", "delivery_state": "not_sent", "prior_run_id": ""}



ETF_RERUN_LOOKBACK_DAYS = 33
ETF_EVIDENCE_RETENTION_DAYS = 30
ETF_VALIDATION_TITLE = "US ETF & Asset Allocation Digest (validation only)"
ETF_BUILD_STEP = "Build US ETF and asset allocation digest"
ETF_RECOVERY_FILES = {"metadata.json", "delivery_receipt.json", "send_intent.json",
                      "collection_manifest.json", "history_before.json"}


def utc_stamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("GitHub evidence timestamps must have a timezone")
    return stamp


def verify_etf_delivery_window(day: date, *, now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("ETF delivery clock requires a timezone")
    local = now.astimezone(BJ)
    if local.date() != day or (local.hour, local.minute) < (7, 30):
        raise ValueError("ETF delivery requires today's Beijing report date at or after 07:30")


def etf_runs(api: GitHub, repository: str, cutoff: datetime):
    """Include old runs that may have been re-run in the affected window."""
    workflow = FAMILIES["etf"][0]
    since = (cutoff.date() - timedelta(days=ETF_RERUN_LOOKBACK_DAYS)).isoformat()
    path = f"/workflows/{workflow}/runs?branch=main&created={urllib.parse.quote('>=' + since)}"
    seen = set()
    for page in range(1, 11):
        payload = api.get(f"{path}&per_page=100&page={page}")
        rows, count = payload.get("workflow_runs"), payload.get("total_count")
        if not isinstance(rows, list) or type(count) is not int or count < 0 or count >= 1000:
            raise RuntimeError("BLOCKED: ETF production runs cannot be enumerated completely")
        for run in rows:
            run_id = run.get("id")
            if (type(run_id) is not int or run_id in seen or run.get("path") != f".github/workflows/{workflow}"
                    or run.get("head_branch") != "main" or run.get("event") not in ("schedule", "workflow_dispatch")
                    or run.get("repository", {}).get("full_name") != repository
                    or run.get("head_repository", {}).get("full_name") != repository
                    or not re.fullmatch(r"[0-9a-f]{40}", run.get("head_sha", ""))):
                raise RuntimeError("BLOCKED: unexpected ETF production run identity or pagination order")
            seen.add(run_id)
            if utc_stamp(run["updated_at"]) >= cutoff and run.get("display_title") != ETF_VALIDATION_TITLE:
                yield run
        if len(rows) < 100:
            if len(seen) != count:
                raise RuntimeError("BLOCKED: incomplete ETF production run listing")
            return
    raise RuntimeError("BLOCKED: ETF production run listing reached the GitHub search limit")


def etf_send_job(api: GitHub, run: dict) -> dict:
    path = f"/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    jobs = []
    try:
        rows = list(api.pages(path, "jobs"))
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 410):
            raise
        rows = []
    for job in rows:
        if job.get("name") != "send":
            continue
        if (job.get("run_id") != run["id"] or job.get("run_attempt") != run["run_attempt"]
                or job.get("head_sha") != run["head_sha"]):
            raise RuntimeError("BLOCKED: ETF send job identity mismatch")
        jobs.append(job)
    if len(jobs) > 1:
        raise RuntimeError("BLOCKED: multiple ETF send jobs for one attempt")
    return jobs[0] if jobs else {}


def etf_attempt_record(api: GitHub, source: dict, attempt: int) -> dict:
    if source["run_attempt"] == attempt:
        return {**source, "attempt_count": attempt}
    attempt_run = api.get(f"/runs/{source['id']}/attempts/{attempt}")
    if (attempt_run.get("id") != source["id"] or attempt_run.get("run_attempt") != attempt
            or attempt_run.get("head_sha") != source["head_sha"] or attempt_run.get("path") != source["path"]
            or attempt_run.get("head_branch") != "main"):
        raise RuntimeError("BLOCKED: ETF run attempt identity mismatch")
    return {**attempt_run, "attempt_count": source["run_attempt"]}


def etf_artifact_identity(artifact: dict, run: dict) -> None:
    identity = artifact.get("workflow_run", {})
    if (identity.get("id") != run["id"] or identity.get("head_sha") != run["head_sha"]
            or identity.get("head_branch") != "main"):
        raise RuntimeError("BLOCKED: ETF artifact/run identity mismatch")


def etf_bound_receipt(values: dict, run: dict, day: date) -> bool:
    if not accepted_receipt(values, run):
        return False
    _, receipt = values["delivery_receipt.json"]
    intent_pair = values.get("send_intent.json")
    stamp = utc_stamp(receipt["accepted_at"])
    started = run.get("send_started_at")
    ended = run.get("send_completed_at")
    if started and stamp < utc_stamp(started):
        return False
    if ended and stamp > utc_stamp(ended):
        return False
    bound = {
        "run_id": str(run["id"]), "run_attempt": str(run["run_attempt"]), "head_sha": run["head_sha"],
        "report_date": day.isoformat(),
        "send_intent_sha256": hashlib.sha256(intent_pair[0]).hexdigest() if intent_pair else None,
    }
    if any(key in receipt for key in bound):
        return intent_pair is not None and all(str(receipt.get(key)) == expected for key, expected in bound.items())
    # A legacy receipt has no attempt field. A multi-attempt run needs the
    # same attempt's intent plus the send-step time bounds to bind it.
    return run["attempt_count"] == 1 or bool(intent_pair and started and ended)


def etf_attempt_artifacts(api: GitHub, run: dict, artifacts, cache: dict) -> tuple[date | None, bool, dict]:
    legacy_name = FAMILIES["etf"][1]
    intent_name = f"etf-send-intent-{run['id']}-{run['run_attempt']}"
    result_name = f"etf-delivery-{run['id']}-{run['run_attempt']}"
    final_name = f"{legacy_name}-{run['id']}-{run['run_attempt']}"
    artifacts = [row for row in artifacts if row.get("name") in {intent_name, result_name, final_name, legacy_name}]

    def load(row: dict) -> dict:
        etf_artifact_identity(row, run)
        if row["id"] not in cache:
            cache[row["id"]] = read_artifact(api, row)
        return cache[row["id"]]

    intents = [load(row) for row in artifacts if row["name"] == intent_name]
    if len(intents) > 1:
        raise RuntimeError("BLOCKED: conflicting ETF send intents for one attempt")
    intent = intents[0] if intents else {}
    days = {verified_intent_day(intent, run, "etf")} if intent else set()
    armed = bool(intent)
    accepted = {}
    for row in artifacts:
        if row["name"] == intent_name:
            continue
        values = load(row).copy()
        if "metadata.json" not in values:
            if row["name"] == result_name or "delivery_receipt.json" in values:
                raise RuntimeError("BLOCKED: ETF attempt artifact lacks original metadata")
            continue
        embedded = values.get("send_intent.json")
        wrong_attempt = embedded and str(embedded[1].get("run_attempt")) != str(run["run_attempt"])
        if wrong_attempt:
            if row["name"] != legacy_name:
                raise RuntimeError("BLOCKED: ETF artifact contains another attempt's send intent")
            continue
        if embedded:
            days.add(verified_intent_day(values, run, "etf"))
            armed = True
        if intent:
            if values["metadata.json"][0] != intent["metadata.json"][0]:
                if row["name"] == legacy_name and run["attempt_count"] > 1 and not embedded:
                    continue
                raise RuntimeError("BLOCKED: ETF receipt artifact differs from attempt metadata")
            if embedded and embedded[0] != intent["send_intent.json"][0]:
                raise RuntimeError("BLOCKED: ETF receipt artifact has a different send intent")
            values["send_intent.json"] = intent["send_intent.json"]
        if not embedded and not intent and (row["name"] != legacy_name or run["attempt_count"] > 1):
            if row["name"] == result_name or (row["name"] == final_name and "delivery_receipt.json" in values):
                raise RuntimeError("BLOCKED: ETF attempt artifact is not tied to a send intent")
            continue
        day = report_day(values["metadata.json"][1], "etf")
        days.add(day)
        if etf_bound_receipt(values, run, day):
            for name in ETF_RECOVERY_FILES & accepted.keys() & values.keys():
                if values[name][0] != accepted[name][0]:
                    raise RuntimeError("BLOCKED: conflicting ETF SMTP evidence for one attempt")
            if not accepted or (ETF_RECOVERY_FILES <= values.keys() and not ETF_RECOVERY_FILES <= accepted.keys()):
                accepted = values
    if len(days) > 1:
        raise RuntimeError("BLOCKED: ETF attempt artifacts disagree on report date")
    return next(iter(days), None), armed, accepted


def etf_attempts(api: GitHub, repository: str, cutoff: datetime, *, current=None, recovery=False):
    for source in etf_runs(api, repository, cutoff):
        attempt_count = source.get("run_attempt")
        if type(attempt_count) is not int or not 1 <= attempt_count <= 100:
            raise RuntimeError("BLOCKED: unexpected ETF run attempt count")
        if recovery and attempt_count == 1 and source.get("conclusion") == "success":
            continue
        artifacts = None
        cache: dict = {}
        for attempt in range(1, attempt_count + 1):
            if (source["id"], attempt) == current:
                continue
            job_key = {**source, "run_attempt": attempt}
            job = etf_send_job(api, job_key)
            steps = {step["name"]: step for step in job.get("steps", [])}
            send = steps.get("Send Gmail", {})
            build = steps.get(ETF_BUILD_STEP, {})
            started = send.get("started_at")
            finished = send.get("completed_at")
            # A report cannot be built for a future edition. This also keeps
            # expired or incomplete evidence for unrelated old attempts out.
            if any(utc_stamp(stamp) < cutoff for stamp in (started, build.get("completed_at")) if stamp):
                continue
            history_done = steps.get("Persist digest history", {}).get("conclusion") == "success"
            if recovery and history_done:
                continue
            run = etf_attempt_record(api, source, attempt)
            if utc_stamp(run["updated_at"]) < cutoff:
                continue
            run.update(send_started_at=started, send_completed_at=finished)
            if artifacts is None:
                artifacts = [row for row in api.pages(f"/runs/{run['id']}/artifacts", "artifacts")
                             if row.get("expired") is not True]
            day, bound, receipt = etf_attempt_artifacts(api, run, artifacts, cache)
            if receipt or (send.get("conclusion") == "success" and day is not None):
                yield run, day, "sent_confirmed", receipt
            elif send.get("conclusion") == "skipped":
                continue
            elif started or bound or (not job and run.get("status") not in {"queued", "requested", "waiting", "pending"}):
                yield run, day, "delivery_unknown", {}
            elif steps.get("Preserve send intent before SMTP", {}).get("conclusion") == "success":
                yield run, day, "delivery_unknown", {}


def reconcile_etf(api: GitHub, repository: str, metadata: dict, *, current=None) -> dict:
    day = report_day(metadata, "etf")
    cutoff = datetime.combine(day, datetime.min.time(), tzinfo=BJ).astimezone(timezone.utc)
    unknown = []
    for run, prior_day, state, _ in etf_attempts(api, repository, cutoff, current=current):
        if prior_day != day and prior_day is not None:
            continue
        if state == "sent_confirmed" and prior_day == day:
            return {"should_send": "false", "delivery_state": "sent_confirmed", "prior_run_id": str(run["id"])}
        unknown.append(f"{run['id']}/{run['run_attempt']}")
    if unknown:
        raise RuntimeError(f"BLOCKED: ETF delivery_unknown for prior attempts {unknown}; reconcile delivery, do not resend")
    return {"should_send": "true", "delivery_state": "not_sent", "prior_run_id": ""}


def collect_etf_recovery(api: GitHub, repository: str, day: date, recovery_dir: Path, *, current=None) -> int:
    recovery_dir.mkdir(parents=True, exist_ok=True)
    window = day - timedelta(days=ETF_EVIDENCE_RETENTION_DAYS)
    cutoff = datetime.combine(window, datetime.min.time(), tzinfo=BJ).astimezone(timezone.utc)
    recovered = 0
    for run, prior_day, state, evidence in etf_attempts(api, repository, cutoff, current=current, recovery=True):
        if state != "sent_confirmed" or prior_day is None or not window <= prior_day <= day:
            continue
        attempt_key = f"{run['id']}/{run['run_attempt']}"
        if not ETF_RECOVERY_FILES <= evidence.keys():
            print(f"::warning::ETF history recovery evidence unavailable for accepted attempt {attempt_key}")
            continue
        if run["attempt_count"] > 1 and not evidence["delivery_receipt.json"][1].get("run_attempt"):
            print(f"::warning::ETF history needs manual reconciliation for legacy attempt {attempt_key}")
            continue
        directory = recovery_dir / f"{run['id']}-{run['run_attempt']}"
        directory.mkdir()
        for name in ETF_RECOVERY_FILES:
            (directory / name).write_bytes(evidence[name][0])
        (directory / "run.json").write_text(json.dumps(run) + "\n", encoding="utf-8")
        recovered += 1
    return recovered


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--family", choices=FAMILIES, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--metadata", type=Path)
    source.add_argument("--collect-etf-recovery", type=Path)
    parser.add_argument("--validation-only", action="store_true")
    args = parser.parse_args()
    repository = os.environ.get("GITHUB_REPOSITORY")
    trusted_repository = repository == "liuruojiang/codex-daily-automation-probe"
    production_ref = os.environ.get("GITHUB_REF") == "refs/heads/main"
    current = None
    if trusted_repository and args.family == "etf":
        current = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    if args.collect_etf_recovery is not None:
        if args.family != "etf" or not trusted_repository or (not production_ref and not args.validation_only):
            raise RuntimeError("BLOCKED: ETF evidence collection requires the trusted repository")
        day = datetime.now(BJ).date()
        recovered = collect_etf_recovery(
            GitHub(repository, os.environ["GITHUB_TOKEN"]), repository, day, args.collect_etf_recovery, current=current,
        )
        print(f"ETF recovery evidence bundles: {recovered}")
        return 0

    raw = args.metadata.read_bytes()
    metadata = json.loads(raw)
    day = report_day(metadata, args.family)
    dispatch_key = os.environ.get("ETF_DISPATCH_KEY", "")
    if args.family == "etf" and dispatch_key and dispatch_key != f"etf-{day.isoformat()}":
        raise RuntimeError("BLOCKED: ETF scheduled slot differs from the generated report date")
    if args.validation_only:
        values = {"should_send": "false", "delivery_state": "validation_only", "prior_run_id": ""}
    else:
        if not trusted_repository or not production_ref:
            raise RuntimeError("BLOCKED: production send requires the trusted repository main branch")
        api = GitHub(repository, os.environ["GITHUB_TOKEN"])
        if args.family == "etf":
            verify_etf_delivery_window(day, now=datetime.now(BJ))
            values = reconcile_etf(api, repository, metadata, current=current)
            if values["should_send"] == "true" and current[1] != 1:
                raise RuntimeError("BLOCKED: start a fresh ETF workflow dispatch for a new delivery")
        else:
            values = reconcile(api, repository, args.family, metadata)
    output = os.environ.get("GITHUB_OUTPUT")
    rendered = "".join(f"{key}={value}\n" for key, value in values.items())
    if output:
        with Path(output).open("a", encoding="utf-8") as handle:
            handle.write(rendered)
    print(rendered, end="")
    if values["should_send"] == "true":
        intent = {"schema_version": 1, "status": "send_intent", "family": args.family,
                  "report_date": day.isoformat(), "run_id": os.environ["GITHUB_RUN_ID"],
                  "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"], "head_sha": os.environ["GITHUB_SHA"],
                  "workflow": FAMILIES[args.family][0], "metadata_sha256": hashlib.sha256(raw).hexdigest(),
                  "created_at": datetime.now(timezone.utc).isoformat()}
        if args.family == "etf":
            for stem in ("collection_manifest", "history_before"):
                payload = (args.metadata.parent / f"{stem}.json").read_bytes()
                intent[f"{stem}_sha256"] = hashlib.sha256(payload).hexdigest()
        (args.metadata.parent / "send_intent.json").write_text(json.dumps(intent, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
