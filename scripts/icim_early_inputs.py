"""Bind a single early run to fresh observations without updating the evening Secret."""
from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import ic_im_chinabond as bond
from icim_legulegu_production import BEIJING, prepare_snapshot, parse_timestamp


def validated(day, slot, observations, now):
    if (not day == slot.date() == now.date() or not time(17, 30) <= slot.time() < time(20)
            or slot.minute not in (0, 30) or not slot <= now < slot + timedelta(minutes=30)):
        raise ValueError("Early window expired")
    if parse_timestamp(json.loads(observations)["browser_started_at"]) < slot:
        raise ValueError("Observation predates this slot")
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "observations.json").write_text(observations, encoding="utf-8")
        snapshot = prepare_snapshot(root, day, "preflight", now)
    rate = bond.resolve(day, now, 0.0, day - timedelta(days=1))
    if rate["mode"] != "official_actual" or parse_timestamp(rate["fetched_at"]) < slot:
        raise ValueError("No fresh same-session ChinaBond yield. Await next scheduled run.")
    return snapshot


if __name__ == "__main__":
    result = validated(date.fromisoformat(os.environ["TARGET_DAY"]), parse_timestamp(os.environ["EARLY_SLOT"]),
                       os.environ["OBSERVATIONS"], datetime.now(BEIJING))
    print(json.dumps(result, separators=(",", ":")))
