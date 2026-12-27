"""Read-only member-basket daily signals, independent of market-wide maintenance.

The input checkpoint is immutable. A confirmed close may produce a separate
candidate checkpoint; publication/adoption belongs to the calling coordinator.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime
import hashlib
import importlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

SCHEMA = "member_daily_checkpoint_v1"
RETURN_BASIS = "sina_ratio_ex_reference_v1"
VERSIONS = ("v2.0", "v2.3", "v2.5")
BJ = ZoneInfo("Asia/Shanghai")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def append_history_bytes(previous_raw, frame, day):
    """Preserve the confirmed prefix exactly; serialize only the new session."""
    header = next(csv.reader(io.StringIO(previous_raw.decode('utf-8-sig'), newline='')))
    if 'date' not in header or set(header) != {'date', *frame.columns}:
        raise ValueError('Checkpoint history columns differ from appended frame')
    newline = '\r\n' if b'\r\n' in previous_raw else '\n'
    stream = io.StringIO(newline='')
    writer = csv.writer(stream, lineterminator=newline)
    current = frame.loc[pd.Timestamp(day)]
    writer.writerow([day if key == 'date' else ('' if pd.isna(current[key]) else repr(float(current[key])))
                     for key in header])
    separator = b'' if previous_raw.endswith((b'\n', b'\r')) else newline.encode()
    return previous_raw + separator + stream.getvalue().encode('utf-8')


def clean(value):
    """Represent unavailable native presentation values as JSON null."""
    return json.loads(pd.Series(value).to_json(date_format="iso", force_ascii=False))


def bound_file(checkpoint_path, specification):
    path = (checkpoint_path.parent / specification["path"]).resolve()
    if not path.is_relative_to(checkpoint_path.parent.resolve()):
        raise ValueError("Checkpoint dependency escapes checkpoint directory")
    raw = path.read_bytes()
    if digest(raw) != specification["sha256"]:
        raise ValueError("Checkpoint dependency hash mismatch: " + str(path))
    return path, raw


def load_checkpoint(path, *, allow_component=False):
    cp = json.loads(path.read_bytes())
    component = cp.get("schema") == "member_daily_component_observation_v1" and cp.get("component_only") is True
    if cp.get("schema") != SCHEMA and not (allow_component and component):
        raise ValueError("Unsupported member daily checkpoint")
    files = {key: bound_file(path, cp[key]) for key in ("period", "history", "turnover", "version_state", "prices")}
    period = json.loads(files["period"][1])
    members = period["effective_members"]
    symbols = [str(row["symbol"]).zfill(6) for row in members]
    if len(symbols) != 100 or len(set(symbols)) != 100 or any(len(s) != 6 or not s.isascii() or not s.isdigit() for s in symbols):
        raise ValueError("Effective period must contain 100 unique symbols")
    weights = [float(row.get("target_weight", 0.01)) for row in members]
    if any(abs(weight - 0.01) > 1e-12 for weight in weights):
        raise ValueError("Daily basket must retain original equal-weight member contract")
    history = pd.read_csv(files["history"][0]).set_index("date")
    history.index = pd.to_datetime(history.index, errors="raise")
    if history.empty or history.index.has_duplicates or not history.index.is_monotonic_increasing:
        raise ValueError("Checkpoint history must be nonempty, unique and increasing")
    if any(stamp != stamp.normalize() or stamp.tzinfo for stamp in history.index):
        raise ValueError("History requires plain session dates")
    if str(history.index[-1].date()) != cp["as_of_date"]:
        raise ValueError("Checkpoint date does not match history")
    price_basis = json.loads(files["prices"][1])
    price_rows = price_basis["rows"]
    if (price_basis.get("schema") != "member_price_basis_v1" or price_basis.get("as_of_date") != cp["as_of_date"]
            or len(price_rows) != 100 or {str(row["symbol"]).zfill(6) for row in price_rows} != set(symbols)
            or any(row.get("previous_raw_date") != cp["as_of_date"] for row in price_rows)):
        raise ValueError("Checkpoint member price basis differs from its effective basket or date")
    numeric = history[["microcap"]].apply(pd.to_numeric, errors="raise")
    if not np.isfinite(numeric).all().all() or not numeric.gt(0).all().all():
        raise ValueError("Invalid microcap checkpoint history")
    return cp, files, period, symbols, history, pd.read_csv(files["turnover"][0]), json.loads(files["version_state"][1])


def validate_clock(document, day, mode, now):
    stamp = datetime.fromisoformat(document["collected_at"])
    if stamp.tzinfo is None or stamp > now:
        raise ValueError("Market observation clock is missing or future")
    if document.get("market_date") != day:
        raise ValueError("Wrong market date")
    local = stamp.astimezone(BJ)
    if mode == "intraday" and (local.date().isoformat() != day or local.hour >= 15
                               or (day >= "2026-12-22" and (local.hour, local.minute) < (14, 45))):
        raise ValueError("Intraday collection outside scheduled window")
    market_close = datetime.fromisoformat(day + "T15:00:00+08:00")
    if mode == "close_confirmed" and (local < market_close or document.get("close_confirmed") is not True):
        raise ValueError("Unconfirmed closing market observation")


def member_level(quotes, symbols, anchor, previous_level, day, mode, now, previous_raw):
    validate_clock(quotes, day, mode, now)
    rows = quotes["rows"]
    keys = [str(row["symbol"]).zfill(6) for row in rows]
    if len(keys) != 100 or len(set(keys)) != 100 or set(keys) != set(symbols):
        raise ValueError("Member prices must cover the exact effective 100, with no duplicate or substituted member")
    returns = []
    for row in rows:
        if row.get("trade_date") != day or row.get("previous_date") != anchor:
            raise ValueError("Member return dates do not bridge checkpoint to signal day")
        if row.get("return_basis_revision") != RETURN_BASIS or not row.get("source"):
            raise ValueError("Missing or incompatible member return basis/source")
        raw_before = float(row["previous_raw_close"])
        bound_before = previous_raw[str(row["symbol"]).zfill(6)]
        if not math.isfinite(raw_before) or raw_before <= 0 or not math.isclose(raw_before, bound_before, rel_tol=1e-10, abs_tol=1e-10):
            raise ValueError("Member price return does not bind the prior checkpoint raw price")
        current, previous = float(row["close_adj"]), float(row["previous_close_adj"])
        if not math.isfinite(current) or not math.isfinite(previous) or current <= 0 or previous <= 0:
            raise ValueError("Invalid adjusted member price")
        returns.append(current / previous - 1)
    return previous_level * (1 + float(np.mean(returns)))


def native_modules():
    return {version: importlib.import_module("microcap_top100_mom16_biweekly_live_v2_" + version[-1]) for version in VERSIONS}


def apply_opening_fees(out, opening_events):
    """Charge R's realized stock exposure and preserve the original NAV base."""
    discounts = pd.Series(1.0, index=out.index)
    seen = set()
    for event in opening_events.itertuples():
        day = pd.Timestamp(event.execution_date)
        # Each execution day has one aggregate turnover row for all filled pairs.
        if day in seen:
            raise ValueError("Duplicate opening turnover on " + str(day.date()))
        seen.add(day)
        rate = float(event.two_side_cost_rate)
        exposure = float(out.at[day, "current_execution_scale"])
        if not 0 <= rate < 1 or not math.isfinite(exposure) or exposure < 0:
            raise ValueError("Invalid realized opening fee or exposure")
        if out.at[day, "holding"] == "cash" and exposure != 0:
            raise ValueError("Cash row has nonzero realized stock exposure")
        effective_fee = rate * exposure
        if not 0 <= effective_fee < 1:
            raise ValueError("Opening fee exceeds the admissible NAV fraction")
        discounts.at[day] *= 1 - effective_fee
    charged = discounts.ne(1.0)
    if "opening_fee" in out:
        raise ValueError("Opening fees already accounted for")
    if not charged.any():
        out["opening_fee"] = 0.0
        return
    # All three pinned native adapters publish these as net aliases.
    for alias, canonical in (("return", "return_net"), ("nav", "nav_net")):
        if not out[alias].equals(out[canonical]):
            raise ValueError("Native net alias contract changed: " + alias)
    # Report the incremental fee separately. The NAV discount below is applied once.
    cost = pd.to_numeric(out.loc[charged, "total_cost"], errors="raise")
    if not (np.isfinite(cost) & (cost >= 0) & (cost < 1)).all():
        raise ValueError("Invalid original cost on opening day")
    out["opening_fee"] = 1 - discounts
    out.loc[charged, "total_cost"] = 1 - (1 - cost) * discounts[charged]
    out.loc[charged, "return_net"] = (1 + out.loc[charged, "return_net"]) * discounts[charged] - 1
    out.loc[charged, "return"] = out.loc[charged, "return_net"]
    first = charged[charged].index[0]
    out.loc[first:, "nav_net"] = out.loc[first:, "nav_net"] * discounts.loc[first:].cumprod()
    out.loc[first:, "nav"] = out.loc[first:, "nav_net"]


def calculate_native(version, module, history, turnover):
    """Use original full-history state machines and original row renderers."""
    # Opening fees are applied to the net stream on the execution date.
    opening_events=turnover[turnover.execution_timing.eq("open")]
    turnover=turnover[turnover.execution_timing.ne("open")].copy()
    if version == "v2.0":
        gross = module.embedded_context.base_mod.run_signal(history[["microcap", "hedge"]])
        out = module.overlay_mod.apply_v2_0_execution(gross, turnover, snapshot=False)
    elif version == "v2.3":
        gross = module.build_spread_log_wls_gross(history[["microcap", "hedge"]])
        out = module.apply_overheat_defense(gross, turnover, enabled=module.OVERHEAT_ENABLED)
    else:
        # No synthetic/stale hedge price is supplied to the unhedged strategy.
        gross = module.build_microcap_log_wls_gross(history[["microcap"]])
        out = module.apply_no_target_vol(module.apply_cost(gross, turnover))
    apply_opening_fees(out, opening_events)
    renderer = module.overlay_mod if version == "v2.0" else module
    row = renderer._build_signal_row(out, {})
    # These are realized model fees for the observed day. The original
    # next_session_* estimates and all decision fields keep their meaning.
    row["opening_fee"] = float(out["opening_fee"].iloc[-1])
    row["total_cost"] = float(out["total_cost"].iloc[-1])
    return row, out


def build(root, checkpoint_path, quotes, hedge, day, mode, out, *, now=None, calendar_sessions=None,
          allow_component_checkpoint=False, opening_packet=None, historical=False,
          verify_risk=False):
    now = now or datetime.now(BJ)
    sys.path.insert(0, str(root.resolve()))
    cp, files, period, symbols, history, turnover, prior_states = load_checkpoint(checkpoint_path, allow_component=allow_component_checkpoint)
    if pd.Timestamp(day) <= history.index[-1]:
        raise ValueError("Daily signal must extend the checkpoint, never replay or overwrite it")
    if period.get("effective_from", cp["as_of_date"]) > day:
        raise ValueError("Period members are not effective on signal day")
    out.mkdir(parents=True, exist_ok=False)
    result = dict(schema="member_daily_result_v1", market_date=day, publication_mode=mode,
                  generated_at=now.isoformat(), status="PARTIAL", versions=[], warnings=[],
                  member_count=100, quote_coverage="0/100", checkpoint=None,
                  checkpoint_sha256=digest(checkpoint_path.read_bytes()),
                  period_sha256=cp["period"]["sha256"], anchor_date=cp["as_of_date"])
    observed = set()
    for row in (quotes or {}).get("rows", []):
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol", "")).zfill(6)
        try:
            price = float(row.get("raw_close", row.get("close_adj")))
            if symbol in symbols and row.get("trade_date") == day and math.isfinite(price) and price > 0:
                observed.add(symbol)
        except (ValueError, TypeError):
            continue
    result.update(observed_member_count=len(observed), missing_member_symbols=sorted(set(symbols)-observed),
                  quote_coverage=f"{len(observed)}/100", quote_errors=(quotes or {}).get("errors", []),
                  collected_at=(quotes or {}).get("collected_at"), basis_error=None)
    from microcap_open import process, MODE, PIN, encode, due as selection_day, risk_snapshot
    opening=None
    marks=None
    turn=files['turnover'][1]
    extended = history.copy()
    member_error = None
    try:
        if cp.get("next_trade_date") and day != cp["next_trade_date"]:
            raise ValueError("Missing confirmed exchange session(s) before today's observation; no intermediate price was filled")
        if calendar_sessions is None:
            from scripts.exchange_calendar import sessions_for_day
            calendar_sessions = sessions_for_day(date.fromisoformat(day))
        sessions = sorted(date.fromisoformat(str(value)) for value in calendar_sessions)
        history_days = [stamp.date() for stamp in history.index]
        if not sessions or sessions[0] > history_days[0] or sessions[-1] < history_days[-1]:
            raise ValueError("Independent calendar does not cover the checkpoint history")
        expected_history = [value for value in sessions if history_days[0] <= value <= history_days[-1]]
        if history_days != expected_history:
            missing = sorted(set(expected_history) - set(history_days))
            extra = sorted(set(history_days) - set(expected_history))
            raise ValueError("Checkpoint history exchange-session coverage differs; missing="
                             + ",".join(value.isoformat() for value in missing)
                             + "; unexpected=" + ",".join(value.isoformat() for value in extra))
        target = date.fromisoformat(day)
        earlier = [value for value in sessions if value < target]
        if target not in sessions or not earlier or earlier[-1].isoformat() != cp["as_of_date"]:
            raise ValueError("Signal does not follow the checkpoint's immediately preceding exchange session")
        previous_raw = {str(row["symbol"]).zfill(6): float(row["previous_raw_close"])
                        for row in json.loads(files["prices"][1])["rows"]}
        # Canonicalize price calculation and persistence, never the exit priority.
        quotes = dict(quotes, rows=sorted(quotes["rows"], key=lambda row:str(row["symbol"]).zfill(6)))
        level = member_level(quotes, symbols, cp["as_of_date"], float(history.microcap.iloc[-1]), day, mode, now, previous_raw)
        level,period,turn,marks,opening=process(cp,period,symbols,day,sessions,quotes,
            float(history.microcap.iloc[-1]),level,mode,out,turn,opening_packet=opening_packet,
            historical=historical,checkpoint_hash=result["checkpoint_sha256"])
        if verify_risk and not historical:
            risk=risk_snapshot([r["symbol"] for r in period["effective_members"]],day,out,datetime.now(BJ))
            result["member_risk"]=risk
            if risk["status"]!="verified":
                result["warnings"].append("持仓估值与名单资格分开。风险警示或待核代码："+",".join(risk["restricted"]+risk["unresolved"]))
        if mode=="intraday" and datetime.now(BJ).hour>=15:raise ValueError("opening validation after deadline")
        if opening:
            if now.date()==datetime.now(BJ).date():result['generated_at']=datetime.now(BJ).isoformat()
            result["opening"]=opening
            result["effective_period"]=period
            if opening.get("model_correction"):
                result["warnings"].append("12月18日按模型修正换仓，依据17日正式名单及18日09:39留存的开盘价。原自动交接为 UNAVAILABLE，仅计模型收益，不代表实盘成交。")
            if opening.get("opening_action_reason") == "NO_OPEN_EVIDENCE":
                result["warnings"].append("目标名单已确认，开盘行情凭证不足。原持有篮子继续估值，本次未发生开盘换手费用。")
            elif opening.get("opening_action_reason") == "NO_EXECUTABLE_PAIRS":
                reason = "没有可配对的买卖席位" if opening["blocked_entries"] else "目标与原持有的股票相同"
                result["warnings"].append(f"{reason}。开盘模拟成交 0 对，原持仓和席位顺序不变，成员开盘费为零。")
            else:
                result['warnings'].append({"READY":"按次一交易日开盘价模拟换仓，隔夜计入原组合。","NO_RECEIPT":"新名单未确认，实际沿用旧篮子并保留原观测状态。","CARRY":"已确认沿用决议，本期沿用原组合。"}[opening["state"]])
                if opening["state"] == "READY":
                    result["warnings"].append("R 日净收益含开盘换手费用。单边费率 0.3%，按买卖席位周转与当日实际股票暴露折算。首笔费用前沿用原生结果。")
            if opening.get("retained_exits") or opening.get("blocked_entries"):
                result["warnings"].append("开盘仅执行两边均可交易的换股，未配对的旧席位仍在持仓。")
            if opening.get("opening_evidence_issues"):
                issues="，".join(sorted(opening["opening_evidence_issues"]))
                result["warnings"].append("开盘证据不完整，以下拟换股没有执行依据："+issues)
        if day == "2026-12-16":
            result["next_rebalance_date"] = period["next_rebalance_date"]
        if selection_day(target,sessions):
            result["selection_pending"]=True
            result['warnings'].append("本日收益按原名单结算，双周名单截止时间为23:00，次一交易日开盘核验。")
        extended.loc[pd.Timestamp(day), "microcap"] = level
        result["quote_coverage"] = "100/100"
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, IndexError, ArithmeticError) as exc:
        member_error = str(exc)
        result["calculation_error"] = member_error
        if any(term in member_error.lower() for term in ("basis", "adjusted", "source", "prior checkpoint raw price")):
            result["basis_error"] = member_error
    hedge_error = None
    try:
        if hedge is None:
            raise ValueError("Current hedge quote unavailable")
        validate_clock(hedge, day, mode, now)
        value = float(hedge["close"])
        if not hedge.get("source") or not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid current hedge quote/source")
        extended.loc[pd.Timestamp(day), "hedge"] = value
    except (ValueError, KeyError, TypeError) as exc:
        hedge_error = str(exc)
    sys.path.insert(0, str(root.resolve()))
    modules = native_modules()
    prior_states = prior_states.get("versions", prior_states)
    period_overdue = False
    if member_error is None and period.get("anchor_day"):
        anchor = date.fromisoformat(period["anchor_day"])
        cut = date.fromisoformat(day)
        period_overdue = any(selection_day(value, sessions) for value in sessions if anchor < value < cut)
    result["period_status"] = "overdue_reference" if period_overdue else "current"
    if period_overdue:
        result["warnings"].append("New rebalance handoff unavailable; signals describe the previous basket only, not a confirmed new-period target")
    signals = {}
    for version, module in modules.items():
        entry = dict(version=version, revision=module.STRATEGY_REVISION, status="partial", signal=None, reason=None)
        error = member_error or (hedge_error if version != "v2.5" else None)
        try:
            if error:
                raise ValueError(error)
            if cp.get("component_only") and version != "v2.5":
                raise ValueError("An earlier hedge-dependent close remains unconfirmed; only the unhedged component observation can continue")
            # Full-history parity protects path-dependent threshold state. Never
            # silently restart a shortened window from cash.
            previous, _ = calculate_native(version, module, history, pd.read_csv(files["turnover"][0]))
            saved = prior_states.get(version, {})
            if "signal" in saved:
                saved = saved["signal"]
            for field in ("next_holding", "strategy_revision"):
                if field in saved and str(saved[field]) != str(previous.iloc[0][field]):
                    raise ValueError("Checkpoint model-state mismatch: " + field)
            row, _ = calculate_native(version, module, extended, pd.read_csv(io.BytesIO(turn)))
            row["date"] = day
            row["signal_timing"] = "close_confirmed" if mode == "close_confirmed" else "intraday_hypothetical_if_now_close"
            row["official_close_confirmed_signal"] = mode == "close_confirmed"
            row["quote_trade_date"] = day
            row["quote_coverage"] = "100/100"
            row["member_daily_revision"] = "fixed_effective_members_v1"
            row["return_net_basis"] = "native_net_with_R_open_fee_by_actual_stock_exposure_v1"
            row.to_csv(out / (version.replace(".", "_") + "_signal.csv"), index=False)
            entry.update(status="reference" if period_overdue else "verified", signal=clean(row.iloc[0].to_dict()))
            signals[version] = entry["signal"]
        except (ValueError, KeyError, RuntimeError, TypeError) as exc:
            entry["reason"] = str(exc)
        result["versions"].append(entry)
    if len(signals) == 3 and not period_overdue:
        result["status"] = "OK"
    price_rows = None
    if mode == "close_confirmed" and len(signals) == 3:
        try:
            price_rows = [{"symbol": str(row["symbol"]).zfill(6), "previous_raw_close": float(row["raw_close"]),
                           "previous_raw_date": day} for row in quotes["rows"]]
            if any(not math.isfinite(row["previous_raw_close"]) or row["previous_raw_close"] <= 0 for row in price_rows):
                raise ValueError("Invalid raw member basis for next checkpoint")
        except (ValueError, TypeError, KeyError) as exc:
            price_rows = None
            result["warnings"].append("Signals retained; next checkpoint unavailable: " + str(exc))
    if price_rows is not None and marks:
        price_rows=[dict(symbol=k,previous_raw_close=x,previous_raw_date=day) for k,x in marks.items()]
    if price_rows is not None:
        # Partial observations never advance the shared confirmed checkpoint.
        (out/"period.json").write_bytes(encode(period))
        (out/"turnover.csv").write_bytes(turn)
        (out / "history.csv").write_bytes(append_history_bytes(files['history'][1], extended, day))
        write_json(out / "version_state.json", dict(schema="member_version_state_v1", versions=signals))
        write_json(out / "member_prices.json", dict(schema="member_price_basis_v1", as_of_date=day, rows=price_rows))
        # A replay of the same dated inputs must generate the same chain identity.
        # The result and replay receipts retain the actual processing time.
        observation = max(datetime.fromisoformat(doc["collected_at"]) for doc in (quotes, hedge))
        next_cp = dict(cp, as_of_date=day, generated_at=observation.astimezone(BJ).isoformat(),
                       generated_at_basis="latest_validated_close_input_v1",
                       period_status="awaiting_handoff" if period_overdue else "current")
        next_cp.update(strategy_sha=PIN,handoff_mode=MODE,previous_checkpoint_sha256=result["checkpoint_sha256"])
        for obsolete in ("recovery_controller","handoff_from","member_risk"):next_cp.pop(obsolete,None)
        from scripts.exchange_calendar import checkpoint_successor
        successor = checkpoint_successor(target, sessions)
        if successor:
            next_cp["next_trade_date"] = successor.isoformat()
        else:
            next_cp.pop("next_trade_date", None)
        for key, name in (("period", "period.json"), ("turnover", "turnover.csv"), ("history", "history.csv"), ("version_state", "version_state.json"), ("prices", "member_prices.json")):
            next_cp[key] = dict(path=name, sha256=digest((out / name).read_bytes()))
        from microcap_open import verify as verify_open
        verify_open(next_cp,{k:(out/next_cp[k]["path"]).read_bytes() for k in ("history","period","turnover")})
        write_json(out / "checkpoint.json", next_cp)
        result["checkpoint"] = "checkpoint.json"
    if (allow_component_checkpoint and mode == "close_confirmed" and result["checkpoint"] is None and "v2.5" in signals
            and member_error is None):
        try:
            observed_prices = [{"symbol": str(row["symbol"]).zfill(6), "previous_raw_close": float(row["raw_close"]),
                                "previous_raw_date": day} for row in quotes["rows"]]
            # The quote document covers the prior basket. After a rotation, the
            # unhedged continuation needs the same post-fill basis as its NAV.
            if marks:
                observed_prices = [dict(symbol=k, previous_raw_close=float(v), previous_raw_date=day)
                                   for k, v in marks.items()]
            if any(not math.isfinite(row["previous_raw_close"]) or row["previous_raw_close"] <= 0 for row in observed_prices):
                raise ValueError("Invalid component observation raw-price basis")
            directory = out / "component_observation"
            directory.mkdir()
            (directory / "period.json").write_bytes(encode(period))
            (directory / "turnover.csv").write_bytes(turn)
            (directory / "history.csv").write_bytes(append_history_bytes(files['history'][1], extended, day))
            # Hedge-dependent states retain their actual original dates.
            component_states = dict(prior_states)
            component_states["v2.5"] = signals["v2.5"]
            write_json(directory / "version_state.json", dict(schema="member_version_state_v1", versions=component_states))
            write_json(directory / "member_prices.json", dict(schema="member_price_basis_v1", as_of_date=day, rows=observed_prices))
            observation = dict(cp, schema="member_daily_component_observation_v1", component_only=True,
                               as_of_date=day, generated_at=now.isoformat(), publishable_shared_checkpoint=False)
            from scripts.exchange_calendar import checkpoint_successor
            successor = checkpoint_successor(target, sessions)
            if successor: observation["next_trade_date"] = successor.isoformat()
            else: observation.pop("next_trade_date", None)
            for key, name in (("period", "period.json"), ("turnover", "turnover.csv"), ("history", "history.csv"),
                              ("version_state", "version_state.json"), ("prices", "member_prices.json")):
                observation[key] = dict(path=name, sha256=digest((directory / name).read_bytes()))
            write_json(directory / "observation.json", observation)
            result["component_observation"] = "component_observation/observation.json"
        except (ValueError, KeyError, TypeError) as exc:
            result["warnings"].append("Current information retained; temporary unhedged continuation unavailable: " + str(exc))
    write_json(out / "quotes.json", quotes)
    if hedge is not None:
        write_json(out / "hedge.json", hedge)
    if mode == "intraday" and day >= "2026-12-22" and verify_risk:
        ready = datetime.now(BJ)
        if ready.date().isoformat() != day or not (14, 45) <= (ready.hour, ready.minute) < (15, 0):
            raise ValueError("Intraday result outside scheduled window")
        result["generated_at"] = ready.isoformat()
    write_json(out / "result.json", result)
    return result


def saved_close_result(checkpoint_path, day, out, *, now=None):
    """Render an already confirmed checkpoint; never collect or recalculate."""
    from scripts.member_period_handoff import verify
    now = now or datetime.now(BJ)
    verified = verify(checkpoint_path)
    close = datetime.fromisoformat(day + "T15:00:00+08:00")
    if close > now or verified["as_of_date"] != day:
        raise ValueError("Saved close checkpoint is future, unclosed or belongs to another market date")
    cp, files, period, symbols, history, turnover, states = load_checkpoint(checkpoint_path)
    states = states.get("versions", states)
    entries = []
    for version in VERSIONS:
        row = states[version]
        confirmed = row.get("official_close_confirmed_signal")
        if str(confirmed).lower() != "true" or row.get("signal_timing") not in {"close_confirmed", "close_confirmed_anchor"}:
            raise ValueError("Saved state is not an original confirmed-close signal: " + version)
        if not all(key in row and row[key] is not None for key in ("current_holding", "next_holding", "strategy_revision")):
            raise ValueError("Saved close state lacks original signal fields")
        entries.append(dict(version=version, revision=row["strategy_revision"],
                            status="reference" if cp.get("period_status") == "awaiting_handoff" else "verified",
                            signal=row, reason=None))
    # The bootstrap binds the original whole-manifest identity. Subsequent
    # checkpoints inherit that source closure and bind their daily history,
    # member prices and complete native signal rows by immutable file hashes.
    if not period.get("source_manifest_sha256") or not period.get("source_files"):
        raise ValueError("Saved close checkpoint lacks its original bound source closure")
    out.mkdir(parents=True, exist_ok=False)
    exported_cp = {key: value for key, value in cp.items() if key != "_directory"}
    for key, (source, raw) in files.items():
        name = key + source.suffix if key != "prices" else "member_prices.json"
        (out / name).write_bytes(raw)
        exported_cp[key] = dict(path=name, sha256=digest(raw))
    write_json(out / "checkpoint.json", exported_cp)
    for entry in entries:
        pd.DataFrame([entry["signal"]]).to_csv(out / (entry["version"].replace(".", "_") + "_signal.csv"), index=False)
    reference = cp.get("period_status") == "awaiting_handoff"
    result = dict(schema="member_daily_result_v1", market_date=day, publication_mode="close_confirmed",
                  generated_at=now.isoformat(), reused_close_checkpoint=True,
                  collection_performed=False, status="PARTIAL" if reference else "OK", versions=entries,
                  warnings=["Reused previously confirmed close calculation; no new market collection or signal calculation"]
                  + (["Rebalance handoff pending; previous basket reference only"] if reference else []),
                  member_count=100, quote_coverage="100/100", quote_coverage_basis="saved_checkpoint_member_prices",
                  period_status="overdue_reference" if reference else "current", checkpoint="checkpoint.json",
                  checkpoint_sha256=digest(checkpoint_path.read_bytes()), period_sha256=cp["period"]["sha256"],
                  anchor_date=cp["as_of_date"])
    write_json(out / "result.json", result)
    return result


def reconcile_replay_roster(checkpoint,quotes,day,out,origin_symbols):
    """Collect exact closes only for new names absent from original tail input."""
    cp,files,_,symbols,_,_,_=load_checkpoint(checkpoint)
    index={row["symbol"]:row for row in quotes["rows"]}
    if len(index)!=len(quotes["rows"]):
        raise ValueError("Duplicate native replay quotes")
    missing=set(symbols)-index.keys()
    if not missing:
        return dict(quotes,rows=[index[k] for k in symbols],
                    errors={k:v for k,v in quotes.get("errors",{}).items() if k in symbols})
    # Only supplement a genuine roster change. An unrelated prior-source
    # failure keeps its original error and cannot be silently relabeled.
    if missing&origin_symbols:
        return quotes
    from scripts.collect_member_daily_inputs import collect_factor,adjusted_pair
    from scripts.stock_daily_alternative import query,verify
    basis={r["symbol"]:r["previous_raw_close"] for r in json.loads(files["prices"][1])["rows"]}
    start=cp["as_of_date"]
    stopped=threading.Event()
    def one(k):
        folder=out/k
        folder.mkdir(parents=True,exist_ok=False)
        native=query(k,day,day,[day],float(basis[k]))
        verify(native)
        write_json(folder/"daily_raw.json",native)
        value=float(native["rows"][0][2])
        vendor=("sh" if k.startswith("6") else "sz")+k
        responses={kind:collect_factor(f"https://finance.sina.com.cn/realstock/company/{vendor}/{kind}.js",
                                      folder,kind,stopped,"close_confirmed") for kind in ("qfq","hfq")}
        pair=adjusted_pair(k,start,day,float(basis[k]),value,
             {key:v[0] for key,v in responses.items()},{key:v[1] for key,v in responses.items()})
        return dict(symbol=k,trade_date=day,previous_date=start,raw_close=value,
                    previous_raw_close=float(basis[k]),source=native["provider"]+"+sina_ratio",
                    quote_time=day+"T15:00:00+08:00",collected_at=datetime.now(BJ).isoformat(),**pair)
    with ThreadPoolExecutor(max_workers=min(8,len(missing))) as pool:
        for row in pool.map(one,sorted(missing)):
            index[row["symbol"]]=row
    errors={k:v for k,v in quotes.get("errors",{}).items() if k in symbols and k not in missing}
    return dict(quotes,rows=[index[k] for k in symbols],errors=errors,collected_at=datetime.now(BJ).isoformat())


def replay_from_manifest(root, checkpoint_path, manifest_path, day, out, *,
                         opening_packets, current_packet, now=None, calendar_sessions=None,
                         verify_risk=False):
    """Rebuild one session at a time from independently dated native inputs."""
    manifest_path=Path(manifest_path).resolve()
    manifest=json.loads(manifest_path.read_bytes())
    cp=json.loads(checkpoint_path.read_bytes())
    anchor=cp["as_of_date"]
    if calendar_sessions is None:
        sys.path.insert(0,str(root.resolve()))
        from scripts.exchange_calendar import sessions_for_day
        calendar_sessions=sessions_for_day(date.fromisoformat(day))
    expected=[str(value) for value in calendar_sessions if anchor<str(value)<=day]
    if (manifest.get("schema")!="member_daily_replay_v1" or manifest.get("mode")!="close_confirmed"
            or manifest.get("anchor_date")!=anchor or manifest.get("latest_date")!=day
            or not expected or expected[-1]!=day or len(expected)>22
            or [entry["date"] for entry in manifest["days"]]!=expected):
        raise ValueError("Dated native replay must cover consecutive exchange sessions")

    def read(entry,key):
        relative=Path(entry[key])
        path=(manifest_path.parent/relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(manifest_path.parent):
            raise ValueError("Native replay path escapes input directory")
        return json.loads(path.read_bytes())

    replay_dir=out.with_name(out.name+"_replay")
    replay_dir.mkdir(parents=True,exist_ok=False)
    current=checkpoint_path
    recovered=[]
    origin_symbols=set(load_checkpoint(checkpoint_path)[3])
    for entry,session in zip(manifest["days"],expected,strict=True):
        historical=session!=day
        target=replay_dir/session if historical else out
        packet=opening_packets.get(session) if historical else current_packet
        quotes=reconcile_replay_roster(current,read(entry,"quotes"),session,
                                       replay_dir/"native-supplements"/session,origin_symbols)
        result=build(root,current,quotes,read(entry,"hedge"),session,
                     "close_confirmed",target,now=now,calendar_sessions=calendar_sessions,
                     opening_packet=packet,historical=historical,verify_risk=verify_risk)
        if not historical:
            break
        if result.get("status")!="OK" or result.get("checkpoint")!="checkpoint.json":
            raise ValueError(f"Unable to reconstruct {session} from original dated evidence: "
                             +str(result.get("calculation_error") or [r["reason"] for r in result["versions"]]))
        rebuilt=target/"checkpoint.json"
        recovered.append(dict(date=session,checkpoint_sha256=digest(rebuilt.read_bytes()),
                              previous_checkpoint_sha256=digest(current.read_bytes()),
                              relative_directory=session))
        current=rebuilt
    receipt=dict(schema="microcap_close_replay_pending_v1",anchor_date=anchor,target_date=day,
                 start_checkpoint_sha256=digest(checkpoint_path.read_bytes()),
                 manifest_sha256=digest(manifest_path.read_bytes()),recovered=recovered)
    write_json(replay_dir/"source_replay_receipt.json",receipt)
    result["replay"]=receipt
    if recovered:
        result["warnings"].append("早前缺口已逐日按原始收盘行情补齐，补齐日的信号按事后重算标注。")
    write_json(out/"result.json",result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "checkpoint", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--quotes", type=Path)
    parser.add_argument("--hedge", type=Path)
    parser.add_argument("--from-checkpoint", action="store_true")
    parser.add_argument("--replay-manifest", type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--mode", choices=("intraday", "close_confirmed"), required=True)
    args = parser.parse_args(argv)
    current_packet=os.environ.get("OPENING_PACKET")
    opening_packets=json.loads(os.environ.get("OPENING_PACKETS_BY_SESSION") or "{}")
    if not isinstance(opening_packets,dict) or len(opening_packets)>7:
        raise ValueError("Invalid dated pre-open receipt map")
    if args.date in opening_packets:
        primary=json.loads(current_packet) if current_packet and current_packet.startswith("{") else current_packet
        if primary not in (None,"") and primary!=opening_packets[args.date]:
            raise ValueError("Direct pre-open packet conflicts with the dated record")
        current_packet=opening_packets[args.date]
    sys.path.insert(0, str(args.root.resolve()))
    if args.from_checkpoint:
        if args.mode != "close_confirmed" or args.quotes or args.hedge or args.replay_manifest:
            parser.error("--from-checkpoint requires close_confirmed without new quotes or hedge")
        result = saved_close_result(args.checkpoint, args.date, args.out)
    elif args.replay_manifest:
        if args.mode!="close_confirmed":
            parser.error("Dated recovery is limited to independently confirmed close observations")
        result=replay_from_manifest(args.root,args.checkpoint,args.replay_manifest,args.date,args.out,
                                    opening_packets=opening_packets,current_packet=current_packet,verify_risk=True)
    else:
        if not args.quotes:
            parser.error("--quotes is required for a new daily calculation")
        result = build(args.root, args.checkpoint, json.loads(args.quotes.read_bytes()),
                       json.loads(args.hedge.read_bytes()) if args.hedge else None,
                       args.date,args.mode,args.out,opening_packet=current_packet,verify_risk=True)
    print(json.dumps({"status": result["status"], "result": str(args.out / "result.json")}))
    return 0  # Valid partial reports are deliverable; each component has status.


if __name__ == "__main__":
    raise SystemExit(main())
