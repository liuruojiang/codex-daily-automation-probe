"""Run the native cold building stages against a fixed, independently closed session."""
from datetime import date
from pathlib import Path
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import json
import os
import shutil

from notice_recovery import sha_file


# These two protected close events predate serialization of return_start_date.
# Keep their archived representation; the exact implied date is verified below.
LEGACY_CLOSE_EVENTS = {"2026-11-12", "2026-11-26"}


def archived_table(root, scratch, path):
    import pandas as pd

    name = path.resolve().relative_to(root.resolve()).as_posix()
    with ZipFile(scratch / "original.zip") as archive:
        manifest = json.loads(archive.read("top100_realtime_state_manifest.json"))
        matches = [item["sha256"] for item in manifest["files"] if item["path"] == name]
        raw = archive.read(name)
    if matches != [sha256(raw).hexdigest()]:
        raise ValueError("Protected history file does not match its archive manifest: " + name)
    return pd.read_csv(BytesIO(raw))


def protect_archived_hedge_closes(root, scratch, base, panel_path, consumed):
    import numpy as np
    import pandas as pd

    column = base.HEDGE_COLUMN
    archived = archived_table(root, scratch, panel_path)
    panel = pd.read_csv(panel_path)
    for table in (archived, panel):
        table["date"] = pd.to_datetime(table["date"], errors="raise")
        if table["date"].isna().any() or not table["date"].is_monotonic_increasing or table["date"].duplicated().any():
            raise ValueError("Protected hedge history requires unique increasing dates")
    boundary = pd.Timestamp(consumed)
    old = archived.loc[archived["date"] <= boundary, ["date", column]].set_index("date")[column]
    mask = panel["date"].le(boundary)
    live = panel.loc[mask, ["date", column]].set_index("date")[column]
    if old.empty or old.index[-1] != boundary or not old.index.equals(live.index):
        raise ValueError("Protected hedge history does not cover the same archived dates")
    old = pd.to_numeric(old, errors="raise")
    live = pd.to_numeric(live, errors="raise")
    if not old.isna().equals(live.isna()) or pd.isna(old.iloc[-1]):
        raise ValueError("Protected hedge close coverage changed")
    old_prices, live_prices = old.dropna(), live.dropna()
    if (not np.isfinite(old_prices).all() or not np.isfinite(live_prices).all()
            or (old_prices <= 0).any() or (live_prices <= 0).any()):
        raise ValueError("Invalid protected hedge closes")
    delta = (old_prices - live_prices).abs()
    if (delta > 0.010000001).any():
        raise ValueError("Rebuilt hedge history materially disagrees with the archived closes")
    if delta.ne(0).any():
        panel.loc[mask, column] = old.to_numpy()
        base._atomic_to_csv(panel, panel_path, index=False, encoding="utf-8")
    return {"protected_rows": len(old), "precision_differences": int(delta.ne(0).sum()),
            "max_abs_price_difference": float(delta.max())}


def protect_legacy_turnover_dates(root, scratch, base, turnover_path, panel_path, consumed):
    import pandas as pd

    archived = archived_table(root, scratch, turnover_path)
    rebuilt = pd.read_csv(turnover_path)
    field = "return_start_date"
    key = "rebalance_date"
    boundary = pd.Timestamp(consumed)
    old_mask = pd.to_datetime(archived[key], errors="raise").le(boundary)
    new_mask = pd.to_datetime(rebuilt[key], errors="raise").le(boundary)
    old = archived.loc[old_mask].reset_index(drop=True)
    current = rebuilt.loc[new_mask].reset_index(drop=True)
    if old[key].duplicated().any() or current[key].duplicated().any():
        raise ValueError("Protected turnover events are not unique")
    pd.testing.assert_frame_equal(old.drop(columns=[field]), current.drop(columns=[field]),
                                  check_dtype=False, rtol=1e-12, atol=5e-13)
    days = pd.DatetimeIndex(pd.to_datetime(pd.read_csv(panel_path, usecols=["date"])["date"], errors="raise"))
    if days.hasnans or days.has_duplicates or not days.is_monotonic_increasing:
        raise ValueError("Protected turnover requires a unique increasing session calendar")
    adjusted = []
    for offset in range(len(old)):
        prior, fresh = old.at[offset, field], current.at[offset, field]
        if (pd.isna(prior) and pd.isna(fresh)) or (isinstance(prior, str) and prior == fresh):
            continue
        event = old.at[offset, key]
        idx = days.searchsorted(pd.Timestamp(event), side="right")
        next_session = days[idx].date().isoformat() if idx < len(days) else None
        if (event not in LEGACY_CLOSE_EVENTS or not pd.isna(prior) or not isinstance(fresh, str)
                or fresh != next_session or old.at[offset, "execution_timing"] != "close"
                or old.at[offset, "execution_date"] != event or old.at[offset, "effective_date"] != event):
            raise ValueError("Unreviewed protected turnover start-date difference: " + str(event))
        rebuilt.at[rebuilt.index[new_mask][offset], field] = prior
        adjusted.append(event)
    if adjusted:
        base._atomic_to_csv(rebuilt, turnover_path, index=False, encoding="utf-8")
    return adjusted


def materialize_rebuilt_execution(base, paths, target):
    import pandas as pd

    meta = json.loads(paths["proxy_meta"].read_bytes())
    members = meta["terminal_effective_members"]
    if (meta["terminal_member_derivation"] != "actual_simulate_rebalance_path_final_current_members"
            or meta["terminal_effective_as_of"] != target.isoformat()
            or not isinstance(members, list) or len(members) != base.TOP_N
            or any(not isinstance(symbol, str) or len(symbol) != 6 or not symbol.isascii()
                   or not symbol.isdigit() for symbol in members)
            or len(set(members)) != base.TOP_N):
        raise ValueError("Cold rebuild did not produce a complete dated executed portfolio")
    anchor = pd.Timestamp(target)
    base._write_proxy_effective_members(paths["proxy_effective_members"], anchor, members)
    if base._continuation_members_at_bridge(paths, anchor) != members:
        raise ValueError("Native executed portfolio readback differs from the dated simulation")


def preserve_proxy_checkpoint(root, paths, args, target, evidence):
    files = [args.index_csv, args.costed_nav_csv, *(paths[name] for name in
             ("proxy_meta", "proxy_members", "proxy_effective_members", "proxy_turnover", "panel_shadow"))]
    checkpoint = evidence / "computed-proxy-checkpoint"
    inventory = {}
    for origin in files:
        origin = origin.resolve()
        relative = origin.relative_to(root).as_posix()
        artifact = checkpoint / relative
        artifact.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin, artifact)
        fingerprint = sha_file(origin)
        if sha_file(artifact) != fingerprint:
            raise ValueError("Computed proxy checkpoint changed during preservation: " + relative)
        inventory[relative] = {"sha256": fingerprint, "bytes": artifact.stat().st_size}
    (checkpoint / "receipt.json").write_text(json.dumps({
        "stage": "computed_pending_protected_history_and_receiver_validation",
        "target": target.isoformat(), "files": inventory, "production_writes": False,
    }, indent=2))


def restore_proxy_inputs(root, paths, args, target, checkpoint, expected_receipt):
    files = [args.index_csv, args.costed_nav_csv, *(paths[name] for name in
             ("proxy_meta", "proxy_members", "proxy_effective_members", "proxy_turnover", "panel_shadow"))]
    locations = {origin.resolve().relative_to(root).as_posix(): origin for origin in files}
    raw = (checkpoint / "receipt.json").read_bytes()
    receipt = json.loads(raw)
    if (sha256(raw).hexdigest() != expected_receipt or receipt["target"] != target.isoformat()
            or receipt["production_writes"] is not False or set(receipt["files"]) != set(locations)
            or receipt["stage"] != "computed_pending_protected_history_and_receiver_validation"):
        raise ValueError("Computed proxy checkpoint has an invalid scope or inventory")
    for name, spec in receipt["files"].items():
        source = checkpoint / name
        if source.stat().st_size != spec["bytes"] or sha_file(source) != spec["sha256"]:
            raise ValueError("Computed proxy checkpoint payload differs: " + name)
    for name, path in locations.items():
        if path != args.costed_nav_csv:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checkpoint / name, path)
    return len(locations) - 1


def rebuild_fixed_archive(root, v20, args, target: date, scratch, evidence, consumed: date):
    from run_top100_v1_6_v1_8_realtime_signals import ensure_static_realtime_inputs
    from scripts import realtime_state_bundle as state
    from scripts.st_notice_refresh import freshness_source_files

    state.validate_archive_session(target)
    if not freshness_source_files(root):
        raise RuntimeError("Fixed cold archive must retain exact native ST observation evidence")
    ensure_static_realtime_inputs(force_refresh=False)
    v20._sync_embedded_base_config()
    base = v20.base_mod
    checkpoint = os.environ.get("MICROCAP_PROXY_CHECKPOINT")
    args.allow_full_rebuild = checkpoint is None
    paths = base.build_output_paths(base.DEFAULT_OUTPUT_PREFIX)
    if checkpoint:
        import pandas as pd
        print("[realtime-state] phase=restore_computed_proxy_checkpoint", flush=True)
        panel, end = paths["panel_shadow"], pd.Timestamp(target)
        reused = restore_proxy_inputs(root, paths, args, target, Path(checkpoint),
                                      os.environ["MICROCAP_PROXY_RECEIPT_SHA256"])
        base.validate_panel_exchange_sessions(pd.read_csv(panel), panel)
    else:
        print("[realtime-state] phase=build_independently_dated_hedge_panel",flush=True)
        panel, end = base.build_refreshed_panel_shadow(args, paths, archive_session=target)
    if end.date()!=target:
        raise ValueError("Native hedge panel does not match the fixed archived session")
    history = protect_archived_hedge_closes(root, scratch, base, panel, consumed)
    from factor_source_checkpoint import restore_checkpoint, verify_restored_checkpoint, write_checkpoint
    from parallel_cold_panels import bind_isolated_process_panels

    frequency = base.freq_mod
    symbols = frequency.load_universe()
    if len(symbols) != 5439 or len(set(symbols)) != 5439:
        raise ValueError("The fixed archive does not contain its exact native scope")
    prior = os.environ.get("MICROCAP_FACTOR_CHECKPOINT")
    restored = None
    if checkpoint and not prior:
        raise ValueError("Computed proxy continuation requires the matching factor sources")
    if prior:
        restored = restore_checkpoint(root, scratch, Path(prior), os.environ["MICROCAP_FACTOR_CHECKPOINT_SHA256"],
                                      symbols, target.isoformat())
    refresh = base.refresh_price_cache_tail

    def refresh_and_preserve(*args, **kwargs):
        refresh(*args, **kwargs)
        print("[realtime-state] phase=preserve_verified_ratio_source_checkpoint", flush=True)
        if restored is None:
            write_checkpoint(root, evidence, symbols, target.isoformat())
        else:
            verify_restored_checkpoint(root, restored)

    if checkpoint:
        print("[realtime-state] phase=revalidate_source_lineage_and_recompute_costed_nav", flush=True)
        refresh_and_preserve(end, args.max_workers)
        if not base.proxy_meta_matches_execution_model(json.loads(paths["proxy_meta"].read_bytes())):
            raise ValueError("Computed proxy checkpoint differs from the rebuilt source lineage")
        base.rebuild_costed_nav_from_proxy_turnover(args, paths, panel, target_end_date=end)
        (evidence / "proxy-resumed.json").write_text(json.dumps({"reused_inputs": reused,
            "native_issuer_panels_recomputed": 0, "target": target.isoformat()}, indent=2))
    else:
        base.refresh_price_cache_tail = refresh_and_preserve
        base.ensure_strategy_files.__globals__["refresh_price_cache_tail"] = refresh_and_preserve
        bind_isolated_process_panels(frequency, evidence)
        print("[realtime-state] phase=rebuild_fixed_dated_proxy_state",flush=True)
        base.ensure_strategy_files(args, paths, panel, end)
    history["preserved_legacy_turnover_events"] = protect_legacy_turnover_dates(
        root, scratch, base, paths["proxy_turnover"], panel, consumed)
    (evidence / "protected-source-continuity.json").write_text(json.dumps(history, indent=2))
    materialize_rebuilt_execution(base, paths, target)
    preserve_proxy_checkpoint(root, paths, args, target, evidence)
    print("[realtime-state] phase=validate_fixed_dated_member_context",flush=True)
    context = base.ensure_realtime_query_base_context(args, paths, panel, end)
    members = base.ensure_static_members_fresh(args, paths, panel, end, context)
    state.persist_reference_summary(v20, args, paths, members, target)
    state.materialize_member_cache_inputs(root, base.freq_mod)
    report = state.validate_archive_state(root,target)
    report["errors"].extend(state.validate_reference_summary(root,target))
    report["ok"] = report["ok"] and not report["errors"]
    if not report["ok"]:
        raise RuntimeError("Native fixed-session archived cold check failed: " + str(report["errors"][:4]))
    return report
