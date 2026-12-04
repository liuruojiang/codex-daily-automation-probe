"""Reconcile the compact Microcap NAV handoff independently of the member digest."""
from __future__ import annotations

import argparse
import base64
import csv
from datetime import date, datetime, timezone
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from uuid import uuid4
import zipfile


MICROCAP = "liuruojiang/codex-daily-automation-probe"
PORTFOLIO = "liuruojiang/multi-asset-allocation"
MAINTENANCE = "microcap-member-maintenance.yml"
PORTFOLIO_WORKFLOW = "a-share-portfolio-close.yml"
NAV = "a-share-microcap-certified-nav"
READY = "microcap-portfolio-whole-ready-v1"
CUTOVER = "2026-12-04"  # Dec 3 has a separate, already active recovery owner.
VERSIONS = {"v20": "2_0", "v23": "2_3", "v25": "2_5"}
FILES = {f"microcap_top100_mom16_biweekly_live_v{v}_{kind}.csv"
         for v in VERSIONS.values() for kind in ("nav", "latest_signal")}


def hash_bytes(data):
    return sha256(data).hexdigest()


def hex_value(value, size=64):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % size, value) is not None


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


class Github:
    def __init__(self):
        self.runs = {}

    def body(self, path):
        return subprocess.check_output(["gh", "api", path], timeout=45)

    def json(self, path):
        return json.loads(self.body(path))

    def items(self, path, field, **query):
        seen = set()
        count = None
        for page in range(1, 5):
            value = self.json(f"{path}?{urlencode(dict(query, per_page=100, page=page))}")
            if count is not None and count != value["total_count"]:
                raise ValueError("GitHub listing changed during reconciliation")
            count = value["total_count"]
            items = value[field]
            for item in items:
                if type(item["id"]) is not int or item["id"] in seen:
                    raise ValueError("Ambiguous GitHub listing")
                seen.add(item["id"])
                yield item
            if len(seen) == count:
                return
            if len(items) != 100 or len(seen) > count:
                break
        raise ValueError("GitHub listing incomplete")

    def artifacts(self, repo, name):
        return [item for item in self.items(f"repos/{repo}/actions/artifacts", "artifacts", name=name)
                if item["name"] == name and not item["expired"]]

    def run(self, repo, number):
        key = (repo, number)
        if key not in self.runs:
            self.runs[key] = self.json(f"repos/{repo}/actions/runs/{number}")
        return self.runs[key]

    def archive(self, repo, item, limit):
        size = item["size_in_bytes"]
        if type(size) is not int or not 0 < size <= limit:
            raise ValueError("GitHub artifact outside compact readback size limit")
        raw = self.body(f"repos/{repo}/actions/artifacts/{item['id']}/zip")
        if len(raw) != size or item["digest"] != "sha256:" + hash_bytes(raw):
            raise ValueError("GitHub artifact digest differs")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [i.filename for i in archive.infolist() if not i.is_dir()]
            if len(names) != len(set(names)) or sum(i.file_size for i in archive.infolist()) > 64 * 2**20:
                raise ValueError("Ambiguous or oversized compact artifact")
            return {name: archive.read(name) for name in names}

    def dispatch(self, key, ready):
        subprocess.run(["gh", "workflow", "run", MAINTENANCE, "-R", MICROCAP, "--ref", "main",
                        "-f", "task=scoped_readback", "-f", "dispatch_key=" + key,
                        "-f", f"artifact_id={ready['whole_artifact_id']}",
                        "-f", "bundle_sha256=" + ready["bundle_sha256"],
                        "-f", "archive_date=" + ready["date"]], check=True, timeout=30)

    def rerun(self, run_id):
        subprocess.run(["gh", "run", "rerun", str(run_id), "-R", MICROCAP], check=True, timeout=30)


def authority(run, item, repo, workflow):
    source = item["workflow_run"]
    return (run["id"] == source["id"] and run["head_sha"] == source["head_sha"]
            and run["path"] == ".github/workflows/" + workflow
            and run["head_branch"] == source["head_branch"] == "main"
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
            and run["status"] == "completed" and run["conclusion"] == "success")


def projection(files, mode):
    raw = files["top100_delivery_manifest.json"]
    manifest = json.loads(raw)
    day, release = manifest["expected_date"], manifest["release_sha"]
    if (date.fromisoformat(day).isoformat() != day or not hex_value(release, 40)
            or manifest["status"] != "complete" or manifest["ok"] is not True
            or manifest["scope"] != "whole_workspace_delivery"):
        raise ValueError("Compact projection lacks its formal manifest")
    streams = manifest["streams"]
    if mode == "scoped":
        check_raw = files["scoped-archive-acceptance.json"]
        check = json.loads(check_raw)
        restore = json.loads(files["scoped-restore.json"])
        native = restore["native_restore"]
        installed = native["installed_file_readback"]
        if (check["ok"] is not True or check["sending"] != "skipped" or check["orders_placed"] is not False
                or check["scope"] != "whole_workspace_archive_recovery_acceptance"
                or check["archive_date"] != restore["seed_date"] or day != check["archive_date"]
                or restore["source_manifest_release_sha"] != release or restore["repository"] != MICROCAP
                or check["source_manifest_release_sha"] != release
                or check["restored_manifest_release_sha"] != release
                or restore["restored_manifest_release_sha"] != release or restore["restored"] is not True
                or native["ok"] is not True or native["expected_date"] != day
                or installed["method"] != "sha256" or not installed["verified_count"] >= installed["archive_files"] > 0
                or restore["source_manifest_sha256"] != hash_bytes(raw)
                or restore["status"] != "scoped_whole_restore_verified"):
            raise ValueError("Independent archive acceptance does not bind the projection")
        archive_sha = restore["bundle_sha256"]
    else:
        check_raw = files["native-check.json"]
        check = json.loads(check_raw)
        original = json.loads(files["original-handoff.json"])
        whole = json.loads(files["whole-publication.json"])
        if (check["ok"] is not True or check["errors"] != [] or check["streams"] != streams
                or check["scope"] != manifest["scope"]
                or check["expected_date"] != day or check["release_sha"] != release
                or original["target"] != day or original["consumer_sha"] != release
                or original["status"] != "native_formal_handoff_verified_not_published"
                or original["email_sent"] is not False or original["orders_placed"] is not False
                or not hex_value(whole["check_stdout_sha256"])
                or type(whole["artifact_id"]) is not int or whole["artifact_id"] <= 0
                or whole["archive_sha256"] != original["formal_archive_sha256"]):
            raise ValueError("Original formal delivery does not bind the projection")
        archive_sha = whole["archive_sha256"]
    if not hex_value(archive_sha):
        raise ValueError("Compact projection has no formal archive digest")
    series = []
    for name in sorted(FILES):
        raw_csv = files[name]
        info = streams[name]
        if (check["streams"][name] != info or info["latest_date"] != day
                or info["sha256"] not in (hash_bytes(raw_csv), hash_bytes(raw_csv.replace(b"\r\n", b"\n")))):
            raise ValueError("Certified Microcap file digest differs: " + name)
        rows = list(csv.DictReader(io.StringIO(raw_csv.decode("utf-8-sig"))))
        if not rows or len(rows) != info["rows"] or rows[-1]["date"] != day:
            raise ValueError("Certified Microcap file rows differ: " + name)
        if name.endswith("_nav.csv"):
            dates = [date.fromisoformat(row["date"]).isoformat() for row in rows]
            if (dates != sorted(set(dates)) or dates[-1] != day
                    or any(not math.isfinite(float(row["return_net"])) or float(row["return_net"]) <= -1
                           for row in rows)):
                raise ValueError("Certified Microcap NAV dates differ: " + name)
            series.append(set(dates))
        elif (len(rows) != 1 or rows[0]["signal_timing"] != "close_confirmed"
              or rows[0]["official_close_confirmed_signal"].lower() != "true"):
            raise ValueError("Certified Microcap signal is not an official closing signal")
    return {"archive_date": day, "archive_sha256": archive_sha, "release_sha": release,
            "manifest_sha256": hash_bytes(raw), "verification_sha256": hash_bytes(check_raw)}, set.intersection(*series)


def publication_mode(gh, run):
    path = f"repos/{MICROCAP}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    for job in gh.items(path, "jobs"):
        passed = {step["name"]: step["number"] for step in job.get("steps", [])
                  if step["conclusion"] == "success"}
        chains = {
            "scoped": ("Verify complete restored three-version archive without sending",
                       "Publish independently verified Microcap returns"),
            "native": ("Earn original formal rebalance and next-session handoff",
                       "Publish verified scoped whole state", "Publish original verified Microcap returns"),
        }
        for mode, chain in chains.items():
            if all(name in passed for name in chain) and all(passed[a] < passed[b] for a, b in zip(chain, chain[1:])):
                return mode
    return None


def projections(gh, ceiling):
    found, errors = [], []
    for item in sorted(gh.artifacts(MICROCAP, NAV), key=lambda row: row["id"], reverse=True)[:6]:
        run = gh.run(MICROCAP, item["workflow_run"]["id"])
        if not authority(run, item, MICROCAP, MAINTENANCE):
            continue
        try:
            mode = publication_mode(gh, run)
            if mode is None:
                raise ValueError("Original workflow has no certified publication steps")
            meta, coverage = projection(gh.archive(MICROCAP, item, 12 * 2**20), mode)
        except (KeyError, ValueError, zipfile.BadZipFile) as exc:
            errors.append({"artifact_id": item["id"], "error": str(exc)})
            continue
        if meta["archive_date"] <= ceiling:
            found.append((dict(meta, artifact_id=item["id"], run_id=run["id"], digest=item["digest"]), coverage))
    return found, errors


def consumer_reports(gh, ceiling):
    reports = []
    items = sorted(gh.artifacts(PORTFOLIO, "a-share-portfolio-state"),
                   key=lambda row: row["id"], reverse=True)[:4]
    for item in items:
        run = gh.run(PORTFOLIO, item["workflow_run"]["id"])
        if not authority(run, item, PORTFOLIO, PORTFOLIO_WORKFLOW) or run["event"] != "workflow_dispatch":
            continue
        files = gh.archive(PORTFOLIO, item, 16 * 2**20)
        for path, raw in files.items():
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}/portfolio/report\.receipt\.json", path):
                continue
            day = path.split("/")[0]
            if day > ceiling:
                continue
            receipt = json.loads(raw)
            generation = receipt["generation"]
            if not re.fullmatch(r"generations/report-[a-zA-Z0-9_-]+", generation):
                raise ValueError("Unexpected portfolio archive generation")
            folder = f"{day}/portfolio/{generation}"
            report_raw = files[folder + "/report.json"]
            report = json.loads(report_raw)
            if (receipt["date"] != day or report["date"] != day
                    or files[folder + "/receipt.json"] != raw
                    or receipt["hashes"]["report.json"] != hash_bytes(report_raw)):
                raise ValueError("Original portfolio report receipt differs")
            reports.append((day, item["id"], run["id"], report))
    return reports


def consumer_readback(target, eligible, reports):
    for day, report_id, run_id, report in sorted(reports, key=lambda item: item[0]):
        if day < target:
            continue
        source = report.get("return_source_proofs", {})
        for item in eligible:
            if all(source.get(version, {}).get("validation_artifact_id") == item["artifact_id"]
                   and source[version].get("artifact_digest") == item["digest"]
                   and source[version].get("manifest_sha256") == item["manifest_sha256"]
                   and source[version].get("verification_sha256") == item["verification_sha256"]
                   and source[version].get("sha256") == item["archive_sha256"]
                   and source[version].get("data_date") == item["archive_date"] for version in VERSIONS):
                return {"report_date": day, "report_artifact_id": report_id,
                        "report_run_id": run_id, "producer_artifact_id": item["artifact_id"]}
    return None


def readback_target(target, found, reports=None):
    candidates = [meta for meta, coverage in found if target in coverage]
    if not candidates:
        latest = max((meta["archive_date"] for meta, _ in found), default=None)
        return {"status": "waiting_for_formal_nav", "latest_formal_nav": latest}
    selected = max(candidates, key=lambda item: (item["archive_date"], item["artifact_id"]))
    if reports is None:
        return {"status": "producer_ready", "producer": selected}
    consumer = consumer_readback(target, candidates, reports)
    return {"status": "closed" if consumer else "awaiting_portfolio_readback",
            "producer": next((entry for entry in candidates
                              if consumer and entry["artifact_id"] == consumer["producer_artifact_id"]), selected),
            "consumer": consumer}


def ready_records(gh, targets):
    found = {}
    for item in sorted(gh.artifacts(MICROCAP, READY), key=lambda row: row["id"], reverse=True)[:12]:
        run = gh.run(MICROCAP, item["workflow_run"]["id"])
        if not authority(run, item, MICROCAP, MAINTENANCE):
            continue
        files = gh.archive(MICROCAP, item, 64 * 1024)
        value = json.loads(files["microcap-portfolio-whole-ready.json"])
        day = value["date"]
        if day not in targets or day in found:
            continue
        if (value["schema"] != "microcap_portfolio_whole_ready_v1" or value["run_id"] != run["id"]
                or not hex_value(value["bundle_sha256"]) or not hex_value(value["runtime_sha"], 40)
                or type(value["whole_artifact_id"]) is not int or value["whole_artifact_id"] <= 0):
            raise ValueError("Whole-state publication identity differs")
        whole = gh.json(f"repos/{MICROCAP}/actions/artifacts/{value['whole_artifact_id']}")
        if (whole["expired"] or whole["name"] != "microcap-scoped-whole-v1-" + value["runtime_sha"]
                or whole["workflow_run"]["id"] != run["id"]
                or not hex_value(whole["digest"].removeprefix("sha256:"))):
            raise ValueError("Original whole-state publication is unavailable or changed")
        found[day] = value
    return found


def follow_projection(gh, state, ready):
    key = f"portfolio-nav-readback-{ready['whole_artifact_id']}"
    journal = state / (key + ".json")
    runs = list(gh.items(f"repos/{MICROCAP}/actions/workflows/{MAINTENANCE}/runs",
                        "workflow_runs", branch="main", event="workflow_dispatch",
                        created=">=" + ready["date"]))
    matches = [item for item in runs if item["display_title"] == "microcap-dispatch:" + key]
    if len(matches) > 1:
        raise ValueError("Multiple original NAV readback runs")
    if matches:
        run = matches[0]
        result = {"status": "readback_pending", "run_id": run["id"], "dispatch_key": key,
                  "whole_artifact_id": ready["whole_artifact_id"]}
        if run["status"] != "completed":
            return result
        artifacts = list(gh.items(f"repos/{MICROCAP}/actions/runs/{run['id']}/artifacts", "artifacts"))
        if any(item["name"] == NAV and not item["expired"] for item in artifacts):
            return dict(result, status="readback_projection_requires_verification")
        retry = state / (key + "-retry.json")
        if retry.exists() or run.get("run_attempt") != 1 or run["conclusion"] not in ("success", "failure", "timed_out"):
            return dict(result, status="readback_needs_review")
        if any(other["status"] != "completed" for other in runs):
            return dict(result, status="original_maintenance_active")
        atomic(retry, dict(result, status="original_readback_retry_intent", attempt=1))
        gh.rerun(run["id"])
        return dict(result, status="original_readback_retry_dispatched")
    if journal.exists():
        return {"status": "original_dispatch_unconfirmed", "dispatch_key": key, "journal": str(journal)}
    # Live readback uses the maintenance workflow's current exact scoped runtime.
    config_path = f"repos/{MICROCAP}/contents/config/microcap_scoped_rebalance.json?ref=main"
    config = json.loads(base64.b64decode(gh.json(config_path)["content"]))
    if config["runtime_sha"] != ready["runtime_sha"]:
        return {"status": "original_runtime_changed", "dispatch_key": key}
    if any(run["status"] != "completed" for run in runs):
        return {"status": "original_maintenance_active", "dispatch_key": key}
    atomic(journal, {"status": "dispatch_intent", "dispatch_key": key, "whole": ready,
                     "created": datetime.now(timezone.utc).isoformat()})
    gh.dispatch(key, ready)
    return {"status": "readback_dispatched", "dispatch_key": key, "journal": str(journal)}


def reconcile(gh, target, state=None, inspect_consumer=False):
    queue = []
    if state:
        queue = [path.stem for path in sorted(state.glob("????-??-??.json"))
                 if CUTOVER <= path.stem < target and json.loads(path.read_bytes())["status"] != "closed"]
    targets = [target, *queue]
    found, issues = projections(gh, target)
    reports = None
    if inspect_consumer:
        reports = consumer_reports(gh, target) if found else []
    result = {day: readback_target(day, found, reports) for day in targets}
    waiting = [day for day in targets if CUTOVER <= day and result[day]["status"] == "waiting_for_formal_nav"]
    if state and waiting:
        ready = ready_records(gh, set(waiting))
        for day in waiting:
            if day in ready:
                result[day]["status"] = "projection_pending"
        for day in sorted(ready):
            try:
                outcome = follow_projection(gh, state, ready[day])
            except subprocess.SubprocessError as exc:
                outcome = {"status": "original_dispatch_unconfirmed", "reason": type(exc).__name__}
            result[day]["readback"] = outcome
            if outcome["status"] in ("readback_dispatched", "original_readback_retry_dispatched",
                                     "original_dispatch_unconfirmed", "original_maintenance_active"):
                break
    for day, value in result.items():
        value.update(target=day, owner="microcap_original_tasks", observed=datetime.now(timezone.utc).isoformat())
        if state and day >= CUTOVER:
            atomic(state / (day + ".json"), value)
    return {"schema": "microcap_portfolio_closeout_v1", "current": result[target],
            "open": [value for value in result.values() if value["status"] != "closed"],
            "invalid_projections": issues}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, type=lambda text: date.fromisoformat(text).isoformat())
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--consumer", action="store_true")
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    try:
        summary = reconcile(Github(), args.target, args.state, args.consumer)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        issue = {"status": "readback_unavailable", "target": args.target,
                 "owner": "microcap_original_tasks", "reason": type(exc).__name__,
                 "observed": datetime.now(timezone.utc).isoformat()}
        if args.state and args.target >= CUTOVER:
            path = args.state / (args.target + ".json")
            if not path.exists():
                atomic(path, issue)
        summary = {"schema": "microcap_portfolio_closeout_v1", "current": issue,
                   "open": [issue], "invalid_projections": []}
    atomic(args.out, summary)
    print(json.dumps(summary, ensure_ascii=False))
