"""Read-only IC/IM version handoff and bounded intraday retry evidence."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

try:
    from . import classify_icim_component_retry as component
except ImportError:
    import classify_icim_component_retry as component


SLOTS = (35, 40, 45, 50, 55)
SHA = re.compile(r"[a-f0-9]{40}")
HASH = re.compile(r"[a-f0-9]{64}")


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new(path, value):
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")


def _identity(workflow):
    pin, digest = workflow["strategy_pin"], workflow["workflow_sha256"]
    if not SHA.fullmatch(pin) or not HASH.fullmatch(digest):
        raise ValueError("Invalid IC/IM workflow identity")
    return pin, digest


def version_receipt(official, installed, source, acceptance, observed, *, errors=None):
    """Compare the formal workflow, current runtime and exact local acceptance."""
    result = dict(schema="icim_local_release_handoff_v1", checked_at=observed.isoformat(),
                  market_date=observed.date().isoformat(),
                  official=official, installed=installed, source=source, acceptance=acceptance,
                  errors=errors or {}, differences={}, intraday_authorized=False)
    if official is not None:
        expected_pin, expected_workflow = _identity(official)
        for name, record in (("installed", installed), ("source", source)):
            if record is not None and record["strategy_pin"] != expected_pin:
                result["differences"][name] = dict(expected=expected_pin, actual=record["strategy_pin"])
        if acceptance is not None:
            actual_pin, actual_workflow = _identity(acceptance)
            if (actual_pin, actual_workflow) != (expected_pin, expected_workflow):
                result["differences"]["acceptance"] = dict(
                    expected_strategy=expected_pin, actual_strategy=actual_pin,
                    expected_workflow=expected_workflow, actual_workflow=actual_workflow)
    if result["errors"] or any(item is None for item in (official, installed, source, acceptance)):
        result.update(status="verification_unavailable", action="restore_readback_and_handoff")
    elif result["differences"]:
        result.update(status="handoff_required", action="prepare_verify_and_adopt_exact_official_release")
    else:
        result.update(status="aligned", action="continue_original_daily_gate")
    return result


def _load_installation(home):
    path = home / "scripts/inspect_local_session_install.py"
    spec = importlib.util.spec_from_file_location("_icim_handoff_install", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.inspect(home, "icim")


def check_version(home, *, clock=None):
    """Use the actual installed and formal entry points. Works before 14:15."""
    errors = {}
    official = installed = source = acceptance = None
    try:
        config_path = home / "scripts/realtime_daily_gate.json"
        config_sha = sha(config_path)
        config = read(config_path)
        root = Path(config["icim_source"]).resolve(strict=True)
        install = _load_installation(home)
        pointer = install["installation"]
        installed = dict(strategy_pin=install["icim_release"]["strategy_pin"],
                         pointer_sha256=install["pointer_sha256"], prepared=pointer["prepared"])
        bundle_scripts = Path(pointer["automation_root"]).resolve(strict=True) / "scripts"
        sys.path.insert(0, str(bundle_scripts))
        import run_icim_local_independent as gate
        if Path(gate.__file__).resolve().parent != bundle_scripts:
            raise ValueError("Version check did not import the installed IC/IM entry")
        native = gate.native_module(home)
        official = gate.remote_workflow(native)
        prepared = Path(pointer["prepared"])
        receipt = Path(pointer["acceptance"])
        receipt_bytes = receipt.read_bytes()
        if hashlib.sha256(receipt_bytes).hexdigest() != pointer["acceptance_sha256"]:
            raise ValueError("Local acceptance hash differs from the installed pointer")
        value = json.loads(receipt_bytes)
        if (value["pass"] is not True or Path(value["prepared"]).resolve() != prepared.resolve()
                or value["prepared_sha256"] != pointer["prepared_receipt_sha256"]):
            raise ValueError("Local acceptance does not qualify the installed inventory")
        acceptance = value["workflow"]
        gate.verify_group_evidence(value)
        if not value.get("artifacts") or any(sha(Path(path)) != expected for path, expected in value["artifacts"].items()):
            raise ValueError("Local acceptance regression artifacts changed")
        head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                       timeout=12, text=True).strip()
        if not SHA.fullmatch(head):
            raise ValueError("Local strategy source does not have an immutable Git identity")
        source = dict(root=str(root), strategy_pin=head)
        if head == installed["strategy_pin"] == official["strategy_pin"]:
            gate.verify_icim(native, prepared, config, head)
        if (sha(home / "icim_local_install.json") != installed["pointer_sha256"]
                or sha(config_path) != config_sha):
            raise ValueError("Local installation changed during version verification")
        if _identity(gate.remote_workflow(native)) != _identity(official):
            raise ValueError("Formal IC/IM workflow changed during version verification")
    except Exception as error:
        errors["verification"] = f"{type(error).__name__}: {error}"
    observed = clock() if clock else datetime.now(component.BEIJING)
    return version_receipt(official, installed, source, acceptance, observed, errors=errors)


def retry_stop(product, market_date, reason, evidence, observed):
    """Record an explicit stop when deciding, using existing underlying evidence."""
    evidence = evidence.resolve(strict=True)
    if (observed.utcoffset() is None or observed.astimezone(component.BEIJING).date() != component.day(market_date)
            or not component.WINDOW_START <= observed.astimezone(component.BEIJING).time() < component.WINDOW_END):
        raise ValueError("A stopped retry must be recorded during the active intraday window")
    return dict(schema="icim_component_retry_stop_v1", product=product, market_date=market_date,
                stopped_at=observed.astimezone(component.BEIJING).isoformat(), reason=reason, evidence=str(evidence),
                evidence_sha256=sha(evidence))


def retry_receipt(product, market_date, classifications, observed, stop_receipt=None):
    """Account for each original slot using its classified, immutable raw inputs."""
    market_date = component.day(market_date)
    if observed.utcoffset() is None:
        raise ValueError("Retry observation clock must have a timezone")
    observed = observed.astimezone(component.BEIJING)
    if observed.date() != market_date or product not in ("IC", "IM"):
        raise ValueError("Retry closeout requires the same product and Beijing session")
    stop = None
    if stop_receipt is not None:
        stop_bytes = stop_receipt.read_bytes()
        stated = json.loads(stop_bytes)
        stopped = component.shanghai(stated["stopped_at"])
        if (stated["reason"] not in ("user_stopped", "prerequisite_blocked")
                or stopped > observed or stated != retry_stop(
                    product, market_date.isoformat(), stated["reason"], Path(stated["evidence"]), stopped)):
            raise ValueError("Stop evidence differs from its recorded product, reason, or clock")
        stop = dict(stopped_at=stopped.isoformat(), reason=stated["reason"],
                    stop_receipt=str(stop_receipt.resolve()),
                    stop_receipt_sha256=hashlib.sha256(stop_bytes).hexdigest())
    records = {}
    for path in classifications:
        classification_bytes = path.read_bytes()
        classified = json.loads(classification_bytes)
        result_path = Path(classified["source_result"])
        hashes_path = Path(classified["ledger_hashes"])
        result_bytes, hashes_bytes = result_path.read_bytes(), hashes_path.read_bytes()
        if (hashlib.sha256(result_bytes).hexdigest() != classified["source_result_sha256"]
                or hashlib.sha256(hashes_bytes).hexdigest() != classified["ledger_hashes_sha256"]):
            raise ValueError("Retry classification no longer matches the original files")
        result = json.loads(result_bytes)
        verified = component.classify(result, json.loads(hashes_bytes), product, market_date)
        if any(classified.get(key) != value for key, value in verified.items()):
            raise ValueError("Retry classification differs from its source")
        start, end = (component.shanghai(result[key]) for key in ("started_at", "completed_at"))
        slot = start.minute // 5 * 5
        if start.hour != 14 or slot not in SLOTS or slot in records or end > observed:
            raise ValueError("Unexpected, duplicate or future retry slot")
        if stop is not None and start >= stopped:
            raise ValueError("Retry launched after the recorded stop")
        records[slot] = dict(status=verified["status"], classification=str(path.resolve()),
                             classification_sha256=hashlib.sha256(classification_bytes).hexdigest(),
                             started_at=start.isoformat(),
                             completed_at=end.isoformat())
    slots = {}
    resolved_at = previous = previous_end = None
    for minute in SLOTS:
        slot_time = datetime.combine(market_date, time(14, minute), component.BEIJING)
        slot_end = slot_time + timedelta(minutes=5)
        if minute in records:
            if resolved_at is not None:
                raise ValueError("Duplicate retry after the component was confirmed")
            status = records[minute]
            new_start = component.shanghai(status["started_at"])
            if previous_end is not None and new_start < previous_end:
                raise ValueError("Concurrent retries for the same product")
            previous = status
            previous_end = component.shanghai(status["completed_at"])
            if status["status"] == "complete_intraday_product_signal":
                resolved_at = previous_end
        elif resolved_at is not None and resolved_at < slot_end:
            status = dict(status="not_needed_component_confirmed", evidence_completed_at=resolved_at.isoformat())
        elif stop is not None and slot_end > stopped:
            status = dict(status="stopped_with_evidence", **stop)
        elif previous_end is not None and previous_end >= slot_end:
            status = dict(status="previous_retry_in_flight", classification=previous["classification"],
                          classification_sha256=previous["classification_sha256"],
                          evidence_completed_at=previous_end.isoformat())
        elif observed >= slot_end:
            status = dict(status="missed_without_disposition")
        else:
            status = dict(status="awaiting_evidence")
        slots[slot_time.strftime("%H:%M")] = status
    states = {value["status"] for value in slots.values()}
    return dict(schema="icim_component_retry_closeout_v1", market_date=market_date.isoformat(),
                product=product, checked_at=observed.isoformat(),
                status=("requires_followup" if "missed_without_disposition" in states else
                        "open" if "awaiting_evidence" in states else "accounted_for"),
                slots=slots)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="mode", required=True)
    version = subs.add_parser("version")
    version.add_argument("--automation-home", type=Path, required=True)
    retry = subs.add_parser("retry-closeout")
    stop = subs.add_parser("retry-stop")
    for sub in (retry, stop):
        sub.add_argument("--product", choices=("IC", "IM"), required=True)
        sub.add_argument("--market-date", required=True)
    retry.add_argument("--classification", type=Path, action="append", default=[])
    retry.add_argument("--stop-receipt", type=Path)
    stop.add_argument("--reason", choices=("user_stopped", "prerequisite_blocked"), required=True)
    stop.add_argument("--evidence", type=Path, required=True)
    for sub in (version, retry, stop):
        sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.mode == "version":
        result = check_version(args.automation_home.resolve())
    elif args.mode == "retry-stop":
        result = retry_stop(args.product, args.market_date, args.reason, args.evidence, datetime.now(component.BEIJING))
    else:
        result = retry_receipt(args.product, args.market_date, args.classification,
                               datetime.now(component.BEIJING), args.stop_receipt)
    write_new(args.out, result)
    print(json.dumps(result, ensure_ascii=False))
    return int(result.get("status") not in {None, "aligned", "accounted_for", "open"})


if __name__ == "__main__":
    raise SystemExit(main())
