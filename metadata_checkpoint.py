"""Persist validated ST metadata and its complete notice observation for a later cold stage."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile
import json

from issuer_overlay import APPROVED_PACKET_SHA
from notice_recovery import sha_file


def pack_metadata_checkpoint(strategy, evidence, target):
    from scripts.st_history_scope import POINTER_PATH, resolve_archive_reference
    from scripts.st_notice_refresh import FRESHNESS, freshness_source_files

    notice = json.loads((evidence / "notice-resume.json").read_bytes())
    issuer = json.loads((evidence / "approved-issuer-overlay.json").read_bytes())
    if (notice["target"] != target or issuer["approved_review_packet_sha256"] != APPROVED_PACKET_SHA
            or len(issuer["applied_event_ids"]) != 6):
        raise ValueError("Checkpoint does not contain all exact issuer approvals")
    authority, authority_sha = resolve_archive_reference(strategy)
    if notice["resumed_authority_sha256"] != authority_sha or not freshness_source_files(strategy):
        raise ValueError("Checkpoint does not match native notice freshness")
    generation = (strategy / authority).parent
    if not generation.is_relative_to(strategy / ".microcap_index_cache/st_notice_sources"):
        raise ValueError("Unexpected metadata observation directory")
    metadata = sorted((strategy / ".microcap_index_cache/security_meta").glob("*.json"))
    if len(metadata) != notice["metadata_refresh"]["verified_symbols"]:
        raise ValueError("Cannot checkpoint an incomplete whole-market metadata set")
    members = sorted({strategy / POINTER_PATH, strategy / FRESHNESS, *metadata,
                      *(path for path in generation.rglob("*") if path.is_file())})
    bundle = evidence / "approved-metadata-checkpoint.zip"
    with ZipFile(bundle, "w", compression=ZIP_DEFLATED) as z:
        files = {}
        for file in members:
            name = file.relative_to(strategy).as_posix()
            body = file.read_bytes()
            files[name] = sha256(body).hexdigest()
            z.writestr(name,body)
        identity = {"target": target, "authority_sha256": authority_sha, "source_archive_sha256": notice["source_archive_sha256"],
                    "approved_packet_sha256": APPROVED_PACKET_SHA, "files": files,
                    "issuer": issuer, "notice_resume": notice}
        z.writestr("checkpoint-manifest.json", json.dumps(identity,sort_keys=True))
    digest = sha_file(bundle)
    proof = {"sha256": digest, "metadata_symbols": len(metadata), "native_files": len(files),
             "target": target, "approved_packet_sha256": APPROVED_PACKET_SHA}
    (evidence / "metadata-checkpoint.json").write_text(json.dumps(proof,indent=2))
    return proof


def restore_metadata_checkpoint(strategy, scratch, evidence, bundle, expected_sha, target, source_observation_sha):
    from scripts.st_history_scope import POINTER_PATH, resolve_archive_reference
    from scripts.st_notice_refresh import FRESHNESS, freshness_source_files

    if sha_file(bundle) != expected_sha:
        raise ValueError("Metadata checkpoint archive SHA-256 differs")
    with ZipFile(bundle) as z:
        report = json.loads(z.read("checkpoint-manifest.json"))
        files = report["files"]
        names = z.namelist()
        if (report["target"] != target or report["approved_packet_sha256"] != APPROVED_PACKET_SHA
                or report["source_archive_sha256"] != source_observation_sha
                or len(names) != len(files) + 1 or set(names) != {*files,"checkpoint-manifest.json"}):
            raise ValueError("Metadata checkpoint scope differs from exact recovery inputs")
        incoming = scratch / "metadata-checkpoint-verified"
        for name, digest in files.items():
            path = PurePosixPath(name)
            if (".." in path.parts or path.is_absolute()
                    or (name not in {POINTER_PATH,FRESHNESS} and path.parts[:2] not in {
                        (".microcap_index_cache","security_meta"), (".microcap_index_cache","st_notice_sources")})):
                raise ValueError("Unexpected metadata checkpoint path")
            raw = z.read(name)
            if sha256(raw).hexdigest() != digest:
                raise ValueError("Metadata checkpoint member hash differs")
            staged = incoming / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(raw)
        import os
        for name in sorted(set(files) - {POINTER_PATH, FRESHNESS}):
            dst = strategy / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(incoming / name,dst)
        for name in (POINTER_PATH,FRESHNESS):
            os.replace(incoming / name,strategy / name)
    if resolve_archive_reference(strategy)[1] != report["authority_sha256"] or not freshness_source_files(strategy):
        raise ValueError("Restored metadata checkpoint failed native freshness readback")
    proof = dict(report["notice_resume"], resumed_metadata_checkpoint_sha256=expected_sha)
    (evidence / "approved-issuer-overlay.json").write_text(json.dumps(report["issuer"],indent=2))
    (evidence / "notice-resume.json").write_text(json.dumps(proof,indent=2))
    count = sum(name.startswith(".microcap_index_cache/security_meta/") for name in report["files"])
    if count != report["notice_resume"]["metadata_refresh"]["verified_symbols"]:
        raise ValueError("Restored metadata checkpoint misses a verified issuer")
    (evidence / "metadata-checkpoint.json").write_text(json.dumps({
        "sha256": expected_sha, "metadata_symbols": count, "native_files": len(report["files"]),
        "target": target, "approved_packet_sha256": APPROVED_PACKET_SHA,
        "restored_and_read_back": True,
    },indent=2))
    return proof
