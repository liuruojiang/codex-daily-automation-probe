"""Exact cloud checkout and immutable model/checkpoint namespace."""
import json
from pathlib import Path

from microcap_open import PIN

# Direct child of PIN. The only change is scripts/exchange_calendar.py.
# CI verifies the parent and the entire diff before adoption.
CALENDAR_EXECUTION = "beef73ff949ac88c1139745c2ff5dbaab4cf0b98"


def read_runtime(path):
    runtime = json.loads(Path(path).read_bytes())
    if runtime != {"schema": "member_daily_runtime_v1", "strategy_sha": PIN,
                   "core_strategy_sha": PIN, "execution_strategy_sha": CALENDAR_EXECUTION}:
        raise ValueError("Unreviewed member calendar runtime or checkpoint namespace")
    return PIN, CALENDAR_EXECUTION


if __name__ == "__main__":
    core, execution = read_runtime(Path(__file__).resolve().parents[1] / "config/microcap_member_runtime.json")
    print(f"sha={core}\nexecution={execution}")
