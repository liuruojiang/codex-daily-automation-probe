"""Expose authenticated share data through each issuer's actual listing horizon."""
from datetime import date
import json

import pandas as pd


def bind_completed_share_sources(strategy, v20, target):
    from scripts.exchange_calendar import sessions_for_day
    from scripts.share_change_source import verify_share_cache

    cache = strategy / ".microcap_index_cache"
    master = pd.read_csv(cache/"security_master.csv",dtype={"symbol":str}).set_index("symbol")
    sessions = sessions_for_day(date.fromisoformat(target))
    required = {}
    for symbol,row in master.iterrows():
        if pd.notna(row["delist_date"]) and str(row["delist_date"]) <= target:
            end = date.fromisoformat(str(row["delist_date"]))
            required[symbol] = max(session.isoformat() for session in sessions if session < end)

    def verified_share_history(symbol, start_date, end_date, force_refresh=False):
        symbol = str(symbol).zfill(6)
        path = cache/"share_change"/f"{symbol}.csv"
        state = json.loads((cache/"share_sources"/f"{symbol}.json").read_bytes())
        end = pd.Timestamp(end_date).date().isoformat()
        required_cutoff = min(end, required.get(symbol,end))
        if state["query_end"] < required_cutoff:
            raise ValueError("Share checkpoint does not cover the native requested horizon: "+symbol)
        verify_share_cache(root=strategy,symbol=symbol,as_of=state["query_end"])
        values = pd.read_csv(path,parse_dates=["change_date"])
        return values.loc[values.change_date <= pd.Timestamp(end)].copy()

    v20.base_mod.fetch_mod.fetch_share_change = verified_share_history
