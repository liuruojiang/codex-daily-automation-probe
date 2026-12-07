"""Verify and resume a real public ST notice observation in an isolated runtime."""
from datetime import date, datetime, timedelta, timezone
from hashlib import file_digest
import json
import re
from uuid import uuid4
from zipfile import ZipFile
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")


def read_json(path):
    return json.loads(path.read_bytes())


def sha_file(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def days_between(first, last):
    if first > last or (last - first).days > 31:
        raise ValueError("Notice recovery must cover one ordered interval of at most 32 days")
    return [
        (first + timedelta(days=offset)).isoformat()
        for offset in range((last - first).days + 1)
    ]


def unpack_observation(source_zip, expected_sha, generation, first, last):
    """Extract only the complete dated notice-page layout under a new generation."""
    if sha_file(source_zip) != expected_sha:
        raise ValueError("Notice recovery artifact SHA-256 mismatch")
    allowed_days = set(days_between(first, last))
    allowed_file = re.compile(r"(?:manifest\.json|page_[0-9]{4}(?:\.receipt)?\.json)\Z")
    with ZipFile(source_zip) as archive:
        infos = archive.infolist()
        names = set()
        manifests = set()
        if sum(info.file_size for info in infos) > 50 * 1024 * 1024:
            raise ValueError("Notice recovery exceeds its 50 MiB uncompressed budget")
        for info in infos:
            name = info.filename
            parts = name.split("/")
            if (name in names or len(parts) != 2 or parts[0] not in allowed_days
                    or not allowed_file.fullmatch(parts[1])):
                raise ValueError("Unexpected or repeated notice recovery member")
            names.add(name)
            if parts[1] == "manifest.json":
                manifests.add(parts[0])
        if manifests != allowed_days:
            raise ValueError("Notice recovery has an incomplete calendar interval")
        generation.mkdir()
        for day in sorted(allowed_days):
            (generation / day).mkdir()
        for name in sorted(names):
            (generation / name).write_bytes(archive.read(name))


def resume_notice_observation(strategy, source_zip, receipt, *, zip_sha, observation_receipt_sha, target):
    """Call the native recovery transaction with the original collection clocks."""
    from scripts.exchange_calendar import latest_completed_session
    from scripts.st_history_scope import resolve_archive_reference
    from scripts.st_notice_incremental import verify_day
    from scripts.st_notice_refresh import PREFIX, refresh_notice_archive

    if sha_file(receipt) != observation_receipt_sha:
        raise ValueError("Notice observation receipt SHA-256 mismatch")
    observed = read_json(receipt)
    actual_target = date.fromisoformat(target)
    first = date.fromisoformat(observed["boundary_date"])
    required_asof = datetime.fromisoformat(observed["required_asof"])
    now = datetime.now(timezone.utc)
    if (observed["source_archive_sha256"] != zip_sha or observed["target"] != target
            or latest_completed_session() != actual_target
            or required_asof.tzinfo is None or required_asof > now
            or required_asof.astimezone(BEIJING).date() != now.astimezone(BEIJING).date()):
        raise ValueError("Notice recovery source, live completed session or observation day differs")
    old_path, old_hash = resolve_archive_reference(strategy)
    authority = read_json(strategy / old_path)
    boundary = authority["daily_increments"][-1]
    if (boundary["date"] != first.isoformat()
            or boundary["manifest"]["sha256"] != observed["archive_boundary_manifest_sha256"]):
        raise ValueError("Notice recovery does not extend the installed exact boundary")
    parent = strategy / PREFIX
    parent.mkdir(parents=True, exist_ok=True)
    generation = parent / ("refresh_replay_" + uuid4().hex[:12])
    unpack_observation(source_zip, zip_sha, generation, first, actual_target)
    for day in days_between(first, actual_target):
        folder = generation / day
        manifest = read_json(folder / "manifest.json")
        exact_files = {"manifest.json"} | {
            page[field] for page in manifest["pages"] for field in ("response", "receipt")
        }
        if exact_files != {path.name for path in folder.iterdir()}:
            raise ValueError("Notice recovery contains files outside its exact manifest")
        verify_day(folder, day, required_asof=required_asof)
    final_observed = generation / first.isoformat() / "manifest.json"
    if sha_file(final_observed) != observed["observed_boundary_manifest_sha256"]:
        raise ValueError("Observed boundary manifest bytes differ")
    resumed = refresh_notice_archive(
        root=strategy, target=target, resume_generation=generation, required_asof=required_asof,
    )
    return {
        "target": target,
        "source_archive_sha256": zip_sha,
        "initial_authority_sha256": old_hash,
        "resumed_authority_sha256": resumed["manifest_sha256"],
        "original_observation_floor": required_asof.isoformat(),
        "verified_source_days": days_between(first, actual_target),
        "native_freshness_file_count": len(resumed["freshness_files"]),
    }
