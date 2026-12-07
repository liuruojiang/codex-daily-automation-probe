"""Resume native source and ST metadata transactions before a cloud cold rebuild."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import csv
import io
import json
import os
import re

import requests

from catalog_review import certify_metadata_review
from cold_market_metadata import build_frozen_metadata, protect_historical_metadata
from notice_recovery import resume_notice_observation

ARCHIVE_BOUNDARY = date(2026, 12, 2)
TARGET = "2026-12-04"


def fetch_original_documents(certificate, directory):
    directory.mkdir()
    originals = certificate["issuer_document_sha256"]

    def fetch(identity):
        if not re.fullmatch(r"AN[0-9]+", identity):
            raise ValueError("Unexpected issuer announcement identity")
        url = f"https://pdf.dfcfw.com/pdf/H2_{identity}_1.pdf"
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        raw = response.content
        if response.url != url or sha256(raw).hexdigest() != originals[identity]:
            raise ValueError("Published issuer original changed: " + identity)
        (directory / f"{identity}.pdf").write_bytes(raw)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, sorted(originals)))


def archived_consumed_boundary(scratch, strategy, args):
    """Verify the consumed date without installing the archived derived data."""
    index = Path(args.index_csv).resolve().relative_to(strategy).as_posix()
    with ZipFile(scratch / "original.zip") as z:
        manifest = json.loads(z.read("top100_realtime_state_manifest.json"))
        raw = z.read(index)
    entry = next(item for item in manifest["files"] if item["path"] == index)
    if sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("Archived consumed-index source differs from its manifest")
    dates = {date.fromisoformat(row["date"]) for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))}
    consumed = max(dates)
    if (consumed != ARCHIVE_BOUNDARY
            or manifest["validation"]["anchor_dates"]["proxy_index"] != consumed.isoformat()):
        raise ValueError("Independently read consumed boundary does not match approved archive")
    return consumed, entry["sha256"]


def install_review_and_resume(strategy, evidence, scratch, args, v20):
    from scripts import st_notice_boundary_review
    from scripts.st_notice_evidence import StNoticeEvidenceError

    config_path = Path(__file__).with_name("catalog-certificate-20261202.json")
    config = json.loads(config_path.read_bytes())
    if config.get("scope") != "isolated_cloud_shadow_only":
        raise ValueError("Notice catalog review certificate is outside the test scope")
    originals = scratch / "catalog-issuer-originals"
    fetch_original_documents(config, originals)
    native_review = st_notice_boundary_review.reviewed_additions

    def review_exact_pair(previous, current, precision):
        try:
            return native_review(previous, current, precision)
        except StNoticeEvidenceError as exc:
            if str(exc) != "ST boundary native events changed; exact-hash history review required; pointer preserved":
                raise
            result = certify_metadata_review(previous, current, precision, config, originals)
            if result is None:
                raise
            return result

    # Extend the exact native audit within the isolated process only.
    st_notice_boundary_review.reviewed_additions = review_exact_pair
    observation = Path(os.environ["RUNNER_TEMP"]) / "notice-observation"
    consumed, index_hash = archived_consumed_boundary(scratch, strategy, args)
    v20._sync_embedded_base_config()
    frequency = v20.base_mod.freq_mod
    symbols = sorted(str(symbol).zfill(6) for symbol in frequency.list_backtest_universe_symbols())
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Whole-market cold recovery has an invalid historical universe")
    old_snapshot = scratch / "original-period-market-metadata"
    print("[realtime-state] phase=rebuild_metadata_at_archived_boundary", flush=True)
    original_metadata_sha = build_frozen_metadata(strategy, frequency, consumed, old_snapshot, symbols, evidence)
    print("[realtime-state] phase=resume_verified_notice_observation", flush=True)
    resumed = resume_notice_observation(
        strategy, observation / "notice-observations.zip", observation / "notice-boundary.json",
        zip_sha=config["source_archive_sha256"], observation_receipt_sha=config["source_receipt_sha256"], target=TARGET,
    )
    receipt = dict(
        resumed, archived_consumed_date=consumed.isoformat(), archived_consumed_index_sha256=index_hash,
        notice_certificate_sha256=sha256(config_path.read_bytes()).hexdigest(),
        historical_rewrite_authorized=False, scope="isolated_cloud_shadow_only",
    )
    (evidence / "notice-resume.json").write_text(json.dumps(receipt, indent=2))
    print("[realtime-state] phase=rebuild_metadata_at_target_session", flush=True)
    new_snapshot = scratch / "target-session-market-metadata"
    target_metadata_sha = build_frozen_metadata(strategy, frequency, TARGET, new_snapshot, symbols, evidence)
    if (original_metadata_sha != resumed["initial_authority_sha256"]
            or target_metadata_sha != resumed["resumed_authority_sha256"]):
        raise ValueError("Frozen metadata and resumed authority do not agree")
    print("[realtime-state] phase=verify_protected_metadata_history", flush=True)
    metadata = protect_historical_metadata(
        strategy, scratch, symbols, consumed, old_snapshot, new_snapshot,
    )
    receipt["metadata_refresh"] = metadata
    (evidence / "notice-resume.json").write_text(json.dumps(receipt, indent=2))
    return receipt
