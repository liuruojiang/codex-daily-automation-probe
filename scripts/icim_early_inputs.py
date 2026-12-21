"""Bind a single early run to fresh observations without updating the evening Secret."""
from datetime import date, datetime, time, timedelta
import hashlib
import sys
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory



def validated(day, slot, observations, now):
    import ic_im_chinabond as bond
    from icim_legulegu_production import prepare_snapshot, parse_timestamp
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


def check_consumed(result, day, raw, rate):
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if (result.get("market_date") != day or set(result.get("signals", {})) != {"IC", "IM"}
            or rate.get("status") != "ok" or rate.get("source_date") != day or not rate.get("page_sha256")):
        raise ValueError("Unverified early session or rate")
    for product, signal in result["signals"].items():
        proof = signal.get("valuation_provenance") or {}
        used = proof.get("gov10y") or {}
        if not (proof.get("mode") == "vip_actual" and proof.get("market_date") == day
                and proof.get("real_data_date") == day and proof.get("snapshot_sha256") == digest
                and used.get("mode") == "official_actual" and used.get("used_date") == day
                and used.get("observed_date") == day and used.get("page_sha256") == rate["page_sha256"]
                and used.get("yield_decimal") == rate["yield_decimal"]):
            raise ValueError(f"{product} did not consume this slot's actual valuation and bond evidence")


if __name__ == "__main__" and sys.argv[1:] == ["--check"]:
    check_consumed(json.loads(Path("strategy-artifacts/result.json").read_bytes()), os.environ["TARGET_DAY"],
                   os.environ["ICIM_LEGULEGU_DAILY_SNAPSHOT"],
                   json.loads(Path(os.environ["ICIM_CHINABOND_SNAPSHOT_FILE"]).read_bytes()))
elif __name__ == "__main__":
    from icim_legulegu_production import BEIJING, parse_timestamp
    result = validated(date.fromisoformat(os.environ["TARGET_DAY"]), parse_timestamp(os.environ["EARLY_SLOT"]),
                       os.environ["OBSERVATIONS"], datetime.now(BEIJING))
    print(json.dumps(result, separators=(",", ":")))
