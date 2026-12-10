"""Keep cloud approval, the original close gate, and live retry distinct."""
from datetime import datetime
import json
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import microcap_cloud_cutover as cutover


OLD = "a" * 40
CANDIDATE = "b" * 40
MERGED = "c" * 40
PLAN = {
    "schema": "microcap_pair_approval_v1", "status": "approved_for_production",
    "candidate_run": 41, "pr": 11, "previous_main": OLD, "controller": CANDIDATE,
    "target": "2026-12-09", "reader": "d" * 40, "whole_sha256": "e" * 64,
}
EVENT = {"issue": {"number": 11}, "comment": {"id": 3}}


def owner_comment():
    fence = chr(96) * 3
    body = f"{cutover.MARKER} {cutover.approval_digest(PLAN)}\n\n{fence}json\n{json.dumps(PLAN)}\n{fence}"
    return {"id": 3, "body": body, "created_at": "2026-12-10T08:43:00Z"}


def configure(monkeypatch, tmp_path, *, main, plan=None):
    values = {
        "api": Mock(side_effect=lambda path: owner_comment() if path.startswith("issues/") else {}),
        "selected_main": Mock(side_effect=main),
        "candidate_plan": Mock(return_value=PLAN if plan is None else plan),
        "_verify_acceptance": Mock(),
        "read_config": Mock(),
        "selected_native_route": Mock(return_value=PLAN["target"]),
        "verify_provenance": Mock(),
        "merge_commit": Mock(return_value=MERGED),
        "assert_original_pull": Mock(),
        "assert_same_configs": Mock(),
        "require_checks": Mock(),
        "require_original_close": Mock(return_value={"delivery": "full_delivered"}),
        "require_activation_window": Mock(),
        "require_no_writers": Mock(),
        "git": Mock(),
    }
    for key, value in values.items():
        monkeypatch.setattr(cutover, key, value)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    return values


def test_approved_release_is_one_exact_lease(monkeypatch, tmp_path):
    controls = configure(monkeypatch, tmp_path, main=[OLD, OLD, MERGED])
    cutover.apply(EVENT, tmp_path)
    command = controls["git"].call_args.args
    assert "push" in command
    assert f"--force-with-lease=refs/heads/main:{OLD}" in command
    assert command[-1] == f"{MERGED}:refs/heads/main"
    assert json.loads((tmp_path / "active.json").read_text())["activated_main"] == MERGED
    assert "handoff=microcap-cloud-cutover-99-1" in (tmp_path / "outputs").read_text()


def test_retry_observes_same_update_without_republishing(monkeypatch, tmp_path):
    controls = configure(monkeypatch, tmp_path, main=[MERGED, MERGED])
    cutover.apply(EVENT, tmp_path)
    controls["git"].assert_not_called()
    controls["require_original_close"].assert_not_called()
    controls["verify_provenance"].assert_called_once()
    assert controls["verify_provenance"].call_args.kwargs == {"require_open": False}


def test_drifted_candidate_is_rejected_before_write(monkeypatch, tmp_path):
    controls = configure(monkeypatch, tmp_path, main=[], plan={**PLAN, "whole_sha256": "f" * 64})
    with pytest.raises(ValueError, match="original frozen candidate"):
        cutover.apply(EVENT, tmp_path)
    controls["git"].assert_not_called()
    controls["merge_commit"].assert_not_called()


def test_partial_original_close_is_not_permission_to_publish():
    report = {"date": "2026-12-10", "delivery": "partial_delivered",
              "normal_transaction": {}, "slot": {"runs": [{"id": 1, "conclusion": "success"}]}}
    with patch.object(cutover, "check", return_value=report):
        with pytest.raises(ValueError, match="unique full SMTP acceptance"):
            cutover.require_original_close(datetime(2026, 12, 10, 17, 15, tzinfo=cutover.BJ))


def test_rejected_close_keeps_intent_but_never_writes_main(monkeypatch, tmp_path):
    controls = configure(monkeypatch, tmp_path, main=[OLD])
    controls["require_original_close"].side_effect = ValueError("partial")
    with pytest.raises(ValueError, match="partial"):
        cutover.apply(EVENT, tmp_path)
    assert (tmp_path / "intent.json").is_file()
    assert not (tmp_path / "active.json").exists()
    controls["git"].assert_not_called()


def test_ported_owner_proof_rejects_github_app_approval():
    who = {"login": "liuruojiang", "type": "User"}
    repo = {"full_name": cutover.REPO}
    pull = {"number": 11, "state": "open", "merged": False,
            "base": {"ref": "main", "sha": OLD, "repo": repo},
            "head": {"sha": CANDIDATE, "repo": repo}}
    comment = dict(owner_comment(), user=who, author_association="OWNER",
                   issue_url=f"https://api.github.com/repos/{cutover.REPO}/issues/11")
    plan = {**PLAN, "approval": {"kind": "owner_comment", "id": 3}}
    evidence = {"pulls/11": pull, "issues/comments/3": comment,
                "pulls/11/reviews?per_page=100&page=1": []}
    assert cutover.verify_provenance(plan, evidence.__getitem__, cutover.REPO)["owner"] == "liuruojiang"
    comment["performed_via_github_app"] = {"id": 123}
    with pytest.raises(cutover.ApprovalRefused, match="authenticated repository owner"):
        cutover.verify_provenance(plan, evidence.__getitem__, cutover.REPO)


def test_rollback_refuses_if_another_original_writer_ran(monkeypatch, tmp_path):
    plan = {**PLAN, "approval": {"kind": "owner_comment", "id": 3}}
    floor = "2026-12-10T09:20:00+00:00"
    cutover.save(tmp_path, "active.json", {"plan": plan, "activated_main": MERGED, "activation_time_floor": floor})
    cutover.save(tmp_path, "readback-rejected.json", {"main": MERGED, "reason": "whole_archive_identity",
                                                     "approval_sha256": cutover.approval_digest(plan)})
    monkeypatch.setattr(cutover, "selected_main", lambda: MERGED)
    monkeypatch.setattr(cutover, "verify_provenance", Mock())
    writer_guard = Mock(side_effect=ValueError("Original production workflow ran"))
    monkeypatch.setattr(cutover, "require_no_writers", writer_guard)
    git = Mock()
    monkeypatch.setattr(cutover, "git", git)
    with pytest.raises(ValueError, match="Original production workflow ran"):
        cutover.rollback(tmp_path, tmp_path, tmp_path)
    writer_guard.assert_called_once_with(since=floor)
    git.assert_not_called()
