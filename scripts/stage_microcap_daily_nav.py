"""Project one confirmed member-checkpoint session using the original three net models."""

import argparse
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys


SCHEMA = "microcap_daily_net_v1"
LEGS = {"v2.0": "v20", "v2.3": "v23", "v2.5": "v25"}
FIRST_SESSION = "2026-12-04"


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def build(root, previous, current, day, strategy, checkpoint_artifact, source_run,
          *, result=None, validation=False, recovery=False):
    if (date.fromisoformat(day).isoformat() != day or not re.fullmatch(r"[0-9a-f]{40}", strategy)
            or (checkpoint_artifact is not None if recovery else
                type(checkpoint_artifact) is not int or checkpoint_artifact<=0)
            or source_run <= 0 or (not validation and day < FIRST_SESSION)):
        raise ValueError("Missing exact daily trade date or checkpoint authority")
    actual = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    from microcap_member_runtime import read_runtime
    core, execution = read_runtime(Path(__file__).resolve().parents[1] / "config/microcap_member_runtime.json")
    if actual != execution or strategy != core:
        raise ValueError("Executed strategy differs from the checkpoint producer")
    sys.path.insert(0, str(root.resolve()))
    from open_member_signal import calculate_native, load_checkpoint, native_modules
    from microcap_open import MODE, BASE, PIN, LEGACY, verify as verify_open, check, syms, validate_next_session
    from microcap_open import is_calendar_migration
    from scripts.member_period_handoff import verify

    verify(previous)
    verify(current)
    before, old_files, _, _, old_history, old_turnover, old_states = load_checkpoint(previous)
    after, files, period, _, history, turnover, states = load_checkpoint(current)
    prior_day = before["as_of_date"]
    if not before.get("next_trade_date"):
        from scripts.exchange_calendar import sessions_for_day
        target=date.fromisoformat(day)
        validate_next_session(before,target,list(sessions_for_day(target)))
    changed=files['period'][1]!=old_files['period'][1]
    event=period.get('transition') if changed else None
    bootstrap=(day=='2026-12-14' and prior_day=='2026-12-11' and before['strategy_sha']==LEGACY and before['period']['sha256']==BASE)
    if after.get("handoff_mode")==MODE:
        check(after["previous_checkpoint_sha256"]==file_hash(previous) and strategy==PIN,"daily ancestor")
        verify_open(after,{k:v[1] for k,v in files.items()})
        if bootstrap:
            check(syms(period["effective_members"])==syms(json.loads(old_files["period"][1])["effective_members"]),"bootstrap changed members")
        elif is_calendar_migration(prior_day, day, before["period"]["sha256"], after["period"]["sha256"]):
            check(not event and period == dict(json.loads(old_files["period"][1]), next_rebalance_date="2026-12-17"),
                  "calendar migration changed basket")
        elif changed:
            check(event and event['previous_period']==before['period']['sha256'] and event['origin']==prior_day
                  and event['day']==day and event['before']==json.loads(old_files["period"][1])["members_digest"],'open boundary proof')
        if event and event.get("opening_action_reason") in ("NO_OPEN_EVIDENCE", "NO_EXECUTABLE_PAIRS"):
            previous_period = json.loads(old_files["period"][1])
            check(event["state"] == "READY" and event["before"] == event["after"]
                  and event["cost"] == 0 and event["bought"] == [] and event["sold"] == []
                  and period["effective_members"] == previous_period["effective_members"]
                  and period["member_as_of"] == previous_period["member_as_of"]
                  and files["turnover"][1] == old_files["turnover"][1],
                  "unfilled opening changed holdings or fees")
        elif event and event["state"]=="READY":
            check(len(event["bought"]) == len(event["sold"]) > 0 and
                  abs(event["cost"] - .00006 * len(event["sold"])) < 1e-12 and
                  files["turnover"][1].startswith(old_files["turnover"][1]) and len(turnover)==len(old_turnover)+1 and
                  turnover.iloc[-1].execution_timing=="open" and turnover.iloc[-1].execution_date==day and
                  abs(turnover.iloc[-1].two_side_cost_rate-event["cost"])<1e-12,"opening cost")
        else:check(files["turnover"][1]==old_files["turnover"][1],"unearned turnover")
    elif changed or old_files["turnover"][1]!=files["turnover"][1] or day>=period['next_rebalance_date']:
        raise ValueError("legacy period change")
    if ((before["strategy_sha"] != strategy and not bootstrap) or after["strategy_sha"] != strategy
            or after["as_of_date"] != day or before.get("next_trade_date",day) != day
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
        before_value = float(old_net.iloc[-1]["return_net"])
        after_value = float(net.iloc[-1]["return_net"])
        shared = net["return_net"].iloc[:-1]
        if (not old_net.index.equals(shared.index) or not (old_net["return_net"] - shared).abs().le(1e-12).all()
                or not all(math.isfinite(value) and value > -1 for value in (before_value, after_value))):
            raise ValueError(f"Appending the checkpoint changed prior net returns for {version}")
        rates[leg], prior[leg], revisions[leg] = after_value, before_value, module.STRATEGY_REVISION
    value = {
        "schema": SCHEMA, "date": day, "previous_date": prior_day,
        "previous_period_sha256":before["period"]["sha256"],"open_transition":event,
        "protocol":after.get("handoff_mode"),
        "strategy_sha": strategy, "period_sha256": after["period"]["sha256"],
        "previous_checkpoint_sha256": file_hash(previous), "checkpoint_sha256": file_hash(current),
        "checkpoint_artifact_id": checkpoint_artifact, "checkpoint_run_id": source_run,
        "returns": rates, "previous_returns": prior, "revisions": revisions,
        "validation": validation,
    }
    if recovery:
        value["recovery"]="retrospective_close_replay_v1"
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--checkpoint-artifact", type=int)
    parser.add_argument("--checkpoint-run", required=True, type=int)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--validation", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--recovery-root", type=Path)
    args = parser.parse_args()
    if args.recovery_root:
        if args.checkpoint_artifact is not None:
            parser.error("Recovered close chain cannot claim a standalone checkpoint ID")
        recover_chain(args)
        return
    payload = build(args.root, args.previous, args.current, args.date, args.strategy, args.checkpoint_artifact,
                    args.checkpoint_run, result=args.result, validation=args.validation)
    args.out.write_text(json.dumps(payload, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def recover_chain(args):
    """Bind each missing close to its original reconstructed predecessor."""
    root=args.recovery_root.resolve()
    receipt=json.loads((root/"source_replay_receipt.json").read_bytes())
    if (receipt["schema"]!="microcap_close_replay_pending_v1" or
            receipt["target_date"]!=args.date or receipt["start_checkpoint_sha256"]!=file_hash(args.previous)):
        raise ValueError("Recovery inputs and verified start checkpoint differ")
    if not receipt["recovered"]:
        return
    result=args.out
    result.mkdir()
    previous=args.previous
    dates=[]
    records=[]
    for item in receipt["recovered"]:
        day=date.fromisoformat(item["date"]).isoformat()
        if item["relative_directory"]!=day or not receipt["anchor_date"]<day<args.date:
            raise ValueError("Recovered package session outside scope")
        dates.append(day)
        if dates!=sorted(set(dates)):
            raise ValueError("Recovery observations are unordered or duplicated")
        folder=root/day
        checkpoint=folder/"checkpoint.json"
        if file_hash(checkpoint)!=item["checkpoint_sha256"] or file_hash(previous)!=item["previous_checkpoint_sha256"]:
            raise ValueError("Recovery checkpoint chain differs")
        value=build(args.root,previous,checkpoint,day,args.strategy,None,args.checkpoint_run,
                    result=folder/"result.json",validation=args.validation,recovery=True)
        output=result/day
        output.mkdir()
        for name in ("checkpoint.json","period.json","history.csv","turnover.csv","version_state.json",
                     "member_prices.json","result.json"):
            shutil.copyfile(folder/name,output/name)
        nav=output/"daily-nav.json"
        nav.write_text(json.dumps(value,sort_keys=True,allow_nan=False)+"\n",encoding="utf-8")
        records.append(dict(item,period_sha256=value["period_sha256"],nav_sha256=file_hash(nav)))
        previous=checkpoint
    receipt.update(schema="microcap_close_replay_v1",recovered=records)
    (result/"replay_receipt.json").write_text(json.dumps(receipt,sort_keys=True)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()

