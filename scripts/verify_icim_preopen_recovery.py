"""Append a single original pending session, checking immutable chain prefixes."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, time
from pathlib import Path

from check_ic_im_v1_4_delivery import BJ, write_outputs


def submitted_observation(raw, execution, signal_day, deadline, strategy_pin, accepted, checked,
                          actor, triggering_actor):
    if not raw:
        return None
    import ic_im_fear_grid_v1 as feed
    if actor != "liuruojiang" or triggering_actor != actor:
        raise ValueError("pre-open observation must originate with the registered user")
    value = json.loads(raw)
    if (not isinstance(value, dict) or set(value) != {"schema", "strategy_sha", "execution_day", "signal_date",
            "started_at", "finished_at", "observation"} or value["schema"] != "icim_preopen_observation_v1"
            or value["strategy_sha"] != strategy_pin or value["execution_day"] != execution.isoformat()
            or value["signal_date"] != signal_day):
        raise ValueError("pre-open observation identity mismatch")
    observed = value["observation"]
    if not isinstance(observed, dict) or not all(k.startswith("fear_") for k in observed):
        raise ValueError("pre-open observation must contain only the formal source fields")
    stamps = [datetime.fromisoformat(s) for s in (
        value["started_at"], observed["fear_fetch_started_at"], observed["fear_retrieved_at"], value["finished_at"])]
    if (any(s.utcoffset() is None or s.astimezone(BJ).date() != execution for s in stamps)
            or not stamps[0].replace(microsecond=0) <= stamps[1] <= stamps[2] <= stamps[3] <= checked
            or stamps[3].replace(microsecond=0) > accepted
            or not accepted <= checked < deadline
            or observed.get("fear_data_date") != signal_day
            or observed.get("fear_greed_index") is None or observed.get("fear_fallback_applied") is not False):
        raise ValueError("pre-open observation did not reach cloud before the cutoff")
    feed.validate_source_evidence({
        **observed, "market_date": signal_day, "close_confirmed": True,
        "signal_generated_at": checked.isoformat(), "signal_generation_timing": "retrospective_replay"
    }, validation_clock=checked)
    return observed


def main():
    import poe_ic_im_v1_4_state as state
    from run_icim_preopen_confirmation import resume_preopen, expire_pending_after_open

    execution = date.fromisoformat(os.environ["EXECUTION_DAY"])
    signal_day = os.environ["TARGET_DAY"]
    deadline = datetime.combine(execution, time(9, 30), tzinfo=BJ)
    now = datetime.now(BJ)
    expiry = os.environ.get("EXPIRY") == "true"
    if now.date() != execution or (now >= deadline and not expiry) or (
        expiry and not deadline <= now < datetime.combine(execution, time(15), tzinfo=BJ)
    ):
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
    raw = os.environ.get("PREOPEN_OBSERVATION", "")
    if expiry and raw:
        raise ValueError("expiry must never consume newly supplied Fear data")
    if expiry:
        receipt = expire_pending_after_open(directory)
    else:
        observed = submitted_observation(
            raw, execution, signal_day, deadline, os.environ["STRATEGY_PIN"],
            datetime.fromisoformat(os.environ["ORIGINAL_RUN_CREATED_AT"]) if raw else now, now,
            os.environ.get("GITHUB_ACTOR"), os.environ.get("TRIGGERING_ACTOR"))
        receipt = resume_preopen(directory, observed=observed)
    latest = store.load_latest()
    state.anchors_from_record(latest)
    if any(hashlib.sha256(file.read_bytes()).hexdigest() != digest for file, digest in before.items()):
        raise RuntimeError("pre-open recovery rewrote a frozen journal or migration record")
    if latest["verified_day"] != signal_day or receipt["verified_day"] != signal_day or latest["digest"] != receipt["digest"]:
        raise RuntimeError("pre-open receipt does not match the required signal day and digest")
    if receipt["status"] == "already_confirmed" and latest == previous:
        promote = False
    elif (receipt["status"] == ("expired_no_trade" if expiry else "confirmed")
          and latest["previous_digest"] == previous["digest"] and latest["sequence"] == previous["sequence"] + 1
          and (deadline <= datetime.now(BJ) < datetime.combine(execution, time(15), tzinfo=BJ)
               if expiry else datetime.now(BJ) < deadline)):
        promote = True
    else:
        raise RuntimeError("pre-open result is not an idempotent skip or timely one-session append")
    if promote:
        for row in latest["signals"].values():
            if expiry:
                if (row.get("grid_decision_status") != "expired_preopen_no_trade"
                        or row.get("grid_action") != "HOLD" or row.get("grid_current") != row.get("grid_target")
                        or row.get("grid_entry_source_current") != row.get("grid_entry_source_target")
                        or row.get("fear_greed_index") is not None):
                    raise RuntimeError("expired grid record must preserve both units and original entry source")
            elif row.get("grid_decision_status") != "confirmed_preopen":
                raise RuntimeError("pre-open confirmation record lacks timely native decision")
    receipt["parent_digest"] = previous["digest"]
    receipt["execution_day"] = execution.isoformat()
    receipt["submitted_observation"] = bool(raw)
    receipt["grid"] = {p: {k: latest["signals"][p].get(k) for k in
                           ["fear_data_date", "fear_greed_index", "fear_retrieved_at", "grid_current",
                            "grid_target", "grid_action", "grid_entry_source_target"]} for p in ("IC", "IM")}
    Path("preopen-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            label = "开盘后按原仓留存" if expiry else "开盘前复核"
            summary.write(f"### {signal_day} 收盘信号在 {execution} {label}\n\n")
            for p, row in receipt["grid"].items():
                summary.write(f"- {p} 网格 {row['grid_current']} → {row['grid_target']}，动作 {row['grid_action']}，"
                              f"恐慌值 {row['fear_greed_index']}（数据日 {row['fear_data_date']}）\n")
    write_outputs({"promote": str(promote).lower(), "status": receipt["status"]})


if __name__ == "__main__":
    main()
