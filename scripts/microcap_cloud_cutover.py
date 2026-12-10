"""Apply one exact Microcap approval from the cloud, then verify its live reader."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timezone, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

from check_microcap_scheduled_delivery import check
from microcap_cutover_approval import (
    ApprovalRefused, EMBEDDED, MARKER, _owner, _pages, _parse_plan, _verify_acceptance,
    approval_digest, verify_provenance,
)
from microcap_scoped_settings import exact_native_seed_date
from microcap_scoped_whole_recovery import bundle_identity, download_artifact, fetch_latest
from prepare_microcap_local import atomic, encode
from read_microcap_cloud_candidate import REPO, api, read_config, register_candidate

BJ = timezone(timedelta(hours=8))
REF = "refs/heads/main"
REPO_URL = f"https://github.com/{REPO}.git"
CONFIGS = ("microcap_local_maintenance", "microcap_scoped_rebalance", "microcap_local_producer_runtime")
WRITERS = ("microcap-member-daily.yml", "microcap-member-maintenance.yml")
GATES = {"automation-tests", "maintenance-native-tests", "member-daily-tests",
         "strategy-tests (microcap)", "strategy-tests (icim)"}
SHA = re.compile(r"[0-9a-f]{40}")


def run(*args, env=None):
    return subprocess.check_output(args, env=env, timeout=90).decode().strip()


def git(*args, env=None):
    return run("git", "--no-replace-objects", *args, env=env)


def selected_main():
    ref = api("git/ref/heads/main")
    result = ref["object"]
    if ref["ref"] != REF or result["type"] != "commit" or not SHA.fullmatch(result["sha"]):
        raise ValueError("Production main did not resolve to an exact commit")
    return result["sha"]


def candidate_plan(candidate_run, previous, out):
    evidence = register_candidate(candidate_run, out / "candidate")
    prior_role = read_config(previous, CONFIGS[2])
    candidate = evidence["candidate_sha"]
    scoped = read_config(candidate, CONFIGS[1])
    if not SHA.fullmatch(prior_role["runtime_sha"]):
        raise ValueError("The current source producer is unbound")
    return {
        "schema": "microcap_pair_approval_v1", "status": "approved_for_production",
        "candidate_run": candidate_run, "target": evidence["target"],
        "pr": evidence["pull_request"], "previous_main": previous,
        "previous_controller": previous, "previous_producer": prior_role["runtime_sha"],
        "controller": candidate, "producer": scoped["producer_sha"], "reader": evidence["reader_sha"],
        "source_asset": evidence["source_asset_id"], "source_sha256": evidence["source_bundle_sha256"],
        "whole_asset": evidence["whole_asset_id"], "whole_sha256": evidence["whole_bundle_sha256"],
        "acceptance_artifact": evidence["acceptance_artifact_id"],
        "acceptance_sha256": evidence["acceptance_digest"].removeprefix("sha256:"),
    }


def save(out, name, value):
    atomic(out / name, encode(value))


def require_checks(plan):
    checks = json.loads(run("gh", "pr", "view", str(plan["pr"]), "-R", REPO,
                            "--json", "headRefOid,statusCheckRollup"))
    reports = checks["statusCheckRollup"]
    if (checks["headRefOid"] != plan["controller"]
            or not GATES <= {r.get("name") for r in reports if r.get("conclusion") == "SUCCESS"}
            or any(r.get("conclusion") != "SUCCESS" for r in reports)):
        raise ValueError("The exact candidate required checks have not all passed")


def require_activation_window(now):
    if now.weekday() >= 5 or not time(16, 15) <= now.time() <= time(18, 55, 59):
        raise ValueError("A new production update waits for the original closing window")


def require_original_close(now):
    require_activation_window(now)
    report = check(now.date(), original_handoff=True)
    trx, slot = report["normal_transaction"], report["slot"]
    rows = slot["runs"]
    if (report["date"] != now.date().isoformat() or report["delivery"] != "full_delivered"
            or not slot["confirmed_delivery_from_slot"] or slot["status"] != "found"
            or len(rows) != 1 or rows[0]["conclusion"] != "success"
            or trx["state"] != "smtp_accepted" or len(trx["marker_ids"]) != 1
            or len(trx["proofs"]) != 1 or trx["proofs"][0]["run_id"] != rows[0]["id"]):
        raise ValueError("The original same-day 16:00 close has no unique full SMTP acceptance")
    return report


def require_no_writers(since=None):
    for workflow in WRITERS:
        for status in ("in_progress", "queued", "waiting", "pending", "requested"):
            rows = api(f"actions/workflows/{workflow}/runs?branch=main&per_page=1&status={status}")
            if rows["total_count"] or rows["workflow_runs"]:
                raise ValueError(f"Original production workflow {workflow} has a {status} run")
        if since is not None:
            created = quote(">=" + since, safe="")
            rows = api(f"actions/workflows/{workflow}/runs?branch=main&per_page=1&created={created}")
            if rows["total_count"] or rows["workflow_runs"]:
                raise ValueError(f"Original production workflow {workflow} ran during this activation")


def assert_original_pull(plan, pull):
    if (pull["draft"] or pull["head"]["sha"] != plan["controller"]
            or pull["base"]["sha"] != plan["previous_main"]):
        raise ValueError("The original production PR is draft or no longer owns its approved base and head")


def merge_commit(plan, stamp):
    previous, candidate = plan["previous_main"], plan["controller"]
    git("fetch", "--no-tags", REPO_URL, previous, candidate)
    tree = git("merge-tree", "--write-tree", previous, candidate)
    if not SHA.fullmatch(tree) or previous == candidate:
        raise ValueError("The approved pair has no clean two-parent merge")
    for stem in CONFIGS:
        path = f"config/{stem}.json"
        if git("rev-parse", f"{tree}:{path}") != git("rev-parse", f"{candidate}:{path}"):
            raise ValueError("The merge changes an approved production configuration")
    identity = {"NAME": "Microcap production adoption", "EMAIL": "automation@users.noreply.github.com",
                "DATE": stamp}
    env = {**os.environ, **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
                           for key, value in identity.items()}}
    commit = git("commit-tree", tree, "-p", previous, "-p", candidate,
                 "-m", f"Merge approved Microcap pair from pull request #{plan['pr']}", env=env)
    if git("show", "-s", "--format=%T %P", commit).split() != [tree, previous, candidate]:
        raise ValueError("The exact production update differs from its approved tree or parents")
    return commit


def assert_same_configs(plan, observed):
    for stem in CONFIGS:
        if read_config(observed, stem) != read_config(plan["controller"], stem):
            raise ValueError("The live default pointers differ from the approved candidate")


def selected_native_route(plan, scoped, out):
    exact = exact_native_seed_date(scoped)
    if exact:
        if exact != plan["target"]:
            raise ValueError("The exact native seed does not belong to the approved date")
        return exact
    token = os.environ["GH_TOKEN"]
    latest = fetch_latest(token, plan["reader"])
    if latest is None:
        raise ValueError("The usual cloud reader cannot find the approved current archive")
    with TemporaryDirectory(dir=out, prefix="default-archive-") as work:
        archive, _ = download_artifact(latest, token, Path(work))
        identity = bundle_identity(archive, plan["reader"], plan["target"])
        if identity["seed_date"] != plan["target"] or identity["bundle_sha256"] != plan["whole_sha256"]:
            raise ValueError("The default archive selection does not bind the approved whole SHA-256")
    return None


def prepare(number, out):
    previous = selected_main()
    plan = candidate_plan(number, previous, out)
    if selected_main() != previous:
        raise ValueError("Production main changed during candidate preparation")
    assert_original_pull(plan, api(f"pulls/{plan['pr']}"))
    require_checks(plan)
    selected_native_route(plan, read_config(plan["controller"], CONFIGS[1]), out)
    save(out, "candidate-plan.json", plan)
    fence = chr(96) * 3
    text = f"{MARKER} {approval_digest(plan)}\n\n{fence}json\n{json.dumps(plan, indent=2)}\n{fence}\n"
    atomic(out / "owner-approval.md", text.encode())


def audit(number, out):
    evidence = register_candidate(number, out / "candidate")
    close = check(datetime.now(BJ).date(), original_handoff=True)
    save(out, "read-only-audit.json", {"historical_candidate": evidence, "original_close": close,
                                      "production_writes": False})


def apply(event, out):
    comment = api(f"issues/comments/{event['comment']['id']}")
    body = str(comment.get("body") or "").replace("\r\n", "\n").rstrip("\n")
    match = EMBEDDED.fullmatch(body)
    if match is None:
        raise ValueError("The original owner comment must bind an embedded portable plan")
    plan = _parse_plan(match[2])
    if plan["pr"] != event["issue"]["number"] or match[1] != approval_digest(plan):
        raise ValueError("The owner signature does not bind the original event and exact plan")
    previous = plan["previous_main"]
    if not SHA.fullmatch(previous):
        raise ValueError("The original production base is invalid")
    if plan != candidate_plan(plan["candidate_run"], previous, out):
        raise ValueError("The owner plan differs from the original frozen candidate evidence")
    plan["approval"] = {"kind": "owner_comment", "id": comment["id"]}
    _verify_acceptance(plan, api, REPO)
    scoped = read_config(plan["controller"], CONFIGS[1])
    exact = selected_native_route(plan, scoped, out)
    current = selected_main()
    verify_provenance(plan, api, REPO, require_open=current == previous)
    activated = merge_commit(plan, comment["created_at"])
    if current not in (previous, activated):
        raise ValueError("Production main belongs to a different transaction")
    lower_bound = comment["created_at"]
    if current == previous:
        lower_bound = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    intent = {"plan": plan, "activated_main": activated, "activation_time_floor": lower_bound}
    save(out, "intent.json", intent)
    if current == previous:
        assert_original_pull(plan, api(f"pulls/{plan['pr']}"))
        require_checks(plan)
        require_no_writers()
        save(out, "original-close.json", require_original_close(datetime.now(BJ)))
        require_no_writers()
        verify_provenance(plan, api, REPO)
        if selected_main() != previous:
            raise ValueError("Production main changed before submission")
        require_activation_window(datetime.now(BJ))
        try:
            git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
                "push", "--porcelain", f"--force-with-lease={REF}:{previous}", REPO_URL,
                f"{activated}:{REF}")
        except subprocess.SubprocessError:
            if selected_main() != activated:
                raise
    if selected_main() != activated:
        raise ValueError("The authorized update did not become the selected main")
    assert_same_configs(plan, activated)
    save(out, "active.json", {**intent, "exact_seed_date": exact})
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(f"reader={plan['reader']}\nmain={activated}\n")
        stream.write(f"handoff=microcap-cloud-cutover-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}\n")


def scheduled_event():
    main = selected_main()
    choices = {}
    for pull in _pages(api, 'pulls?state=open&base=main', scan_pages=3):
        if pull["draft"] or pull["head"]["repo"]["full_name"] != REPO:
            continue
        number = pull["number"]
        for comment in _pages(api, f"issues/{number}/comments", scan_pages=3):
            match = EMBEDDED.fullmatch(str(comment.get("body") or "").replace("\r\n", "\n").rstrip("\n"))
            if not match or not _owner(comment, REPO):
                continue
            try:
                plan = _parse_plan(match[2])
                if (type(plan.get("candidate_run")) is not int or plan["candidate_run"] <= 0
                        or plan.get("previous_main") != main or plan.get("controller") != pull["head"]["sha"]
                        or plan.get("pr") != number or match[1] != approval_digest(plan)):
                    continue
                plan["approval"] = {"kind": "owner_comment", "id": comment["id"]}
                verify_provenance(plan, api, REPO)
            except ApprovalRefused:
                continue
            previous = choices.get(match[1])
            if previous is None or previous["comment"]["id"] < comment["id"]:
                choices[match[1]] = {"issue": {"number": number}, "comment": {"id": comment["id"]}}
    if len(choices) > 1:
        raise ValueError("Multiple exact owner approvals target the same live main")
    return next(iter(choices.values()), None)


def readback(root, controller, handoff, out, scratch):
    from microcap_reviewed_runtime_recovery import read_archive_acceptance
    from microcap_scoped_whole_recovery import recover
    state = json.loads((handoff / "active.json").read_bytes())
    plan, main = state["plan"], state["activated_main"]
    if selected_main() != main or run("git", "-C", str(controller), "rev-parse", "HEAD") != main:
        raise ValueError("The live activation changed before independent readback")
    assert_same_configs(plan, main)
    verify_provenance(plan, api, REPO, require_open=False)
    scoped = read_config(main, CONFIGS[1])
    seed = scoped["whole_seed"]
    prior = read_archive_acceptance(handoff / "candidate/original-diagnostics.zip", plan["acceptance_sha256"])
    restored = recover(root=root, runtime_sha=plan["reader"], not_after=plan["target"],
                       bundle=scratch / "live-whole.zip", receipt=out / "native-default-restore.json",
                       token=os.environ["GH_TOKEN"], fallback_url=seed["url"],
                       fallback_sha256=seed["sha256"], prior_acceptance=prior,
                       verify_installed_files=True, exact_release_date=state["exact_seed_date"])
    if selected_main() != main:
        raise ValueError("The original active main changed during independent readback")
    if (restored.get("restored") is not True or restored["seed_date"] != plan["target"]
            or restored["bundle_sha256"] != plan["whole_sha256"]
            or restored.get("prior_archive_acceptance_sha256") != plan["acceptance_sha256"]):
        reject(out, state, "whole_archive_identity")
        raise ValueError("Independent live reader did not consume the exact approved archive")
    source_directory = scratch / "source-readback"
    subprocess.run([sys.executable, "-B", str(controller / "scripts/restore_microcap_scoped_inputs.py"),
                    "--root", str(root), "--config", str(controller / ("config/" + CONFIGS[0] + ".json")),
                    "--not-after-date", plan["target"], "--out", str(source_directory)],
                   check=True, timeout=900)
    source = json.loads((source_directory / "receipt.json").read_bytes())
    if selected_main() != main:
        raise ValueError("The original active main changed during independent source readback")
    if (source.get("status") != "native_scoped_sources_staged" or source.get("source_target") != plan["target"]
            or source.get("bundle_sha256") != plan["source_sha256"] or source.get("issuer_count") != 300):
        reject(out, state, "source_archive_identity")
        raise ValueError("Independent live reader did not consume the exact approved source package")
    assert_same_configs(plan, main)
    save(out, "live-consumer.json", {"status": "verified_live_configured_archive_consumer",
                                    "main": main, "target": plan["target"], "source_asset": plan["source_asset"],
                                    "consumer": restored, "source": source, "sending": "skipped"})


def reject(out, state, reason):
    save(out, "readback-rejected.json", {"main": state["activated_main"],
                                          "approval_sha256": approval_digest(state["plan"]), "reason": reason})
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(f"rejection=microcap-cloud-live-readback-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}\n")


def rollback(handoff, evidence, out):
    state = json.loads((handoff / "active.json").read_bytes())
    rejected = json.loads((evidence / "readback-rejected.json").read_bytes())
    plan, active = state["plan"], state["activated_main"]
    previous = plan["previous_main"]
    if (rejected["main"] != active or rejected["approval_sha256"] != approval_digest(plan)
            or rejected["reason"] not in ("whole_archive_identity", "source_archive_identity")
            or not SHA.fullmatch(active) or not SHA.fullmatch(previous)):
        raise ValueError("Independent rejection does not bind this exact active transaction")
    verify_provenance(plan, api, REPO, require_open=False)
    if selected_main() != active:
        raise ValueError("The rejected transaction no longer owns main")
    require_no_writers(since=state["activation_time_floor"])
    git("fetch", "--no-tags", REPO_URL, active, previous)
    if git("rev-parse", f"{active}^1") != previous:
        raise ValueError("The rejected commit does not own its original rollback tree")
    tree = git("rev-parse", f"{previous}^{{tree}}")
    stamp = datetime.now(timezone.utc).isoformat()
    env = {**os.environ, "GIT_AUTHOR_NAME": "Microcap production adoption",
           "GIT_COMMITTER_NAME": "Microcap production adoption",
           "GIT_AUTHOR_EMAIL": "automation@users.noreply.github.com",
           "GIT_COMMITTER_EMAIL": "automation@users.noreply.github.com",
           "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    commit = git("commit-tree", tree, "-p", active, "-m", f"Restore rejected Microcap pair from PR #{plan['pr']}", env=env)
    if git("show", "-s", "--format=%T %P", commit).split() != [tree, active]:
        raise ValueError("Rollback tree or parent differs from the frozen transaction")
    require_no_writers(since=state["activation_time_floor"])
    git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "push", "--porcelain", f"--force-with-lease={REF}:{active}", REPO_URL, f"{commit}:{REF}")
    if selected_main() != commit:
        raise ValueError("The guarded rollback is not the selected main")
    save(out, "rolled-back.json", {"status": "rolled_back", "rejected_main": active, "main": commit,
                                  "restored_tree": tree})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("candidate_run", type=int)
    p.add_argument("out", type=Path)
    p = sub.add_parser("audit")
    p.add_argument("candidate_run", type=int)
    p.add_argument("out", type=Path)
    p = sub.add_parser("apply")
    p.add_argument("event", type=Path)
    p.add_argument("out", type=Path)
    p = sub.add_parser("schedule")
    p.add_argument("out", type=Path)
    p = sub.add_parser("readback")
    for name in ("root", "controller", "handoff", "out", "scratch"):
        p.add_argument(name, type=Path)
    p = sub.add_parser("rollback")
    for name in ("handoff", "evidence", "out"):
        p.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.candidate_run, args.out)
    elif args.mode == "audit":
        audit(args.candidate_run, args.out)
    elif args.mode == "apply":
        apply(json.loads(args.event.read_bytes()), args.out)
    elif args.mode == "schedule":
        event = scheduled_event()
        if event is not None:
            apply(event, args.out)
    elif args.mode == "readback":
        readback(args.root, args.controller, args.handoff, args.out, args.scratch)
    else:
        rollback(args.handoff, args.evidence, args.out)


if __name__ == "__main__":
    main()
