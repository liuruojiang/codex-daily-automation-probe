"""Observe the dated cloud handoff without sending or publishing formal state."""
import argparse
from datetime import date, datetime, time as clock_time, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

from shadow_handoff_contract import NATIVE_REPORT, icim_native
from shadow import Trial, check_calendar, import_strategy, revision
import shadow


ZONE = ZoneInfo("Asia/Shanghai")
ANCHORS = {"2026-12-09": "2026-12-08", "2026-12-10": "2026-12-09"}
ICIM_PIN = "b0a4f799722222219820362d8ff44808c2850fe0"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(ZONE)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".tmp")
    part.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    part.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def invoke(command, *, timeout, **kwargs):
    return subprocess.run([sys.executable, "-B", *map(str, command)], check=True,
                          timeout=timeout, **kwargs)


def restore_icim(automation, scratch, cutoff):
    state = scratch / "ledger"
    output = scratch / "restore.env"
    invoke([automation / "scripts/restore_ic_im_v1_4_ledger.py", "--state-dir", state,
            "--before-created-at", cutoff, "--required"], timeout=125,
           env={**os.environ, "GITHUB_OUTPUT": str(output)})
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    require(values.get("restored") == "true", "No formally published ledger restored")
    return state, int(values["artifact_id"])


def icim_ledger(strategy, state, anchor):
    require(revision(strategy) == ICIM_PIN, "ICIM strategy identity mismatch")
    sys.path.insert(0, str(strategy))
    from poe_ic_im_v1_4_state import StateStore
    latest = StateStore(state).load_latest()
    require(latest["verified_day"] == anchor, "ICIM ledger misses exact previous session")
    return {field: latest[field] for field in ("verified_day", "sequence", "digest")}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["microcap", "icim", "observe"])
    parser.add_argument("day", choices=ANCHORS)
    parser.add_argument("strategy", type=Path)
    parser.add_argument("automation", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--morning", type=Path)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--recovery", action="store_true")
    args = parser.parse_args()
    strategy, automation, out = (p.resolve() for p in (args.strategy, args.automation, args.output))
    day, anchor = args.day, ANCHORS[args.day]
    current = now()
    require((current.date().isoformat() == day and not args.smoke) or
            (args.smoke and args.mode != "observe" and current.date().isoformat() == anchor),
            "Outside the fixed shadow trial date")
    if args.mode != "observe" and not args.smoke:
        if args.recovery:
            require(args.mode == "icim" and clock_time(12) <= current.time() < clock_time(14, 12),
                    "Outside the bounded ICIM recovery window")
        else:
            require(clock_time(8, 30) <= current.time() < clock_time(12), "Outside morning trial window")
    run = os.environ["GITHUB_RUN_ID"]
    handoff = {"status": "incomplete", "session": day, "anchor": anchor, "source": "cloud",
               "smoke": args.smoke, "recovery": args.recovery, "github_run_id": run, "started_at": current.isoformat(),
               "sending": "skipped", "production_writes": False, "orders_placed": False}
    out.mkdir(parents=True, exist_ok=True)
    receipt = out / "receipt.json"
    save(receipt, handoff)
    try:
        with tempfile.TemporaryDirectory(prefix="handoff-", dir=os.environ["RUNNER_TEMP"]) as temp:
            scratch = Path(temp)
            if args.mode == "microcap":
                import_strategy(strategy, automation)
                handoff["calendar"] = check_calendar(anchor, day)
                shadow.DAY, shadow.ANCHOR, shadow.CHECKPOINT_ARTIFACT = day, anchor, None
                (out / "native").mkdir(exist_ok=True)
                trial = Trial("preflight", strategy, automation, out / "native", scratch)
                trial.live()
                handoff["checkpoint"] = trial.record["checkpoint"]
            elif args.mode == "icim":
                cutoff = current.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                state, artifact = restore_icim(automation, scratch, cutoff)
                handoff.update(cutoff=cutoff, artifact_id=artifact, ledger=icim_ledger(strategy, state, anchor))
            else:
                observe(args.morning, handoff, strategy, automation, scratch, out)
            handoff["status"] = "verified"
    except Exception as exc:
        handoff.update(status="blocked", error_type=type(exc).__name__, reason=str(exc)[:400])
        raise
    finally:
        handoff["finished_at"] = now().isoformat()
        save(receipt, handoff)


def observe(morning_path, handoff, strategy, automation, scratch, out):
    morning = read(morning_path)
    day, anchor = handoff["session"], handoff["anchor"]
    require(morning["status"] == "verified" and morning["source"] == "cloud" and
            not morning["smoke"] and morning["github_run_id"] == handoff["github_run_id"] and
            (morning["session"], morning["anchor"]) == (day, anchor), "Invalid morning handoff")
    state, artifact = restore_icim(automation, scratch, morning["cutoff"])
    require(artifact == morning["artifact_id"], "Restored artifact differs from morning handoff")
    require(icim_ledger(strategy, state, anchor) == morning["ledger"], "Ledger differs from morning handoff")
    handoff.update(artifact_id=artifact, ledger=morning["ledger"],
                   used_afternoon_recovery=morning.get("recovery", False),
                   morning_receipt_sha256=hashlib.sha256(morning_path.read_bytes()).hexdigest())
    due = datetime.combine(date.fromisoformat(day), clock_time(14, 15), ZONE)
    remaining = (due - now()).total_seconds()
    require(-60 <= remaining <= 3600, "Runner admission outside observation window")
    while (remaining := (due - now()).total_seconds()) > 0:
        time.sleep(min(remaining, 20))
    gate = now()
    ledger = icim_ledger(strategy, state, anchor)
    require(ledger == morning["ledger"], "Post-14:15 ledger gate changed")
    start = now()
    require(0 <= (start - due).total_seconds() <= 60, "Missed intraday start deadline")
    handoff.update(gate_started_at=gate.isoformat(), collection_started_at=start.isoformat())
    save(out / "receipt.json", handoff)
    invoke([strategy / "run_ic_im_v1_4_github_digest.py", "--state-dir", state,
            "--out-dir", out / "report", "--mode", "realtime", "--max-sessions", "1",
            "--network-budget-per-product", "90", "--expected-market-date", day], timeout=275,
           cwd=strategy)
    finished = now()
    result = read(out / "report/result.json")
    require(icim_ledger(strategy, state, anchor) == ledger, "Realtime mutated restored ledger")
    require(result["publication_mode"] == "realtime" and result["market_date"] == day and
            result["completed_day"] == result["verified_day"] == anchor and
            result["digest"] == ledger["digest"] and result["advanced_sessions"] == 0 and
            set(result["signals"]) == {"IC", "IM"} and finished.time() < clock_time(15),
            "The actual result did not pass the realtime contract")
    completeness = icim_native(result, (out / "report" / NATIVE_REPORT).read_bytes(), day, ledger)
    handoff.update(report_ready_at=finished.isoformat(), collection_delay_seconds=(start-due).total_seconds(),
                   report_delay_seconds=(finished-due).total_seconds(),
                   signal_completeness=completeness,
                   incomplete_components=result.get("incomplete_components", {}),
                   report_sha256=result["report_sha256"], intraday_window_met=True,
                   report_within_120_seconds=(finished-due).total_seconds() <= 120)


if __name__ == "__main__":
    main()
