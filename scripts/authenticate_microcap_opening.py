"""Verify the exact dated cloud receipt before collecting or publishing member data."""
from __future__ import annotations

import hashlib
import hmac
import json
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


if __name__ == "__main__":
    verify(os.environ)
    print("Authenticated original opening receipt")

