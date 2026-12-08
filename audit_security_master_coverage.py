"""Compare a sealed Microcap master with exchange and independent listing sources."""
import csv
from datetime import date, datetime
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from shadow import ARCHIVE_SHA, ARCHIVE_SIZE, ARCHIVE_URL

MASTER = ".microcap_index_cache/security_master.csv"
ARCHIVE_MASTER_SHA = "82995456dc5744ceb3923f3d55a986c0a3eaf97434e76dfc0faf87429dc0e427"
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
CNINFO = "https://www.cninfo.com.cn/new/data/szse_stock.json"
SSE_URL = "https://query.sse.com.cn/sseQuery/commonQuery.do"
SSE_LIST = "https://www.sse.com.cn/assortment/stock/list/share/"
SZSE_URL = "https://www.szse.cn/api/report/ShowReport"
SZSE_LIST = "https://www.szse.cn/market/product/stock/list/index.html"


def fetch(url, headers=None):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    return urlopen(request, timeout=18)


class SealedArchive(io.RawIOBase):
    offset = 0

    def tell(self):
        return self.offset

    def seek(self, amount, whence=0):
        self.offset = (0, self.offset, ARCHIVE_SIZE)[whence] + amount
        return self.offset

    def read(self, size=-1):
        first = self.offset
        end = ARCHIVE_SIZE if size < 0 else min(ARCHIVE_SIZE, first + size)
        if end <= first:
            return b""
        if end - first > 80 * 1024**2:
            raise ValueError("ZIP range exceeds the audit bound")
        with fetch(ARCHIVE_URL, {"Range": f"bytes={first}-{end-1}"}) as response:
            if response.status != 206 or response.headers.get("Content-Range") != f"bytes {first}-{end-1}/{ARCHIVE_SIZE}":
                raise ValueError("The archive server did not return the exact requested byte range")
            raw = response.read(end - first + 1)
        if len(raw) != end - first:
            raise ValueError("Incomplete archive byte range")
        self.offset = end
        return raw


def master_rows(raw):
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    master = {}
    for row in rows:
        code = row["symbol"]
        exchange, board = market_identity(code)
        listed = date.fromisoformat(row["list_date"])
        delisted = date.fromisoformat(row["delist_date"]) if row["delist_date"] else None
        if (row["exchange"], row["board"]) != (exchange, board) or (delisted and delisted <= listed):
            raise ValueError(f"Invalid securities master market or lifecycle: {code}")
        master[code] = row
    if len(master) != len(rows) or len(rows) < 5000:
        raise ValueError("Invalid or incomplete securities master")
    return master


def market_identity(code):
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        raise ValueError(f"Invalid security code: {code}")
    prefixes = {"00": ("SZSE", "主板"), "20": ("SZSE", "主板"), "30": ("SZSE", "创业板"),
                "60": ("SSE", "主板"), "68": ("SSE", "科创板"), "90": ("SSE", "主板")}
    if code[:2] not in prefixes:
        raise ValueError(f"Unrecognized securities master market: {code}")
    return prefixes[code[:2]]


def listing_rows(records, expected, region):
    result = {}
    expected_market = {"主板A股": ("SSE", "主板"), "科创板": ("SSE", "科创板")}
    minimum = {"主板A股": 1500, "科创板": 500, "SZSE": 2500}[region]
    for row in records:
        code = row["code"]
        exchange, board = market_identity(code)
        if ((region == "SZSE" and (exchange != "SZSE" or code.startswith("20")))
                or (region != "SZSE" and (exchange, board) != expected_market[region])
                or code.startswith("90") or row.get("board", board) != board
                or not row["name"] or date.fromisoformat(row["list_date"]).year < 1990):
            raise ValueError(f"Invalid official listing row for {region}: {code}")
        result[code] = row
    if len(result) != len(records) or len(records) != expected or expected < minimum:
        raise ValueError(f"Incomplete official listing for {region}: unique={len(result)}, rows={len(records)}, source_total={expected}")
    return result


def save(evidence, name, value):
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    (evidence / name).write_bytes(raw)
    return sha256(raw).hexdigest()


def sina_shenzhen(evidence):
    from concurrent.futures import ThreadPoolExecutor

    def page(number):
        params = urlencode(dict(page=number, num=80, sort="symbol", asc=1, node="sz_a", symbol="_s_a", _s_r_a="init"))
        with fetch(SINA + "getHQNodeData?" + params) as response:
            return json.loads(response.read().decode("gb18030"))

    with fetch(SINA + "getHQNodeStockCount?node=sz_a") as response:
        expected = int(json.load(response))
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(page, range(1, (expected + 79) // 80 + 1)))
    rows = [dict(code=row["code"], name=row["name"], symbol=row["symbol"]) for batch in pages for row in batch]
    by_code = {row["code"]: row for row in rows if row["symbol"] == "sz" + row["code"]}
    if expected < 2500 or len(by_code) != expected or len(rows) != expected:
        raise ValueError("Sina Shenzhen A-share count differs from retrieved unique rows")
    return by_code, save(evidence, "sina-szse-active.json", rows)


def cninfo_shenzhen(evidence):
    with fetch(CNINFO) as response:
        raw = response.read()
    (evidence / "cninfo-szse-disclosure.json").write_bytes(raw)
    rows = [row for row in json.loads(raw)["stockList"] if row.get("category") == "A股"]
    result = {row["code"]: row for row in rows}
    if len(result) != len(rows) or len(result) < 2500:
        raise ValueError("CNINFO Shenzhen A-share disclosure list is incomplete")
    return result, sha256(raw).hexdigest()


def sse_page(region):
    options = {"STOCK_TYPE": {"主板A股": "1", "科创板": "8"}[region], "REG_PROVINCE": "", "CSRC_CODE": "",
               "STOCK_CODE": "", "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L", "COMPANY_STATUS": "2,4,5,7,8",
               "type": "inParams", "isPagination": "true", "pageHelp.cacheSize": 1, "pageHelp.beginPage": 1,
               "pageHelp.pageSize": 2000, "pageHelp.pageNo": 1, "pageHelp.endPage": 1}
    with fetch(SSE_URL + "?" + urlencode(options), {"Referer": SSE_LIST}) as response:
        payload = json.load(response)
    page = payload["pageHelp"]
    if page["pageNo"] != 1 or page["pageCount"] != 1 or page["data"] != payload["result"]:
        raise ValueError("SSE official result is not a complete single-page listing")
    return payload["result"], page["total"]


def szse_snapshot(evidence):
    import pandas as pd

    params = {"CATALOGID": "1110", "TABKEY": "tab1"}
    with fetch(SZSE_URL + "/data?" + urlencode({**params, "PAGENO": 1}), {"Referer": SZSE_LIST}) as response:
        payload = json.load(response)
    meta = payload[0]["metadata"]
    if meta["catalogid"] != "1110" or meta["tabkey"] != "tab1" or int(meta["pageno"]) != 1:
        raise ValueError("SZSE official count is outside the requested A-share listing")
    save(evidence, "exchange-SZSE-source-count.json", meta)
    with fetch(SZSE_URL + "?" + urlencode({**params, "SHOWTYPE": "xlsx"}), {"Referer": SZSE_LIST}) as response:
        workbook = response.read()
    (evidence / "exchange-SZSE-source.xlsx").write_bytes(workbook)
    frame = pd.read_excel(io.BytesIO(workbook), dtype={"A股代码": str})
    records = [{"code": row["A股代码"].split(".")[0].zfill(6), "name": row["A股简称"],
                "list_date": date.fromisoformat(str(row["A股上市日期"])[:10]).isoformat(),
                "board": row["板块"]} for row in frame.to_dict("records")]
    return records, int(meta["recordcount"])


def direct_exchange(evidence, region):
    if region == "SZSE":
        records, count = szse_snapshot(evidence)
    else:
        rows, count = sse_page(region)
        records = [{"code": row["A_STOCK_CODE"], "name": row["SEC_NAME_CN"],
                    "list_date": date.fromisoformat(row["LIST_DATE"]).isoformat()} for row in rows]
    result = listing_rows(records, count, region)
    save(evidence, f"exchange-{region}-total.json", {"official_total": count, "retrieved": len(result)})
    return result, save(evidence, f"exchange-{region}.json", records)


def main(evidence, local):
    from concurrent.futures import ThreadPoolExecutor

    evidence.mkdir(exist_ok=True, parents=True)
    local_bytes = local.read_bytes()
    with ZipFile(SealedArchive()) as archive:
        manifest = json.loads(archive.read("top100_realtime_state_manifest.json"))
        hashes = {row["path"]:row["sha256"] for row in manifest["files"]}
        raw = archive.read(MASTER)
    if sha256(raw).hexdigest() != hashes[MASTER] or hashes[MASTER] != ARCHIVE_MASTER_SHA:
        raise ValueError("Sealed archive master failed manifest identity")
    old, current = master_rows(raw), master_rows(local_bytes)
    limit = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    report = dict(observed_bjt=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                  archive_sha256=ARCHIVE_SHA, archive_master_sha256=hashes[MASTER],
                  local_master_sha256=sha256(local_bytes).hexdigest(),
                  archive_rows=len(old), local_rows=len(current), markets={}, sources={})

    def compare(label, rows, source):
        rows = {k:v for k,v in rows.items() if not v.get("list_date") or v["list_date"] <= limit}
        excluded_cdr = sorted(code for code in rows if code.startswith("689"))
        rows = {code: row for code, row in rows.items() if code not in excluded_cdr}
        scope = "SZSE" if label.startswith("SZSE") else "SSE"
        board = "科创板" if label == "SSE STAR" else "主板" if label == "SSE main" else None
        def active(master):
            return {k for k,v in master.items() if v["exchange"] == scope and (board is None or v["board"] == board)
                    and not k.startswith(("20", "90", "689"))
                    and v["list_date"] <= limit and (not v["delist_date"] or v["delist_date"] > limit)}
        differences = {"source": source, "source_codes": len(rows), "excluded_cdr": excluded_cdr}
        for which, master in (("archive", old), ("local", current)):
            differences[which + "_missing_master"] = [rows[k] for k in sorted(rows.keys() - master.keys())]
            differences[which + "_listed_but_marked_delisted"] = sorted(k for k in rows.keys() & master.keys() if master[k]["delist_date"] and master[k]["delist_date"] <= limit)
            differences[which + "_active_not_in_source"] = len(active(master) - rows.keys())
            differences[which + "_active_not_in_source_codes"] = sorted(active(master) - rows.keys())
            differences[which + "_listing_date_mismatch"] = [
                {"code": code, "source_date": rows[code]["list_date"], "master_date": master[code]["list_date"]}
                for code in sorted(rows.keys() & master.keys())
                if rows[code].get("list_date") and rows[code]["list_date"] != master[code]["list_date"]]
        report["markets"][label] = differences

    with ThreadPoolExecutor(max_workers=5) as pool:
        jobs = {"SSE main": pool.submit(direct_exchange, evidence,"主板A股"),
                "SSE STAR": pool.submit(direct_exchange,evidence,"科创板"),
                "SZSE official": pool.submit(direct_exchange,evidence,"SZSE"),
                "SZSE Sina": pool.submit(sina_shenzhen,evidence),
                "SZSE CNINFO": pool.submit(cninfo_shenzhen,evidence)}
        observations = {}
        for label, future in jobs.items():
            try:
                rows, digest = future.result()
                observations[label] = rows
                report["sources"][label] = {"count":len(rows),"sha256":digest}
            except (OSError, ValueError, KeyError, ImportError, IndexError, TypeError) as error:
                report["sources"][label] = {"failed":type(error).__name__, "detail": str(error)}
    for label in ("SSE main", "SSE STAR", "SZSE official", "SZSE Sina"):
        if label in observations:
            compare(label, observations[label], label)
    if "SZSE Sina" in observations and "SZSE CNINFO" in observations:
        quote, disclosure = observations["SZSE Sina"], observations["SZSE CNINFO"]
        compare("SZSE corroborated", {code:quote[code] for code in quote.keys() & disclosure.keys()},
                "Sina active quote inventory and exchange-designated CNINFO disclosure list")
        report["sources"]["SZSE quote_only_codes"] = sorted(quote.keys() - disclosure.keys())
    official = ("SSE main", "SSE STAR", "SZSE official")
    report["official_source_complete"] = all(label in observations for label in official)
    for which in ("archive", "local"):
        report[which + "_active_a_share_coverage_pass"] = report["official_source_complete"] and all(
            not any(report["markets"][label][which + "_" + key] for key in
                    ("missing_master", "listed_but_marked_delisted", "active_not_in_source_codes", "listing_date_mismatch"))
            for label in official)
    save(evidence, "master-coverage.json", report)
    print(json.dumps({k:{"source":v["source_codes"],"archive_missing":len(v["archive_missing_master"]),
                        "local_missing":len(v["local_missing_master"])} for k,v in report["markets"].items()}))


if __name__ == "__main__":
    main(*map(Path,sys.argv[1:]))
