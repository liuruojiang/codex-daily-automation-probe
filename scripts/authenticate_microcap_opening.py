"""Verify the exact dated cloud receipt before collecting or publishing member data."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import os
import re

OWNER = "liuruojiang"
REPO = OWNER + "/codex-daily-automation-probe"


def verify(env):
    if (env.get("GITHUB_REPOSITORY") != REPO or env.get("GITHUB_REF") != "refs/heads/main" or
            env.get("GITHUB_ACTOR") != OWNER or env.get("GITHUB_TRIGGERING_ACTOR") != OWNER):
        raise ValueError("Opening records require the original production workflow identity")
    secret, proof = env.get("OPENING_HANDOFF_KEY", ""), env.get("OPENING_PROOF", "")
    dispatch_key, packet, history = (env.get(k, "") for k in
                                    ("DISPATCH_KEY", "OPENING_PACKET", "OPENING_PACKETS_BY_SESSION"))
    verify_signature(secret, proof, dispatch_key, packet, history)


def verify_signature(secret, proof, dispatch_key, packet, history):
    if not re.fullmatch("[a-f0-9]{64}", secret) or not re.fullmatch("[a-f0-9]{64}", proof):
        raise ValueError("Opening handoff signing configuration is incomplete")
    if not re.fullmatch(r"microcap-(?:intraday-\d{4}-\d{2}-\d{2}|daily-\d{8}T08\d{7}Z)", dispatch_key):
        raise ValueError("Unexpected opening dispatch key")
    payload = "\n".join((dispatch_key, packet, history)).encode("utf-8")
    expected = hmac.new(secret.encode("ascii"), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(proof, expected):
        raise ValueError("Opening records differ from the authenticated cloud dispatch")
    recent = json.loads(history)
    if not isinstance(recent, dict) or len(recent) > 6:
        raise ValueError("Invalid dated opening history")


def archived_opening(envelope, signal_day, session, secret):
    """Recover the original R packet only after verifying its signed bytes."""
    if (envelope.get("schema") != "microcap_original_opening_archive_v2" or
            envelope.get("key_version") != "archive-hmac-v1" or envelope.get("signal_day") != signal_day or
            envelope.get("session") != session or envelope.get("dispatch_key") != "microcap-intraday-" + session or
            envelope.get("by_session") != "{}"):
        raise ValueError("Archived opening envelope date, history or key version differs")
    raw = envelope["packet"]
    if not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != envelope.get("packet_sha256"):
        raise ValueError("Archived opening packet bytes differ")
    verify_signature(secret, envelope["proof"], envelope["dispatch_key"], raw, envelope["by_session"])
    item = json.loads(raw)
    if not isinstance(item, dict) or item.get("opening_session") != session:
        raise ValueError("Archived opening packet does not name R")
    day = date.fromisoformat(session)
    tz = ZoneInfo("Asia/Shanghai")
    frozen_at = datetime.fromisoformat(item["as_of"])
    if (frozen_at.utcoffset() is None or
            not datetime.combine(day,time(9,10),tz) <= frozen_at < datetime.combine(day,time(9,25),tz)):
        raise ValueError("Archived opening is outside the frozen R window")
    if "decision" in item:
        decision = item["decision"]
        if (not isinstance(decision, dict) or decision.get("day") != signal_day or
                decision.get("next_session") != session or decision.get("state") not in ("READY", "CARRY") or
                "state" in item):
            raise ValueError("Archived opening decision differs from the historical T/R contract")
        state = decision["state"]
        restored = item
    else:
        state = item.get("state")
        if state not in ("ABSENT", "UNAVAILABLE"):
            raise ValueError("Archived opening packet is not an explicit signed outcome")
        restored = state
    if envelope.get("state") != state:
        raise ValueError("Archived opening label disagrees with the signed outcome")
    return restored


if __name__ == "__main__":
    verify(os.environ)
    print("Authenticated original opening receipt")

