"""Use only an existing reviewed exchange delisting to bound native daily stock requests."""
import os


def confirmed_delist_cutoff(strategy, target):
    from scripts.scoped_cap_boundary import missing_active_coverage
    import pandas as pd

    symbol = "002731"
    master = pd.read_csv(strategy / ".microcap_index_cache/security_master.csv",dtype={"symbol":str})
    master["symbol"] = master["symbol"].str.zfill(6)
    present = set(master["symbol"]) - {symbol}
    missing_before, _ = missing_active_coverage(strategy, master, "2026-11-12", present, set())
    missing_at_target, evidence = missing_active_coverage(strategy, master, target, present, set())
    if symbol not in missing_before or symbol in missing_at_target or not evidence:
        raise ValueError("Reviewed 002731 delisting is not applicable to the exact sealed master")
    return {"symbol":symbol,"last_trading_session":"2026-11-12","delisted_from":"2026-11-13",
            "source_files":evidence}


def bounded_daily_request(native, symbol, args, known_delist):
    if symbol != known_delist["symbol"]:
        return native(*args)
    import pandas as pd

    root, _, target, sessions, master, get_provider, allow_network, force_source_query = args
    protected = known_delist["last_trading_session"]
    if target < protected:
        return native(*args)
    row = native(root, symbol, protected, sessions[sessions <= pd.Timestamp(protected)],
                 master, get_provider, allow_network, force_source_query)
    return dict(row, requested_market_session=target, verified_through_lifecycle=protected,
                reviewed_exchange_delist=known_delist["delisted_from"])


def with_vetted_alternative(native, args, primary):
    if str(primary) not in {
        "Daily provider omitted/added exchange sessions; suspension cannot be inferred",
        "Daily provider query failed, empty, or wrong schema; group stopped",
    }:
        raise primary
    selected = os.environ.get("MICROCAP_DAILY_STOCK_PROVIDER")
    if selected not in (None,"baostock"):
        raise primary
    os.environ["MICROCAP_DAILY_STOCK_PROVIDER"] = "tencent"
    try:
        return native(*args)
    finally:
        if selected is None:
            os.environ.pop("MICROCAP_DAILY_STOCK_PROVIDER",None)
        else:
            os.environ["MICROCAP_DAILY_STOCK_PROVIDER"] = selected
