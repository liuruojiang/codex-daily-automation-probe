"""Workflow regressions for the compact incremental NAV producer."""

from pathlib import Path
import re

import yaml


def test_replay_mode_routes_to_original_checkpoints_and_cannot_enter_mail_jobs():
    flow = Path(__file__).resolve().parents[1] / ".github/workflows/microcap-member-daily.yml"
    jobs = yaml.load(flow.read_bytes(), Loader=yaml.BaseLoader)["jobs"]
    for name in ("reconcile_marker", "send"):
        assert "inputs.portfolio_nav_replay_date == ''" in jobs[name]["if"]
    replay = jobs["portfolio_nav_replay"]
    assert "github.actor == github.repository_owner" in replay["if"]
    run = "\n".join(step.get("run", "") for step in replay["steps"])
    assert run.count("--current-only") == 2
    assert 'microcap-nav-validation-' in run
    assert 'a-share-microcap-daily-net-validation-v1' in run
    assert 'refresh-all' not in run and 'send_report' not in run


def test_original_16_slot_publishes_only_after_exact_checkpoint_and_before_its_own_audit():
    flow = Path(__file__).resolve().parents[1] / ".github/workflows/microcap-member-daily.yml"
    steps = yaml.load(flow.read_bytes(), Loader=yaml.BaseLoader)["jobs"]["send"]["steps"]
    positions = {step["id"]: i for i, step in enumerate(steps) if "id" in step}
    assert positions["checkpoint_upload"] < positions["daily_nav"] < positions["daily_nav_upload"] < positions["portfolio_nav_handoff"]
    nav = steps[positions["daily_nav"]]
    assert "steps.compute.outcome == 'success'" in nav["if"]
    assert "steps.checkpoint_upload.outputs.artifact-id != ''" in nav["if"]
    assert "inputs.external_schedule" in nav["if"] and "close_confirmed" in nav["if"]
    assert "--result daily-result/result.json" in nav["run"]
    assert "refresh-all" not in nav["run"]
    upload = steps[positions["daily_nav_upload"]]
    assert re.match(r"a-share-microcap-daily-net-v1-", upload["with"]["name"])
