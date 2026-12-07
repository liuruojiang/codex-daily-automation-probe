"""Bind the six user-approved original issuer documents in the isolated cold run."""
from hashlib import sha256
from pathlib import Path
import json

from resume_originals import fetch_original_documents

APPROVED_PACKET_SHA = "fae072c1c3269d6d1e23a6231f3f75e7cdb0ff54869779c48f8e7237d63c2617"


def approved_events(packet):
    raw = Path(packet).read_bytes()
    if sha256(raw).hexdigest() != APPROVED_PACKET_SHA:
        raise ValueError("Approved issuer review packet identity differs")
    proof = json.loads(raw)
    events = {event["id"]: event for event in proof["events"]}
    if len(events) != 6 or proof["candidate_rewrite_allowed"] or proof["historical_parity_verified"]:
        raise ValueError("Approved packet scope differs")
    return proof, events


def bind_approved_row(review, native, symbol, notice_date):
    separator = ":" if ":" in review["title"] else "："
    native_title = review["title"].split(separator, 1)[-1]
    expected = (review["id"], review["symbol"], review["notice_date"], native_title, review["public_pdf"])
    actual = (
        native.get("announcement_id"), symbol, notice_date, native.get("title"), native.get("source_url"),
    )
    if (expected != actual or native.get("issuer_symbol") != symbol
            or native.get("source_provider") != "eastmoney"):
        raise ValueError("Approved issuer announcement does not match the actual source row: " + review["id"])


def install_approved_issuer_overlay(scratch, evidence, strategy_sha, archived_source_sha, source_observation_sha):
    from scripts import st_notice_evidence

    packet = Path(__file__).with_name("issuer-review-packet.json")
    proof, events = approved_events(packet)
    if (proof["approved_strategy_runtime"] != strategy_sha
            or proof["frozen_source_sha256"] != archived_source_sha
            or proof["current_notice_observation_sha256"] != source_observation_sha):
        raise ValueError("Issuer approvals do not bind this run's exact runtime and source")
    originals = scratch / "approved-issuer-originals"
    fetch_original_documents(
        {"issuer_document_sha256": {identity: event["issuer_document_sha256"] for identity, event in events.items()}},
        originals,
    )
    native_loader = st_notice_evidence.load_verified_events
    used = set()

    def read_with_exact_approval(root, symbol, first_trade, last_trade, notices):
        result = native_loader(root, symbol, first_trade, last_trade, notices)
        rows = notices.to_dict("records") if hasattr(notices, "to_dict") else notices
        for row in rows:
            identity = row.get("announcement_id")
            if identity not in events:
                continue
            review = events[identity]
            bind_approved_row(review, row, symbol, str(row.get("notice_date"))[:10])
            if identity in result and result[identity]["risk_actions"] != review["candidate_risk_actions"]:
                raise ValueError("An existing native registry action contradicts the approved packet")
            result[identity] = {
                "symbol": symbol,
                "notice_date": review["notice_date"],
                "actual_effective_date": review["documented_market_effective_date"],
                "risk_actions": dict(review["candidate_risk_actions"]),
                "reviewed_issuer_sha256": review["issuer_document_sha256"],
                "approved_review_packet_sha256": APPROVED_PACKET_SHA,
            }
            used.add(identity)
        return result

    st_notice_evidence.load_verified_events = read_with_exact_approval
    entry = {
        "approved_review_packet_sha256": APPROVED_PACKET_SHA,
        "approved_issuer_count": len(events),
        "approved_securities": sorted({item["symbol"] for item in events.values()}),
        "scope": "user_approved_isolated_cloud_recomputation_only",
        "formal_registry_written": False,
        "historical_outputs_accepted": False,
    }
    output = evidence / "approved-issuer-overlay.json"
    output.write_text(json.dumps(entry, indent=2))

    def verify_used():
        entry["applied_event_ids"] = sorted(used)
        output.write_text(json.dumps(entry, indent=2))
        if set(events) != used:
            raise ValueError("The full cold source did not reference every approved issuer review")

    return verify_used
