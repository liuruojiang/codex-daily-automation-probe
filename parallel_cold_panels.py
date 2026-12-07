"""Execute the native per-issuer reader in separate processes during isolated replay."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context
from pathlib import Path
import json
import os
import time

import pandas as pd

_worker_inputs = None


def read_native_issuer(symbol):
    native_reader, args = _worker_inputs
    return native_reader(symbol, *args)


def build_panels(frequency, args, symbols, max_workers, evidence=None):
    global _worker_inputs
    dates, cap_dates = args[:2]
    population = sorted(str(symbol).zfill(6) for symbol in symbols)
    if len(population) != len(set(population)) or not population:
        raise ValueError("Native isolated panel requires an explicit unique symbol population")
    if _worker_inputs is not None:
        raise RuntimeError("A native isolated panel is already using the process workers")
    workers = min(max_workers, 4, len(os.sched_getaffinity(0)), len(population))
    _worker_inputs = (frequency.load_symbol_cache, args)
    caps = {pd.Timestamp(day): {} for day in cap_dates}
    output = {}
    empty = []
    errors = {}
    completed = 0
    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("fork")) as pool:
            futures = {pool.submit(read_native_issuer, symbol): symbol for symbol in population}
            for future in as_completed(futures):
                requested = futures[future]
                try:
                    result = future.result()
                    if result is None:
                        empty.append(requested)
                    else:
                        symbol, returns, market_cap, buyable, sellable = result
                        if symbol != requested:
                            raise ValueError("The native stock panel reader returned a different symbol")
                        output[symbol] = (returns, buyable, sellable)
                        for day, value in market_cap.items():
                            if pd.notna(value):
                                caps[pd.Timestamp(day)][symbol] = float(value)
                except Exception as error:
                    errors[requested] = type(error).__name__ + ": " + str(error)
                completed += 1
                if evidence and (completed % 128 == 0 or completed == len(population)):
                    progress = dict(requested=len(population), processed=completed,
                                    loaded=len(output), unavailable=len(empty), failed=len(errors), workers=workers)
                    (evidence / "historical-panel-progress.json").write_text(json.dumps(progress, indent=2))
                    print(f"[cold-panel] {completed}/{len(population)} processed; native failures={len(errors)}", flush=True)
    finally:
        _worker_inputs = None

    if errors:
        sample = "; ".join(f"{symbol}: {errors[symbol]}" for symbol in sorted(errors)[:10])
        raise RuntimeError(f"Native isolated panel load failed for {len(errors)} symbols: {sample}")
    ordered = sorted(output)
    frames = tuple(pd.concat([output[symbol][i].rename(symbol) for symbol in ordered], axis=1).reindex(dates)
                   if ordered else pd.DataFrame(index=dates) for i in range(3))
    frames[0].attrs["symbol_load_stats"] = {
        "requested_count": len(population), "loaded_count": len(ordered),
        "legitimately_unavailable_count": len(empty), "legitimately_unavailable": sorted(empty),
        "failure_count": 0, "failures": {},
    }
    return frames[0], caps, frames[1], frames[2]


def bind_isolated_process_panels(frequency, evidence):
    native = frequency.load_cache_panels
    checked = False
    report_path = evidence / "historical-panel-equivalence.json"

    def process_panels(symbols, trading_dates, cap_dates, max_workers=8,
                       trade_constraint_mode=frequency.TRADE_CONSTRAINT_MODE_NEXT_OPEN,
                       exclude_historical_st_from_caps=True):
        nonlocal checked
        args = trading_dates, cap_dates, trade_constraint_mode, exclude_historical_st_from_caps
        if not checked:
            offset = max(len(symbols) // 8, 1)
            sample = sorted(set(symbols[::offset]) | ({"000001", "600000", "002731", "688121"} & set(symbols)))
            start = time.monotonic()
            expected = native(sample, trading_dates, cap_dates, max_workers,
                              trade_constraint_mode, exclude_historical_st_from_caps)
            native_seconds = time.monotonic() - start
            start = time.monotonic()
            actual = build_panels(frequency, args, sample, max_workers)
            process_seconds = time.monotonic() - start
            for i in (0, 2, 3):
                pd.testing.assert_frame_equal(expected[i].sort_index(axis=1), actual[i], check_exact=True)
            if expected[1] != actual[1] or expected[0].attrs["symbol_load_stats"] != actual[0].attrs["symbol_load_stats"]:
                raise ValueError("Native per-symbol panel handling changes the validated sample")
            report_path.write_text(json.dumps(dict(symbols=sample, source="native_archived_market_data",
                market_days=len(trading_dates), rebalance_days=len(cap_dates), full_sample_equal=True,
                native_seconds=native_seconds, process_seconds=process_seconds),indent=2))
            checked = True
        return build_panels(frequency, args, symbols, max_workers, evidence)

    frequency.load_cache_panels = process_panels