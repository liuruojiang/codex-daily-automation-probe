"""Exact audit of provider metadata changes with no change to native ST selection."""
from copy import deepcopy
from hashlib import sha256

ALLOWED_METADATA_FIELDS = frozenset({"columns", "sort_date"})


def digest(value):
    return sha256(value).hexdigest()


def metadata_differences(previous, current):
    differences = {}
    for identity in sorted(previous.keys() & current.keys()):
        old, new = previous[identity], current[identity]
        fields = {
            key for key in old.keys() | new.keys()
            if key != "display_time"
            and (old.get(key) != new.get(key) or (key in old) != (key in new))
        }
        if fields:
            differences[identity] = sorted(fields)
    return differences


def evaluate_metadata(previous, current, precision):
    """Read both through the normal selectors and the original display-time policy."""
    from microcap_top100_mom16_biweekly_live_v2_0 import freq_mod
    from scripts.st_notice_boundary_20261111 import _selectors
    from scripts.st_notice_boundary_20261117 import canonical, stable
    from scripts.st_notice_evidence import StNoticeEvidenceError

    if previous.keys() != current.keys():
        raise StNoticeEvidenceError("Notice additions/removals require their own exact review")
    differences = metadata_differences(previous, current)
    if not differences or any(set(fields) - ALLOWED_METADATA_FIELDS for fields in differences.values()):
        raise StNoticeEvidenceError("The notice changes extend past catalog-column and sort metadata")
    comparable = deepcopy(current)
    affected = {}
    for identity, fields in differences.items():
        old, new = previous[identity], current[identity]
        if not set(fields) <= old.keys() & new.keys():
            raise StNoticeEvidenceError("A reviewed metadata field was added or removed")
        old_decision = (_selectors(old), freq_mod.classify_st_notice_risk_actions(old["title"]))
        new_decision = (_selectors(new), freq_mod.classify_st_notice_risk_actions(new["title"]))
        if old_decision != new_decision:
            raise StNoticeEvidenceError("A catalog change alters native ST selection: " + identity)
        for field in fields:
            comparable[identity][field] = deepcopy(old[field])
        affected[identity] = {
            "fields": fields, "title": old["title"], "notice_date": old["notice_date"],
            "symbols": sorted({code["stock_code"] for code in old["codes"]}),
            "native_st_selected": sorted(old_decision[0]),
            "native_st_actions": old_decision[1],
        }
    original_precision = precision(previous, comparable)
    changed = sorted(identity for identity in previous if previous[identity] != current[identity])
    return dict(
        original_precision,
        policy="exact_reviewed_catalog_columns_and_sort_metadata_v1",
        boundary_native_content_unchanged=False,
        changed_event_count=len(changed),
        changed_event_ids_sha256=digest(canonical(changed)),
        previous_stable_native_sha256=digest(canonical(stable(previous))),
        current_stable_native_sha256=digest(canonical(stable(current))),
        affected=affected,
        risk_projection_unchanged=True,
        original_archive_boundary_preserved=True,
        historical_state_rewrite_authorized=False,
    )


def certify_metadata_review(previous, current, precision, certificate, document_dir):
    """Apply only a certificate matching both complete stable datasets and every original PDF."""
    from scripts.st_notice_boundary_20261117 import canonical, stable
    from scripts.st_notice_evidence import StNoticeEvidenceError

    if (digest(canonical(stable(previous))) != certificate["previous_stable_native_sha256"]
            or digest(canonical(stable(current))) != certificate["current_stable_native_sha256"]):
        return None
    decision = evaluate_metadata(previous, current, precision)
    affected = decision["affected"]
    documents = certificate["issuer_document_sha256"]
    if (affected != certificate["affected"] or set(documents) != set(affected)
            or certificate.get("historical_state_rewrite_authorized") is not False):
        raise StNoticeEvidenceError("Exact metadata review certificate scope differs")
    for identity, expected in documents.items():
        path = document_dir / (identity + ".pdf")
        raw = path.read_bytes()
        if (digest(raw) != expected or not raw.startswith(b"%PDF-")
                or b"%%EOF" not in raw[-1024:]):
            raise StNoticeEvidenceError("Exact issuer source PDF differs: " + identity)
    return dict(decision, issuer_document_sha256=documents)
