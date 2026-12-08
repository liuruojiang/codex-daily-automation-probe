"""Compare a sealed Microcap master with exchange and independent listing sources."""
import csv
from datetime import datetime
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
SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
CNINFO = "https://www.cninfo.com.cn/new/data/szse_stock.json"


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
    master = {row["symbol"].zfill(6): row for row in rows}
    if len(master) != len(rows) or len(rows) < 5000:
        raise ValueError("Invalid or incomplete securities master")
    return master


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


def direct_exchange(evidence, region):
    import akshare as ak
    if region == "SZSE":
        frame = ak.stock_info_sz_name_code("A股列表")
        code, name, listed = "A股代码", "A股简称", "A股上市日期"
    else:
        frame = ak.stock_info_sh_name_code(symbol=region)
        code, name, listed = "证券代码", "证券简称", "上市日期"
    records = [{"code": str(x[code]).zfill(6), "name": str(x[name]), "list_date": str(x[listed])[:10]}
               for x in frame.to_dict("records")]
    result = {x["code"]: x for x in records if len(x["code"]) == 6 and x["code"].isascii() and x["code"].isdigit()}
    if len(result) != len(records) or len(result) < 300:
        raise ValueError("Official listing source is incomplete")
    return result, save(evidence, f"exchange-{region}.json", records)


def main(evidence, local):
    from concurrent.futures import ThreadPoolExecutor

    evidence.mkdir(exist_ok=True, parents=True)
    local_bytes = local.read_bytes()
    with ZipFile(SealedArchive()) as archive:
        manifest = json.loads(archive.read("top100_realtime_state_manifest.json"))
        hashes = {row["path"]:row["sha256"] for row in manifest["files"]}
        raw = archive.read(MASTER)
    if sha256(raw).hexdigest() != hashes[MASTER]:
        raise ValueError("Sealed archive master failed manifest identity")
    old, current = master_rows(raw), master_rows(local_bytes)
    limit = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    report = dict(observed_bjt=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                  archive_sha256=ARCHIVE_SHA, archive_master_sha256=hashes[MASTER],
                  local_master_sha256=sha256(local_bytes).hexdigest(),
                  archive_rows=len(old), local_rows=len(current), markets={}, sources={})

    def compare(label, rows, source):
        rows = {k:v for k,v in rows.items() if not v.get("list_date") or v["list_date"] <= limit}
        scope = "SZSE" if label.startswith("SZSE") else "SSE"
        board = "科创板" if label == "SSE STAR" else "主板" if label == "SSE main" else None
        def active(master):
            return {k for k,v in master.items() if v["exchange"] == scope and (board is None or v["board"] == board)
                    and v["list_date"] <= limit and (not v["delist_date"] or v["delist_date"] > limit)}
        differences = {"source": source, "source_codes": len(rows)}
        for which, master in (("archive", old), ("local", current)):
            differences[which + "_missing_master"] = [rows[k] for k in sorted(rows.keys() - master.keys())]
            differences[which + "_listed_but_marked_delisted"] = sorted(k for k in rows.keys() & master.keys() if master[k]["delist_date"] and master[k]["delist_date"] <= limit)
            differences[which + "_active_not_in_source"] = len(active(master) - rows.keys())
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
            except (OSError, ValueError, KeyError, ImportError) as error:
                report["sources"][label] = {"failed":type(error).__name__}
    for label in ("SSE main", "SSE STAR", "SZSE official", "SZSE Sina"):
        if label in observations:
            compare(label, observations[label], label)
    if "SZSE Sina" in observations and "SZSE CNINFO" in observations:
        quote, disclosure = observations["SZSE Sina"], observations["SZSE CNINFO"]
        compare("SZSE corroborated", {code:quote[code] for code in quote.keys() & disclosure.keys()},
                "Sina active quote inventory and exchange-designated CNINFO disclosure list")
        report["sources"]["SZSE quote_only_codes"] = sorted(quote.keys() - disclosure.keys())
    save(evidence, "master-coverage.json", report)
    print(json.dumps({k:{"source":v["source_codes"],"archive_missing":len(v["archive_missing_master"]),
                        "local_missing":len(v["local_missing_master"])} for k,v in report["markets"].items()}))


if __name__ == "__main__":
    main(*map(Path,sys.argv[1:]))
