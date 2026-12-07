"""Check the cloud factor provider and whether the seed includes the new Shanghai IPO."""
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import csv
import io
import json
import sys
import tempfile

import pandas as pd

from approved_suspension import ARCHIVE_SHA, fingerprint

TARGET = "2026-12-04"
IPO = "688845"
SAMPLE = ("000001", "600000", "002731", "688121")
STOCK_SHA = "96a8e30f1ce35c2efb4603f645740aa2663d141f5d0d893db646e87b7e98bd49"


def main():
    strategy, archive_path, stock_path, evidence = map(lambda item: Path(item).resolve(), sys.argv[1:])
    sys.path.insert(0, str(strategy))
    from scripts.exchange_calendar import sessions_for_day
    from scripts.share_change_source import refresh_share_change, verify_share_cache
    from scripts.stock_return_basis_store import load_or_build
    from scripts.stock_daily_inputs import FIELDS
    from scripts.tradeability_evidence import enrich_price_with_trade_status

    if (fingerprint(archive_path), fingerprint(stock_path)) != (ARCHIVE_SHA, STOCK_SHA):
        raise ValueError("Probe inputs differ from the specific isolated archive and native market delta")
    with tempfile.TemporaryDirectory() as temporary, ZipFile(archive_path) as archive, ZipFile(stock_path) as changes:
        root = Path(temporary).resolve()
        stock_manifest = json.loads(changes.read("stock-delta-manifest.json"))
        original = json.loads(archive.read("top100_realtime_state_manifest.json"))
        original_hashes = {item["path"]: item["sha256"] for item in original["files"]}

        def read_member(name):
            if name in stock_manifest["files"]:
                source, expected = changes, stock_manifest["files"][name]
            else:
                source, expected = archive, original_hashes[name]
            raw = source.read(name)
            if sha256(raw).hexdigest() != expected:
                raise ValueError("Archive member changed: " + name)
            return raw

        sessions = [value.isoformat() for value in sessions_for_day(date.fromisoformat(TARGET))]
        cache = ".microcap_index_cache"
        master = list(csv.DictReader(io.StringIO(read_member(cache + "/security_master.csv").decode("utf-8-sig"))))
        symbols = {row["symbol"].zfill(6): row for row in master}
        ipo = {"symbol": IPO, "official_listing_session": "2026-12-02", "issuer_post_ipo_total_shares": 151033334,
               "issuer_listing_url": "https://static.cninfo.com.cn/finalpage/2026-12-01/1225697680.PDF",
               "seed_master_rows": int(IPO in symbols), "seed_has_price": f"{cache}/prices_raw/{IPO}.csv" in original_hashes,
               "seed_has_share": f"{cache}/share_change/{IPO}.csv" in original_hashes,
               "seed_has_factor": f"{cache}/return_basis/sources/{IPO}/qfq.js" in original_hashes}
        report = {"archive_sha256": ARCHIVE_SHA, "target": TARGET, "started_at": datetime.now().astimezone().isoformat(),
                  "new_listing_boundary": ipo, "factors": {}}

        def save():
            (evidence / "source-frontier.json").write_text(json.dumps(report, indent=2))

        for symbol in SAMPLE:
            price = root / f"original-raw/{symbol}.csv"
            price.parent.mkdir(exist_ok=True)
            price.write_bytes(read_member(f"{cache}/prices_raw/{symbol}.csv"))
            factor_root = root / (cache + "/return_basis")
            folder = factor_root / "sources" / symbol
            folder.mkdir(parents=True, exist_ok=True)
            for kind in ("qfq", "hfq"):
                for ending in ("js", "json"):
                    name = f"{cache}/return_basis/sources/{symbol}/{kind}.{ending}"
                    (folder / (kind + "." + ending)).write_bytes(read_member(name))
            lifecycle = {"002731": "2026-11-13", "688121": "2026-12-04"}.get(symbol, symbols[symbol]["delist_date"] or None)
            before = datetime.now().astimezone().isoformat()
            try:
                frame, manifest = load_or_build(basis_root=factor_root, symbol=symbol, raw_path=price,
                                                as_of=TARGET, sessions=sessions, list_date=symbols[symbol]["list_date"],
                                                delist_date=lifecycle, allow_network=True)
                report["factors"][symbol] = {"ok": True, "rows": len(frame), "manifest": manifest,
                                            "started_at": before}
            except Exception as error:
                report["factors"][symbol] = {"ok": False, "error": type(error).__name__, "reason": str(error)[:170],
                                            "started_at": before}
            report["factors"][symbol]["finished_at"] = datetime.now().astimezone().isoformat()
            save()

        ipo_root = root / "new-issuer"
        ipo_cache = ipo_root / cache
        for name in ("prices_raw", "trade_status", "share_change"):
            (ipo_cache / name).mkdir(parents=True, exist_ok=True)
        import baostock as bs
        try:
            login = bs.login()
            if login.error_code != "0":
                raise ValueError("Native raw market login failed")
            values = bs.query_history_k_data_plus("sh." + IPO, FIELDS, start_date=ipo["official_listing_session"],
                                                  end_date=TARGET, frequency="d", adjustflag="3")
            records = []
            while values.error_code == "0" and values.next():
                records.append(values.get_row_data())
            if values.error_code != "0" or values.fields != FIELDS.split(","):
                raise ValueError("Native IPO price schema or source failed")
            market_days = [day for day in sessions if ipo["official_listing_session"] <= day <= TARGET]
            rows = [dict(zip(values.fields, value, strict=True)) for value in records]
            if [row["date"] for row in rows] != market_days or any(row["tradestatus"] != "1" or row["isST"] != "0"
                                                                 for row in rows):
                raise ValueError("Active IPO rows do not match its listing dates and status")
            raw = pd.DataFrame([{"date": row["date"], "close_raw": row["close"]} for row in rows])
            raw_path = ipo_cache / "prices_raw" / (IPO + ".csv")
            raw.to_csv(raw_path, index=False, lineterminator="\n")
            provider = {"request": {"code": "sh." + IPO, "adjustflag": "3", "frequency": "d",
                                     "start": ipo["official_listing_session"], "end": TARGET},
                        "error_code": values.error_code, "fields": values.fields, "rows": records}
            provider_path = ipo_cache / "trade_status" / "observed.json"
            provider_path.write_text(json.dumps(provider))
            sidecar = {"schema_version": 1, "symbol": IPO, "raw_price_sha256": fingerprint(raw_path),
                       "lifecycle": {"list_date": ipo["official_listing_session"], "delist_date": ""},
                       "provider_queries": [{"path": provider_path.name, "sha256": fingerprint(provider_path)}]}
            (ipo_cache / "trade_status" / (IPO + ".json")).write_text(json.dumps(sidecar))
            typed = pd.read_csv(raw_path, parse_dates=["date"])
            current = enrich_price_with_trade_status(root=ipo_root, symbol=IPO, raw_path=raw_path, price=typed,
                master=pd.DataFrame([{"symbol": IPO, "list_date": ipo["official_listing_session"], "delist_date": ""}]),
                trading_dates=pd.DatetimeIndex(sessions), require_evidence=True)
            if current.attrs["verified_trade_status_dates"] != market_days or not current.tradestatus.eq(1).all():
                raise ValueError("Native readback could not reproduce the IPO trading dates")
            ipo["observed_raw_prices"] = rows
            ipo["daily_total_caps_cny"] = [float(row["close"]) * ipo["issuer_post_ipo_total_shares"] for row in rows]
        except Exception as error:
            ipo["raw_price_error"] = {"type": type(error).__name__, "reason": str(error)[:170]}
        finally:
            bs.logout()
        save()
        try:
            share_path = ipo_cache / "share_change" / (IPO + ".csv")
            refresh_share_change(root=ipo_root, symbol=IPO, cache_path=share_path, as_of=TARGET, allow_network=True)
            ipo["native_share_proof"] = verify_share_cache(root=ipo_root, symbol=IPO, as_of=TARGET)
        except Exception as error:
            ipo["share_error"] = {"type": type(error).__name__, "reason": str(error)[:170]}
        report["finished_at"] = datetime.now().astimezone().isoformat()
        save()


if __name__ == "__main__":
    main()