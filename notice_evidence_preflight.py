"""Inventory missing issuer-body evidence across all approved archived notice days."""
import ast
from collections import Counter
from hashlib import sha256
from pathlib import Path, PurePosixPath
import json
import re
import sys
from zipfile import ZipFile

from notice_recovery import days_between, sha_file, unpack_observation
from issuer_overlay import approved_events, bind_approved_row


def native_title_parser(runtime):
    source = runtime / "microcap_top100_mom16_biweekly_live_v2_0.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if "def _parse_st_notice_risk_transition" not in node.value:
            continue
        freq = ast.parse(node.value)
        func = next(n for n in freq.body if isinstance(n, ast.FunctionDef)
                    and n.name == "_parse_st_notice_risk_transition")
        namespace = {"re": re}
        exec(compile(ast.Module(body=[func], type_ignores=[]), str(source), "exec"), namespace)
        return namespace[func.name]
    raise ValueError("Pinned native risk-title parser was not found")


def read_archive_rows(bundle, spec):
    manifest_path = PurePosixPath(spec["path"])
    manifest = bundle.read(str(manifest_path))
    if sha256(manifest).hexdigest() != spec["sha256"]:
        raise ValueError("Archived announcement manifest mismatch")
    items = json.loads(manifest)
    for page in items["pages"]:
        data = bundle.read(str(manifest_path.parent / page["response"]))
        if sha256(data).hexdigest() != page["response_sha256"]:
            raise ValueError("Archived announcement page mismatch")
        yield from json.loads(data)["data"]["list"]


def main():
    from datetime import date
    runtime_zip, frozen, registry_path, source, scratch, evidence = map(Path, sys.argv[1:7])
    runtime = runtime_zip
    if not runtime_zip.is_dir():
        runtime = scratch / "runtime"
        with ZipFile(runtime_zip) as bundle:
            bundle.extractall(runtime)
    sys.path.insert(0, str(runtime))
    from scripts.st_history_scope import _daily_notice_row
    from scripts.st_notice_evidence import StNoticeEvidenceError, is_equity_issuer
    from scripts.st_notice_incremental import verify_day

    parser = native_title_parser(runtime)
    registry_source = json.loads(registry_path.read_bytes())["events"]
    registry = {event["announcement_id"]: event for event in registry_source}
    observe = json.loads((source/"notice-boundary.json").read_bytes())
    approvals = {}
    if len(sys.argv) == 8:
        approval, approvals = approved_events(sys.argv[7])
        if (approval["frozen_source_sha256"] != observe["archive_sha256"]
                or approval["current_notice_observation_sha256"] != observe["source_archive_sha256"]):
            raise ValueError("Issuer packet does not match the original and forward observations")
    first, end = map(date.fromisoformat,(observe["boundary_date"],observe["target"]))
    fresh = scratch/"notice-observation"
    unpack_observation(source/"notice-observations.zip",observe["source_archive_sha256"],fresh,first,end)
    if sha_file(frozen) != observe["archive_sha256"]:
        raise ValueError("Frozen archive differs from the original cloud trial")
    uncovered = {}
    counts = Counter()

    def inspect_day(day, rows, population):
        counts["days"] += 1
        for row in rows:
            counts["rows"] += 1
            identity = row["art_code"]
            for symbol in {code["stock_code"] for code in row.get("codes", [])}:
                if symbol not in population or not is_equity_issuer(row, symbol):
                    continue
                try:
                    selected = _daily_notice_row(row,symbol,day,registry)
                    if selected is None:
                        continue
                    counts["selected_issuer_events"] += 1
                    if identity in approvals:
                        bind_approved_row(approvals[identity], selected, symbol, day)
                        counts["exact_approved_issuer_docs"] += 1
                    elif identity not in registry:
                        parser(selected["title"])
                except StNoticeEvidenceError as exc:
                    reason = str(exc).split(": ",1)[0]
                    uncovered[identity, symbol] = {"id":identity,"symbol":symbol,"notice_date":day,
                        "title":row["title"],"reason":reason,
                        "public_pdf":f"https://pdf.dfcfw.com/pdf/H2_{identity}_1.pdf"}

    with ZipFile(frozen) as z:
        pointer = json.loads(z.read(".microcap_index_cache/st_notice_archive_pointer.json"))
        manifest = z.read(pointer["manifest_path"])
        if sha256(manifest).hexdigest() != pointer["manifest_sha256"]:
            raise ValueError("Frozen ST authority does not match the observed archive")
        authority = json.loads(manifest)
        population = set(authority["symbols"])
        for day in authority["daily_increments"]:
            inspect_day(day["date"],read_archive_rows(z,day["manifest"]),population)
        for day in days_between(first,end)[1:]:
            folder=fresh/day
            verify_day(folder, day)
            m=json.loads((folder/"manifest.json").read_bytes())
            rows=[row for page in m["pages"] for row in json.loads((folder/page["response"]).read_bytes())["data"]["list"]]
            inspect_day(day,rows,population)
    result={"counts":dict(counts),"archive_population":len(population),"incomplete_issuer_evidence_count":len(uncovered),
            "findings":sorted(uncovered.values(),key=lambda x:(x["notice_date"],x["symbol"],x["id"])),
            "scope":"approved daily source suffix and captured forward observations only",
            "source_archive_sha256":observe["source_archive_sha256"]}
    evidence.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k!="findings"},ensure_ascii=False))

if __name__ == "__main__":
    main()
