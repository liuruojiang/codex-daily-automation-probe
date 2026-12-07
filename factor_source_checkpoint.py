"""Preserve and verify the independently fetched native ratio-factor source bytes."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile
import json
import os

from notice_recovery import sha_file


def write_checkpoint(root, evidence, symbols, target):
    cut = datetime.fromisoformat(target + "T15:00:00+08:00")
    source = root / ".microcap_index_cache/return_basis/sources"
    members = {}
    package = evidence / "native-factor-sources.zip"
    staged = evidence / "native-factor-sources.tmp"
    with ZipFile(staged, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        for symbol in sorted(symbols):
            for kind in ("qfq", "hfq"):
                object_name = f"{symbol}/{kind}.js"
                receipt_name = f"{symbol}/{kind}.json"
                body = (source / object_name).read_bytes()
                receipt_bytes = (source / receipt_name).read_bytes()
                receipt = json.loads(receipt_bytes)
                if (receipt["status"] != 200 or sha256(body).hexdigest() != receipt["sha256"]
                        or datetime.fromisoformat(receipt["retrieved_at_utc"]) < cut):
                    raise ValueError("Native factor source checkpoint failed readback for " + symbol)
                for name, raw in ((object_name, body), (receipt_name, receipt_bytes)):
                    members[name] = sha256(raw).hexdigest()
                    archive.writestr(name, raw)
        archive.writestr("factor-checkpoint-manifest.json", json.dumps(
            dict(target=target, symbols=sorted(symbols), files=members), sort_keys=True))
    os.replace(staged, package)
    proof = dict(target=target, symbols=len(symbols), files=len(members), bytes=package.stat().st_size,
                 sha256=sha_file(package))
    (evidence / "native-factor-sources.json").write_text(json.dumps(proof, indent=2))
    return proof


def restore_checkpoint(root, scratch, checkpoint, expected_sha, symbols, target):
    if sha_file(checkpoint) != expected_sha:
        raise ValueError("Ratio source checkpoint identity differs")
    destination = root / ".microcap_index_cache/return_basis/sources"
    temporary = scratch / "native-factor-sources-ready"
    cut = datetime.fromisoformat(target + "T15:00:00+08:00")
    with ZipFile(checkpoint) as archive:
        manifest_name = "factor-checkpoint-manifest.json"
        manifest = json.loads(archive.read(manifest_name))
        files = manifest["files"]
        expected = {f"{symbol}/{kind}.{ending}" for symbol in symbols for kind in ("qfq", "hfq")
                    for ending in ("js", "json")}
        if (manifest["symbols"] != sorted(symbols) or manifest["target"] != target or expected != set(files)
                or len(archive.namelist()) != len(expected)+1 or set(archive.namelist()) != {*expected, manifest_name}):
            raise ValueError("Ratio source checkpoint is missing a native issuer/source pair")
        for name, digest in files.items():
            relative = PurePosixPath(name)
            raw = archive.read(name)
            if sha256(raw).hexdigest() != digest:
                raise ValueError("Ratio source checkpoint member hash differs")
            if relative.suffix == ".json":
                receipt = json.loads(raw)
                if (receipt["status"] != 200 or receipt["sha256"] != files[relative.with_suffix(".js").as_posix()]
                        or datetime.fromisoformat(receipt["retrieved_at_utc"]) < cut):
                    raise ValueError("Ratio source checkpoint receipt failed native source equivalence")
            path = temporary / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
    for name in sorted(files):
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary / name, path)
    return files


def verify_restored_checkpoint(root, files):
    source = root / ".microcap_index_cache/return_basis/sources"
    for relative, expected in files.items():
        if sha_file(source / relative) != expected:
            raise ValueError("Native refresh changed a ratio source pinned for isolated replay: " + relative)
