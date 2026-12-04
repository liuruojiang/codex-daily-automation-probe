"""Report local IC/IM preopen collection, dispatch and scheduler evidence."""
import argparse
import hashlib
import json
import os
from datetime import date, datetime, time
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo

OUTPUT = Path("E:/Codex/Outputs/icim_preopen_fear")
BEIJING = ZoneInfo("Asia/Shanghai")
RECEIPT_NAME = re.compile(r"[0-9]{6}-[0-9a-f]{32}\.json")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def clock(value):
    observed = datetime.fromisoformat(value)
    if observed.tzinfo is None:
        raise ValueError("Preopen receipt timestamp has no timezone")
    return observed.astimezone(BEIJING)


def valid_observation(path, receipt, execution_day, signal_day):
    window_start = datetime.combine(execution_day, time(9), BEIJING)
    cutoff = datetime.combine(execution_day, time(9, 30), BEIJING)
    started, finished = map(clock, (receipt["started_at"], receipt["finished_at"]))
    observation = receipt["observation"]
    fetch_started, retrieved = map(clock, (observation["fear_fetch_started_at"], observation["fear_retrieved_at"]))
    sources = observation["fear_available_sources"]
    if (not window_start <= started <= finished < cutoff
            or not started.replace(microsecond=0) <= fetch_started <= retrieved <= finished
            or receipt["execution_day"] != execution_day.isoformat()
            or receipt["signal_date"] != signal_day.isoformat()
            or observation["fear_data_date"] != signal_day.isoformat()
            or observation["fear_fallback_applied"] is not False
            or observation["fear_strategy_metric"] != "legacy_six_component_sentiment"
            or observation["fear_greed_index"] is None
            or not sources or not set(sources) <= {"csv", "page"}):
        return False
    for name in sources:
        source = path.with_suffix({"csv": ".csv", "page": ".html"}[name])
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != receipt["raw_sha256"][name] or digest != observation[f"fear_{name}_sha256"]:
            return False
    return True


def accepted_dispatch(directory, receipt, dispatch, execution_day):
    if (dispatch["status"] != "request_accepted_not_confirmed"
            or dispatch["execution_day"] != execution_day.isoformat()):
        return False
    completed = clock(dispatch["requested_at"])
    finished = clock(receipt["finished_at"])
    if completed.date() != execution_day or completed < finished:
        return False
    intent_path = directory / "dispatch-intent.json"
    launch_path = directory / "dispatch-launch.json"
    if not intent_path.exists() and not launch_path.exists():
        # Legacy receipts do not carry a separate authorization clock.
        return completed.time() < time(9, 30)
    intent, launch = read(intent_path), read(launch_path)
    authorized = clock(launch["authorized_at"])
    reserved = clock(intent["intent_at"])
    expected = {
        "execution_day": execution_day.isoformat(), "started_at": receipt["started_at"],
        "finished_at": receipt["finished_at"], "strategy_sha": intent["strategy_sha"],
        "dispatch_key": f"icim-preopen-{execution_day.isoformat()}",
    }
    return (all(intent.get(key) == launch.get(key) == value for key, value in expected.items())
            and re.fullmatch(r"[0-9a-f]{40}", expected["strategy_sha"]) is not None
            and finished <= reserved <= authorized <= completed
            and authorized.date() == execution_day and time(9) <= authorized.time() < time(9, 30))


def observe(directory, execution_day, signal_day):
    attempts = []
    for path in sorted(directory.glob("*.json")):
        if not RECEIPT_NAME.fullmatch(path.name):
            continue
        attempt = {"receipt": path.name, "qualified": False}
        try:
            receipt = read(path)
            attempt.update(status=receipt["status"], started_at=receipt["started_at"])
            if receipt["status"] == "available":
                attempt["qualified"] = valid_observation(path, receipt, execution_day, signal_day)
            dispatch_file = path.with_suffix(".dispatch.json")
            if dispatch_file.is_file():
                dispatch = read(dispatch_file)
                accepted = attempt["qualified"] and accepted_dispatch(directory, receipt, dispatch, execution_day)
                attempt["dispatch_status"] = ("request_accepted_not_confirmed" if accepted
                                              else "request_failed_or_unknown")
                if accepted:
                    attempt["command_completed_at"] = dispatch["requested_at"]
        except (OSError, ValueError, TypeError, KeyError) as exc:
            attempt["error"] = f"{type(exc).__name__}: {exc}"
        attempts.append(attempt)
    qualified = any(a["qualified"] for a in attempts)
    if any(a.get("dispatch_status") == "request_accepted_not_confirmed" for a in attempts):
        dispatch_status = "request_accepted_not_confirmed"
    elif (directory / "dispatch-intent.json").is_file() or any(a.get("dispatch_status") for a in attempts):
        dispatch_status = "request_failed_or_unknown"
    else:
        dispatch_status = "no_dispatch_receipt"
    launchers = []
    for p in sorted(directory.glob("launcher-*.start.json")):
        result_file = p.with_suffix("").with_suffix(".result.json")
        try:
            result = read(result_file) if result_file.is_file() else {"status": "completion_unknown"}
            launchers.append({"receipt": p.name, **result})
        except (OSError, ValueError, TypeError) as exc:
            launchers.append({"receipt": p.name, "status": "invalid", "error": str(exc)})
    return {
        "schema": "icim_preopen_local_readback_v1",
        "execution_day": execution_day.isoformat(),
        "signal_day": signal_day.isoformat(),
        "collection_status": ("captured_on_time" if qualified else "no_eligible_observation" if attempts
                              else "no_collection_receipt"),
        "dispatch_status": dispatch_status,
        "attempts": attempts,
        "launchers": launchers,
    }


def scheduler():
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    query = """
$ErrorActionPreference = 'Stop'
$t = Get-ScheduledTask -TaskName 'ICIM-Fear-Preopen'
$i = Get-ScheduledTaskInfo -TaskName $t.TaskName -TaskPath $t.TaskPath
$history = $null
$boot = $null
try {
    $log = [System.Diagnostics.Eventing.Reader.EventLogConfiguration]::new('Microsoft-Windows-TaskScheduler/Operational')
    $history = $log.IsEnabled
    $log.Dispose()
} catch {}
try {
    $boot = (Get-CimInstance Win32_OperatingSystem -OperationTimeoutSec 4).LastBootUpTime.ToString('o')
} catch {}
[pscustomobject]@{state=[string]$t.State; last_run=$i.LastRunTime.ToString('o');
  last_result=$i.LastTaskResult; history_enabled=$history; last_boot=$boot} | ConvertTo-Json -Compress
"""
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", query],
                                check=True, capture_output=True, timeout=12,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "error_type": type(exc).__name__}


def missed_window_reason(result, scheduler_evidence, execution_day):
    if result["collection_status"] != "no_collection_receipt":
        return None
    try:
        boot = clock(scheduler_evidence["last_boot"])
    except (KeyError, TypeError, ValueError):
        boot = None
    if boot is not None and boot.date() == execution_day and boot.time() >= time(9, 30):
        return "boot_after_cutoff_without_collection_receipt"
    if any(attempt.get("status") == "outside_preopen_window" for attempt in result["launchers"]):
        return "launcher_outside_window_without_collection_receipt"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execution-day", required=True, type=date.fromisoformat)
    parser.add_argument("--signal-day", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    root = OUTPUT.resolve()
    directory = root / args.execution_day.isoformat()
    if root.drive.upper() != "E:" or directory.resolve() != directory:
        parser.error("Expected physically local E-drive preopen evidence")
    result = observe(directory, args.execution_day, args.signal_day)
    result["scheduler"] = scheduler()
    reason = missed_window_reason(result, result["scheduler"], args.execution_day)
    if reason:
        result["missing_collection_reason"] = reason
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
