"""Time a bounded, read-only series on actual exchange sessions."""
from datetime import date
import os
from pathlib import Path
import sys

import shadow
from shadow_clock_contract import verify_native


TRIAL_SESSIONS = {date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)}
SMOKE_SESSION = date(2026, 12, 8)


def main():
    mode = sys.argv[1]
    strategy, automation, evidence = (Path(x).resolve() for x in sys.argv[2:5])
    session = shadow.now().date()
    allowed = {SMOKE_SESSION} if mode == "preflight" else TRIAL_SESSIONS
    if mode not in {"preflight", "intraday", "close_confirmed"} or session not in allowed:
        raise SystemExit("This shadow invocation is outside its fixed observation dates or mode")
    shadow.import_strategy(strategy, automation)
    from scripts.exchange_calendar import sessions_for_day

    sessions = sessions_for_day(session)
    if session not in sessions:
        raise SystemExit("Independent exchange calendar did not admit this observation")
    previous = max(day for day in sessions if day < session)
    shadow.DAY, shadow.ANCHOR = session.isoformat(), previous.isoformat()
    shadow.CHECKPOINT_ARTIFACT = None
    shadow.main()
    if mode == "preflight":
        return

    try:
        timing = verify_native(shadow.read(evidence / "receipt.json"), session.isoformat(), mode)
    except (ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Native observation could not be verified: {error}") from error
    shadow.write(evidence / "punctuality.json", {
        "session": session.isoformat(), "mode": mode, "github_run_id": int(os.environ["GITHUB_RUN_ID"]),
        "scheduled_github_prelaunch_utc": os.environ["SHADOW_CRON_SLOT"],
        **timing, "production_writes": False,
    })
    if not timing["punctual"]:
        raise SystemExit("Valid shadow report missed the separate punctuality thresholds")


if __name__ == "__main__":
    main()
