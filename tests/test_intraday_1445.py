from datetime import datetime
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from open_member_signal import validate_clock
from run_icim_intraday_cloud import collection_slot


@pytest.mark.parametrize("day,stamp,allowed", [
    ("2026-12-21", "14:15:00", True),
    ("2026-12-22", "14:15:00", False),
    ("2026-12-22", "14:44:59", False),
    ("2026-12-22", "14:45:00", True),
    ("2026-12-22", "14:59:59", True),
    ("2026-12-22", "15:00:00", False),
])
def test_market_admission(day, stamp, allowed):
    value = f"{day}T{stamp}+08:00"
    at = datetime.fromisoformat(value)
    args = (dict(collected_at=value, market_date=day), day, "intraday", at)
    if allowed:
        validate_clock(*args)
    else:
        with pytest.raises(ValueError, match="scheduled window"):
            validate_clock(*args)
    assert (collection_slot(day) <= at.time() and at.hour < 15) == allowed
