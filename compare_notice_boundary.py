from collections import Counter
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
import json
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

DAY = "2026-12-02"
TARGET = "2026-12-04"
ARCHIVE_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
MANIFEST_SHA = "8205456d0738ae50ff3abe49e45610f0727b73089f8be96dc9511cc89831ce7f"


def digest(raw):
    return sha256(raw).hexdigest()


def row_digest(row):
    return digest(json.dumps(row, sort_keys=True, ensure_ascii=False).encode())


def export_old_notice(archive, folder):
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA:
            raise ValueError("Wrong original archive")
    with ZipFile(archive) as z:
        pointer = json.loads(z.read(".microcap_index_cache/st_notice_archive_pointer.json"))
        authority = z.read(pointer["manifest_path"])
        if digest(authority) != pointer["manifest_sha256"]:
            raise ValueError("Wrong original authority")
        boundary = json.loads(authority)["daily_increments"][-1]
        path = PurePosixPath(boundary["manifest"]["path"])
        manifest = z.read(str(path))
        if boundary["date"] != DAY or digest(manifest) != MANIFEST_SHA:
            raise ValueError("Wrong original boundary")
        (folder / "manifest.json").write_bytes(manifest)
        for page in json.loads(manifest)["pages"]:
            for field in ("response", "receipt"):
                name = page[field]
                if PurePosixPath(name).name != name:
                    raise ValueError("Unexpected boundary file name")
                raw = z.read(str(path.parent / name))
                if digest(raw) != page[field + "_sha256"]:
                    raise ValueError("Archived boundary file changed")
                (folder / name).write_bytes(raw)


def main():
    strategy, archive, output = [Path(value).resolve() for value in sys.argv[1:]]
    sys.path.insert(0, str(strategy))
    from scripts.st_notice_incremental import collect_days
    from scripts.st_notice_refresh import _boundary_precision_drift, _native, StNoticeEvidenceError

    evidence = {"boundary_date": DAY, "archive_sha256": ARCHIVE_SHA,
                "archive_boundary_manifest_sha256": MANIFEST_SHA}
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        old_folder = work / "old"
        old_folder.mkdir()
        export_old_notice(archive, old_folder)
        previous = _native(old_folder, DAY)
        try:
            started_at = datetime.now(timezone.utc)
            collect_days(work / "observed", DAY, TARGET, required_asof=started_at)
        except Exception as exc:
            evidence.update(status="source_failed", exception_type=type(exc).__name__,
                            response_code=getattr(getattr(exc, "response", None), "status_code", None))
            output.write_text(json.dumps(evidence, indent=2))
            return 1
        observed = work / "observed"
        source_archive = output.with_name("notice-observations.zip")
        members = sorted(path for path in observed.rglob("*") if path.is_file())
        if sum(path.stat().st_size for path in members) > 50 * 1024 * 1024:
            raise ValueError("Source evidence exceeds its 50 MiB archive budget")
        with ZipFile(source_archive, "w", compression=ZIP_DEFLATED) as z:
            for path in members:
                z.write(path, path.relative_to(observed).as_posix())
        evidence.update(target=TARGET, required_asof=started_at.isoformat(),
                        source_archive_files=len(members),
                        source_archive_sha256=digest(source_archive.read_bytes()))
        current_manifest = observed / DAY / "manifest.json"
        current = _native(current_manifest.parent, DAY)
        added = set(current) - set(previous)
        removed = set(previous) - set(current)
        fields = Counter()
        for identity in set(current) & set(previous):
            a, b = previous[identity], current[identity]
            fields.update(key for key in set(a) | set(b) if a.get(key) != b.get(key) or (key in a) != (key in b))
        evidence.update(
            original_rows=len(previous), observed_rows=len(current),
            observed_at=datetime.now().astimezone().isoformat(),
            observed_boundary_manifest_sha256=digest(current_manifest.read_bytes()),
            added_count=len(added), removed_count=len(removed),
            changed_fields=dict(sorted(fields.items())),
            original_rows_sha256=row_digest(previous), observed_rows_sha256=row_digest(current),
            added_row_hashes=sorted(row_digest(current[k]) for k in added),
            removed_row_hashes=sorted(row_digest(previous[k]) for k in removed),
            non_display_changes={
                key: {field: [previous[key].get(field), current[key].get(field)]
                      for field in sorted(set(previous[key]) | set(current[key]))
                      if field != "display_time" and previous[key].get(field) != current[key].get(field)}
                for key in sorted(set(previous) & set(current))
                if any(field != "display_time" and previous[key].get(field) != current[key].get(field)
                       for field in set(previous[key]) | set(current[key]))
            },
        )
        try:
            _boundary_precision_drift(previous, current)
        except StNoticeEvidenceError:
            evidence["status"] = "history_review_required"
        else:
            evidence["status"] = "existing_boundary_policy_passed"
        output.write_text(json.dumps(evidence, indent=2))
        return 0


if __name__ == "__main__":
    sys.exit(main())
