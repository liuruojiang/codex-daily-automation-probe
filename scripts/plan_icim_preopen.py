"""Bind a pre-open attempt to the accepted run, trading morning and deadline."""
from __future__ import annotations

import os
from datetime import datetime, time

import ic_im_v1_4_delivery_contract as exchange
from check_ic_im_v1_4_delivery import BJ, write_outputs
from resolve_ic_im_v1_4_scheduled_slot import read_run_created_at

NATIVE = {"45 0 * * 1-5": time(8, 45), "12 1 * * 1-5": time(9, 12)}
EXPIRY_CRON = "35 1 * * 1-5"


def verify_uploaded_ledger(artifact, expected_id, run_id, execution_day, *, expiry=False):
    """A late cloud upload must leave this run ineligible for evening recovery."""
    if (artifact.get("name") != "ic-im-v1-4-r1-ledger" or artifact.get("id") != expected_id
            or (artifact.get("workflow_run") or {}).get("id") != run_id or artifact.get("expired") is not False):
        raise ValueError("GitHub returned a different ledger or producer")
    stamp = datetime.fromisoformat(artifact["created_at"].replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("GitHub upload timestamp lacks timezone")
    local = stamp.astimezone(BJ)
    if expiry:
        if local.date() != execution_day or not time(9, 30) <= local.time() < time(15):
            raise RuntimeError("expired ledger was not published during the next session")
    elif local.date() != execution_day or local.time() >= time(9, 30):
        raise RuntimeError("the canonical ledger was not published before the opening")


@exchange.with_calendar_policy()
def trading_morning(payload, day):
    return exchange.adjacent_session(day, -1) if exchange.is_session(day) else None


def plan(event, cron, key, created, now, *, expiry=False, owner='', submitted_observation=False):
    if created.utcoffset() is None or now.utcoffset() is None or created > now:
        raise ValueError("invalid authenticated pre-open clock")
    accepted, clock = created.astimezone(BJ), now.astimezone(BJ)
    day = accepted.date()
    if expiry and ((event == "workflow_dispatch" and key == f"icim-expiry-{day.isoformat()}")
                   or (event == "schedule" and cron == EXPIRY_CRON and not key)):
        earliest, latest = time(9, 30), time(15)
    elif not expiry and event == "workflow_dispatch" and key == f"icim-preopen-{day.isoformat()}":
        earliest = time(8, 45)
        latest = time(9, 30)
    elif not expiry and event == "schedule" and cron in NATIVE and not key:
        earliest = NATIVE[cron]
        latest = time(9, 30)
    else:
        raise ValueError("pre-open event or original execution date mismatched")
    if owner not in ('', 'local', 'cloud'):
        raise ValueError('Invalid IC/IM pre-open owner')
    if owner and not expiry and (event != 'workflow_dispatch' or submitted_observation != (owner == 'local')):
        return {"eligible": "false", "execution_day": day.isoformat(), "owner_mismatch": "true"}
    if day != clock.date() or accepted.time() < earliest or clock.time() >= latest:
        return {"eligible": "false", "execution_day": day.isoformat()}
    target = trading_morning({"market_date": day.isoformat()}, day)
    if target is None or target >= exchange.VALUATION_ONLY_FROM:
        return {"eligible": "false", "execution_day": day.isoformat()}
    return {"eligible": "true", "execution_day": day.isoformat(),
            "target_day": target.isoformat(), "expiry": str(expiry).lower()}


def main():
    env = os.environ
    created = read_run_created_at(repository=env["GITHUB_REPOSITORY"], token=env["GITHUB_TOKEN"],
        api_url=env["GITHUB_API_URL"], run_id=env["GITHUB_RUN_ID"], event=env["GITHUB_EVENT_NAME"],
        head_sha=env["GITHUB_SHA"])
    result = plan(env["GITHUB_EVENT_NAME"], env.get("SCHEDULE_CRON", ""), env.get("DISPATCH_KEY", ""),
                  created, datetime.now(BJ), expiry=(env.get("EXPIRY") == "true"
                    or env.get("SCHEDULE_CRON") == EXPIRY_CRON),
                  owner=env.get("ICIM_PREOPEN_OWNER", ""),
                  submitted_observation=bool(env.get("PREOPEN_OBSERVATION")))
    result["original_run_created_at"] = created.isoformat()
    write_outputs(result)
    print(result)


if __name__ == "__main__":
    main()
