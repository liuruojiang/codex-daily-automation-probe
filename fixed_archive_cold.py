"""Run the native cold building stages against a fixed, independently closed session."""
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import json
import os
import shutil

from notice_recovery import sha_file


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


def restore_protected_hedge_prices(root, base, panel, original, consumed, target):
    import pandas as pd
    from scripts.index_history_preflight import preserve_existing_closes

    relative = panel.resolve().relative_to(root).as_posix()
    with ZipFile(original) as archive:
        manifest = json.loads(archive.read("top100_realtime_state_manifest.json"))
        expected = next(item["sha256"] for item in manifest["files"] if item["path"] == relative)
        raw = archive.read(relative)
        if sha256(raw).hexdigest() != expected:
            raise ValueError("Archived hedge panel differs from its manifest")
    column = base.HEDGE_COLUMN
    archived = pd.read_csv(BytesIO(raw), parse_dates=["date"])
    rebuilt = pd.read_csv(panel, parse_dates=["date"])
    boundary = pd.Timestamp(consumed)
    if archived.date.max() != boundary or rebuilt.date.max() != pd.Timestamp(target):
        raise ValueError("Protected and resumed hedge panels have the wrong dates")
    protected = rebuilt.date <= boundary
    pd.testing.assert_series_equal(archived.date, rebuilt.loc[protected, "date"].reset_index(drop=True))
    closes = rebuilt.loc[protected, ["date", column]].rename(columns={column: "close"})
    available = closes.close.notna()
    if not available.reset_index(drop=True).equals(archived[column].notna()):
        raise ValueError("Protected hedge history changed which sessions have a quoted close")
    restored = preserve_existing_closes(closes.loc[available], archived, column)
    changed = int((closes.loc[available, "close"] != restored.close).sum())
    rebuilt.loc[restored.index, column] = restored.close.to_numpy()
    base.validate_panel_exchange_sessions(rebuilt, panel)
    base._atomic_to_csv(rebuilt, panel, index=False, encoding="utf-8")
    written = pd.read_csv(panel, parse_dates=["date"])
    pd.testing.assert_series_equal(written.loc[protected, column].reset_index(drop=True), archived[column])
    return {"archived_panel_sha256": expected, "protected_through": consumed.isoformat(),
            "changed_closes": changed, "maximum_precision_difference": restored.attrs["canonical_max_precision_difference"],
            "new_closes": int((~protected).sum())}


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
    args.allow_full_rebuild = True
    paths = base.build_output_paths(base.DEFAULT_OUTPUT_PREFIX)
    from factor_source_checkpoint import restore_checkpoint, verify_restored_checkpoint, write_checkpoint
    from parallel_cold_panels import bind_isolated_process_panels

    frequency = base.freq_mod
    symbols = frequency.load_universe()
    if len(symbols) != 5439 or len(set(symbols)) != 5439:
        raise ValueError("The fixed archive does not contain its exact native scope")
    prior = os.environ.get("MICROCAP_FACTOR_CHECKPOINT")
    restored = None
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

    checkpoint = os.environ.get("MICROCAP_PROXY_CHECKPOINT")
    if checkpoint:
        import pandas as pd

        print("[realtime-state] phase=restore_computed_proxy_and_protected_hedge", flush=True)
        end, panel = pd.Timestamp(target), paths["panel_shadow"]
        count = restore_proxy_inputs(root, paths, args, target, Path(checkpoint),
                                     os.environ["MICROCAP_PROXY_RECEIPT_SHA256"])
        hedge = restore_protected_hedge_prices(root, base, panel, scratch / "original.zip", consumed, target)
        print("[realtime-state] phase=verify_reused_proxy_raw_input_lineage", flush=True)
        refresh_and_preserve(end, args.max_workers)
        meta = json.loads(paths["proxy_meta"].read_bytes())
        if not base.proxy_meta_matches_execution_model(meta):
            raise ValueError("Resumed proxy does not match the native rebuilt input fingerprints")
        base.rebuild_costed_nav_from_proxy_turnover(args, paths, panel, target_end_date=end)
        base.assert_proxy_tail_is_actionable(args.index_csv, end)
        args.allow_full_rebuild = False
        (evidence / "resumed-proxy.json").write_text(json.dumps({"reused_inputs": count,
            "native_issuer_panels_recomputed": 0, "hedge": hedge}, indent=2))
    else:
        print("[realtime-state] phase=build_independently_dated_hedge_panel", flush=True)
        panel, end = base.build_refreshed_panel_shadow(args, paths, archive_session=target)
        if end.date() != target:
            raise ValueError("Native hedge panel does not match the fixed archived session")
        base.refresh_price_cache_tail = refresh_and_preserve
        base.ensure_strategy_files.__globals__["refresh_price_cache_tail"] = refresh_and_preserve
        bind_isolated_process_panels(frequency, evidence)
        print("[realtime-state] phase=rebuild_fixed_dated_proxy_state", flush=True)
        base.ensure_strategy_files(args, paths, panel, end)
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
