import sys
from pathlib import Path
import pandas as pd
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from open_member_signal import apply_opening_fees


def test_opening_cost_is_compounded_once_and_reconciles():
    dates = pd.date_range("2026-12-21",periods=3)
    out = pd.DataFrame({"current_execution_scale":[1., .5, 0.], "holding":["basket","basket","cash"],
                        "total_cost":[0., .003, 0.], "return_net":[0.,1.02*.997-1,0.]},index=dates)
    out["return"] = out.return_net
    out["nav"] = out["nav_net"] = (1+out.return_net).cumprod()
    events = pd.DataFrame(dict(execution_date=dates[1:],two_side_cost_rate=[.002,.003]))
    apply_opening_fees(out, events)
    assert out.opening_fee.tolist() == pytest.approx([0,.001,0])
    assert out.total_cost.tolist() == pytest.approx([0,1-.997*.999,0])
    assert out.return_net.iloc[1] == pytest.approx(1.02*.997*.999-1)
    assert out["return"].equals(out.return_net) and out.nav.equals(out.nav_net)
    assert out.nav.to_list() == pytest.approx((1+out.return_net).cumprod().tolist())
    with pytest.raises(ValueError,match="already"):
        apply_opening_fees(out, events)


@pytest.mark.parametrize("has_opening", [False, True])
def test_cash_and_no_opening_preserve_cost_and_return(has_opening):
    day = pd.Timestamp("2026-12-18")
    out = pd.DataFrame(dict(current_execution_scale=[0.], holding=["cash"],
                            total_cost=[.003], return_net=[-.003]), index=[day])
    before = out.copy()
    events = pd.DataFrame(dict(execution_date=[day], two_side_cost_rate=[.005]))
    apply_opening_fees(out, events if has_opening else events.iloc[:0])
    assert out.pop("opening_fee").tolist() == [0.]
    pd.testing.assert_frame_equal(out, before)


@pytest.mark.parametrize("bad", [float("nan"), -0.01, 1.0])
def test_invalid_source_cost_is_rejected_without_partial_mutation(bad):
    day = pd.Timestamp("2026-12-18")
    out = pd.DataFrame(dict(current_execution_scale=[1.], holding=["basket"],
                            total_cost=[bad], return_net=[0.], nav_net=[1.]), index=[day])
    out["return"] = out.return_net
    out["nav"] = out.nav_net
    before = out.copy()
    with pytest.raises(ValueError, match="original cost"):
        apply_opening_fees(out, pd.DataFrame(dict(execution_date=[day], two_side_cost_rate=[.001])))
    pd.testing.assert_frame_equal(out, before)


def test_duplicate_opening_execution_date_cannot_double_charge():
    day = pd.Timestamp("2026-12-18")
    net = pd.DataFrame(dict(current_execution_scale=[1.], holding=["basket"],
                            total_cost=[0.], return_net=[.01], nav_net=[1.01]), index=[day])
    net["return"] = net.return_net
    net["nav"] = net.nav_net
    before = net.copy()
    events = pd.DataFrame(dict(execution_date=["2026-12-18", "2026-12-18 00:00:00"],
                               two_side_cost_rate=[.00054, .00054]))
    with pytest.raises(ValueError, match="Duplicate opening"):
        apply_opening_fees(net, events)
    pd.testing.assert_frame_equal(net, before)


def test_missing_hedge_after_open_keeps_actual_unhedged_basket_and_fee(tmp_path, monkeypatch):
    """A partial observation can resume V2.5 only, with the new roster and the original fee event."""
    import json
    from datetime import datetime
    from types import SimpleNamespace
    import open_member_signal as daily
    import microcap_open as rotation

    prior, today, following = "2026-12-17", "2026-12-18", "2026-12-21"
    original = [f"{i:06}" for i in range(1, 101)]
    after = original[1:] + ["000101"]
    def roster(names):
        return {"effective_members": [{"symbol": s} for s in names], "anchor_day": prior}

    cp = {"schema": daily.SCHEMA, "as_of_date": prior, "next_trade_date": today}
    for key, name, value in [
        ("history", "history.csv", b"date,microcap,hedge\n2026-12-17,1000,5000\n"),
        ("turnover", "turnover.csv", b"execution_date,two_side_cost_rate,execution_timing\n"),
        ("period", "period.json", rotation.encode(roster(original))),
        ("version_state", "version_state.json", rotation.encode({"versions": {}})),
        ("prices", "member_prices.json", rotation.encode(dict(
            schema="member_price_basis_v1", as_of_date=prior, rows=[
                dict(symbol=s, previous_raw_date=prior, previous_raw_close=10.) for s in original]))),
    ]:
        (tmp_path / name).write_bytes(value)
        cp[key] = dict(path=name, sha256=daily.digest(value))
    path = tmp_path / "checkpoint.json"
    daily.write_json(path, cp)
    quotes = dict(market_date=today, collected_at=today+"T16:00:00+08:00", close_confirmed=True,
                  rows=[dict(symbol=s, trade_date=today, previous_date=prior,
                             previous_raw_close=10., raw_close=10., close_adj=10., previous_close_adj=10.,
                             source="controlled", return_basis_revision=daily.RETURN_BASIS) for s in original])
    def rotate(*args, **kwargs):
        return (1000., roster(after), args[10] + b"2026-12-18,0.00006,open\n",
                {s: (11. if s == after[-1] else 10.) for s in after}, {"state": "READY"})

    def model(version, module, history, turnover):
        return pd.DataFrame([{"opening_fee": turnover.two_side_cost_rate.sum()}]), None

    monkeypatch.setattr(rotation, "process", rotate)
    monkeypatch.setattr(daily, "native_modules", lambda: {
        v: SimpleNamespace(STRATEGY_REVISION=v) for v in daily.VERSIONS})
    monkeypatch.setattr(daily, "calculate_native", model)
    monkeypatch.setitem(sys.modules, "scripts.exchange_calendar", SimpleNamespace(
        checkpoint_successor=lambda day, sessions: sessions[-1]))
    output = tmp_path / "partial"
    with monkeypatch.context() as restore:
        restore.setattr(sys, "path", list(sys.path))
        result = daily.build(tmp_path, path, quotes, None, today, "close_confirmed", output,
                             now=datetime.fromisoformat(today+"T17:00:00+08:00"),
                             calendar_sessions=[prior, today, following], allow_component_checkpoint=True)
    assert result["status"] == "PARTIAL" and result["checkpoint"] is None
    candidate = output / result["component_observation"]
    with pytest.raises(ValueError, match="Unsupported"):
        daily.load_checkpoint(candidate)
    component, files, _, names, _, events, saved = daily.load_checkpoint(candidate, allow_component=True)
    assert component["publishable_shared_checkpoint"] is False and names == after
    prices = json.loads(files["prices"][1])["rows"]
    assert {row["symbol"]: row["previous_raw_close"] for row in prices}["000101"] == 11.
    assert len(events) == 1 and events.execution_date.iloc[0] == today
    assert saved["versions"]["v2.5"]["opening_fee"] == pytest.approx(.00006)
