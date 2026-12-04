"""Bind the formal-page parser repair to the audited daily-source release."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_ic_im_v1_4_digest as digest
import verify_icim_source_release as verifier

OLD = "docs/ic_im_report_close_observation_20261124_v3_manifest.json"
NEW = "docs/ic_im_fear_formal_page_20261202_v1_manifest.json"
RELEASE = "20261202-fear-formal-page-v1"
COMMIT = "d" * 40


def proof(name):
    raw = (ROOT / name).read_bytes()
    m = json.loads(raw)
    return {"status": "verified", "release": m["release"], "strategy_sha": COMMIT,
            "manifest_sha256": hashlib.sha256(raw).hexdigest(), "source_sha256": m["files"],
            "support_sha256": m["support_files"], "verified_at": datetime.now(timezone.utc).isoformat()}


def test_only_the_reviewed_fear_parser_inventory_changes():
    old, new = (json.loads((ROOT / name).read_bytes()) for name in (OLD, NEW))
    assert new["release"] == RELEASE and new["build_identity_unchanged"] is True
    assert len(new["files"]) == 32 and new["files"].keys() == old["files"].keys()
    assert {k for k in new["files"] if new["files"][k] != old["files"][k]} == {
        "ic_im_fear_grid_v1.py"}
    for key in ("support_files", "historical_exclusion_registry",
                "historical_exclusion_registry_sha256", "daily_gate_deselections",
                "daily_gate_outer_timeout_seconds", "required_test_helpers"):
        assert new[key] == old[key]
    assert new["required_local_tests"] == old["required_local_tests"] + [
        "test_ic_im_fear_page_layout_20261202.py"]
    assert len(new["required_local_tests"]) == 67
    assert len(new["daily_gate_deselections"]) == 5
    assert all(new["fixture_sha256"][k] == v for k, v in old["fixture_sha256"].items())


def test_renderer_requires_exact_current_source_proof(tmp_path):
    path = tmp_path / "proof.json"
    current = proof(NEW)
    path.write_text(json.dumps(current))
    assert digest.source_provenance(str(path), COMMIT, RELEASE) == current
    wrong_parser = {**current["source_sha256"],
                    "ic_im_fear_grid_v1.py": proof(OLD)["source_sha256"]["ic_im_fear_grid_v1.py"]}
    for bad in (proof(OLD), {**current, "support_sha256": {}},
                {**current, "source_sha256": wrong_parser},
                {**current, "manifest_sha256": "0" * 64}):
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="source provenance"):
            digest.source_provenance(str(path), COMMIT, RELEASE)


def test_verifier_refuses_fallback_to_the_old_manifest(tmp_path, monkeypatch):
    old_path = tmp_path / OLD
    old_path.parent.mkdir(parents=True)
    old_path.write_bytes((ROOT / OLD).read_bytes())

    def git(args, **kwargs):
        if args[-2:] == ["rev-parse", "HEAD"]:
            return COMMIT + "\n"
        if "ls-tree" in args:
            return NEW + "\n" + OLD + "\n"
        pytest.fail("new pinned manifest must reject before reading the old manifest")

    monkeypatch.setattr(verifier.subprocess, "check_output", git)
    with pytest.raises(ValueError, match="pinned release manifest is missing"):
        verifier.verify(tmp_path, COMMIT)


def test_current_failure_cannot_omit_bound_diagnostic(tmp_path):
    with pytest.raises(ValueError, match="current producer requires a bound failure diagnostic"):
        digest.verified_failure_diagnostic(tmp_path / "result.json", {}, proof(NEW))


def test_production_and_readiness_preserve_the_same_release_and_pin():
    daily = (ROOT / ".github/workflows/ic-im-v1-4-daily-digest.yml").read_text()
    ready = (ROOT / ".github/workflows/ic-im-v1-4-delivery-readiness.yml").read_text()
    current_release = "20261204-510500-sina-close-identity-v1"
    assert daily.count("--expected-source-release " + current_release) == 1
    assert ready.count("--expected-source-release " + current_release) == 1
    pins = re.findall(r"repository: liuruojiang/ic-im-rolling-arbitrage\s+ref: ([0-9a-f]{40})\b", daily)
    assert len(pins) == 1
    assert daily.count("--expected-strategy-sha " + pins[0]) == 1
    assert daily.count("--expected-source-sha " + pins[0]) == 1
    assert "--expected-source-sha ${{ steps.pin.outputs.sha }}" in ready
