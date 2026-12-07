"""Run the native cold building stages against a fixed, independently closed session."""
from datetime import date
from pathlib import Path
import os


def rebuild_fixed_archive(root, v20, args, target: date, scratch, evidence):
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
    print("[realtime-state] phase=build_independently_dated_hedge_panel",flush=True)
    panel, end = base.build_refreshed_panel_shadow(args, paths, archive_session=target)
    if end.date()!=target:
        raise ValueError("Native hedge panel does not match the fixed archived session")
    from factor_source_checkpoint import restore_checkpoint, write_checkpoint
    from parallel_cold_panels import bind_isolated_process_panels

    frequency = base.freq_mod
    symbols = frequency.load_universe()
    if len(symbols) != 5439 or len(set(symbols)) != 5439:
        raise ValueError("The fixed archive does not contain its exact native scope")
    prior = os.environ.get("MICROCAP_FACTOR_CHECKPOINT")
    if prior:
        restore_checkpoint(root, scratch, Path(prior), os.environ["MICROCAP_FACTOR_CHECKPOINT_SHA256"],
                           symbols, target.isoformat())
    refresh = base.refresh_price_cache_tail

    def refresh_and_preserve(*args, **kwargs):
        refresh(*args, **kwargs)
        print("[realtime-state] phase=preserve_verified_ratio_source_checkpoint", flush=True)
        write_checkpoint(root, evidence, symbols, target.isoformat())

    base.refresh_price_cache_tail = refresh_and_preserve
    base.ensure_strategy_files.__globals__["refresh_price_cache_tail"] = refresh_and_preserve
    bind_isolated_process_panels(frequency, evidence)
    print("[realtime-state] phase=rebuild_fixed_dated_proxy_state",flush=True)
    base.ensure_strategy_files(args, paths, panel, end)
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
