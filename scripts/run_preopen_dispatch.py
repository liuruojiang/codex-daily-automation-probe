"""Run the immutable IC/IM preopen collector with the installed gh wire format."""
import argparse
from base64 import b64decode
from functools import partial
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, time
from uuid import uuid4
from zoneinfo import ZoneInfo

OUTPUT = Path("E:/Codex/Outputs/icim_preopen_fear")
WORKFLOW_PATH = ".github/workflows/ic-im-v1-4-daily-digest.yml"


def write_record(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def launch_disposition(day, started):
    # Monday 21 Dec still belongs to Friday's legacy close.
    if started.date().isoformat() > "2026-12-21":
        return "valuation_only_no_preopen"
    if not time(9) <= started.time() < time(9, 30):
        return "outside_preopen_window"
    if (day / "dispatch-intent.json").exists():
        return "prior_dispatch_intent_present"
    return None


def remote_strategy_pin(source, run):
    response = run(
        [str(source.GH), "api", "--method", "GET",
         f"repos/{source.REPOSITORY}/contents/{WORKFLOW_PATH}?ref=main"],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=12,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    item = json.loads(response.stdout)
    if (item.get("path") != WORKFLOW_PATH or item.get("type") != "file"
            or item.get("encoding") != "base64" or not isinstance(item.get("content"), str)):
        raise ValueError("Formal IC/IM workflow source is unavailable")
    workflow = b64decode("".join(item["content"].splitlines()), validate=True).decode("utf-8")
    checkouts = r"^[ \t]*repository:[ \t]*liuruojiang/ic-im-rolling-arbitrage[ \t]*"
    references = re.findall(checkouts + r"\r?\n[ \t]*ref:[ \t]*([a-f0-9]{40})[ \t]*\r?$", workflow, re.M)
    if len(references) != len(re.findall(checkouts + r"\r?$", workflow, re.M)) or len(set(references)) != 1:
        raise ValueError("Formal IC/IM workflow lacks one immutable strategy pin")
    return references[0]


def workflow_transport(source, out, argv, *, now=datetime.now, run=subprocess.run, **kwargs):
    if argv == [str(source.GH), "api", "user", "--jq", ".login"]:
        return run(argv, **kwargs)
    expected = [str(source.GH), "workflow", "run", source.WORKFLOW,
                "--repo", source.REPOSITORY, "--ref", "main", "--json"]
    if argv != expected:
        raise ValueError("Unexpected IC/IM preopen transport command")
    payload = json.loads(kwargs.pop("input"))
    if (set(payload) != {"preopen", "dispatch_key", "preopen_observation", "publication_mode"}
            or payload["preopen"] is not True or payload["publication_mode"] != "close_confirmed"):
        raise ValueError("Unexpected immutable preopen dispatch input")
    observation = json.loads(payload["preopen_observation"])
    today = now(source.BEIJING)
    key = f"icim-preopen-{today.date().isoformat()}"
    if (payload["dispatch_key"] != key or observation["execution_day"] != today.date().isoformat()
            or not time(9) <= today.time() < time(9, 30)):
        raise ValueError("Preopen dispatch outside its registered execution day or cutoff")
    if remote_strategy_pin(source, run) != observation["strategy_sha"]:
        raise ValueError("Preopen observation strategy differs from the official workflow")
    verified = now(source.BEIJING)
    if verified.date() != today.date() or not time(9) <= verified.time() < time(9, 30) or verified < today:
        raise ValueError("Preopen clock left the authorized window during workflow verification")
    # gh workflow run --json expects map[string]string, including boolean inputs.
    payload["preopen"] = "true"
    day = out / observation["execution_day"]
    identity = {field: observation[field] for field in ("execution_day", "started_at", "finished_at", "strategy_sha")}
    identity["dispatch_key"] = key
    write_record(day / "dispatch-intent.json", {**identity, "intent_at": verified.isoformat()})
    requested = now(source.BEIJING)
    if requested.date() != today.date() or not time(9) <= requested.time() < time(9, 30) or requested < verified:
        raise ValueError("Preopen clock left the authorized window while recording dispatch intent")
    # The next slot can retry collection or read-only auth. Once a write was
    # authorized, an unknown result cannot be safely submitted a second time.
    try:
        return run(argv, input=json.dumps(payload, ensure_ascii=False), **kwargs)
    finally:
        # This clock describes the launch authorization, even when the response
        # arrives later than 09:30. The intent is already durable if no response returns.
        write_record(day / "dispatch-launch.json", {**identity, "authorized_at": requested.isoformat()})


def main(*, now=datetime.now):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector", required=True, type=Path)
    parser.add_argument("--dispatch-sha", required=True)
    parser.add_argument("--dispatch-manifest", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    if out.drive.upper() != "E:" or out != OUTPUT.resolve():
        parser.error("Expected the original E-drive preopen evidence directory")
    started = now(ZoneInfo("Asia/Shanghai"))
    day = out / started.date().isoformat()
    if day.resolve() != day:
        parser.error("Preopen date directory resolves outside its evidence directory")
    day.mkdir(parents=True, exist_ok=True)
    attempt = day / f"launcher-{started:%H%M%S}-{uuid4().hex}"
    record = {"started_at": started.isoformat(), "strategy_sha": args.dispatch_sha}
    write_record(attempt.with_suffix(".start.json"), record)
    try:
        disposition = launch_disposition(day, started)
        if disposition:
            write_record(attempt.with_suffix(".result.json"), {**record, "status": disposition})
            return 0
        collector = args.collector.resolve(strict=True)
        root = Path(__file__).resolve().parent
        if collector.name != "run_icim_preopen_fear.py" or collector.parent.parent != root:
            raise ValueError("Expected the installed immutable IC/IM collector")
        sys.path.insert(0, str(collector.parent))
        source = importlib.import_module("run_icim_preopen_fear")
        if Path(source.__file__).resolve() != collector:
            raise ValueError("Loaded preopen collector differs from the action")
        source.dispatch_receipt = partial(source.dispatch_receipt,
                                          run=partial(workflow_transport, source, out))
        sys.argv = [str(collector), "--dispatch-sha", args.dispatch_sha,
                    "--dispatch-manifest", args.dispatch_manifest, "--out", str(out)]
        result = source.main()
    except Exception as exc:
        write_record(attempt.with_suffix(".result.json"), {**record, "status": "failed",
                     "error_type": type(exc).__name__, "error": str(exc)})
        raise
    write_record(attempt.with_suffix(".result.json"), {**record, "status": "finished", "exit_code": result})
    return result


if __name__ == "__main__":
    raise SystemExit(main())
