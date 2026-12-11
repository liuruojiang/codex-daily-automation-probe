"""Restore sealed December 10 inputs into the isolated native candidate."""
import argparse
import hashlib
import json
import re
import subprocess
import zipfile
from collections import Counter
from pathlib import Path

from prepare_microcap_local import atomic
from restore_microcap_rebalance_recovery import relative, verify_manifest, verify_plan_binding

DATE = "2026-12-10"
SOURCE_RUN = 48593456319
CONSUMER = "ac8d7f4ec2748b09037d05889086deffda36f064"
PRODUCER = "b842c091458f2f6faa16243046366f07028bc9a3"
ARCHIVE_SHA = "56ee52e97b3d4ed4ebf0814f2fc09175705c2c537278a1c8a189dac77a2ef27b"
STOCK_PREFIX = "scoped-source-state/runtime/"
RUN_PREFIX = f"scoped-source-state/runs/{DATE}/"
BOUNDARY_PREFIX = f"scoped-prepare/boundaries/{DATE}/"
STAGE_PATTERN = re.compile(r"(\d{6})-(price|share|ratio)\.json")
STOCK_PATHS = (
    ".microcap_index_cache/prices_raw/", ".microcap_index_cache/trade_status/",
    ".microcap_index_cache/return_basis/", ".microcap_index_cache/share_change/",
    ".microcap_index_cache/share_sources/",
)
MASTER = ".microcap_index_cache/security_master.csv"
SHARE_SOURCES = STOCK_PREFIX + ".microcap_index_cache/share_sources/"
ARCHIVED_COLLECTION = (
    "providers/dual_source_dated_window_v1/301429/"
    "8bba242771d6e7520ab2cdeccb1705dc4271bf5d892090f7d8320f3708227243/collection.json"
)
ARCHIVED_COLLECTION_SHA = "dea8082fc59dba7b4678d4dc03a955825495d0cceb4ef6ba70e5ae2623f4fd59"


def read_object(archive, manifest, name, expected=None):
    hashed = manifest["files"][name]
    info = archive.getinfo(name)
    if (info.file_size != manifest["sizes"][name] or (expected is not None and hashed != expected)
            or info.is_dir()):
        raise ValueError(f"Sealed object identity differs: {name}")
    data = archive.read(info)
    if hashlib.sha256(data).hexdigest() != hashed:
        raise ValueError(f"Sealed object bytes differ: {name}")
    return data


def inspect(archive, manifest):
    stages = Counter()
    inputs = {}
    for name in manifest["files"]:
        if not name.startswith(RUN_PREFIX):
            continue
        match = STAGE_PATTERN.fullmatch(name.removeprefix(RUN_PREFIX))
        if match is None:
            continue
        symbol, stage = match.groups()
        receipt = json.loads(read_object(archive, manifest, name))
        status = receipt["status"]
        context = receipt["context"]
        if (receipt["key"] != f"{symbol}-{stage}" or context["target"] != DATE
                or context["runtime_sha"] != PRODUCER or status not in {"complete", "failed"}):
            raise ValueError("Unexpected sealed stock receipt identity")
        stages[(stage, status)] += 1
        if status != "complete":
            continue
        for path, digest in receipt["files"].items():
            relative(path)
            if path != MASTER and not path.startswith(STOCK_PATHS):
                raise ValueError(f"Sealed receipt reaches outside the stock cache: {path}")
            if manifest["files"].get(STOCK_PREFIX + path) != digest or inputs.setdefault(path, digest) != digest:
                raise ValueError(f"Sealed stock input is missing or inconsistent: {path}")
    if stages != {("price", "complete"): 300, ("ratio", "complete"): 300,
                  ("share", "complete"): 298, ("share", "failed"): 2}:
        raise ValueError("Original sealed stock-stage inventory differs")
    pages = {
        name for name in manifest["files"] if name.startswith(BOUNDARY_PREFIX)
    }
    if pages != {BOUNDARY_PREFIX + stem + suffix
                 for stem in ("page-01", "page-02") for suffix in (".json", ".receipt.json")}:
        raise ValueError("Original boundary-page inventory differs")
    return inputs, pages


def archived_quote_dependencies(archive, manifest):
    collection = json.loads(read_object(archive, manifest, SHARE_SOURCES + ARCHIVED_COLLECTION,
                                        ARCHIVED_COLLECTION_SHA))
    if collection["symbol"] != "301429" or collection["query_end"] != DATE:
        raise ValueError("Archived quote belongs to another security or session")
    dependencies = {}
    for kind in ("tencent_quote", "sina_quote"):
        entry = collection["files"][kind]
        spec = entry["attempt_budget"]
        name = relative(spec["path"]).as_posix()
        prefix = f"quote_failover/backup/{DATE}/{kind}-"
        if not name.startswith(prefix) or not name.endswith("/success.json"):
            raise ValueError("Archived backup quote budget escaped its original scope")
        budget = json.loads(read_object(archive, manifest, SHARE_SOURCES + name, spec["sha256"]))
        if budget["target"] != DATE or budget["purpose"] != kind:
            raise ValueError("Archived backup quote budget has another identity")
        dependencies[name] = spec["sha256"]
        folder = name.rsplit("/", 1)[0] + "/"
        for path, digest in budget["files"].items():
            if not relative(path).as_posix().startswith(folder):
                raise ValueError("Archived backup quote object escaped its original attempt")
            dependencies[path] = digest
    return {SHARE_SOURCES + path: digest for path, digest in dependencies.items()}


def hydrate(archive, manifest, inputs, producer):
    if not (producer.parent / "bootstrap.json").is_file():
        raise ValueError("Native bootstrap must finish before warming the producer cache")
    tracked = subprocess.check_output(
        ["git", "-C", str(producer), "ls-files", "-z", "--", ".microcap_index_cache"]
    ).decode().split("\0")
    protected = set(tracked) | {MASTER}
    for name, digest in sorted(inputs.items()):
        destination = producer.joinpath(*relative(name).parts)
        if not destination.resolve().is_relative_to(producer):
            raise ValueError("Stock cache path escaped its isolated producer")
        if destination.is_file() and hashlib.sha256(destination.read_bytes()).hexdigest() == digest:
            continue
        if name in protected:
            raise ValueError(f"Sealed stock input differs from tracked or authoritative baseline: {name}")
        atomic(destination, read_object(archive, manifest, STOCK_PREFIX + name, digest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=["inspect", "boundaries", "hydrate"])
    parser.add_argument("archive", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA:
            raise ValueError("Sealed download SHA-256 differs")
        with zipfile.ZipFile(stream) as archive:
            manifest = verify_manifest(
                json.loads(archive.read("scoped-recovery-manifest.json")), CONSUMER, PRODUCER, DATE
            )
            if (manifest["target"] != DATE or manifest["source_run_id"] != SOURCE_RUN
                    or manifest["source_run_attempt"] != 1 or manifest["phase"] != "state"):
                raise ValueError("Sealed source transaction differs")
            verify_plan_binding(manifest, read_object(archive, manifest, "scoped-recovery-plan.json"))
            inputs, pages = inspect(archive, manifest)
            workspace = args.workspace.resolve()
            archived_quotes = archived_quote_dependencies(archive, manifest)
            if args.step == "boundaries":
                selected = {**dict.fromkeys(pages), **archived_quotes}
                for name, digest in sorted(selected.items()):
                    destination = workspace.joinpath(*relative(name).parts)
                    if not destination.resolve().is_relative_to(workspace):
                        raise ValueError("Original archive path escaped the isolated workspace")
                    raw = read_object(archive, manifest, name, digest)
                    if destination.exists() and destination.read_bytes() != raw:
                        raise ValueError("Original archive object differs from the present object")
                    if not destination.exists():
                        atomic(destination, raw)
            if args.step == "hydrate":
                hydrate(archive, manifest, inputs, workspace / "scoped-source-state" / "runtime")
    print(json.dumps({"step": args.step, "source_run": SOURCE_RUN, "target": DATE,
                      "successful_stage_inputs": 898, "stock_objects": len(inputs),
                      "original_boundary_pages": len(pages), "archived_quote_objects": len(archived_quotes),
                      "requires_native_readback": True}))


if __name__ == "__main__":
    main()
