"""Append a single original pending session, checking immutable chain prefixes."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, time
from pathlib import Path

from check_ic_im_v1_4_delivery import BJ, write_outputs


def main():
    import poe_ic_im_v1_4_state as state
    from run_icim_preopen_confirmation import resume_preopen

    execution = date.fromisoformat(os.environ["EXECUTION_DAY"])
    signal_day = os.environ["TARGET_DAY"]
    deadline = datetime.combine(execution, time(9, 30), tzinfo=BJ)
    now = datetime.now(BJ)
    if now.date() != execution or now >= deadline:
        raise TimeoutError("pre-open slot expired before confirmation")
    directory = Path("state")
    store = state.StateStore(directory)
    previous = store.load_latest()
    state.anchors_from_record(previous)
    migration = directory / "migration_record.json"
    origin = json.loads(migration.read_text(encoding="utf-8"))["new_ledger"]
    if origin["strategy_revision"] != "r1" or origin["digest"] != store.load_sequence(0)["digest"]:
        raise ValueError("invalid migration proof")
    before = {f: hashlib.sha256(f.read_bytes()).hexdigest()
              for f in [*sorted((directory / "journal").glob("*.json")), migration]}
    if previous["verified_day"] != signal_day:
        original = json.loads((directory / "pending_fear" / (signal_day + ".json")).read_text(encoding="utf-8"))
        if (original.get("schema") != "icim_pending_fear_v1" or original.get("signal_date") != signal_day
                or original.get("parent_digest") != previous["digest"]):
            raise RuntimeError("pending evidence does not belong to the restored chain and signal date")
    receipt = resume_preopen(directory)
    latest = store.load_latest()
    state.anchors_from_record(latest)
    if any(hashlib.sha256(file.read_bytes()).hexdigest() != digest for file, digest in before.items()):
        raise RuntimeError("pre-open recovery rewrote a frozen journal or migration record")
    if latest["verified_day"] != signal_day or receipt["verified_day"] != signal_day or latest["digest"] != receipt["digest"]:
        raise RuntimeError("pre-open receipt does not match the required signal day and digest")
    if receipt["status"] == "already_confirmed" and latest == previous:
        promote = False
    elif (receipt["status"] == "confirmed" and latest["previous_digest"] == previous["digest"]
          and latest["sequence"] == previous["sequence"] + 1 and datetime.now(BJ) < deadline):
        promote = True
    else:
        raise RuntimeError("pre-open result is not an idempotent skip or timely one-session append")
    receipt["parent_digest"] = previous["digest"]
    receipt["execution_day"] = execution.isoformat()
    receipt["grid"] = {p: {k: latest["signals"][p].get(k) for k in
                           ["fear_data_date", "fear_greed_index", "fear_retrieved_at", "grid_current",
                            "grid_target", "grid_action", "grid_entry_source_target"]} for p in ("IC", "IM")}
    Path("preopen-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(f"### {signal_day} 收盘信号在 {execution} 开盘前复核\n\n")
            for p, row in receipt["grid"].items():
                summary.write(f"- {p} 网格 {row['grid_current']} → {row['grid_target']}，动作 {row['grid_action']}，"
                              f"恐慌值 {row['fear_greed_index']}（数据日 {row['fear_data_date']}）\n")
    write_outputs({"promote": str(promote).lower(), "status": receipt["status"]})


if __name__ == "__main__":
    main()
