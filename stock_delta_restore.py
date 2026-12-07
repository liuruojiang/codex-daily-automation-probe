"""Restore approved stock-pair deltas for revalidation by the normal native gate."""
from hashlib import sha256
from pathlib import PurePosixPath
from zipfile import ZipFile
import json
import os
import re

from notice_recovery import sha_file


def restore_stock_delta(strategy, scratch, bundle, expected_sha, target):
    if sha_file(bundle) != expected_sha:
        raise ValueError("Stock checkpoint SHA-256 mismatch")
    incoming = scratch / "stock-checkpoint-verified"
    with ZipFile(bundle) as z:
        manifest_name = "stock-delta-manifest.json"
        manifest = json.loads(z.read(manifest_name))
        files = manifest["files"]
        members = z.namelist()
        if manifest["target"] != target or len(members) != len(files) + 1 or set(members) != {*files, manifest_name}:
            raise ValueError("Stock checkpoint manifest differs from its archive")
        for name, digest in files.items():
            path = PurePosixPath(name)
            allowed = (
                re.fullmatch(r"\.microcap_index_cache/prices_raw/[0-9]{6}\.csv", name)
                or re.fullmatch(r"\.microcap_index_cache/trade_status/[0-9]{6}\.json", name)
                or re.fullmatch(r"\.microcap_index_cache/trade_status/daily/[a-zA-Z0-9_]+/response\.json",name)
            )
            if not allowed or path.is_absolute() or ".." in path.parts:
                raise ValueError("Stock checkpoint member is outside native stock evidence")
            payload = z.read(name)
            if sha256(payload).hexdigest() != digest:
                raise ValueError("Stock checkpoint member SHA-256 mismatch")
            staged = incoming / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(payload)
        for name in sorted(files):
            dst = strategy / name
            dst.parent.mkdir(parents=True,exist_ok=True)
            os.replace(incoming / name,dst)
    return {"target":target,"delta_sha256":expected_sha,"files":len(files)}
