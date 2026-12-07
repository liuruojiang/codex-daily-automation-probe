"""Apply the pinned, previously reviewed exchange lifecycle in an isolated cold runtime."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import csv
import io
import json
import os

from cold_market_metadata import build_frozen_metadata
from reviewed_lifecycle import confirmed_delist_cutoff


def apply_reviewed_delisting(strategy, scratch, evidence, target, frequency):
    proof = confirmed_delist_cutoff(strategy, target)
    symbol = proof["symbol"]
    terminal = date.fromisoformat(proof["last_trading_session"])
    removed = date.fromisoformat(proof["delisted_from"])
    if terminal >= removed:
        raise ValueError("Reviewed last trade does not precede exchange removal")
    cache = strategy / ".microcap_index_cache"
    master = cache / "security_master.csv"
    sidecar = cache / "trade_status" / (symbol + ".json")
    prices = cache / "prices_raw" / (symbol + ".csv")
    old_master = master.read_bytes()
    old_sidecar = sidecar.read_bytes()
    rows = list(csv.DictReader(io.StringIO(old_master.decode("utf-8-sig"))))
    affected = [row for row in rows if row["symbol"].zfill(6)==symbol]
    raw_price_dates = [date.fromisoformat(row["date"]) for row in csv.DictReader(
        io.StringIO(prices.read_bytes().decode("utf-8-sig")))]
    sidecar_record = json.loads(old_sidecar)
    if (len(affected)!=1 or affected[0]["delist_date"] or sidecar_record["lifecycle"]["delist_date"] not in (None, "")
            or not raw_price_dates or max(raw_price_dates)!=terminal):
        raise ValueError("Exact reviewed archived issuer raw-price/lifecycle boundary differs")
    if sha256(prices.read_bytes()).hexdigest()!=sidecar_record["raw_price_sha256"]:
        raise ValueError("Verified issuer raw prices no longer match their native sidecar")
    affected[0]["delist_date"] = removed.isoformat()
    string = io.StringIO(newline="")
    csv_writer = csv.DictWriter(string,fieldnames=list(rows[0]),lineterminator="\n")
    csv_writer.writeheader()
    csv_writer.writerows(rows)
    sidecar_record["lifecycle"]["delist_date"] = removed.isoformat()
    proposed = {master:string.getvalue().encode(),
                sidecar:json.dumps(sidecar_record,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()}
    prepared = scratch / "reviewed-delisting"
    prepared.mkdir()
    originals = {master:old_master,sidecar:old_sidecar}
    for path, payload in originals.items():
        (prepared / ("before-" + path.name)).write_bytes(payload)
    for path, payload in proposed.items():
        (prepared / ("new-" + path.name)).write_bytes(payload)
    try:
        for path in proposed:
            os.replace(prepared / ("new-" + path.name),path)
        frequency.load_security_master.__globals__["_SECURITY_MASTER_MEMO"] = None
        destination = prepared / "security-meta"
        build_frozen_metadata(strategy,frequency,target,destination,[symbol],evidence)
        native_meta = json.loads((destination / (symbol + ".json")).read_bytes())
        if native_meta["delist_date"] != removed.isoformat() or native_meta["last_trade_date"] != terminal.isoformat():
            raise ValueError("Native rebuilt metadata disagrees with the exchange delisting")
        os.replace(destination / (symbol + ".json"),cache / "security_meta" / (symbol + ".json"))
    except Exception:
        for path, original in originals.items():
            if path.read_bytes() == proposed[path]:
                os.replace(prepared / ("before-" + path.name),path)
        raise
    scope = {**proof,"only_in_isolated_cold_runtime":True,"target":target,
             "original_raw_price_sha256":sidecar_record["raw_price_sha256"],
             "source_changes":{p.name:{"before":sha256(originals[p]).hexdigest(),
                                       "after":sha256(proposed[p]).hexdigest()} for p in originals}}
    (evidence / "reviewed-delisting-applied.json").write_text(json.dumps(scope,indent=2))
    return scope
