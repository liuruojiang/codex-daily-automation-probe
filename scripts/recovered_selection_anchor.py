"""Export the exact prior close only from a published, validated recovery chain."""
from datetime import date
import json
import os
from pathlib import Path
import sys

from microcap_open import FIRST_SIGNAL, MODE, PIN, PHASE_PERIOD, check, sha, verify


def export_anchor(root, current, day, strategy):
    result = json.loads((current.parent / "result.json").read_bytes())
    if date.fromisoformat(day) < FIRST_SIGNAL or result.get("selection_pending") is not True:
        return
    cp = json.loads(current.read_bytes())
    receipt = json.loads((root / "replay_receipt.json").read_bytes())
    check(receipt["schema"] == "microcap_close_replay_v1" and receipt["target_date"] == day
          and result["market_date"] == cp["as_of_date"] == day and result["status"] == "OK"
          and result["publication_mode"] == "close_confirmed" and cp["strategy_sha"] == strategy == PIN
          and cp["handoff_mode"] == MODE, "selection recovery day or runtime")
    row = receipt["recovered"][-1]
    prior = date.fromisoformat(row["date"]).isoformat()
    check(prior < day and row["relative_directory"] == prior == result["anchor_date"], "selection anchor date")
    path = root / prior
    raw = (path / "checkpoint.json").read_bytes()
    previous = json.loads(raw)
    nav = (path / "daily-nav.json").read_bytes()
    value = json.loads(nav)
    check(sha(raw) == row["checkpoint_sha256"] == cp["previous_checkpoint_sha256"]
          == result["checkpoint_sha256"] == value["checkpoint_sha256"] and
          sha(nav) == row["nav_sha256"] and value["recovery"] == "retrospective_close_replay_v1"
          and previous["as_of_date"] == value["date"] == prior and previous["next_trade_date"] == day
          and previous["strategy_sha"] == strategy and previous["handoff_mode"] == MODE
          and previous.get("period_status","current") == "current"
          and previous["period"]["sha256"] == row["period_sha256"] == value["period_sha256"]
          == cp["period"]["sha256"], "prior date, proof or ancestor mismatch")
    files = {}
    for key, name in (("period","period.json"),("prices","member_prices.json"),("history","history.csv"),
                      ("turnover","turnover.csv"),("version_state","version_state.json")):
        check(previous[key]["path"] == name, "checkpoint file path")
        files[key] = (path/name).read_bytes()
        check(sha(files[key]) == previous[key]["sha256"], "checkpoint dependency")
    verify(previous, files)
    check(json.loads(files["period"])["next_rebalance_date"] == day and
          (day != FIRST_SIGNAL.isoformat() or previous["period"]["sha256"] == PHASE_PERIOD),
          "unexpected selection anchor")
    out = root.parent / "selection-anchor"
    out.mkdir()
    for key, data in files.items():
        (out / previous[key]["path"]).write_bytes(data)
    (out / "checkpoint.json").write_bytes(raw)


if __name__ == "__main__":
    export_anchor(Path(sys.argv[1]), Path(sys.argv[2]), os.environ["TARGET"], os.environ["STRATEGY"])
