"""The exception never authorizes manufacturing a missing or conflicting receipt."""
from pathlib import Path
import sys
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import microcap_open as mo


@pytest.mark.parametrize("state", [None, "", "ABSENT", "READY", "CARRY"])
def test_model_change_rejects_other_receipts(monkeypatch, state):
    monkeypatch.setenv("MODEL_20261218_AUTH", "success")
    with pytest.raises(ValueError, match="original UNAVAILABLE"):
        mo.correction_1218({}, None, [], state)


def test_original_and_checked_model_inputs_both_required(monkeypatch):
    monkeypatch.delenv("MODEL_20261218", raising=False)
    monkeypatch.setenv("MODEL_20261218_AUTH", "skipped")
    with pytest.raises(ValueError, match="original UNAVAILABLE"):
        mo.correction_1218({}, None, [], "UNAVAILABLE")
    monkeypatch.setenv("MODEL_20261218_AUTH", "success")
    with pytest.raises(ValueError, match="record|missing"):
        mo.correction_1218({}, None, [], "UNAVAILABLE")
    import gzip, base64
    monkeypatch.setenv("MODEL_20261218", base64.b64encode(gzip.compress(b"{}")).decode())
    with pytest.raises(ValueError, match="record changed"):
        mo.correction_1218({}, None, [], "UNAVAILABLE")


def test_delivery_never_supplies_the_private_snapshot_to_mail_steps():
    flow = Path(__file__).resolve().parents[1] / ".github/workflows/microcap-member-daily.yml"
    steps = yaml.safe_load(flow.read_bytes())["jobs"]["send"]["steps"]
    receivers = [s for s in steps if "MODEL_20261218" in s.get("env", {})]
    assert [s["id"] for s in receivers] == ["compute"]
    auth = next(s for s in steps if s.get("id") == "opening_auth")
    assert steps.index(auth) < steps.index(receivers[0])
    gate = receivers[0]["env"]["MODEL_20261218"]
    assert "steps.opening_auth.outcome == 'success'" in gate
    assert "steps.previous.outputs.model_1218 == 'true'" in gate
