"""Read official Shanghai and Shenzhen active listing sets against the frozen archive."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import csv
import io
import json
import subprocess
import sys

from approved_suspension import ARCHIVE_SHA, fingerprint

TARGET = "2026-12-04"
MARKETS = {
    "SSE main": ("ak.stock_info_sh_name_code(symbol='主板A股')", "证券代码", "上市日期", "证券简称"),
    "SSE STAR": ("ak.stock_info_sh_name_code(symbol='科创板')", "证券代码", "上市日期", "证券简称"),
    "SZSE A": ("ak.stock_info_sz_name_code(symbol='A股列表')", "A股代码", "A股上市日期", "A股简称"),
}


def listings(source, evidence, label):
    function, code, listed, name = source
    program = ("import akshare as ak,json; frame=" + function +
               "; print(frame.to_json(orient='records',force_ascii=False,date_format='iso'))")
    output = subprocess.run([sys.executable, "-X", "utf8", "-c", program], encoding="utf-8", check=True,
                            timeout=50, capture_output=True)
    payload = output.stdout.encode()
    columns = json.loads(payload)
    valid = {}
    for row in columns:
        symbol = str(row[code]).split(".")[0].zfill(6)
        day = str(row[listed])[:10]
        if len(symbol) == 6 and symbol.isascii() and symbol.isdigit() and day[:2] in ("19", "20") and day <= TARGET:
            if symbol in valid:
                raise ValueError("Duplicate exact listing symbol")
            valid[symbol] = {"symbol": symbol, "list_date": day, "name": row[name], "source_market": label}
    if len(valid) < 300:
        raise ValueError("Official listing inventory did not reach the expected broad market size")
    (evidence / ("exchange-" + label.replace(" ", "-") + ".json")).write_bytes(payload)
    return valid, sha256(payload).hexdigest()


def main():
    archive_path, evidence = [Path(item).resolve() for item in sys.argv[1:]]
    if fingerprint(archive_path) != ARCHIVE_SHA:
        raise ValueError("The archival population input changed")
    with ZipFile(archive_path) as archive:
        meta = json.loads(archive.read("top100_realtime_state_manifest.json"))
        hashes = {item["path"]: item["sha256"] for item in meta["files"]}
        master_path = ".microcap_index_cache/security_master.csv"
        payload = archive.read(master_path)
        if sha256(payload).hexdigest() != hashes[master_path]:
            raise ValueError("Archive security master identity differs")
        held_master = {row["symbol"].zfill(6): row for row in csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))}
    evidence_map = {
        "raw": ".microcap_index_cache/prices_raw/{symbol}.csv",
        "shares": ".microcap_index_cache/share_change/{symbol}.csv",
        "factors": ".microcap_index_cache/return_basis/sources/{symbol}/qfq.js",
    }
    present = sorted(item["list_date"] for item in held_master.values()
                     if item["exchange"] in ("SSE","SZSE") and item["list_date"])
    report = {"archive_sha256": ARCHIVE_SHA, "target": TARGET,
              "listed_date_max_in_archive_sse_szse_master": present[-1], "markets": {}}
    for name, source in MARKETS.items():
        try:
            verified, digest = listings(source, evidence, name)
            missing = []
            for symbol, item in verified.items():
                components = [kind for kind, pattern in evidence_map.items() if pattern.format(symbol=symbol) not in hashes]
                if components or symbol not in held_master:
                    missing.append({**item, "master_missing": symbol not in held_master, "absent_evidence": components})
            report["markets"][name] = {"ok": True, "snapshot_sha256": digest, "official_symbols": len(verified),
                                       "recent_active_missing": sorted(missing, key=lambda row: (row["list_date"], row["symbol"]))}
        except (ValueError, KeyError, subprocess.SubprocessError) as error:
            report["markets"][name] = {"ok": False, "reason": type(error).__name__}
        (evidence / "master-cohort-audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    if not any(report["markets"][name]["ok"] for name in MARKETS):
        raise ValueError("No exchange inventory could be independently read")


if __name__ == "__main__":
    main()