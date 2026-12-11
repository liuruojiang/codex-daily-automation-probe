"""Install the reviewed 605177 forward observation in an isolated producer."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys


def install(root, observations):
    sys.path.insert(0, str(root))
    from scripts.share_change_source import (
        DEC10_605177_FILES, DEC10_605177_KIND, DEC10_605177_PREFIX,
        _atomic, reviewed_dec10_605177_candidate, verify_share_cache,
    )

    source = root / ".microcap_index_cache/share_sources"
    state_path = source / "605177.json"
    share = root / ".microcap_index_cache/share_change/605177.csv"
    old_state, old_share = state_path.read_bytes(), share.read_bytes()
    current = json.loads(old_state)
    previous = current.get("previous_state", {})
    cutoff = "2026-12-10"
    verified = verify_share_cache(root=root, symbol="605177", as_of=cutoff)
    if current.get("kind") == DEC10_605177_KIND:
        return verified
    if (current.get("schema_version") != 1 or current.get("query_end") != cutoff
            or previous.get("sha256") != "5106cf504ec18860479cbfe94d666199484164b4ac3bd62ad43b84f41d5393b3"
            or current.get("response_sha256") != "6b5a6d47f53d788ff5677b903eac19693d9a28c6778176590054ec7595025de0"):
        raise ValueError("The exact known empty Dec 10 query and its original Dec 8 seed are required")

    def checked(path, expected):
        body = path.read_bytes()
        if sha256(body).hexdigest() != expected:
            raise ValueError(f"605177 source object changed: {path.name}")
        return body

    def keep(path, data):
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError(f"605177 immutable evidence collision: {path.name}")
        else:
            _atomic(path, data)

    previous_day = json.loads(checked(source / previous["path"], previous["sha256"]))["query_end"]
    for name, digest in DEC10_605177_FILES.items():
        original = "AN202612081832485326.pdf" if name == "issuer-2026-054.raw" else name
        keep(source / DEC10_605177_PREFIX / name, checked(observations / original, digest))
    manifest = dict(schema=DEC10_605177_KIND, symbol="605177", previous_day=previous_day,
                    query_end=cutoff, files=DEC10_605177_FILES)
    new_share = reviewed_dec10_605177_candidate(manifest, symbol="605177", previous_day=previous_day,
        end=cutoff, previous_candidate=old_share, bound=lambda name, digest: checked(source / name, digest))
    encoded = json.dumps(manifest, sort_keys=True).encode()
    manifest_path = DEC10_605177_PREFIX + "proof.json"
    keep(source / manifest_path, encoded)
    archived = f"states/{sha256(old_state).hexdigest()}.json"
    keep(source / archived, old_state)
    share_hash = sha256(new_share).hexdigest()
    keep(source / "snapshots/605177" / (share_hash + ".csv"), new_share)
    new_state = dict(schema_version=2, symbol="605177", kind=DEC10_605177_KIND,
        query_start="2026-12-09", query_end=cutoff, candidate_sha256=share_hash,
        evidence_manifest=dict(path=manifest_path, sha256=sha256(encoded).hexdigest()),
        previous_state=previous, superseded_empty_query=dict(path=archived, sha256=sha256(old_state).hexdigest()),
        installed_at=datetime.now(timezone.utc).isoformat())
    if state_path.read_bytes() != old_state or share.read_bytes() != old_share:
        raise ValueError("605177 isolated source changed during admission")
    try:
        _atomic(share, new_share)
        _atomic(state_path, json.dumps(new_state, sort_keys=True).encode())
        return verify_share_cache(root=root, symbol="605177", as_of=cutoff)
    except BaseException:
        _atomic(share, old_share)
        _atomic(state_path, old_state)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    print(json.dumps(install(args.root.resolve(), args.observations.resolve())))
