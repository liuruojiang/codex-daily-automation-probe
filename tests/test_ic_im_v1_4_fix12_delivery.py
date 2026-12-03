"""FIX12 close-email cutover and protected-route regression cases."""
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_ic_im_v1_4_digest as digest
import check_ic_im_v1_4_delivery as gate
import ic_im_put_execution_contract as opening
import ic_im_v1_4_delivery_contract as contract
import ic_im_v1_4_mail_transaction as mail
import prepare_ic_im_v1_4_marker as marker


CUTOVER = date(2026, 12, 3)


def test_fix12_close_marker_and_intent_use_the_same_signal_day_namespace():
    before = date(2026, 12, 2)
    assert gate.expected_identity_for_day(before) == (gate.FIX11_BUILD, gate.FIX11_DELIVERY_REVISION)
    assert gate.FIX11_IDENTITY_TAG in gate.marker_prefix(before, "close_confirmed")
    build, revision = gate.expected_identity_for_day(CUTOVER)
    assert (build, revision) == (gate.FIX12_BUILD, gate.FIX12_DELIVERY_REVISION)
    tag = hashlib.sha256(f"{build}\n{revision}".encode()).hexdigest()[:12]
    payload = {"status": "ok", "strategy_revision": "r1", "publication_mode": "close_confirmed",
               "market_date": str(CUTOVER), "completed_day": str(CUTOVER),
               "verified_day": str(CUTOVER), "build": build, "delivery_revision": revision,
               "digest": "e" * 64}
    name = marker.marker_name(payload)
    prefix = gate.marker_prefix(CUTOVER, "close_confirmed")
    assert tag in name and name.startswith(prefix)
    assert gate.marker_exists({"artifacts": [{"name": name}]}, prefix)
    assert gate.pending_send_exists({"artifacts": [{"name": name + "-send-intent"}]}, prefix)
    assert not gate.marker_exists({"artifacts": [{"name": name}]}, gate.marker_prefix(before, "close_confirmed"))
    assert mail.build_transaction(payload, b"{}", CUTOVER, "close_confirmed", "normal")["marker_name"] == name
    with pytest.raises(ValueError, match="signal-day identity"):
        marker.marker_name({**payload, "build": gate.FIX11_BUILD})


def test_fix12_mail_describes_confirmed_d_state_and_tightened_grid():
    signal = {"market_date": str(CUTOVER), "momentum_volume_ratio": .84, "momentum_volume_pass": True,
              "momentum_score": 1.0, "momentum_abs20": .02, "momentum_next_weight": 1.0}
    assert "D 成交量门禁放行" in digest.momentum_reason("IM", signal)
    assert "未通过0.85门槛" not in digest.momentum_reason("IM", signal)
    placeholder = {**signal, "momentum_volume_placeholder": True, "momentum_volume_pass": False}
    assert "未计入 D 确认天数，D 成交量门禁关闭" in digest.momentum_reason("IM", placeholder)
    assert "估值≤0.9入场、≥1.7退出" in digest.grid_reason("IM", signal)
    assert "恐慌≤15入场、≥50退出" in digest.grid_reason("IC", signal)


def test_fix12_short_entry_has_no_implicit_exit_of_the_held_long_put():
    seller = {"contract": "MO2612-P-6500", "security_id": None, "kind": "option"}
    future = {"contract": "IM2612", "security_id": None, "kind": "future"}
    plan = dict(product="IM", signal_day=str(CUTOVER), execution_day="2026-12-04", new_qty=1.5,
                new_contract=seller["contract"], new_security_id=None,
                signal_premium=70., execution_revision=opening.REVISION, action="ENTER_SHORT_PUT",
                core_eod_contract=future["contract"], required_quotes=[seller, future],
                previous_anchor={"v14_route_state": "future", "post_core_contract": future["contract"],
                                 "verified_core_put_qty_normalized": 2.,
                                 "post_core_put_contract": "MO2703-P-7000"})
    opening._plan("IM", plan, "short_put", CUTOVER, contract.is_session, contract.adjacent_session)
    with pytest.raises(ValueError, match="exactly every required leg"):
        opening._plan("IM", {**plan, "required_quotes": [seller]}, "short_put", CUTOVER,
                      contract.is_session, contract.adjacent_session)


def test_fix12_ordinary_plan_allows_long_put_resize_while_selling_put():
    core = {"changed": True, "old_qty": 2., "new_qty": 1.5, "old_contract": "MO2703-P-7000",
            "new_contract": "MO2703-P-7000", "old_security_id": None, "new_security_id": None}
    momentum = {"changed": False, "old_qty": 0., "new_qty": 0., "old_contract": None,
                "new_contract": None, "old_security_id": None, "new_security_id": None}
    plan = {"product": "IM", "signal_day": str(CUTOVER), "execution_day": "2026-12-04",
            "legs": {"core": core, "momentum": momentum}, "parent_puts": 4}
    signal = dict(product="IM", market_date=str(CUTOVER), next_trade_date="2026-12-04",
                  core_put_current_contract=core["old_contract"], core_put_target_contract=core["new_contract"],
                  core_put_current_qty_normalized=2., core_put_target_qty_normalized=1.5,
                  momentum_put_current_qty_normalized=0., momentum_put_target_qty_normalized=0.,
                  v14_route_state="short_put", v14_ordinary_put_pending=plan,
                  v14_ordinary_put_plan_status="scheduled_t_plus_1_open", v14_profit_pending=False,
                  v14_roll_pending=False, v14_settlement_pending=False, v14_profit_trigger_day=None,
                  v14_profit_execution_day=None, v14_profit_old_contract=None,
                  v14_profit_reentry_contract=None)
    digest.validate_ordinary_put_plan("IM", signal, "2026-12-04")
    contract.validate_pending_plans("IM", signal)
    core["new_qty"] = 2.
    with pytest.raises(ValueError, match="ordinary Put core leg"):
        digest.validate_ordinary_put_plan("IM", signal, "2026-12-04")


def test_fix12_pinned_manifest_is_bound_in_the_mail_builder(tmp_path):
    path = Path(__file__).resolve().parents[1] / "docs/ic_im_fix12_adversarial_repair_20261203_v4_manifest.json"
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "4d0bccfedff95b39b9c78dc0421af0ae620375601dd5926fbd4d53fdc5697aaa"
    )
    manifest = json.loads(raw)
    sha = "a" * 40
    provenance = {
        "release": manifest["release"], "strategy_sha": sha, "status": "verified",
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "source_sha256": manifest["files"], "support_sha256": manifest["support_files"],
        "verified_at": "2026-12-02T12:00:00+00:00",
    }
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps(provenance), encoding="utf8")
    assert digest.source_provenance(str(proof), sha, manifest["release"]) == provenance
    provenance["support_sha256"] = {}
    proof.write_text(json.dumps(provenance), encoding="utf8")
    with pytest.raises(ValueError, match="support bytes"):
        digest.source_provenance(str(proof), sha, manifest["release"])

