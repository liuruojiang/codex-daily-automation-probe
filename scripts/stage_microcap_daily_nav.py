"""Project one confirmed member-checkpoint session using the original three net models."""

import argparse
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
import sys


SCHEMA = "microcap_daily_net_v1"
LEGS = {"v2.0": "v20", "v2.3": "v23", "v2.5": "v25"}
FIRST_SESSION = "2026-12-04"


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def build(root, previous, current, day, strategy, checkpoint_artifact, source_run,
          *, result=None, validation=False):
    if (date.fromisoformat(day).isoformat() != day or not re.fullmatch(r"[0-9a-f]{40}", strategy)
            or checkpoint_artifact <= 0 or source_run <= 0 or (not validation and day < FIRST_SESSION)):
        raise ValueError("Missing exact daily trade date or checkpoint authority")
    actual = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if actual != strategy:
        raise ValueError("Executed strategy differs from the checkpoint producer")
    sys.path.insert(0, str(root.resolve()))
    from open_member_signal import calculate_native, load_checkpoint, native_modules
    from microcap_open import MODE, BASE, PIN, LEGACY, verify as verify_open, check, syms
    from scripts.member_period_handoff import verify

    verify(previous)
    verify(current)
    before, old_files, _, _, old_history, old_turnover, old_states = load_checkpoint(previous)
    after, files, period, _, history, turnover, states = load_checkpoint(current)
    prior_day = before["as_of_date"]
    changed=files['period'][1]!=old_files['period'][1]
    event=period.get('transition') if changed else None
    bootstrap=(day=='2026-12-14' and prior_day=='2026-12-11' and before['strategy_sha']==LEGACY and before['period']['sha256']==BASE)
    if after.get("handoff_mode")==MODE:
        check(after["previous_checkpoint_sha256"]==file_hash(previous) and strategy==PIN,"daily ancestor")
        verify_open(after,{k:v[1] for k,v in files.items()})
        if bootstrap:
            check(syms(period["effective_members"])==syms(json.loads(old_files["period"][1])["effective_members"]),"bootstrap changed members")
        elif changed:
            check(event and event['previous_period']==before['period']['sha256'] and event['origin']==prior_day
                  and event['day']==day and event['before']==json.loads(old_files["period"][1])["members_digest"],'open boundary proof')
        if event and event["state"]=="READY":
            check(files["turnover"][1].startswith(old_files["turnover"][1]) and len(turnover)==len(old_turnover)+1 and
                  turnover.iloc[-1].execution_timing=="open" and turnover.iloc[-1].execution_date==day and
                  abs(turnover.iloc[-1].two_side_cost_rate-event["cost"])<1e-12,"opening cost")
        else:check(files["turnover"][1]==old_files["turnover"][1],"unearned turnover")
    elif changed or old_files["turnover"][1]!=files["turnover"][1] or day>=period['next_rebalance_date']:
        raise ValueError("legacy period change")
    if ((before["strategy_sha"] != strategy and not bootstrap) or after["strategy_sha"] != strategy
            or after["as_of_date"] != day or before["next_trade_date"] != day
            or before.get("period_status", "current") != "current" or after["period_status"] != "current"
            or period["effective_from"]>day or (period.get("next_rebalance_date") and day>period["next_rebalance_date"])
            or not files["history"][1].startswith(old_files["history"][1])
            or len(history) != len(old_history) + 1):
        raise ValueError("Daily checkpoint must append exactly one session within the same confirmed period")
    if result is not None:
        original = json.loads(result.read_bytes())
        if (original["status"] != "OK" or original["market_date"] != day or original["anchor_date"] != prior_day
                or original["checkpoint_sha256"] != file_hash(previous) or original["checkpoint"] != "checkpoint.json"
                or original["publication_mode"] != "close_confirmed" or original["period_status"] != "current"
                or original["quote_coverage"] != "100/100"
                or len(original["versions"]) != len(LEGS)
                or {item["version"] for item in original["versions"] if item["status"] == "verified"} != set(LEGS)):
            raise ValueError("The original 16:00 calculation did not confirm all three models")
    rates, prior, revisions = {}, {}, {}
    for version, module in native_modules().items():
        leg = LEGS[version]
        old_signal, old_net = calculate_native(version, module, old_history, old_turnover)
        new_signal, net = calculate_native(version, module, history, turnover)
        for field in ("strategy_revision", "next_holding"):
            if (old_signal.iloc[0][field] != old_states["versions"][version][field]
                    or new_signal.iloc[0][field] != states["versions"][version][field]):
                raise ValueError(f"Checkpoint model state changed for {version}: {field}")
        if bootstrap:
            check(before["version_state"]["sha256"]=="73f2b52f1d92348f6c7d713dd45a15ad499e9d97c73cd64bd154c62dd1467f94"
                  and old_states["versions"][version]["official_close_confirmed_signal"]=="True","frozen Dec11 CSV receipt")
            old_states["versions"][version]["official_close_confirmed_signal"]=True
        if any(state["signal_timing"] != "close_confirmed" or state["official_close_confirmed_signal"] is not True
               for state in (old_states["versions"][version], states["versions"][version])):
            raise ValueError(f"Checkpoint signal is not confirmed for {version}")
        def settle(frame,events):
            frame=frame.copy()
            for entry in events.loc[events.execution_timing.eq("open")].itertuples():
                i=frame.index.get_loc(__import__("pandas").Timestamp(entry.execution_date))
                if frame.iloc[i-1]["holding"]!="cash" and frame.iloc[i]["holding"]!="cash":
                    frame.loc[frame.index[i],"return_net"]=(1+float(frame.iloc[i]["return_net"]))*(1-float(entry.two_side_cost_rate))-1
            return frame
        old_net,net=settle(old_net,old_turnover),settle(net,turnover)
        before_value = float(old_net.iloc[-1]["return_net"])
        after_value = float(net.iloc[-1]["return_net"])
        shared = net["return_net"].iloc[:-1]
        if (not old_net.index.equals(shared.index) or not (old_net["return_net"] - shared).abs().le(1e-12).all()
                or not all(math.isfinite(value) and value > -1 for value in (before_value, after_value))):
            raise ValueError(f"Appending the checkpoint changed prior net returns for {version}")
        rates[leg], prior[leg], revisions[leg] = after_value, before_value, module.STRATEGY_REVISION
    return {
        "schema": SCHEMA, "date": day, "previous_date": prior_day,
        "previous_period_sha256":before["period"]["sha256"],"open_transition":event,
        "protocol":after.get("handoff_mode"),
        "strategy_sha": strategy, "period_sha256": after["period"]["sha256"],
        "previous_checkpoint_sha256": file_hash(previous), "checkpoint_sha256": file_hash(current),
        "checkpoint_artifact_id": checkpoint_artifact, "checkpoint_run_id": source_run,
        "returns": rates, "previous_returns": prior, "revisions": revisions,
        "validation": validation,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--checkpoint-artifact", required=True, type=int)
    parser.add_argument("--checkpoint-run", required=True, type=int)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--validation", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    payload = build(args.root, args.previous, args.current, args.date, args.strategy, args.checkpoint_artifact,
                    args.checkpoint_run, result=args.result, validation=args.validation)
    args.out.write_text(json.dumps(payload, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

