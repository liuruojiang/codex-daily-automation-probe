"""Verify complete, non-overlapping native share checkpoints before cold simulation."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
import json
import os

from notice_recovery import sha_file


def restore_share_checkpoints(strategy, scratch, source_archive_sha, target, bundles):
    covered = set()
    population = set()
    package_indexes = set()
    changes = {}
    staged = scratch / "verified-share-checkpoints"
    for item in bundles:
        archive = Path(item["path"])
        if sha_file(archive) != item["sha256"]:
            raise ValueError("Share checkpoint archive hash mismatch")
        with ZipFile(archive) as z:
            manifest_name = "share-delta-manifest.json"
            package = json.loads(z.read(manifest_name))
            files = package["files"]
            expected = set(package["expected_symbols"])
            proven = set(package["verified_symbols"])
            if (package["target"] != target or package["archive_sha256"] != source_archive_sha
                    or package["shard_count"] != 12 or package["shard"] in package_indexes
                    or expected & population or not proven <= expected
                    or len(z.namelist()) != len(files)+1 or set(z.namelist()) != {*files,manifest_name}):
                raise ValueError("Share checkpoint partition or scope differs")
            package_indexes.add(package["shard"])
            population.update(expected)
            covered.update(proven)
            for name, digest in files.items():
                path = PurePosixPath(name)
                if (len(path.parts) < 3 or path.parts[:2] not in {
                        (".microcap_index_cache","share_sources"),(".microcap_index_cache","share_change")
                    } or path.is_absolute() or ".." in path.parts):
                    raise ValueError("Share checkpoint member is outside the source scope")
                if name in changes and changes[name]!=digest:
                    raise ValueError("Share checkpoint members have conflicting bytes")
                raw = z.read(name)
                if sha256(raw).hexdigest()!=digest:
                    raise ValueError("Share checkpoint member hash mismatch")
                destination = staged/name
                destination.parent.mkdir(parents=True,exist_ok=True)
                destination.write_bytes(raw)
                changes[name]=digest
    if package_indexes!=set(range(12)) or covered!=population or len(population)!=5439:
        raise ValueError(f"Incomplete native share checkpoints: {len(covered)} of {len(population)} verified")
    for name in sorted(changes):
        destination = strategy/name
        destination.parent.mkdir(parents=True,exist_ok=True)
        os.replace(staged/name,destination)
    return {"target":target,"verified_symbols":len(covered),"delta_files":len(changes),"partitions":len(package_indexes)}
