"""Materialize complete market metadata for cold recovery from verified native sources."""
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import json
import os
import re
import traceback


@contextmanager
def isolated_metadata_writer(frequency, destination):
    """Use the same frozen-source boundary as the native metadata transaction."""
    from scripts.st_notice_evidence import StNoticeEvidenceError

    bindings = frequency.build_security_meta.__globals__
    changes = {"SECURITY_META_DIR": destination, "SHARED_SECURITY_META_DIR": None}

    def forbidden(*args, **kwargs):
        raise StNoticeEvidenceError("Network fallback forbidden in cold market metadata proof")

    for name in ("fetch_cninfo_st_notices", "fetch_sz_name_change_history"):
        changes[name] = forbidden
    missing = object()
    original_globals = {name: bindings.get(name, missing) for name in changes}
    original_attrs = {name: getattr(frequency, name, missing) for name in changes}
    try:
        bindings.update(changes)
        for name, value in changes.items():
            setattr(frequency, name, value)
        yield
    finally:
        for name, value in original_globals.items():
            if value is missing:
                bindings.pop(name, None)
            else:
                bindings[name] = value
        for name, value in original_attrs.items():
            if value is missing:
                delattr(frequency, name)
            else:
                setattr(frequency, name, value)


def build_frozen_metadata(strategy, frequency, target, destination, symbols, evidence):
    import pandas as pd
    from scripts.st_history_scope import resolve_archive_reference
    from scripts.st_metadata_refresh import frozen_notice_sources

    target = pd.Timestamp(target)
    expected = resolve_archive_reference(strategy)[1]
    destination.mkdir()
    symbol = None
    examined = 0
    try:
        with isolated_metadata_writer(frequency, destination), frozen_notice_sources(strategy):
            for symbol in symbols:
                payload = frequency.build_security_meta(symbol, as_of=target)
                path = destination / f"{symbol}.json"
                if (not payload or payload.get("st_notice_archive_sha256") != expected
                        or not payload.get("notice_source_complete")
                        or not frequency._notice_horizon_covers(payload, target)
                        or not path.is_file() or json.loads(path.read_bytes()) != payload):
                    raise RuntimeError("Required frozen market metadata cannot be reproduced: " + symbol)
                examined += 1
    except Exception as error:
        frames = traceback.extract_tb(error.__traceback__)
        reason = str(error).strip()
        if not re.fullmatch(r"[a-zA-Z0-9_: ,.()/-]{1,170}", reason) or "http" in reason.lower():
            reason = "See source lines and phase"
        diagnostic = {
            "target": target.date().isoformat(),
            "symbols_proved_before_error": examined,
            "first_unresolved_symbol": symbol,
            "failure": type(error).__name__,
            "reason": reason,
            "frames": [
                {"module": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                for frame in frames if Path(frame.filename).name.startswith(("st_", "cold_market_metadata", "resume_cold_base"))
            ],
        }
        (evidence / "whole-metadata-blocker.json").write_text(json.dumps(diagnostic, indent=2))
        raise
    if {p.stem for p in destination.glob("*.json")} != set(symbols):
        raise RuntimeError("Whole-market metadata symbol set differs from historical master")
    return expected


def protect_historical_metadata(strategy, scratch, symbols, consumed, old_snapshot, new_snapshot):
    from scripts.st_metadata_refresh import _history_equal

    existing = strategy / ".microcap_index_cache/security_meta"
    for symbol in symbols:
        name = f"{symbol}.json"
        archived = json.loads((existing / name).read_bytes())
        rebuilt = json.loads((old_snapshot / name).read_bytes())
        current = json.loads((new_snapshot / name).read_bytes())
        old_horizon = min(date.fromisoformat(archived["notice_query_end_date"]), consumed)
        if (not archived.get("notice_source_complete")
                or not _history_equal(archived, rebuilt, old_horizon.isoformat())
                or not _history_equal(rebuilt, current, consumed.isoformat())
                or rebuilt.get("st_notice_evidence_sha256") != current.get("st_notice_evidence_sha256")):
            raise RuntimeError("Historical ST or active eligibility changed: " + symbol)
    backup = scratch / "archived-market-metadata"
    os.replace(existing, backup)
    try:
        os.replace(new_snapshot, existing)
    except OSError:
        os.replace(backup, existing)
        raise
    return {"verified_symbols": len(symbols), "protected_through": consumed.isoformat()}


def check_archived_outputs(strategy, scratch, results, consumed, evidence):
    """Protect prior published membership, turnover and economics with an independent readback."""
    from io import BytesIO
    import pandas as pd

    receipt = {}
    with ZipFile(scratch / "original.zip") as z:
        manifest = json.loads(z.read("top100_realtime_state_manifest.json"))
        file_hashes = {item["path"]: item["sha256"] for item in manifest["files"]}
        for path, date_column in results:
            name = Path(path).resolve().relative_to(strategy).as_posix()
            original = z.read(name)
            if sha256(original).hexdigest() != file_hashes[name]:
                raise RuntimeError("Archived historical comparison bytes changed")
            old = pd.read_csv(BytesIO(original), dtype={"symbol": str})
            new = pd.read_csv(path, dtype={"symbol": str})
            if date_column == "as_of_date":
                turnover = pd.read_csv(next(path for path, field in results if str(path).endswith("_proxy_turnover.csv")))
                if (pd.to_datetime(turnover["rebalance_date"], errors="raise").dt.date > consumed).any():
                    receipt[name] = {"matched": None, "reason": "terminal basket advanced after a newer rebalance"}
                    continue
                if len(old) != 100 or len(new) != 100:
                    raise RuntimeError("Protected terminal basket does not contain 100 members")
                old = old.drop(columns=[date_column])
                new = new.drop(columns=[date_column])
            else:
                old = old.loc[pd.to_datetime(old[date_column], errors="raise").dt.date <= consumed].reset_index(drop=True)
                new = new.loc[pd.to_datetime(new[date_column], errors="raise").dt.date <= consumed].reset_index(drop=True)
            try:
                pd.testing.assert_frame_equal(old, new, check_dtype=False, rtol=1e-12, atol=5e-13)
            except AssertionError as exc:
                receipt[name] = {"matched": False, "archived_rows": len(old), "rebuilt_rows": len(new)}
                (evidence / "protected-history-readback.json").write_text(json.dumps(receipt, indent=2))
                raise RuntimeError("Archived strategy history differs and requires exact review: " + name) from exc
            receipt[name] = {"matched": True, "protected_rows": len(old)}
    (evidence / "protected-history-readback.json").write_text(json.dumps(receipt, indent=2))
    return receipt
