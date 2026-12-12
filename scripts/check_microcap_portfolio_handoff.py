"""Reconcile the compact Microcap NAV handoff independently of the member digest."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import csv
import gzip
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from uuid import uuid4
import zipfile


MICROCAP = "liuruojiang/codex-daily-automation-probe"
PORTFOLIO = "liuruojiang/multi-asset-allocation"
MAINTENANCE = "microcap-member-maintenance.yml"
MEMBER_DAILY = "microcap-member-daily.yml"
PORTFOLIO_WORKFLOW = "a-share-portfolio-close.yml"
WAITING_PERFORMANCE = "awaiting_portfolio_performance"
ICIM_WORKFLOW = ".github/workflows/icim-fix12-cloud-nav.yml"
NAV = "a-share-microcap-certified-nav"
DAILY_NAV = "a-share-microcap-daily-net-v1-"
READY = "microcap-portfolio-whole-ready-v1"
CUTOVER = "2026-12-04"  # Dec 3 has a separate, already active recovery owner.
BIWEEKLY_CUTOVER = "2026-12-14"
DEC11_READBACK_DATE = "2026-12-11"
DEC11_READBACK_RUNTIME = "5264e467ff211d1d09e177bf57a79d67ac5ea5d9"
DEC11_BASE_RUNTIME = "ac8d7f4ec2748b09037d05889086deffda36f064"
VERSIONS = {"v20": "2_0", "v23": "2_3", "v25": "2_5"}
PORTFOLIO_LEGS = (*VERSIONS, "IC", "IM", "A")
MICROCAP_CONFLICTS = {"Microcap", "cloud_Microcap_returns", "handoff_Microcap",
                      *(f"published_{leg}" for leg in VERSIONS)}
CHECKPOINT_STEPS = ("Verify close checkpoint candidate", "Publish verified member checkpoint")
PORTFOLIO_STATE_LIMIT = 32_000_000
PORTFOLIO_EXPANDED_LIMIT = 200_000_000
FILES = {f"microcap_top100_mom16_biweekly_live_v{v}_{kind}.csv"
         for v in VERSIONS.values() for kind in ("nav", "latest_signal")}


def hash_bytes(data):
    return sha256(data).hexdigest()


def hex_value(value, size=64):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % size, value) is not None


def dec11_readback(ready):
    return ready["date"] == DEC11_READBACK_DATE and ready["runtime_sha"] == DEC11_READBACK_RUNTIME


def zip_names(archive, expanded_limit):
    members = [item for item in archive.infolist() if not item.is_dir()]
    names = {item.filename for item in members}
    if len(names) != len(members) or sum(item.file_size for item in members) > expanded_limit:
        raise ValueError("Ambiguous or oversized compact artifact")
    return names


def compact_zip(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return {name: archive.read(name) for name in zip_names(archive, 64 * 2**20)}


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


class Github:
    def __init__(self):
        self.runs = {}

    def body(self, path):
        token = os.environ.get("A_SHARE_UPSTREAM_TOKEN")
        env = dict(os.environ, GH_TOKEN=token) if token and path.startswith(f"repos/{MICROCAP}/actions/") else None
        return subprocess.check_output(["gh", "api", "--method", "GET", path], timeout=45, env=env)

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
        return compact_zip(raw)

    def dispatch(self, key, ready):
        command = ["gh", "workflow", "run", MAINTENANCE, "-R", MICROCAP, "--ref", "main",
                   "-f", "task=scoped_readback", "-f", "dispatch_key=" + key,
                   "-f", f"artifact_id={ready['whole_artifact_id']}",
                   "-f", "bundle_sha256=" + ready["bundle_sha256"],
                   "-f", "archive_date=" + ready["date"]]
        if dec11_readback(ready):
            command.extend(["-f", "readback_runtime_sha=" + DEC11_READBACK_RUNTIME])
        subprocess.run(command, check=True, timeout=30)

    def rerun(self, run_id):
        subprocess.run(["gh", "run", "rerun", str(run_id), "-R", MICROCAP], check=True, timeout=30)

    def replay_daily(self, key, target):
        subprocess.run(["gh", "workflow", "run", MEMBER_DAILY, "-R", MICROCAP, "--ref", "main",
                        "-f", "portfolio_nav_replay_date=" + target, "-f", "validation_only=false",
                        "-f", "dispatch_key=" + key], check=True, timeout=30)


def authority(run, item, repo, workflow):
    source = item["workflow_run"]
    return (run["id"] == source["id"] and run["head_sha"] == source["head_sha"]
            and run["path"] == ".github/workflows/" + workflow
            and run["head_branch"] == source["head_branch"] == "main"
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
            and run["status"] == "completed" and run["conclusion"] == "success")


def daily_authority(run):
    repository = run["repository"]
    return (run["head_branch"] == "main" and run["path"].split("@", 1)[0] == ".github/workflows/" + MEMBER_DAILY
            and repository["full_name"] == run["head_repository"]["full_name"] == MICROCAP
            and run["actor"]["login"] == repository["owner"]["login"]
            and run["event"] == "workflow_dispatch")


def scheduled_title(day):
    return "microcap-dispatch:microcap-daily-" + day.replace("-", "") + "T0800"


def original_daily(run, day):
    return daily_authority(run) and re.fullmatch(re.escape(scheduled_title(day)) + r"[0-5][0-9][0-9]{3}Z",
                                                 run["display_title"]) is not None


def finished_daily(run, *, original=False):
    conclusions = ("success", "failure") if original else ("success",)
    return run["status"] == "completed" and run["conclusion"] in conclusions


def daily_jobs(gh, run):
    path = f"repos/{MICROCAP}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    return [job for job in gh.items(path, "jobs") if job["run_id"] == run["id"]
            and job["run_attempt"] == run["run_attempt"] and job["head_sha"] == run["head_sha"]]


def upload_verified(jobs, artifact, names, *, original=False):
    def stamp(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    created = stamp(artifact["created_at"])
    conclusions = ("success", "failure") if original else ("success",)
    for job in jobs:
        if job["status"] != "completed" or job["conclusion"] not in conclusions:
            continue
        steps = {step["name"]: step for step in job.get("steps", []) if step["conclusion"] == "success"}
        if all(name in steps for name in names) and all(
                stamp(steps[a]["completed_at"]) <= stamp(steps[b]["started_at"])
                for a, b in zip(names, names[1:])) and stamp(steps[names[-1]]["started_at"]) <= created:
            return True
    return False


def artifact_identity(item, run, *, branch='main'):
    source = item["workflow_run"]
    repo_id = run["repository"]["id"]
    return (item["expired"] is False and source["head_branch"] == run["head_branch"] == branch
            and source["id"] == run["id"] and source["head_sha"] == run["head_sha"]
            and source["repository_id"] == source["head_repository_id"] == run["head_repository"]["id"] == repo_id
            and re.fullmatch(r"sha256:[0-9a-f]{64}", item["digest"]) is not None)


def checkpoint_name(day, strategy, period):
    return f"microcap-member-checkpoint-v2-{strategy}-{day}-current-{period[:12]}"


def daily_value(raw, day, *, recovered=False):
    data = json.loads(raw)
    if (data["schema"] != "microcap_daily_net_v1" or data["date"] != day or data["validation"] is not False
            or date.fromisoformat(data["previous_date"]).isoformat() != data["previous_date"]
            or not data["previous_date"] < day
            or not hex_value(data["strategy_sha"], 40)
            or any(not hex_value(data[key]) for key in ("checkpoint_sha256", "previous_checkpoint_sha256", "period_sha256"))
            or type(data["checkpoint_run_id"]) is not int or data["checkpoint_run_id"] <= 0
            or (recovered and (data.get("recovery") != "retrospective_close_replay_v1"
                               or data["checkpoint_artifact_id"] is not None))
            or (not recovered and (type(data["checkpoint_artifact_id"]) is not int
                                   or data["checkpoint_artifact_id"] <= 0))):
        raise ValueError("Unexpected daily NAV identity")
    for key in ("returns", "previous_returns"):
        values = data[key]
        if set(values) != set(VERSIONS) or any(type(value) not in (float, int)
                or not math.isfinite(value) or value <= -1 for value in values.values()):
            raise ValueError("Invalid three-version daily NAV")
    return data


def validated_daily(gh, item, run, day, *, current_receipt=None):
    is_current = current_receipt is not None
    replay = run["display_title"] == "microcap-dispatch:microcap-nav-replay-" + day
    if (not daily_authority(run) or not artifact_identity(item, run) or item["name"] != DAILY_NAV + day
            or not (original_daily(run, day) or replay)
            or (not is_current and not finished_daily(run, original=not replay))
            or (is_current and (replay or str(run["id"]) != os.environ.get("GITHUB_RUN_ID")
                               or run["head_sha"] != os.environ.get("GITHUB_SHA")))):
        raise ValueError("Daily NAV is outside the original producing workflow")
    lane = "replayed" if replay else "original"
    steps = (f"Verify {lane} portfolio daily net returns", f"Publish {lane} portfolio daily net returns")
    if not is_current:
        jobs = daily_jobs(gh, run)
        chain = steps if replay else (*CHECKPOINT_STEPS, *steps)
        if not upload_verified(jobs, item, chain, original=not replay):
            raise ValueError("Daily NAV has no credible verification and upload steps")
    files = gh.archive(MICROCAP, item, 16_384)
    if set(files) != {"daily-nav.json"} or len(files["daily-nav.json"]) > 32_768:
        raise ValueError("Unexpected daily NAV file inventory")
    raw = files["daily-nav.json"]
    if is_current and raw != current_receipt:
        raise ValueError("Published daily NAV differs from its current original receipt")
    data = daily_value(raw, day)
    checkpoint = gh.json(f"repos/{MICROCAP}/actions/artifacts/{data['checkpoint_artifact_id']}")
    source = gh.run(MICROCAP, data["checkpoint_run_id"]) if replay else run
    if (data["checkpoint_run_id"] != source["id"] or checkpoint["id"] != data["checkpoint_artifact_id"]
            or not original_daily(source, day) or not artifact_identity(checkpoint, source)
            or (not is_current and not finished_daily(source, original=True))
            or checkpoint["name"] != checkpoint_name(day, data["strategy_sha"], data["period_sha256"])):
        raise ValueError("Daily NAV does not bind the original current checkpoint")
    if not is_current:
        source_jobs = daily_jobs(gh, source) if replay else jobs
        if not upload_verified(source_jobs, checkpoint, CHECKPOINT_STEPS, original=True):
            raise ValueError("Original daily checkpoint has no credible verification and upload steps")
    source_files = gh.archive(MICROCAP, checkpoint, 2 * 2**20)
    if (hash_bytes(source_files["checkpoint.json"]) != data["checkpoint_sha256"]
            or hash_bytes(source_files["period.json"]) != data["period_sha256"]):
        raise ValueError("Original daily checkpoint contents do not bind the net returns")
    if day >= BIWEEKLY_CUTOVER:
        cp = verify_opening_checkpoint(source_files, day)
        period = json.loads(source_files["period.json"])
        event = data.get("open_transition")
        if (data.get("protocol") != cp["handoff_mode"] or cp["strategy_sha"] != data["strategy_sha"]
                or cp["previous_checkpoint_sha256"] != data["previous_checkpoint_sha256"]
                or (event and (event != period.get("transition") or
                              event["previous_period"] != data.get("previous_period_sha256")))):
            raise ValueError("Biweekly daily NAV differs from the adjacent verified checkpoint")
    identity = {"date": day, "artifact_id": item["id"], "run_id": run["id"], "digest": item["digest"],
                "checkpoint_sha256": data["checkpoint_sha256"],
                "period_sha256": data["period_sha256"], "strategy_sha": data["strategy_sha"]}
    return data, identity


def daily_projection(gh, day):
    candidates = []
    artifacts = gh.artifacts(MICROCAP, DAILY_NAV + day)
    for item in artifacts:
        run = gh.run(MICROCAP, item["workflow_run"]["id"])
        if finished_daily(run, original=original_daily(run, day)):
            candidates.append(validated_daily(gh, item, run, day))
    if not candidates:
        if artifacts:
            raise ValueError("An original daily NAV artifact has not finished publication")
        return []
    if any(data != candidates[0][0] for data, _ in candidates):
        raise ValueError("Original daily NAV publications disagree")
    return candidates


def verify_opening_checkpoint(files, expected):
    from microcap_open import verify
    checkpoint = json.loads(files["checkpoint.json"])
    payload = {}
    for key, name in (
        ("period", "period.json"), ("history", "history.csv"), ("turnover", "turnover.csv"),
        ("version_state", "version_state.json"), ("prices", "member_prices.json"),
    ):
        spec = checkpoint[key]
        raw = files[name]
        if spec["path"] != name or spec["sha256"] != hash_bytes(raw):
            raise ValueError("Biweekly checkpoint file identity differs: " + name)
        payload[key] = raw
    if checkpoint.get("schema") != "member_daily_checkpoint_v1" or checkpoint["as_of_date"] != expected:
        raise ValueError("Biweekly checkpoint date differs")
    verify(checkpoint, payload)
    return checkpoint


def recovered_projection(gh, repair_date):
    """Read a retrospective, hash-bound close chain emitted by the scheduled owner."""
    name = "microcap-recovered-close-chain-" + repair_date
    candidates = {}
    for item in gh.artifacts(MICROCAP, name):
        run = gh.run(MICROCAP, item["workflow_run"]["id"])
        if not finished_daily(run, original=True):
            continue
        if not original_daily(run, repair_date) or not artifact_identity(item, run):
            raise ValueError("Recovered close chain has an unexpected producing run")
        if not upload_verified(daily_jobs(gh, run), item, ("Preserve recovered close chain",), original=True):
            raise ValueError("Recovered close chain has no verified original upload step")
        files = gh.archive(MICROCAP, item, 16 * 2**20)
        receipt = json.loads(files["replay_receipt.json"])
        anchor = receipt["anchor_date"]
        previous_hash = receipt["start_checkpoint_sha256"]
        previous_period = None
        days = receipt["recovered"]
        if (receipt["schema"] != "microcap_close_replay_v1" or receipt["target_date"] != repair_date
                or date.fromisoformat(anchor).isoformat() != anchor or not hex_value(previous_hash)
                or not 0 < len(days) <= 21):
            raise ValueError("Recovered close chain has an invalid date or anchor")
        names = {"replay_receipt.json"}
        for row in days:
            day = row["date"]
            if (not anchor < day < repair_date or date.fromisoformat(day).isoformat() != day
                    or row["relative_directory"] != day or row["previous_checkpoint_sha256"] != previous_hash):
                raise ValueError("Recovered close chain skips its prior checkpoint")
            required = ("checkpoint.json", "period.json", "history.csv", "turnover.csv",
                        "version_state.json", "member_prices.json", "result.json", "daily-nav.json")
            bound = {key: files[day + "/" + key] for key in required}
            names.update(day + "/" + key for key in required)
            cp = verify_opening_checkpoint(bound, day)
            state = json.loads(bound["result.json"])
            raw = bound["daily-nav.json"]
            data = daily_value(raw, day, recovered=True)
            if (hash_bytes(raw) != row["nav_sha256"]
                    or hash_bytes(bound["checkpoint.json"]) != row["checkpoint_sha256"]
                    or cp["period"]["sha256"] != row["period_sha256"]
                    or cp["strategy_sha"] != data["strategy_sha"]
                    or cp["previous_checkpoint_sha256"] != previous_hash
                    or state["status"] != "OK" or state["publication_mode"] != "close_confirmed"
                    or state["market_date"] != day or state["anchor_date"] != anchor
                    or state["checkpoint_sha256"] != previous_hash
                    or data["previous_date"] != anchor or data["previous_checkpoint_sha256"] != previous_hash
                    or data["checkpoint_sha256"] != row["checkpoint_sha256"]
                    or data["period_sha256"] != row["period_sha256"] or data["checkpoint_run_id"] != run["id"]):
                raise ValueError("Recovered close chain artifacts do not share the original calculation")
            if previous_period is not None and data["previous_period_sha256"] != previous_period:
                raise ValueError("Recovered close chain period mismatch")
            identity = {"date": day, "artifact_id": item["id"], "run_id": run["id"], "digest": item["digest"],
                        "checkpoint_sha256": data["checkpoint_sha256"], "period_sha256": data["period_sha256"],
                        "strategy_sha": data["strategy_sha"], "recovery": data["recovery"]}
            if day in candidates and candidates[day][0] != data:
                raise ValueError("Competing recovered close chains disagree")
            candidates[day] = (data, identity)
            anchor, previous_hash, previous_period = day, row["checkpoint_sha256"], row["period_sha256"]
        if names != files.keys():
            raise ValueError("Recovered close chain contains unrelated files")
    return candidates


def same_return(observed, expected):
    return type(observed) in (int, float) and expected - 1e-12 <= observed <= expected + 1e-12


def consumption(day, report_id, run_id, report, artifact_id, target):
    asof = report.get("performance", {}).get("asof")
    covered = False
    if isinstance(asof, str) and report.get("performance_status") not in {"INVALID", "CONFLICT_REFERENCE"}:
        try:
            parsed = date.fromisoformat(asof)
        except ValueError:
            pass
        else:
            covered = parsed.isoformat() == asof and asof >= target
    return {"report_date": day, "report_artifact_id": report_id,
            "report_run_id": run_id, "producer_artifact_id": artifact_id,
            "portfolio_status": report.get("status"), "portfolio_performance_asof": asof,
            "portfolio_performance_covers_target": covered}


def daily_consumer(target, candidates, reports):
    for day, report_id, run_id, report in sorted(reports, key=lambda item: (item[0], item[1]), reverse=True):
        if day < target or MICROCAP_CONFLICTS.intersection(report.get("return_conflicts", {})):
            continue
        proofs = report.get("return_source_proofs", {})
        returns = report.get("return_streams", {})
        for data, identity in candidates:
            if all(isinstance(proofs.get(leg), dict)
                   and proofs[leg].get("classification") == "verified_member_daily_net_extension_v1"
                   and any(isinstance(proof, dict)
                           and all(type(proof.get(key)) is type(value) and proof[key] == value
                                   for key, value in identity.items())
                           for proof in proofs[leg].get("daily_nav_sources", []))
                   and same_return(returns.get(leg, {}).get(target), data["returns"][leg])
                   for leg in VERSIONS):
                return consumption(day, report_id, run_id, report, identity["artifact_id"], target)
    return None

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
    series = {}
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
            leg = next(key for key, version in VERSIONS.items() if name.endswith(f"_v{version}_nav.csv"))
            series[leg] = {row["date"]: float(row["return_net"]) for row in rows}
        elif (len(rows) != 1 or rows[0]["signal_timing"] != "close_confirmed"
              or rows[0]["official_close_confirmed_signal"].lower() != "true"):
            raise ValueError("Certified Microcap signal is not an official closing signal")
    return {"archive_date": day, "archive_sha256": archive_sha, "release_sha": release,
            "manifest_sha256": hash_bytes(raw), "verification_sha256": hash_bytes(check_raw)}, {
                day: {leg: values[day] for leg, values in series.items()}
                for day in set.intersection(*(set(values) for values in series.values()))}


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


@contextmanager
def portfolio_members(files):
    if "portfolio-state.zip" not in files:
        yield files.keys(), files.__getitem__
        return
    if set(files) != {"portfolio-state.zip"} or len(files["portfolio-state.zip"]) > PORTFOLIO_STATE_LIMIT:
        raise ValueError("Ambiguous or oversized portfolio state envelope")
    with zipfile.ZipFile(io.BytesIO(files["portfolio-state.zip"])) as archive:
        yield zip_names(archive, PORTFOLIO_EXPANDED_LIMIT), archive.read


def portfolio_authority(gh, run, item):
    if (run["repository"]["full_name"] != PORTFOLIO
            or run["head_repository"]["full_name"] != PORTFOLIO
            or run["path"].split("@", 1)[0] != ".github/workflows/" + PORTFOLIO_WORKFLOW
            or not artifact_identity(item, run, branch=run["head_branch"])):
        return False
    event = run["event"]
    if event == "release":
        tag = run.get("head_branch", "")
        if (not re.fullmatch(r"icim-model-nav-[0-9]{4}-[0-9]{2}-[0-9]{2}", tag)
                or run.get("display_title") != "A-share portfolio NAV release " + tag
                or run.get("actor", {}).get("login") != PORTFOLIO.split("/")[0]):
            return False
        from urllib.parse import quote
        published = gh.json(f"repos/{PORTFOLIO}/releases/tags/{quote(tag, safe='')}")
        if (published.get("tag_name") != tag or published.get("target_commitish") != "main"
                or published.get("draft") is not False or published.get("prerelease") is not False
                or published.get("author", {}).get("login") != PORTFOLIO.split("/")[0]):
            return False
        comparison = gh.json(f"repos/{PORTFOLIO}/compare/{run['head_sha']}...main")
        if (comparison.get("status") not in {"ahead", "identical"}
                or comparison.get("merge_base_commit", {}).get("sha") != run["head_sha"]):
            return False
    elif run["head_branch"] != "main":
        return False
    elif event == "workflow_run":
        match = re.fullmatch(r"A-share portfolio cloud NAV ([1-9][0-9]*)", run.get("display_title", ""))
        if match is None:
            return False
        producer = gh.run(PORTFOLIO, int(match[1]))
        if (producer["id"] != int(match[1]) or producer["head_branch"] != "main"
                or producer["repository"]["full_name"] != PORTFOLIO
                or producer["head_repository"]["full_name"] != PORTFOLIO
                or producer["path"].split("@", 1)[0] != ICIM_WORKFLOW
                or producer["status"] != "completed" or producer["conclusion"] != "success"
                or (producer["event"] != "schedule" and (producer["event"] != "workflow_dispatch"
                    or producer.get("actor", {}).get("login") != PORTFOLIO.split("/")[0]))):
            return False
    elif event == "workflow_dispatch":
        if (run.get("actor", {}).get("login") != PORTFOLIO.split("/")[0]
                or not re.fullmatch(r"A-share portfolio delivery [0-9]{4}-[0-9]{2}-[0-9]{2}",
                                    run.get("display_title", ""))):
            return False
    elif event != "schedule":
        return False
    jobs = gh.items(f"repos/{PORTFOLIO}/actions/runs/{run['id']}/jobs", "jobs", filter="all")
    created = datetime.fromisoformat(item["created_at"])
    uploads = [step for job in jobs if job["name"] == "hosted-report"
               and job["run_id"] == run["id"] and 1 <= job["run_attempt"] <= run["run_attempt"]
               and job["head_sha"] == run["head_sha"] for step in job.get("steps", [])
               if step["name"] == "Archive portfolio state" and step["status"] == "completed"
               and step["conclusion"] == "success"
               and datetime.fromisoformat(step["started_at"]) <= created <= datetime.fromisoformat(step["completed_at"])]
    return len(uploads) == 1


def consumer_reports(gh, ceiling, targets=()):
    reports = []
    floor = min(targets, default="")
    seen = set()
    items = sorted(gh.artifacts(PORTFOLIO, "a-share-portfolio-state"),
                   key=lambda row: row["id"], reverse=True)
    accepted = 0
    for item in items[:16]:
        if accepted == 4:
            break
        run = gh.run(PORTFOLIO, item["workflow_run"]["id"])
        if not portfolio_authority(gh, run, item):
            continue
        files = gh.archive(PORTFOLIO, item, PORTFOLIO_STATE_LIMIT)
        accepted += 1
        with portfolio_members(files) as (names, read):
            receipts = [path for path in names
                        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}/portfolio/report\.receipt\.json", path)]
            if not receipts:
                raise ValueError("Portfolio state archive has no formal report receipts")
            for path in receipts:
                day = path.split("/")[0]
                if not floor <= day <= ceiling:
                    continue
                raw = read(path)
                receipt = json.loads(raw)
                generation = receipt["generation"]
                if not re.fullmatch(r"generations/report-[a-zA-Z0-9_-]+", generation):
                    raise ValueError("Unexpected portfolio archive generation")
                folder = f"{day}/portfolio/{generation}"
                report_raw = read(folder + "/report.json")
                report_sha = hash_bytes(report_raw)
                if (date.fromisoformat(day).isoformat() != day or receipt["date"] != day
                        or read(folder + "/receipt.json") != raw or receipt["hashes"]["report.json"] != report_sha):
                    raise ValueError("Original portfolio report receipt differs")
                report = json.loads(report_raw)
                if report["date"] != day:
                    raise ValueError("Original portfolio report date differs")
                if (day, report_sha) in seen:
                    continue
                seen.add((day, report_sha))
                if targets:
                    days = {*targets, day}
                    streams = report.get("return_streams", {})
                    if not isinstance(streams, dict):
                        raise ValueError("Original portfolio return streams are invalid")
                    report["return_streams"] = {leg: {target: values[target] for target in days if target in values}
                                                for leg, values in streams.items()
                                                if leg in PORTFOLIO_LEGS and isinstance(values, dict)}
                reports.append((day, item["id"], run["id"], report))
    return reports


def consumer_readback(target, eligible, reports):
    for day, report_id, run_id, report in sorted(reports, key=lambda item: item[0]):
        if day < target or MICROCAP_CONFLICTS.intersection(report.get("return_conflicts", {})):
            continue
        source = report.get("return_source_proofs", {})
        returns = report.get("return_streams", {})
        for item, daily_returns in eligible:
            if all(isinstance(source.get(version), dict)
                   and source[version].get("validation_artifact_id") == item["artifact_id"]
                   and source[version].get("artifact_digest") == item["digest"]
                   and source[version].get("manifest_sha256") == item["manifest_sha256"]
                   and source[version].get("verification_sha256") == item["verification_sha256"]
                   and source[version].get("sha256") == item["archive_sha256"]
                   and source[version].get("source_data_date", source[version].get("data_date")) == item["archive_date"]
                   and same_return(returns.get(version, {}).get(target), daily_returns[version])
                   for version in VERSIONS):
                return consumption(day, report_id, run_id, report, item["artifact_id"], target)
    return None


def readback_target(target, found, reports=None):
    eligible = [(meta, coverage[target]) for meta, coverage in found if target in coverage]
    candidates = [meta for meta, _ in eligible]
    if not candidates:
        latest = max((meta["archive_date"] for meta, _ in found), default=None)
        return {"status": "waiting_for_formal_nav", "latest_formal_nav": latest}
    selected = max(candidates, key=lambda item: (item["archive_date"], item["artifact_id"]))
    if reports is None:
        return {"status": "producer_ready", "producer": selected}
    consumer = consumer_readback(target, eligible, reports)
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
        if dec11_readback(value) and (whole["id"] != value["whole_artifact_id"]
                                     or not artifact_identity(item, run) or not artifact_identity(whole, run)):
            raise ValueError("Dated whole-state publication does not bind its original repository and commit")
        found[day] = value
    return found


def follow_projection(gh, state, ready):
    key = f"portfolio-nav-readback-{ready['whole_artifact_id']}"
    dated_readback = dec11_readback(ready)
    if ready["runtime_sha"] == DEC11_READBACK_RUNTIME and not dated_readback:
        return {"status": "original_runtime_changed", "dispatch_key": key}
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
    # The reviewed Dec 11 archive uses the dated scoped runtime while main keeps its ordinary reader.
    config_path = f"repos/{MICROCAP}/contents/config/microcap_scoped_rebalance.json?ref=main"
    config = json.loads(base64.b64decode(gh.json(config_path)["content"]))
    expected_runtime = DEC11_BASE_RUNTIME if dated_readback else ready["runtime_sha"]
    if config["runtime_sha"] != expected_runtime:
        return {"status": "original_runtime_changed", "dispatch_key": key}
    if any(run["status"] != "completed" for run in runs):
        return {"status": "original_maintenance_active", "dispatch_key": key}
    atomic(journal, {"status": "dispatch_intent", "dispatch_key": key, "whole": ready,
                     "created": datetime.now(timezone.utc).isoformat()})
    gh.dispatch(key, ready)
    return {"status": "readback_dispatched", "dispatch_key": key, "journal": str(journal)}


def current_checkpoint(gh, run, day, strategy):
    pattern = re.compile(rf"microcap-member-checkpoint-v2-{strategy}-{day}-current-[0-9a-f]{{12}}")
    artifacts = gh.items(f"repos/{MICROCAP}/actions/runs/{run['id']}/artifacts", "artifacts")
    choices = [item for item in artifacts if pattern.fullmatch(item["name"]) and artifact_identity(item, run)]
    if not choices:
        return None
    jobs = daily_jobs(gh, run)
    valid = []
    for item in choices:
        if not upload_verified(jobs, item, CHECKPOINT_STEPS, original=True):
            continue
        files = gh.archive(MICROCAP, item, 2 * 2**20)
        value = json.loads(files["checkpoint.json"])
        period = json.loads(files["period.json"])
        history_raw = files["history.csv"]
        history = list(csv.DictReader(io.StringIO(history_raw.decode("utf-8-sig"))))
        if (value["schema"] != "member_daily_checkpoint_v1" or value["as_of_date"] != day
                or value["period_status"] != "current" or value["strategy_sha"] != strategy
                or value["period"]["sha256"] != hash_bytes(files["period.json"])
                or value["history"]["sha256"] != hash_bytes(history_raw)
                or item["name"] != checkpoint_name(day, strategy, value["period"]["sha256"])
                or len(history) < 2 or history[-1]["date"] != day):
            raise ValueError("Original current checkpoint cannot be verified for daily NAV replay")
        if value.get("handoff_mode") == "free_biweekly_open_v1":
            from microcap_open import verify
            verify(value, {"period": files["period.json"], "history": history_raw,
                           "turnover": files["turnover.csv"]})
            effective = period["effective_from"]
            closing = period.get("next_rebalance_date")
            transition = period.get("transition")
            ordinary = effective <= history[-2]["date"] < day and (not closing or day <= closing)
            opening = (effective == day and transition and transition["day"] == day
                       and transition["origin"] == history[-2]["date"])
            if not (ordinary or opening):
                raise ValueError("Opening checkpoint does not bridge the prior exchange session")
            valid.append((item["id"], hash_bytes(files["checkpoint.json"])))
        elif day < BIWEEKLY_CUTOVER and period["effective_from"] <= history[-2]["date"] < day < period["next_rebalance_date"]:
            valid.append((item["id"], hash_bytes(files["checkpoint.json"])))
    if len({digest for _, digest in valid}) > 1:
        raise ValueError("Original current checkpoints disagree before daily NAV replay")
    return max(valid, default=None)


def follow_daily(gh, state, day):
    key = "microcap-nav-replay-" + day
    journal = state / (key + ".json")
    runs = list(gh.items(f"repos/{MICROCAP}/actions/workflows/{MEMBER_DAILY}/runs", "workflow_runs",
                        branch="main", event="workflow_dispatch", created=">=" + day))
    matching = [item for item in runs if item["display_title"] == "microcap-dispatch:" + key]
    if len(matching) > 1:
        raise ValueError("Multiple exact daily NAV replay runs")
    if matching:
        run = gh.run(MICROCAP, matching[0]["id"])
        if not daily_authority(run):
            raise ValueError("Daily replay has an unexpected workflow owner")
        return {"status": "readback_pending" if run["status"] != "completed" else "readback_needs_review",
                "dispatch_key": key, "run_id": run["id"]}
    if journal.exists():
        return {"status": "original_dispatch_unconfirmed", "dispatch_key": key, "journal": str(journal)}
    scheduled = [item for item in runs if item["display_title"].startswith(scheduled_title(day))]
    if len(scheduled) > 1:
        raise ValueError("Multiple original scheduled runs for daily NAV replay")
    if not scheduled:
        return {"status": "waiting_for_formal_nav"}
    run = gh.run(MICROCAP, scheduled[0]["id"])
    if not original_daily(run, day) or not finished_daily(run, original=True):
        return {"status": "waiting_for_formal_nav"}
    config_path = f"repos/{MICROCAP}/contents/config/microcap_member_runtime.json?ref=main"
    config = json.loads(base64.b64decode(gh.json(config_path)["content"]))
    strategy = config["strategy_sha"]
    if not hex_value(strategy, 40):
        raise ValueError("Invalid current member strategy pin")
    checkpoint = current_checkpoint(gh, run, day, strategy)
    if checkpoint is None:
        return {"status": "waiting_for_formal_nav"}
    if any(other["status"] != "completed" for other in runs):
        return {"status": "original_maintenance_active", "dispatch_key": key}
    receipt = {"status": "daily_replay_dispatch_intent", "date": day, "dispatch_key": key,
               "original_run_id": run["id"], "checkpoint_artifact_id": checkpoint[0],
               "checkpoint_sha256": checkpoint[1], "created": datetime.now(timezone.utc).isoformat()}
    journal.parent.mkdir(parents=True, exist_ok=True)
    try:
        with journal.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        return {"status": "original_dispatch_unconfirmed", "dispatch_key": key, "journal": str(journal)}
    gh.replay_daily(key, day)
    return {"status": "readback_dispatched", "dispatch_key": key, "journal": str(journal)}


def certified_performance(row):
    proof = row.get("portfolio_performance", {})
    fix12 = proof.get("fix12", {})
    return (proof.get("status") == "verified_formal_performance"
            and fix12.get("date") == proof.get("asof")
            and hex_value(str(fix12.get("digest", "")).removeprefix("sha256:"))
            and all(type(fix12.get(key)) is int and fix12[key] > 0 for key in ("artifact_id", "run_id")))


def pending_performance(row):
    return row.get("status") == WAITING_PERFORMANCE or (
        row.get("status") == "closed" and isinstance(row.get("consumer"), dict)
        and not certified_performance(row))


def existing_consumer(row, target):
    proof = row.get("consumer")
    producer = row.get("producer")
    if (row.get("target") != target or not isinstance(proof, dict) or not isinstance(producer, dict)
            or proof.get("producer_artifact_id") != producer.get("artifact_id")
            or not isinstance(proof.get("report_date"), str) or proof["report_date"] < target
            or any(type(proof.get(key)) is not int or proof[key] <= 0
                   for key in ("report_run_id", "report_artifact_id", "producer_artifact_id"))):
        return None
    return proof


def fix12_report_readback(gh, target, day, report):
    proofs = report.get("return_source_proofs", {})
    legs = ("IC", "IM")
    proof = proofs.get("IC")
    if not isinstance(proof, dict) or proof != proofs.get("IM") or proof.get("data_date") != day:
        return None
    artifact, number = proof.get("icim_cloud_artifact_id"), proof.get("icim_cloud_run_id")
    if any(type(value) is not int or value <= 0 for value in (artifact, number)):
        return None
    item = gh.json(f"repos/{PORTFOLIO}/actions/artifacts/{artifact}")
    run = gh.run(PORTFOLIO, number)
    name_prefix = f"icim-fix12-model-nav-{day}"
    if (item.get("id") != artifact or item.get("digest") != proof.get("artifact_digest")
            or not re.fullmatch(re.escape(name_prefix) + r"(?:-[1-9][0-9]*)?", item.get("name", ""))
            or not artifact_identity(item, run)
            or (run["event"] != "schedule" and
                (run["event"] != "workflow_dispatch" or run.get("actor", {}).get("login") != PORTFOLIO.split("/")[0]))):
        return None
    files = gh.archive(PORTFOLIO, item, 2**20)
    name = day + ".json.gz"
    if set(files) != {"nav-receipt.json", name}:
        return None
    receipt = json.loads(files["nav-receipt.json"])
    attempt = receipt.get("producer_run_attempt")
    if (receipt.get("schema") != "icim_cloud_model_nav_v1" or receipt.get("date") != day
            or type(attempt) is not int or not 0 < attempt <= run["run_attempt"]
            or item.get("name") not in {f"icim-fix12-model-nav-{day}", f"icim-fix12-model-nav-{day}-{attempt}"}
            or receipt.get("package_sha256") != hash_bytes(files[name])
            or receipt["package_sha256"] != proof.get("source_package_sha256")
            or any(receipt.get(field) != proof.get("icim_" + field)
                   for field in ("signal_run_id", "signal_artifact_id", "ledger_digest"))):
        return None
    producer = run if attempt == run["run_attempt"] else gh.json(
        f"repos/{PORTFOLIO}/actions/runs/{number}/attempts/{attempt}")
    if (producer.get("run_attempt") != attempt
            or not authority(producer, item, PORTFOLIO, ICIM_WORKFLOW.rsplit("/", 1)[1])):
        return None
    jobs = gh.items(f"repos/{PORTFOLIO}/actions/runs/{number}/attempts/{attempt}/jobs", "jobs")
    uploads = [step for job in jobs
               if job.get("name") == "publish" and job.get("run_id") == number
               and job.get("run_attempt") == attempt and job.get("head_sha") == run["head_sha"]
               for step in job["steps"] if step["name"] == "Upload verified FIX12 model NAV"
               and step["conclusion"] == "success"]
    if len(uploads) != 1 or not uploads[0]["started_at"] <= item["created_at"] <= uploads[0]["completed_at"]:
        return None
    with gzip.GzipFile(fileobj=io.BytesIO(files[name])) as package:
        payload = package.read(2**20 + 1)
    if len(payload) > 2**20:
        return None
    value = json.loads(payload)
    if (value.get("schema") != "a_share_certified_nav_handoff_v1" or value.get("family") != "ICIM"
            or value.get("data_date") != day
            or any(value.get("upstream", {}).get(key) != proof.get(key)
                   for key in ("build_identity", "classification", "sha256", "verification_sha256"))):
        return None
    streams = value.get("streams", {})
    for leg in legs:
        for session in {target, day}:
            expected = streams.get(leg, {}).get(session)
            if type(expected) not in (int, float) or not math.isfinite(expected) or not same_return(
                    report["return_streams"][leg].get(session), expected):
                return None
    return {"artifact_id": artifact, "run_id": number, "digest": item["digest"], "date": day}


def performance_readback(target, reports, proof, gh):
    for day, artifact, run, report in reports:
        if (day < target or (day, artifact, run) !=
                (proof["report_date"], proof["report_artifact_id"], proof["report_run_id"])):
            continue
        if (report.get("date") != day or report.get("performance_status") != "CURRENT"
                or report.get("status") != "COMPLETE" or report.get("signal_status") != "CONFIRMED"
                or report.get("return_conflicts")):
            continue
        performance = report.get("performance")
        streams = report.get("return_streams")
        if not isinstance(performance, dict) or not isinstance(streams, dict):
            continue
        coverage = performance.get("return_sources_through")
        if (performance.get("asof") != day or not isinstance(coverage, dict)
                or not all(coverage.get(leg) == day and isinstance(streams.get(leg), dict)
                           for leg in PORTFOLIO_LEGS)):
            continue
        rows = (streams[leg].get(session) for leg in PORTFOLIO_LEGS for session in {target, day})
        if all(type(value) in (int, float) and -math.inf < value < math.inf for value in rows):
            fix12 = fix12_report_readback(gh, target, day, report)
            if fix12 is not None:
                return {"report_date": day, "report_artifact_id": artifact, "report_run_id": run,
                        "asof": day, "status": "verified_formal_performance", "fix12": fix12}


def track_performance(target, value, previous, reports, gh):
    proof = value.get("consumer")
    if proof is None:
        proof = existing_consumer(previous, target)
        if proof is None:
            return value
        value = {**value, "producer": previous["producer"], "consumer": proof}
    coverage = performance_readback(target, reports, proof, gh)
    value["microcap_status"] = "closed"
    value["portfolio_performance"] = coverage or {
        "status": "awaiting_formal_performance", "target": target,
        "last_asof": proof.get("portfolio_performance_asof"),
        "owner": "original_a_share_portfolio"}
    value["status"] = "closed" if coverage else WAITING_PERFORMANCE
    return value


def load_state(state, ceiling):
    rows = {}
    if state:
        for path in sorted(state.glob("????-??-??.json")):
            if CUTOVER <= path.stem <= ceiling:
                result = json.loads(path.read_bytes())
                if result.get("target") != path.stem:
                    raise ValueError("Portfolio closeout date differs from its filename")
                rows[path.stem] = result
    return rows


def reconcile_performance(gh, ceiling, state):
    history = load_state(state, ceiling)
    rows = {day: row for day, row in history.items()
            if pending_performance(row) and existing_consumer(row, day)}
    current = history.get(ceiling, {})
    new_day = (ceiling >= CUTOVER and not existing_consumer(current, ceiling)
               and current.get("status") != "closed")
    targets = sorted(set(rows) | ({ceiling} if new_day else set()))
    reports = consumer_reports(gh, ceiling, targets) if targets else []
    for day in targets:
        if not any(report[0] >= day for report in reports):
            continue
        candidates = daily_projection(gh, day)
        previous = rows.get(day)
        if previous and previous["producer"].get("artifact_id"):
            candidates = [(data, identity) for data, identity in candidates
                          if identity == previous["producer"]]
        consumed = daily_consumer(day, candidates, reports)
        if consumed:
            producer = next(identity for _, identity in candidates
                            if identity["artifact_id"] == consumed["producer_artifact_id"])
            rows[day] = {"target": day, "owner": "microcap_original_tasks",
                         "producer": producer, "consumer": consumed}
    result = []
    for day, row in sorted(rows.items()):
        value = track_performance(day, dict(row), row, reports, gh)
        value["observed"] = datetime.now(timezone.utc).isoformat()
        atomic(state / (day + ".json"), value)
        result.append(value)
    return {"schema": "microcap_portfolio_performance_followup_v1", "checked": result,
            "open": [row for row in result if row["status"] == WAITING_PERFORMANCE]}


def reconcile(gh, target, state=None, inspect_consumer=False, *, current_artifact=None, current_receipt=None, allow_dispatch=True):
    if current_artifact is not None:
        if current_artifact <= 0 or current_receipt is None or state or inspect_consumer:
            raise ValueError("Current daily NAV shortcut requires exactly one read-only original receipt")
        artifact = gh.json(f"repos/{MICROCAP}/actions/artifacts/{current_artifact}")
        if artifact["id"] != current_artifact:
            raise ValueError("The upload receipt names a different daily artifact")
        run = gh.run(MICROCAP, artifact["workflow_run"]["id"])
        _, identity = validated_daily(gh, artifact, run, target, current_receipt=current_receipt)
        current = {"status": "producer_ready", "producer": identity, "target": target,
                   "owner": "microcap_original_tasks", "observed": datetime.now(timezone.utc).isoformat()}
        return {"schema": "microcap_portfolio_closeout_v1", "current": current,
                "open": [current], "invalid_projections": []}
    previous = load_state(state, target)
    queue = [day for day, row in previous.items() if day < target
             and (row["status"] != "closed" or pending_performance(row))]
    targets = [target, *queue]
    recent = (date.fromisoformat(target) - timedelta(days=35)).isoformat()
    daily_targets = {target} if target >= CUTOVER else set()
    # Always check today. Limit older compact checks so a long outage cannot exhaust the 11:00 slot.
    recent_queue = [day for day in queue if day >= recent and not existing_consumer(previous[day], day)]
    daily_targets.update(recent_queue[:2] + recent_queue[-3:])
    found, issues = projections(gh, target)
    daily = {}
    invalid_days = set()
    for day in sorted(daily_targets):
        try:
            candidates = daily_projection(gh, day)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            invalid_days.add(day)
            issues.append({"date": day, "error": str(exc)})
        else:
            if candidates:
                daily[day] = candidates
    if target >= BIWEEKLY_CUTOVER and any(day not in daily and day < target for day in daily_targets):
        try:
            recovered = recovered_projection(gh, target)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            issues.append({"date": target, "error": str(exc)})
        else:
            for day in daily_targets - daily.keys() - invalid_days:
                if day in recovered:
                    daily[day] = [recovered[day]]
    reports = None
    if inspect_consumer:
        saved_proof = any(existing_consumer(previous.get(day, {}), day) for day in targets)
        reports = consumer_reports(gh, target, targets) if found or daily or saved_proof else []
    result = {day: readback_target(day, found, reports) for day in targets}
    for day, candidates in daily.items():
        formal = result[day]
        if formal["status"] == "closed":
            continue
        consumed = daily_consumer(day, candidates, reports) if reports is not None else None
        if consumed or formal["status"] == "waiting_for_formal_nav":
            producers = [identity for _, identity in candidates]
            producer = (next(item for item in producers if item["artifact_id"] == consumed["producer_artifact_id"])
                        if consumed else max(producers, key=lambda item: item["artifact_id"]))
            status = "closed" if consumed else "producer_ready" if reports is None else "awaiting_portfolio_readback"
            result[day] = {"status": status, "producer": producer, "consumer": consumed}
    for day in invalid_days:
        if result[day]["status"] == "waiting_for_formal_nav":
            result[day]["status"] = "readback_projection_requires_verification"
    if inspect_consumer:
        for day in targets:
            old = previous.get(day, {})
            if old.get("status") == "closed" and certified_performance(old):
                result[day] = old
            else:
                result[day] = track_performance(day, result[day], old, reports, gh)
    waiting = [day for day in targets if CUTOVER <= day and result[day]["status"] == "waiting_for_formal_nav"]
    if state and waiting and allow_dispatch:
        legacy_waiting = {day for day in waiting if day < BIWEEKLY_CUTOVER}
        ready = ready_records(gh, legacy_waiting) if legacy_waiting else {}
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
        if not ready:
            for day in sorted(daily_targets.intersection(waiting)):
                dispatch_unknown = False
                try:
                    outcome = follow_daily(gh, state, day)
                except subprocess.SubprocessError as exc:
                    outcome = {"status": "original_dispatch_unconfirmed", "reason": type(exc).__name__}
                    dispatch_unknown = True
                if outcome["status"] == "waiting_for_formal_nav":
                    continue
                result[day]["status"] = "projection_pending"
                result[day]["readback"] = outcome
                if dispatch_unknown or outcome["status"] in ("readback_dispatched", "original_maintenance_active"):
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
    parser.add_argument("--performance-only", action="store_true")
    parser.add_argument("--read-only", action="store_true", help="Check and persist proof without dispatching recovery")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--current-daily-artifact", type=int)
    parser.add_argument("--current-daily-receipt", type=Path)
    args = parser.parse_args()
    if (args.current_daily_artifact is None) != (args.current_daily_receipt is None):
        parser.error("The current daily artifact and original receipt are required together")
    if args.performance_only and (not args.state or args.consumer or args.current_daily_artifact is not None):
        parser.error("Performance follow-up requires the original state and no producer actions")
    try:
        if args.performance_only:
            summary = reconcile_performance(Github(), args.target, args.state)
        else:
            summary = reconcile(Github(), args.target, args.state, args.consumer,
                                current_artifact=args.current_daily_artifact,
                                current_receipt=args.current_daily_receipt.read_bytes() if args.current_daily_receipt else None, allow_dispatch=not args.read_only)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        issue = {"status": "readback_unavailable", "target": args.target,
                 "owner": "microcap_original_tasks", "reason": type(exc).__name__,
                 "observed": datetime.now(timezone.utc).isoformat()}
        if args.state and not args.performance_only and args.target >= CUTOVER:
            path = args.state / (args.target + ".json")
            if not path.exists():
                atomic(path, issue)
        summary = {"schema": "microcap_portfolio_closeout_v1", "current": issue,
                   "open": [issue], "invalid_projections": []}
    atomic(args.out, summary)
    print(json.dumps(summary, ensure_ascii=False))


