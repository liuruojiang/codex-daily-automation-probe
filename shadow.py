"""One trading-day Microcap shadow benchmark. No formal writes or messages."""
from datetime import date, datetime
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from zoneinfo import ZoneInfo

BJ = ZoneInfo("Asia/Shanghai")
DAY = "2026-12-07"
ANCHOR = "2026-12-04"
LIVE_SHA = "e1e014b9af50eadaa9b52d6f881e3e0855ac4846"
LIVE_AUTOMATION = "3380b6028db616d4436fa1143d34747b4e1b4a0d"
CHECKPOINT_ARTIFACT = 15821451226
RAW_SHA = "1c67da62445f1252deeffe5e1ed887f8625e2096"
RAW_AUTOMATION = "0f31ab856c6c57ab5caa3600e06eeba6815eef47"
ARCHIVE_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
ARCHIVE_SIZE = 824640774
ARCHIVE_URL = ("https://github.com/liuruojiang/codex-daily-automation-probe/releases/download/"
               "microcap-scoped-whole-20261202-1c67da62/microcap-whole-delivery-state-20261202-1c67da62.zip")


def now():
    return datetime.now(BJ)


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def wait_clock(clock, observation):
    due = datetime.fromisoformat(DAY + "T" + clock + ":00+08:00")
    if now().date() < date.fromisoformat(DAY):
        raise RuntimeError("Runner admitted on the wrong calendar day")
    require(now().date().isoformat() == DAY, "Runner missed the selected trading day")
    while (remaining := (due - now()).total_seconds()) > 0:
        time.sleep(min(remaining, 10))
    current = now()
    require(current.date().isoformat() == DAY, "Runner missed the selected trading day")
    if observation == "intraday":
        require(current.hour < 15, "Runner missed the intraday source cutoff")
    return due.isoformat(), current.isoformat()


def revision(path):
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()


def check_calendar(anchor, day):
    from scripts.exchange_calendar import sessions_for_day
    target = date.fromisoformat(day)
    sessions = sessions_for_day(target)
    earlier = [x for x in sessions if x < target]
    require(target in sessions and earlier and earlier[-1].isoformat() == anchor,
            "Independent calendar disagrees with intended real session or prior anchor")
    return {"session": day, "previous_session": anchor, "source": "akshare.tool_trade_date_hist_sina"}


def classify_log(path):
    # Public evidence contains only bounded failure classifications, not payloads or request headers.
    markers = set()
    last_phases = []
    source_hosts = set()
    native_frames = set()
    exception_classes = set()
    classified_errors = set()
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            source_hosts.update(host.lower() for host in re.findall(
                r"(?i)(?<![a-z0-9._-])(?:[a-z0-9_-]+\.)+(?:cninfo\.com\.cn|szse\.cn|sse\.com\.cn|sina\.com\.cn|eastmoney\.com|baostock\.com|sohu\.com|qq\.com|10jqka\.com\.cn|akshare\.xyz)\b", line
            ))
            frame = re.search(r'File "[^"]*[/\\]([a-zA-Z0-9_]+\.py)", line \d+, in ([a-zA-Z0-9_<>]+)', line)
            if frame and frame[1] in {
                "st_notice_evidence.py", "st_notice_refresh.py",
                "st_metadata_refresh.py", "realtime_state_bundle.py",
                "run_top100_v1_6_v1_8_realtime_signals.py",
                "collect_member_daily_inputs.py", "share_change_source.py",
            }:
                native_frames.add(f"{frame[1]}:{frame[2]}")
            exception_classes.update(re.findall(
                r"\b(HTTPError|StNoticeEvidenceError|ConnectionError|RemoteDisconnected|RuntimeError|Timeout|ValueError)\s*:", line
            ))
            error = re.search(
                r"(?:RuntimeError|StNoticeEvidenceError|SecurityMetaHistoryEvidenceUnresolved): "
                r"((?:Required frozen market metadata cannot be reproduced|Historical ST or active eligibility changed"
                r"|Metadata seed is not bound to previous archive): [0-9]{6})\s*$", line
            )
            if error:
                classified_errors.add(error[1])
            original_error = re.search(
                r"(?:ValueError|RuntimeError|StNoticeEvidenceError): "
                r"((?:Daily |BaoStock |Share source |Stock daily |Stock return |Verified |No backtest-universe |"
                r"Unsupported |Trade status |Missing verified |Incomplete |Return-basis |Unverified ratio |state refresh failed)[^\r\n]{1,190})", line
            )
            if original_error and "://" not in original_error[1]:
                classified_errors.add(original_error[1])
            phase_match = re.search(r"(?:START native |top100-refresh\] |realtime-state\] phase=)([a-zA-Z0-9_-]+)", line)
            if phase_match:
                last_phases.append(phase_match.group(1))
                last_phases = last_phases[-15:]
            for tag, pattern in {
                "source_403": r"\b403\b|forbidden", "source_429": r"\b429\b|rate.limit",
                "source_5xx": r"\b50[0234]\b", "timeout": r"timed.out|timeout",
                "network": r"connectionerror|remotedisconnected|failed to establish",
                "calendar": r"exchange calendar|trade calendar",
                "history_rewrite": r"rewrite|migration required|historical.*changed",
                "st_member": r"notice|st snapshot|excluded member",
                "coverage": r"coverage|missing|unavailable", "disk": r"no space left|enospc",
            }.items():
                if re.search(pattern, line, re.I):
                    markers.add(tag)
    return {
        "failure_classifications": sorted(markers),
        "native_last_phases": last_phases,
        "allowlisted_source_hosts": sorted(source_hosts),
        "exception_classes": sorted(exception_classes),
        "native_frames": sorted(native_frames),
        "classified_native_errors": sorted(classified_errors),
    }


def wait_cold_stage(process, output_path, stage, deadline):
    """Emit phase-only progress for a long-lived cloud stage."""
    with output_path.open(encoding="utf-8", errors="replace") as log:
        phase = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, 0)
            try:
                process.wait(timeout=min(remaining, 60))
                return
            except subprocess.TimeoutExpired:
                for line in log:
                    match = re.search(r"(?:START native |top100-refresh\] |realtime-state\] phase=)([a-zA-Z0-9_-]+)", line)
                    if match:
                        phase = match.group(1)
                    if re.fullmatch(r"\[cold-panel\] \d+/\d+ processed; native failures=\d+\n?", line):
                        phase = line.strip()
                print(f"[shadow] still running {stage}, last native phase={phase or 'initialization'}", flush=True)


class Trial:
    def __init__(self, mode, strategy, automation, evidence, scratch):
        self.mode = mode
        self.strategy = strategy
        self.automation = automation
        self.evidence = evidence
        self.scratch = scratch
        self.record = {
            "trial": "microcap-cloud-shadow-20261207", "trial_revision": "raw-gated-fixed-close", "mode": mode,
            "runner_admitted_at": now().isoformat(), "status": "incomplete",
            "sending": "skipped", "orders_placed": False, "production_writes": False,
            "strategy_sha": revision(strategy), "automation_sha": revision(automation), "stages": [],
        }
        self.report_path = evidence / "receipt.json"
        self.save()

    def save(self):
        write(self.report_path, self.record)

    def run(self, stage, command, *, timeout=None):
        path = self.scratch / (stage + ".log")
        item = {"name": stage, "started_at": now().isoformat()}
        self.record["stages"].append(item)
        self.save()
        start = time.monotonic()
        try:
            with path.open("wb") as f:
                p = subprocess.Popen(command, cwd=self.scratch, stdout=f, stderr=subprocess.STDOUT,
                                     start_new_session=True)
                try:
                    if self.mode == "raw" and timeout is not None and timeout > 120:
                        wait_cold_stage(p, path, stage, start + timeout)
                    else:
                        p.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(p.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(p.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        p.wait()
                    raise
            item["exit_code"] = p.returncode
            require(p.returncode == 0, stage + " did not pass")
        except subprocess.TimeoutExpired:
            item["timeout"] = True
            raise RuntimeError(stage + " timed out")
        finally:
            item.update(completed_at=now().isoformat(), seconds=time.monotonic()-start)
            if path.is_file() and item.get("exit_code") != 0:
                item.update(classify_log(path))
            self.save()
        return path

    def py(self, stage, file, *args, timeout=None):
        return self.run(stage, [sys.executable, "-B", str(file), *map(str, args)], timeout=timeout)

    def checkpoint(self):
        # Read only the Friday current checkpoint; pin its exact already published identity.
        cp_dir = self.scratch / "checkpoint"
        saved = self.py("restore_previous_published_checkpoint",
            self.automation / "scripts/restore_microcap_member_checkpoint.py",
            "--strategy-sha", LIVE_SHA, "--not-after-date", ANCHOR, "--expected-date", ANCHOR,
            "--current-only", "--out", cp_dir, timeout=180)
        source = read(saved)
        artifact = source.get("artifact_id")
        require(source.get("source") == "published_checkpoint_artifact" and type(artifact) is int
                and (CHECKPOINT_ARTIFACT is None or artifact == CHECKPOINT_ARTIFACT),
                "Exact previous-session checkpoint identity did not match")
        cp = cp_dir / "checkpoint.json"
        value = read(cp)
        require(value["as_of_date"] == ANCHOR and value["next_trade_date"] == DAY, "Wrong checkpoint session")
        self.py("verify_checkpoint", self.strategy / "scripts/member_period_handoff.py",
                "verify", "--checkpoint", cp, timeout=120)
        self.record["checkpoint"] = {"artifact_id": artifact, "date": ANCHOR, "sha256": digest(cp)}
        self.save()
        return cp

    def live(self):
        require(self.record["strategy_sha"] == LIVE_SHA and self.record["automation_sha"] == LIVE_AUTOMATION, "Pinned daily runtime differs")
        self.record["calendar"] = check_calendar(ANCHOR, DAY)
        self.save()
        cp = self.checkpoint()
        if self.mode == "preflight":
            self.record["status"] = "calendar_and_published_checkpoint_verified_no_live_source_test"
            return
        mode = self.mode
        clock = "14:15" if mode == "intraday" else "16:00"
        due, admitted = wait_clock(clock, mode)
        self.record["collection_scheduled_at"] = due
        self.record["collection_admission_at"] = admitted
        self.save()
        inputs = self.scratch / "inputs"
        results = self.scratch / "result"
        self.py("collect_native_same_day_inputs", self.strategy / "scripts/collect_member_daily_inputs.py",
                "--root", self.strategy, "--checkpoint", cp, "--date", DAY, "--mode", mode, "--out", inputs)
        self.py("compute_native_three_versions", self.strategy / "scripts/member_daily_signal.py",
                "--root", self.strategy, "--checkpoint", cp, "--quotes", inputs / "quotes.json",
                "--hedge", inputs / "hedge.json", "--date", DAY, "--mode", mode, "--out", results)
        result = results / "result.json"
        self.py("render_report_without_sending", self.automation / "scripts/build_microcap_member_digest.py",
                "--result", result, "--context-root", results, "--context-checkpoint", cp,
                "--expected-date", DAY, "--out", self.scratch / "report")
        self.record["report_ready_at"] = now().isoformat()
        receipt = read(result)
        quotes = read(inputs / "quotes.json")
        hedge = read(inputs / "hedge.json")
        signal_checks = [{
            "version": x["version"], "status": x["status"],
            "market_date": (x.get("signal") or {}).get("quote_trade_date"),
            "confirmed_close": (x.get("signal") or {}).get("official_close_confirmed_signal"),
        } for x in receipt["versions"]]
        self.record["result"] = {
            "market_date": receipt["market_date"], "anchor_date": receipt["anchor_date"],
            "publication_mode": receipt["publication_mode"], "status": receipt["status"],
            "quote_coverage": receipt["quote_coverage"], "quotes_collected_at": quotes.get("collected_at"),
            "hedge_collected_at": hedge.get("collected_at"), "hedge_source_present": bool(hedge.get("source")),
            "hedge_error": bool(hedge.get("error")), "versions": signal_checks, "sha256": digest(result),
        }
        expected_close = mode == "close_confirmed"
        complete = (receipt["status"] == "OK" and receipt["market_date"] == DAY and receipt["anchor_date"] == ANCHOR
                    and receipt["quote_coverage"] == "100/100" and hedge.get("market_date") == DAY
                    and hedge.get("close_confirmed") is expected_close and bool(hedge.get("source"))
                    and sorted(x["version"] for x in signal_checks) == ["v2.0", "v2.3", "v2.5"]
                    and all(x["status"] == "verified" and x["market_date"] == DAY and
                            x["confirmed_close"] is expected_close for x in signal_checks))
        cutoff = datetime.fromisoformat(DAY + ("T15:00:00+08:00" if mode == "intraday" else "T16:30:00+08:00"))
        self.record["acceptance_cutoff"] = cutoff.isoformat()
        self.record["report_ready_by_cutoff"] = datetime.fromisoformat(self.record["report_ready_at"]) < cutoff
        self.record["status"] = "complete_on_time" if complete and self.record["report_ready_by_cutoff"] else (
            "complete_late" if complete else "partial_or_invalid")
        self.save()
        require(self.record["status"] == "complete_on_time", "No complete current-session shadow result within the stated window")

    def raw(self):
        require(self.record["strategy_sha"] == RAW_SHA and self.record["automation_sha"] == RAW_AUTOMATION, "Pinned recovery runtime differs")
        self.record["calendar"] = check_calendar(ANCHOR, DAY)
        self.record["raw_recovery_target"] = ANCHOR
        self.record["rebuild_market_session"] = DAY
        fixed_archive = os.environ.get("MICROCAP_FIXED_ARCHIVE_COLD") == "1"
        if fixed_archive:
            from scripts.realtime_state_bundle import validate_archive_session
            validate_archive_session(date.fromisoformat(ANCHOR))
            self.record["archive_scope"] = "fixed_dated_cold_recovery"
            self.record["collection_admission_at"] = now().isoformat()
        else:
            self.record["collection_scheduled_at"], self.record["collection_admission_at"] = wait_clock("08:20", "raw")
        from scripts.exchange_calendar import latest_completed_session
        if not fixed_archive:
            require(latest_completed_session().isoformat() == ANCHOR, "Raw recovery target moved")
        self.save()
        archive = self.scratch / "original.zip"
        self.run("download_public_raw_source_package", ["curl", "--fail", "--location", "--max-time", "900",
                 "--output", str(archive), ARCHIVE_URL], timeout=910)
        require(archive.stat().st_size == ARCHIVE_SIZE and digest(archive) == ARCHIVE_SHA, "Approved raw source package differs")
        self.record["historical_source_package"] = {"archive_session": "2026-12-02", "size": ARCHIVE_SIZE, "sha256": ARCHIVE_SHA}
        self.save()
        observation = Path(os.environ["RUNNER_TEMP"]) / "notice-observation"
        preflight_path = self.evidence / "issuer-evidence-findings.json"
        self.py("preflight_source_body_evidence", Path(__file__).with_name("notice_evidence_preflight.py"),
                self.strategy, archive, self.strategy / "data/st_notice_evidence/registry.json",
                observation, self.scratch, preflight_path,
                Path(__file__).with_name("issuer-review-packet.json"), timeout=180)
        findings = read(preflight_path)
        require(findings["counts"].get("exact_approved_issuer_docs") == 6, "Approved issuer source identities not fully observed")
        count = findings["incomplete_issuer_evidence_count"]
        self.record["issuer_evidence_gap_count"] = count
        if count:
            self.record["status"] = "source_body_review_required"
            self.save()
            raise RuntimeError(f"Exact issuer-body review is required for {count} notices before raw expansion")
        self.py("install_only_raw_source_payload", Path(__file__).resolve(), "--stage-raw",
                self.strategy, self.automation, self.evidence, self.scratch, timeout=1200)
        self.record["raw_sources"] = read(self.evidence / "raw-input-inventory.json")
        self.save()
        # Do not fall back to prior NAVs, force a different pricing model or suppress native guards.
        admitted = datetime.fromisoformat((self.evidence / "runner-admitted.txt").read_text().strip())
        remaining = 321 * 60 - (now() - admitted).total_seconds()
        require(remaining > 0, "Hosted runner cold-rebuild budget is exhausted before native start")
        self.py("native_explicit_cold_rebuild", Path(__file__).resolve(), "--cold-rebuild",
                self.strategy, self.automation, self.evidence, self.scratch, timeout=remaining)
        if os.environ.get("MICROCAP_METADATA_ONLY") == "1":
            self.record["metadata_checkpoint"] = read(self.evidence / "metadata-checkpoint.json")
            self.record["status"] = "approved_metadata_checkpoint_validated"
            return
        result = read(self.evidence / "cold-native.json")
        require(result.get("ok") is True, "Native cold rebuild did not pass")
        self.py("independent_cold_base_acceptance", Path(__file__).resolve(), "--accept-cold",
                self.strategy, self.automation, self.evidence, self.scratch,
                timeout=55 * 60 if fixed_archive else 180)
        acceptance = read(self.evidence / "independent-cold-base.json")
        require(acceptance.get("ok") is True, "Independent cold base acceptance did not pass")
        self.record["cold_native"] = result
        self.record["independent_acceptance"] = acceptance
        if fixed_archive:
            self.py("native_dated_repackage", Path(__file__).resolve(), "--pack-cold",
                    self.strategy, self.automation, self.evidence, self.scratch, timeout=45 * 60)
            self.record["repacked_base"] = read(self.evidence / "cold-package.json")
        self.record["status"] = "frozen_universe_raw_to_base_rebuilt_and_validated"


def import_strategy(strategy, automation):
    sys.path[:0] = [str(strategy), str(automation / "scripts")]


def stage_raw(strategy, automation, evidence, scratch):
    import_strategy(strategy, automation)
    os.chdir(strategy)
    from scripts import top100_cloud_delivery as native
    from microcap_native_staged_validation import REVIEWED_FORWARD_DELISTING, REVIEWED_FORWARD_DELISTING_SHA256
    from microcap_streamed_native_restore import stage_payload, verify_installed_bytes
    from collections import Counter

    print("START native verify_package", flush=True)
    stage = scratch / "staged-official-archive"
    stage.mkdir()
    files, original_manifest, _ = stage_payload(native, scratch / "original.zip", stage, strategy,
        REVIEWED_FORWARD_DELISTING, REVIEWED_FORWARD_DELISTING_SHA256, {})
    require(original_manifest["expected_date"] == "2026-12-02", "Archive unexpectedly changed")
    # Keep original quotes, factors, status/share and PIT metadata, with no derived proxy, turnover or adjusted tables.
    permitted = {"share_sources", "st_notice_sources", "trade_status", "prices_raw", "security_meta",
                 "share_change", "scoped_native_metadata", "local_current_names", "active_universe.csv",
                 "current_st.csv", "security_master.csv", "st_notice_archive_pointer.json"}
    previous_cache = strategy / ".microcap_index_cache"
    if previous_cache.is_dir():
        previous_cache.rename(scratch / "checkout-cache-held-aside")
    selected = {}
    counts = Counter()
    for name, expected in files.items():
        parts = PurePosixPath(name).parts
        if parts[0] != ".microcap_index_cache" or len(parts) < 2:
            continue
        if parts[1] not in permitted and not (parts[1:3] == ("return_basis", "sources")):
            continue
        target = strategy / name
        require(target.resolve() == target and name not in native.SOURCE_FILES, "Raw payload crosses source authority boundary")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage / name, target)
        selected[name] = expected
        counts["return_basis/sources" if parts[1] == "return_basis" else parts[1]] += 1
    verify_installed_bytes(native.state, strategy, selected)
    require(counts["prices_raw"] > 0 and counts["return_basis/sources"] > 0, "Original raw data/factors missing")
    if (strategy / "outputs").is_dir():
        (strategy / "outputs").rename(scratch / "tracked-derived-outputs-held-aside")
    (strategy / "outputs").mkdir()
    require(not any((strategy / "outputs").iterdir()), "Generated base outputs still present")
    shutil.rmtree(stage)
    write(evidence / "raw-input-inventory.json", {"verified_files": len(selected), "categories": dict(counts),
          "archive_derived_files_installed": 0, "initial_generated_output_files": 0,
          "base_source_mode": "approved_raw_archive_plus_native_public_source_refresh"})


def cold_rebuild(strategy, automation, evidence, scratch):
    import_strategy(strategy, automation)
    os.chdir(strategy)
    from scripts import realtime_state_bundle as state
    from scripts.exchange_calendar import latest_completed_session
    from scripts.top100_delivery import csv_info
    import microcap_top100_mom16_biweekly_live_v2_0 as v20

    print("START native cold_rebuild", flush=True)
    fixed_archive = os.environ.get("MICROCAP_FIXED_ARCHIVE_COLD") == "1"
    if fixed_archive:
        state.validate_archive_session(date.fromisoformat(ANCHOR))
    else:
        require(now().date().isoformat() == DAY and latest_completed_session().isoformat() == ANCHOR, "Cold recovery clock or anchor changed")
    args = v20._build_base_args()
    paths = v20.base_mod.build_output_paths(v20.base_mod.DEFAULT_OUTPUT_PREFIX)
    before = [Path(args.index_csv), Path(args.costed_nav_csv), paths["panel_shadow"],
              paths["proxy_meta"], paths["proxy_members"], paths["proxy_turnover"]]
    require(not any(p.exists() for p in before), "Cold rebuild received an existing computed base")
    from resume_cold_base import install_review_and_resume
    from cold_market_metadata import check_archived_outputs
    resumed = install_review_and_resume(strategy, evidence, scratch, args, v20)
    share_checkpoints = os.environ.get("MICROCAP_SHARE_CHECKPOINTS")
    if share_checkpoints:
        from isolated_share_reviews import bind_verified_zero_total_event
        from share_checkpoint_restore import restore_share_checkpoints
        bind_verified_zero_total_event()
        shares = restore_share_checkpoints(strategy, scratch, ARCHIVE_SHA, ANCHOR, read(Path(share_checkpoints)))
        write(evidence / "share-checkpoints-restored.json", shares)
    stock_delta = os.environ.get("MICROCAP_STOCK_DELTA")
    if stock_delta:
        from stock_delta_restore import restore_stock_delta
        proof = restore_stock_delta(strategy, scratch, Path(stock_delta),
                                    os.environ["MICROCAP_STOCK_DELTA_SHA256"], ANCHOR)
        write(evidence / "stock-checkpoint-restored.json",proof)
    if os.environ.get("MICROCAP_METADATA_ONLY") == "1":
        return
    if stock_delta:
        from apply_reviewed_lifecycle import apply_reviewed_delisting
        v20._sync_embedded_base_config()
        print("[realtime-state] phase=bind_confirmed_exchange_delisting", flush=True)
        from approved_suspension import bind_cached_only_stock_gate, install_verified_suspension
        official_suspension = install_verified_suspension(strategy, ANCHOR)
        print("[realtime-state] phase=bind_002731_delisting", flush=True)
        apply_reviewed_delisting(strategy, scratch, evidence, ANCHOR, v20.base_mod.freq_mod)
        from approved_suspension import rebuild_suspension_metadata
        rebuild_suspension_metadata(strategy, scratch, evidence, ANCHOR, v20.base_mod.freq_mod, official_suspension)
        bind_cached_only_stock_gate(strategy, ANCHOR, official_suspension)
    if share_checkpoints:
        from archived_share_view import bind_completed_share_sources
        bind_completed_share_sources(strategy, v20, ANCHOR)
    if fixed_archive:
        from fixed_archive_cold import rebuild_fixed_archive
        report = rebuild_fixed_archive(strategy, v20, args, date.fromisoformat(ANCHOR), scratch, evidence,
                                       date.fromisoformat(resumed["archived_consumed_date"]))
    else:
        report = state.refresh_state(strategy, max_workers=8, allow_full_rebuild=True, max_anchor_age_days=None)
    require(report.get("ok") is True, str(report.get("errors", "Native cold recovery failed")))
    require(all(report["anchor_dates"][x] == ANCHOR for x in ("proxy_index","costed_nav","panel_shadow")), "Wrong rebuilt anchors")
    outputs = {"proxy_index": csv_info(Path(args.index_csv))[0], "costed_nav": csv_info(Path(args.costed_nav_csv))[0],
               "panel_shadow": csv_info(paths["panel_shadow"])[0]}
    import pandas as pd
    turnover = pd.read_csv(paths["proxy_turnover"], usecols=["rebalance_date"])
    members = pd.read_csv(paths["proxy_members"], usecols=["rebalance_date"])
    t, m = turnout(turnover), turnout(members)
    require(t["latest_date"] == m["latest_date"] and t["latest_date"] <= ANCHOR, "Turnover does not match latest member rebalance")
    outputs.update(turnover=t, historical_members=m)
    print("[realtime-state] phase=verify_protected_archived_outputs", flush=True)
    parity = check_archived_outputs(strategy, scratch,
        [(args.index_csv, "date"), (args.costed_nav_csv, "date"),
         (paths["proxy_members"], "rebalance_date"), (paths["proxy_effective_members"], "as_of_date"),
         (paths["proxy_turnover"], "rebalance_date")],
        date.fromisoformat(resumed["archived_consumed_date"]), evidence)
    write(evidence / "cold-native.json", {"ok": True, "anchors": report["anchor_dates"], "verified_outputs": outputs,
          "protected_archived_outputs": parity,
          "official_publication": False, "cold_mode": "fixed_dated_native_full_rebuild" if fixed_archive else "native_explicit_full_rebuild",
          "notice_recovery": resumed,
          "source_completion_session": ANCHOR})
    print("END native cold_rebuild", flush=True)


def turnout(frame):
    index = frame["rebalance_date"].astype(str).str.slice(0, 10)
    return {"rows": len(frame), "latest_date": index.max()}



def independently_accept_cold(strategy, automation, evidence, scratch):
    import_strategy(strategy, automation)
    os.chdir(strategy)
    from scripts.realtime_state_bundle import validate_refreshed_state
    from scripts.exchange_calendar import latest_completed_session
    from cold_market_metadata import check_archived_outputs
    from resume_cold_base import install_catalog_review
    from issuer_overlay import APPROVED_PACKET_SHA
    import microcap_top100_mom16_biweekly_live_v2_0 as v20

    anchor = date.fromisoformat(ANCHOR)
    fixed_archive = os.environ.get("MICROCAP_FIXED_ARCHIVE_COLD") == "1"
    install_catalog_review(scratch)
    if os.environ.get("MICROCAP_SHARE_CHECKPOINTS"):
        from isolated_share_reviews import bind_verified_zero_total_event
        bind_verified_zero_total_event()
    if fixed_archive:
        from scripts.realtime_state_bundle import validate_archive_state, validate_reference_summary
        current = validate_archive_state(strategy, anchor)
        current["errors"].extend(validate_reference_summary(strategy, anchor))
        current["ok"] = current["ok"] and not current["errors"]
    else:
        require(latest_completed_session() == anchor, "Independent acceptance has a different completed session")
        current = validate_refreshed_state(strategy, anchor, None)
    require(current.get("ok") is True, "Independent native refreshed-state verification failed")
    actual = current["anchor_dates"]
    require(all(actual[key] == ANCHOR for key in ("proxy_index", "costed_nav", "panel_shadow")),
            "Independent acceptance found a stale base file")
    readiness = read(evidence / "approved-issuer-overlay.json")
    require(readiness["approved_review_packet_sha256"] == APPROVED_PACKET_SHA
            and len(readiness["applied_event_ids"]) == 6, "Scoped issuer approvals are incomplete")
    v20._sync_embedded_base_config()
    args = v20._build_base_args()
    paths = v20.base_mod.build_output_paths(v20.base_mod.DEFAULT_OUTPUT_PREFIX)
    isolated_evidence = scratch / "independent-history-readback"
    isolated_evidence.mkdir()
    parity = check_archived_outputs(strategy, scratch,
        [(args.index_csv, "date"), (args.costed_nav_csv, "date"),
         (paths["proxy_members"], "rebalance_date"), (paths["proxy_effective_members"], "as_of_date"),
         (paths["proxy_turnover"], "rebalance_date")],
        date.fromisoformat("2026-12-02"), isolated_evidence)
    write(evidence / "independent-cold-base.json", {
        "ok": True, "scope": "fixed_dated_base_state_only" if fixed_archive else "base_state_only", "anchor_dates": actual,
        "approved_review_packet_sha256": APPROVED_PACKET_SHA,
        "historical_files": parity, "production_writes": False,
    })

def pack_cold_base(strategy, automation, evidence, scratch):
    import_strategy(strategy, automation)
    os.chdir(strategy)
    install_cold_validation_reviews(scratch)
    from scripts.realtime_state_bundle import pack_state

    sources = {
        "outputs/shadow_cold_issuer_receipt.json": evidence / "approved-issuer-overlay.json",
        "outputs/shadow_cold_admitted_sources.json": evidence / "accepted-stage-inputs.json",
    }
    for relative, origin in sources.items():
        shutil.copyfile(origin, strategy / relative)
    bundle = Path(os.environ["RUNNER_TEMP"]) / "rebuilt-cold-base.zip"
    payload = pack_state(strategy, bundle, None, extra_files=sources, archive_session=date.fromisoformat(ANCHOR))
    if payload["ok"] is not True or not bundle.is_file():
        problems = [classify_pack_error(str(error)) for error in payload.get("errors", [])]
        write(evidence / "cold-package-failure.json", {
            "ok": False, "archive_session": ANCHOR, "package_exists": bundle.is_file(),
            "rejected_checks": problems[:40], "error_count": len(problems),
        })
        raise RuntimeError("Native fixed-date cold packaging validation failed")
    write(evidence / "cold-package.json", {"ok": True, "archive_session": ANCHOR,
          "scope": "isolated_fixed_dated_base_state_only", "bytes": bundle.stat().st_size,
          "sha256": digest(bundle), "package": bundle.name, "current_signal_ready": False})


def classify_pack_error(message):
    patterns = (
        ("member_cache", r"^incomplete member cache for transport: ([a-zA-Z0-9_./-]+): (.*)"),
        ("ranking_cache", r"^ranking universe cache unavailable: ([a-zA-Z0-9_./-]+): (.*)"),
        ("missing_file", r"^missing required file: ([a-zA-Z0-9_./-]+)$"),
    )
    for check, pattern in patterns:
        match = re.match(pattern, message)
        if match:
            result = {"check": check, "relative_cache": match[1]}
            if match.lastindex == 2:
                detail = match[2]
                dates = re.fullmatch(r"raw-price cache ends at (\d{4}-\d{2}-\d{2}), before anchor (\d{4}-\d{2}-\d{2})", detail)
                if dates:
                    result.update(reason="stale_close", cache_session=dates[1], archive_session=dates[2])
                elif "columns" in detail or "invalid cache schema" in detail:
                    result["reason"] = "invalid_schema"
                elif "empty" in detail:
                    result["reason"] = "empty"
                elif "No such file" in detail:
                    result["reason"] = "not_found"
            return result
    lower = message.lower()
    for token, check in (
        ("security metadata lineage", "metadata_lineage"),
        ("stock return basis", "return_basis"),
        ("reference summary", "reference_summary"),
        ("archive daily anchor", "archive_anchor"),
        ("effective member", "effective_members"),
        ("raw-price", "raw_prices"),
        ("share", "share_sources"),
        ("notice", "notice_sources"),
    ):
        if token in lower:
            return {"check": check}
    return {"check": "other_native_validation"}


def install_cold_validation_reviews(scratch):
    # Same exact-scope review setup and relative path base as producer verification.
    from resume_cold_base import install_catalog_review
    install_catalog_review(scratch)
    install_cold_share_review()


def install_cold_share_review():
    from isolated_share_reviews import bind_verified_zero_total_event
    bind_verified_zero_total_event()


def verify_received_cold_package(strategy, automation, evidence, bundle, source_evidence, original):
    import_strategy(strategy, automation)
    os.chdir(strategy)
    install_cold_validation_reviews(original.parent)
    from scripts.realtime_state_bundle import restore_state, validate_archive_state, validate_reference_summary

    receipt = read(source_evidence / "cold-package.json")
    require(receipt["archive_session"] == ANCHOR and bundle.stat().st_size == receipt["bytes"]
            and digest(bundle) == receipt["sha256"] and not receipt["current_signal_ready"],
            "Cold archive differs from the independently fetched producer receipt")
    require(digest(original) == ARCHIVE_SHA, "Original approved parity source differs")
    restored = restore_state(strategy, bundle, None)
    require(restored["ok"] is True, "Native receiver failed: " + str(restored.get("errors", [])[:4]))
    require((strategy / "outputs/shadow_cold_issuer_receipt.json").read_bytes() ==
            (source_evidence / "approved-issuer-overlay.json").read_bytes(),
            "Native receiver did not restore the exact six-document approval receipt")
    require((strategy / "outputs/shadow_cold_admitted_sources.json").read_bytes() ==
            (source_evidence / "accepted-stage-inputs.json").read_bytes(),
            "Native receiver did not restore the exact ledger of source checkpoints")
    anchor = date.fromisoformat(ANCHOR)
    archived = validate_archive_state(strategy, anchor)
    errors = validate_reference_summary(strategy, anchor)
    require(archived["ok"] is True and not errors and not archived["current_signal_ready"],
            "Received archive's native fixed-session validation failed: " + str((archived["errors"] + errors)[:4]))

    from cold_market_metadata import check_archived_outputs
    import microcap_top100_mom16_biweekly_live_v2_0 as v20
    os.chdir(strategy)
    args = v20._build_base_args()
    paths = v20.base_mod.build_output_paths(v20.base_mod.DEFAULT_OUTPUT_PREFIX)
    parity = check_archived_outputs(strategy, original.parent,
        [(args.index_csv, "date"), (args.costed_nav_csv, "date"),
         (paths["proxy_members"], "rebalance_date"), (paths["proxy_effective_members"], "as_of_date"),
         (paths["proxy_turnover"], "rebalance_date")], date.fromisoformat("2026-12-02"), evidence)
    write(evidence / "accepted-received-cold-base.json", {"ok": True, "archive_session": ANCHOR,
          "scope": "isolated_fixed_dated_base_state_only", "package": receipt, "anchor_dates": archived["anchor_dates"],
          "independent_archived_history": parity, "production_writes": False, "current_signal_ready": False})


def main():
    mode = sys.argv[1]
    strategy, automation, evidence = [Path(a).resolve() for a in sys.argv[2:5]]
    if mode == "--stage-raw":
        return stage_raw(strategy, automation, evidence, Path(sys.argv[5]))
    if mode == "--cold-rebuild":
        try:
            return cold_rebuild(strategy, automation, evidence, Path(sys.argv[5]))
        except Exception as error:
            frames = traceback.extract_tb(error.__traceback__)
            reason = re.sub(r"https?://[^\s]+", "[public source]", str(error).splitlines()[0])[:280]
            details = {"error": type(error).__name__, "reason": reason,
                       "frames": [{"file": Path(frame.filename).name, "line": frame.lineno,
                                   "function": frame.name} for frame in frames[-12:]]}
            write(evidence / "cold-native-failure.json", details)
            print(json.dumps(details), flush=True)
            raise
    if mode == "--accept-cold":
        return independently_accept_cold(strategy, automation, evidence, Path(sys.argv[5]))
    if mode == "--pack-cold":
        return pack_cold_base(strategy, automation, evidence, Path(sys.argv[5]).resolve())
    if mode == "--verify-received-cold":
        return verify_received_cold_package(strategy, automation, evidence, *(Path(n).resolve() for n in sys.argv[5:]))
    import_strategy(strategy, automation)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="microcap-shadow-", dir=os.environ["RUNNER_TEMP"]) as d:
        scratch = Path(d)
        trial = Trial(mode, strategy, automation, evidence, scratch)
        samples = []
        done = threading.Event()

        def sampler():
            while not done.is_set():
                samples.append(shutil.disk_usage(scratch).free)
                done.wait(2.0)

        thread = threading.Thread(target=sampler)
        thread.start()
        try:
            if mode == "raw":
                trial.raw()
            else:
                trial.live()
        except Exception as exc:
            if trial.record["status"] == "incomplete":
                trial.record["status"] = "blocked"
            trial.record["failure"] = {"kind": type(exc).__name__, "detail": str(exc)[:260] if type(exc) is RuntimeError else "see stage classifications"}
            raise SystemExit(1)
        finally:
            done.set()
            thread.join()
            samples.append(shutil.disk_usage(scratch).free)
            trial.record["capacity"] = {"start_free_bytes": samples[0], "minimum_free_bytes": min(samples),
                                        "peak_additional_bytes": samples[0]-min(samples), "samples": len(samples)}
            trial.record.update(finished_at=now().isoformat(), runner_seconds=time.monotonic()-started)
            trial.save()
            print(json.dumps({key:trial.record[key] for key in ("trial","mode","status","finished_at","capacity")}), flush=True)


if __name__ == "__main__":
    main()

