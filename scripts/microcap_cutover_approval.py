"""Verify the original Microcap owner approval contract in any environment."""
from datetime import datetime
from hashlib import sha256
import json
import re
import subprocess

MARKER = "Microcap-Production-Approval-SHA256:"
APPROVAL_LINE = re.compile(r"Microcap-Production-Approval-SHA256: ([a-f0-9]{64})")
EMBEDDED = re.compile(r"Microcap-Production-Approval-SHA256: ([a-f0-9]{64})\n\n```json\n(.*)\n```",
                      re.DOTALL)
WORKFLOW = ".github/workflows/microcap-member-maintenance.yml"
TAG_WORKFLOW_PATH = ".github/workflows/microcap-candidate-acceptance.yml"
TAG_PREFIX = "microcap-accept-v1-"


def acceptance_tag(plan):
    return f"{TAG_PREFIX}{plan['pr']}-{plan['controller']}-{plan['whole_sha256'][:16]}"


def acceptance_route(run, plan):
    return (run.get("path") == WORKFLOW
            or (run.get("path") == TAG_WORKFLOW_PATH and run.get("event") == "push"
                and run.get("display_title") == "microcap-dispatch:" + acceptance_tag(plan)))


class ApprovalRefused(ValueError):
    """GitHub answered, and the required owner authorization is absent or stale."""


class ApprovalUnavailable(RuntimeError):
    """The approval could not be observed through the authenticated API."""


def approval_digest(plan):
    value = {key: item for key, item in plan.items() if key != "approval"}
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ApprovalRefused("The approved plan cannot be represented as canonical JSON") from exc
    return sha256(raw).hexdigest()


def _request(api, path):
    try:
        return api(path)
    except (OSError, KeyError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        # A private/API 404 alone cannot prove withdrawal.
        raise ApprovalUnavailable(f"Could not read original GitHub evidence at {path}") from exc


def _object(value):
    return value if isinstance(value, dict) else {}


def _same_repo(data, repository):
    return isinstance(data, dict) and str(data.get("full_name", "")).casefold() == repository.casefold()


def _owner(author, repository):
    return (author.get("author_association") == "OWNER"
            and author.get("performed_via_github_app") is None
            and _object(author.get("user")).get("type") == "User"
            and str(_object(author.get("user")).get("login", "")).casefold() == repository.split("/", 1)[0].casefold())


def _body(author):
    return str(author.get("body") or "").replace("\r\n", "\n").rstrip("\n")


def _check_pull(pr, plan, repository, *, require_open):
    if not isinstance(pr, dict) or not all(isinstance(pr.get(key), dict) for key in ("base", "head")):
        raise ApprovalUnavailable("GitHub returned incomplete original PR evidence")
    base, head = _object(pr.get("base")), _object(pr.get("head"))
    if (pr.get("number") != plan["pr"] or base.get("ref") != "main"
            or base.get("sha") != plan.get("previous_main")
            or head.get("sha") != plan.get("controller")
            or not _same_repo(base.get("repo"), repository)
            or not _same_repo(head.get("repo"), repository)
            or (require_open and (pr.get("state") != "open" or pr.get("merged")))):
        raise ApprovalRefused("The original PR has no active approval for this exact base and candidate head")


def verify_provenance(plan, api, repository, *, require_open=True):
    """Reconcile one exact approval; raises ApprovalRefused or ApprovalUnavailable."""
    approval = plan.get("approval")
    if (not isinstance(approval, dict) or set(approval) != {"kind", "id"}
            or approval["kind"] not in ("owner_comment", "owner_review")
            or type(approval["id"]) is not int or approval["id"] <= 0
            or type(plan.get("pr")) is not int or plan["pr"] <= 0):
        raise ApprovalRefused("An exact GitHub repository-owner comment or review ID is required")
    pull = _request(api, f"pulls/{plan['pr']}")
    _check_pull(pull, plan, repository, require_open=require_open)
    item = approval["id"]
    if approval["kind"] == "owner_comment":
        author = _object(_request(api, f"issues/comments/{item}"))
        expected_url = f"https://api.github.com/repos/{repository}/issues/{plan['pr']}"
        if str(author.get("issue_url", "")).casefold() != expected_url.casefold():
            raise ApprovalRefused("The owner comment belongs to another pull request")
    else:
        author = _object(_request(api, f"pulls/{plan['pr']}/reviews/{item}"))
        if author.get("state") != "APPROVED" or author.get("commit_id") != plan["controller"]:
            raise ApprovalRefused("The original owner review was dismissed or approves a different commit")
    if not author or "id" not in author:
        raise ApprovalUnavailable("GitHub returned incomplete original owner approval metadata")
    if author.get("id") != item or not _owner(author, repository):
        raise ApprovalRefused("The approval was not issued by the authenticated repository owner")
    _check_owner_veto(plan, api, repository, author, approval["kind"])
    body = _body(author)
    marker = APPROVAL_LINE.fullmatch(body) or EMBEDDED.fullmatch(body)
    if marker is None or marker[1] != approval_digest(plan):
        raise ApprovalRefused("The owner approval no longer binds the exact production plan")
    if marker.re == EMBEDDED:
        embedded = _parse_plan(marker[2])
        if approval_digest(embedded) != marker[1]:
            raise ApprovalRefused("The approved manifest has changed")
    return {"kind": approval["kind"], "id": item, "digest": marker[1],
            "owner": author["user"]["login"], "pr": plan["pr"]}


def _event_time(value):
    try:
        when = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ApprovalUnavailable("The order of owner approval and change request could not be established") from exc
    if when.tzinfo is None or when.utcoffset() is None:
        raise ApprovalUnavailable("The order of owner approval and change request could not be established")
    return when


def _check_owner_veto(plan, api, repository, author, kind):
    timestamp = "created_at" if kind == "owner_comment" else "submitted_at"
    for event in _pages(api, f"pulls/{plan['pr']}/reviews", scan_pages=3):
        event = _object(event)
        if not _owner(event, repository) or event.get("state") != "CHANGES_REQUESTED":
            continue
        commit = event.get("commit_id")
        if not commit:
            raise ApprovalUnavailable("The owner change request lacks its reviewed commit")
        if commit != plan["controller"]:
            continue
        decision_at = _event_time(author.get(timestamp))
        veto_at = _event_time(event.get("submitted_at"))
        if veto_at > decision_at:
            raise ApprovalRefused("The repository owner requested changes after the original approval")
        if veto_at == decision_at:
            raise ApprovalUnavailable("Owner approval and change request share a timestamp; order is unknown")


def _parse_plan(content):
    def strict_object(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON field")
        return result
    def invalid_numeric(value):
        raise ValueError(value)

    try:
        value = json.loads(content, object_pairs_hook=strict_object, parse_constant=invalid_numeric)
    except (ValueError, RecursionError) as exc:
        raise ApprovalRefused("The embedded approval contains invalid JSON") from exc
    if (not isinstance(value, dict) or "approval" in value
            or value.get("schema") != "microcap_pair_approval_v1"
            or value.get("status") != "approved_for_production"):
        raise ApprovalRefused("The owner comment must embed the original approved Microcap manifest")
    return value


def _verify_acceptance(plan, api, repository):
    number = plan.get("acceptance_artifact")
    if type(number) is not int or number <= 0:
        raise ApprovalRefused("The manifest lacks the independent acceptance artifact")
    artifact = _object(_request(api, f"actions/artifacts/{number}"))
    source_run = _object(artifact.get("workflow_run")).get("id")
    if (artifact.get("id") != number or artifact.get("expired") is not False
            or type(artifact.get("size_in_bytes")) is not int
            or not 0 < artifact["size_in_bytes"] < 32 * 1024**2
            or artifact.get("digest") != "sha256:" + str(plan.get("acceptance_sha256"))
            or type(source_run) is not int or source_run <= 0):
        raise ApprovalRefused("The independent acceptance artifact differs from the approved manifest")
    run = _object(_request(api, f"actions/runs/{source_run}"))
    if (run.get("id") != source_run or run.get("head_sha") != plan["controller"]
            or not acceptance_route(run, plan) or run.get("status") != "completed"
            or run.get("conclusion") != "success" or not _same_repo(run.get("repository"), repository)
            or not _same_repo(run.get("head_repository"), repository)):
        raise ApprovalRefused("There is no successful independent archive acceptance for the approved commit")


def _pages(api, path, *, scan_pages):
    for page in range(1, scan_pages + 1):
        prefix = "&" if "?" in path else "?"
        rows = _request(api, f"{path}{prefix}per_page=100&page={page}")
        if not isinstance(rows, list):
            raise ApprovalUnavailable(f"Unexpected GitHub listing at {path}")
        yield from rows
        if len(rows) < 100:
            return
    raise ApprovalUnavailable(f"GitHub paging limit reached at {path}")
