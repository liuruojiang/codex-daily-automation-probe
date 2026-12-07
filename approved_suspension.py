"""Bind the exact 688121 public issuer notices to native archived trade evidence."""
from datetime import date, datetime
from hashlib import file_digest, sha256
from pathlib import Path
from zipfile import ZipFile
import csv
import io
import json
import os
import sys
import tempfile

import pandas as pd

SYMBOL = "688121"
TARGET = "2026-12-04"
LAST_TRADE = "2026-10-28"
HALTED_FROM = "2026-10-29"
ARCHIVE_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
SUSPENSION_PROOF_SHA = "3ded862a07002b0086fd47718f67450289633ae2eb9b3b6218887ee9c2e0e678"
DOCUMENTS = {
    "halt.html": {
        "url": "https://epaper.cs.com.cn/zgzqb/html/2026-10/29/nw.D110000zgzqb_20261029_7-B020.htm",
        "sha256": "87a8d60d6c609f02f2a6ddc188f548b97ba6700132de5bcf857a5d0129914b3e",
    },
    "removal.html": {
        "url": "https://epaper.cs.com.cn/zgzqb/html/2026-11/28/nw.D110000zgzqb_20261128_3-B012.htm",
        "sha256": "68abd2b992ee4ccf80cf0a3570fad51cb9461ef292f09bf0847be39860250886",
    },
}


def fingerprint(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode()


def verify_documents(directory):
    for name, source in DOCUMENTS.items():
        if fingerprint(directory / name) != source["sha256"]:
            raise ValueError("The public issuer notice bytes differ: " + name)


def apply_suspension(strategy, directory, target):
    from scripts.exchange_calendar import sessions_for_day
    from scripts.tradeability_evidence import enrich_price_with_trade_status

    verify_documents(directory)
    if target != TARGET or datetime.now().astimezone() < datetime.fromisoformat(TARGET + "T15:00:00+08:00"):
        raise ValueError("Reviewed suspension applies only to the fixed complete December 4 scope")
    cache = strategy / ".microcap_index_cache"
    base = cache / "trade_status"
    master_path = cache / "security_master.csv"
    sidecar = base / (SYMBOL + ".json")
    prices = cache / "prices_raw" / (SYMBOL + ".csv")
    original_master, original_sidecar = master_path.read_bytes(), sidecar.read_bytes()
    rows = list(csv.DictReader(io.StringIO(original_master.decode("utf-8-sig"))))
    matches = [row for row in rows if row["symbol"].zfill(6) == SYMBOL]
    record = json.loads(original_sidecar)
    price = pd.read_csv(prices, parse_dates=["date"])
    if (len(matches) != 1 or matches[0]["exchange"] != "SSE" or matches[0]["list_date"] != "2021-09-06"
            or matches[0]["delist_date"] or record["lifecycle"].get("delist_date")
            or price.empty or not price.date.is_monotonic_increasing or price.date.duplicated().any()
            or price.date.iloc[-1].date().isoformat() != LAST_TRADE or float(price.close_raw.iloc[-1]) != 0.4
            or fingerprint(prices) != record["raw_price_sha256"]):
        raise ValueError("The sealed 688121 raw prices or legacy security lifecycle differ")
    sessions = pd.DatetimeIndex(sessions_for_day(date.fromisoformat(target)))
    suspension = sessions[(sessions >= HALTED_FROM) & (sessions < target)]
    expected = tuple(suspension.strftime("%Y-%m-%d"))
    if not expected or expected[0] != HALTED_FROM or expected[-1] != "2026-12-03" or pd.Timestamp(target) not in sessions:
        raise ValueError("Independent calendar disagrees with the reviewed suspension boundaries")

    document_dir = base / "reviewed_cold_688121"
    document_dir.mkdir()
    proofs = {}
    for name, source in DOCUMENTS.items():
        destination = document_dir / name
        destination.write_bytes((directory / name).read_bytes())
        proofs[name] = {"path": destination.relative_to(base).as_posix(), "sha256": source["sha256"]}
    reviews = record.setdefault("reviewed_suspensions", [])
    if any(item["date"] in expected for item in reviews):
        raise ValueError("Reviewed suspension would overwrite prior source evidence")
    for day in expected:
        review = document_dir / (day + ".json")
        review.write_bytes(json_bytes({
            "symbol": SYMBOL, "date": day, "status": "official_suspension",
            "document_sha256": DOCUMENTS["halt.html"]["sha256"],
            "source_url": DOCUMENTS["halt.html"]["url"],
            "rationale": "Issuer notice 2026-118 fixes the start; issuer notice 2026-128 fixes removal and excludes a delisting trading period.",
            "removal_notice": proofs["removal.html"],
        }))
        reviews.append({"date": day, "document": proofs["halt.html"],
                        "review": {"path": review.relative_to(base).as_posix(), "sha256": fingerprint(review)}})

    matches[0]["delist_date"] = target
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    record["lifecycle"]["delist_date"] = target
    master_path.write_bytes(output.getvalue().encode())
    sidecar.write_bytes(json_bytes(record))
    try:
        master = pd.read_csv(master_path, dtype={"symbol": str})
        verified = enrich_price_with_trade_status(root=strategy, symbol=SYMBOL, raw_path=prices,
                                                   price=price, master=master, trading_dates=sessions,
                                                   require_evidence=True)
        tail = verified.loc[verified.date >= HALTED_FROM]
        status_dates = set(verified.attrs["verified_trade_status_dates"])
        if (tuple(tail.date.dt.strftime("%Y-%m-%d")) != expected
                or not tail.tradestatus.eq(0).all() or not tail.close_raw.eq(0.4).all()
                or not {LAST_TRADE, *expected} <= status_dates
                or not bool(verified.loc[verified.date == LAST_TRADE, "tradestatus"].eq(1).all())
                or fingerprint(prices) != record["raw_price_sha256"]):
            raise ValueError("Native readback did not prove every reviewed non-trading session or the original terminal trade")
    except Exception:
        master_path.write_bytes(original_master)
        sidecar.write_bytes(original_sidecar)
        raise
    return {
        "symbol": SYMBOL, "target": target, "status": "native_official_suspension_verified",
        "only_in_isolated_cold_runtime": True, "raw_prices_unchanged": True,
        "raw_sha256": record["raw_price_sha256"], "sidecar_sha256": fingerprint(sidecar),
        "last_trade": LAST_TRADE, "last_close": 0.4, "delisted_from": target, "suspended_sessions": expected,
        "exchange": "SSE", "documents": DOCUMENTS,
        "exchange_decision_url": "https://www.sse.com.cn/disclosure/announcement/listing/stock/c/c_20261127_10839297.shtml",
    }


def install_verified_suspension(strategy, target):
    source = Path(os.environ["MICROCAP_SUSPENSION_CHECKPOINT"])
    expected = json.loads(source.read_bytes())
    if fingerprint(source) != SUSPENSION_PROOF_SHA:
        raise ValueError("The admitted standalone suspension receipt has changed")
    actual = apply_suspension(strategy, source.parent / "issuer-documents", target)
    if {**actual, "source_archive_sha256": ARCHIVE_SHA} != {**expected, "suspended_sessions": tuple(expected["suspended_sessions"])}:
        raise ValueError("The native suspension readback disagrees with the independently obtained receipt")
    return actual


def rebuild_suspension_metadata(strategy, scratch, evidence, target, frequency, proof):
    from cold_market_metadata import build_frozen_metadata

    destination = scratch / "suspension-security-meta"
    build_frozen_metadata(strategy, frequency, target, destination, [SYMBOL], evidence)
    cache = strategy / ".microcap_index_cache"
    candidate = destination / (SYMBOL + ".json")
    metadata = json.loads(candidate.read_bytes())
    if metadata["delist_date"] != target or metadata["last_trade_date"] != LAST_TRADE:
        raise ValueError("The native metadata dates disagree with the official delisting interval")
    candidate.replace(cache / "security_meta" / candidate.name)
    (evidence / "verified-suspension-consumed.json").write_bytes(json_bytes(proof))


def bind_cached_only_stock_gate(strategy, target, proof):
    from scripts import stock_daily_inputs
    from scripts.tradeability_evidence import enrich_price_with_trade_status

    native = stock_daily_inputs._one

    def verify(root, symbol, request_target, sessions, master, provider, allow_network, force_source_query):
        if Path(root).resolve() != strategy.resolve() or request_target != target or force_source_query:
            raise ValueError("Cold archive attempted a stock read outside the admitted root or date")
        if symbol != SYMBOL:
            return native(root, symbol, target, sessions, master, provider, False, False)
        cache = strategy / ".microcap_index_cache"
        raw = cache / "prices_raw" / (symbol + ".csv")
        sidecar = cache / "trade_status" / (symbol + ".json")
        if (fingerprint(raw) != proof["raw_sha256"] or fingerprint(sidecar) != proof["sidecar_sha256"]
                or fingerprint(cache / "security_master.csv") != master.attrs["source_sha256"]):
            raise ValueError("The proved 688121 native source inputs changed")
        price = pd.read_csv(raw, parse_dates=["date"])
        output = enrich_price_with_trade_status(root=strategy, symbol=symbol, raw_path=raw, price=price,
                                                 master=master, trading_dates=sessions, require_evidence=True)
        tail = output.loc[output.date >= HALTED_FROM]
        if (tuple(tail.date.dt.strftime("%Y-%m-%d")) != proof["suspended_sessions"]
                or not tail.tradestatus.eq(0).all() or not tail.close_raw.eq(proof["last_close"]).all()):
            raise ValueError("The earlier official suspension proof did not survive consumption")
        return {"symbol": symbol, "status": proof["status"], "target": target,
                "raw_sha256": proof["raw_sha256"], "sidecar_sha256": proof["sidecar_sha256"]}

    stock_daily_inputs._one = verify


def extract_seed(source, root):
    if fingerprint(source) != ARCHIVE_SHA:
        raise ValueError("The original stock inputs archive differs")
    with ZipFile(source) as archive:
        manifest = json.loads(archive.read("top100_realtime_state_manifest.json"))
        hashes = {item["path"]: item["sha256"] for item in manifest["files"]}
        cache = ".microcap_index_cache"
        included = [f"{cache}/security_master.csv", f"{cache}/prices_raw/{SYMBOL}.csv",
                    f"{cache}/trade_status/{SYMBOL}.json"]
        included.extend(path for path in hashes if path.startswith(f"{cache}/trade_status/")
                        and "/" in path.removeprefix(f"{cache}/trade_status/"))
        for name in included:
            destination = root / name
            if not destination.resolve().is_relative_to(root):
                raise ValueError("Archive evidence escaped its isolated input directory")
            payload = archive.read(name)
            if sha256(payload).hexdigest() != hashes[name]:
                raise ValueError("Archived stock evidence file identity differs")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)


if __name__ == "__main__":
    strategy, source, evidence = [Path(item).resolve() for item in sys.argv[1:]]
    sys.path.insert(0, str(strategy))
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
        root = Path(temp).resolve()
        extract_seed(source, root)
        proof = apply_suspension(root, evidence / "issuer-documents", TARGET)
        proof["source_archive_sha256"] = ARCHIVE_SHA
        (evidence / "native-suspension-proof.json").write_bytes(json_bytes(proof))