"""Time a bounded, read-only series on actual exchange sessions."""
from datetime import date, datetime
import os
from pathlib import Path
import sys

import shadow


TRIAL_SESSIONS = {date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)}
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

    receipt = shadow.read(evidence / "receipt.json")
    due = datetime.fromisoformat(receipt["collection_scheduled_at"])
    start = datetime.fromisoformat(next(stage["started_at"] for stage in receipt["stages"]
                                        if stage["name"] == "collect_native_same_day_inputs"))
    ready = datetime.fromisoformat(receipt["report_ready_at"])
    start_delay, report_delay = (start - due).total_seconds(), (ready - due).total_seconds()
    punctual = 0 <= start_delay <= 60 and 0 <= report_delay <= 120
    shadow.write(evidence / "punctuality.json", {
        "session": session.isoformat(), "mode": mode, "github_run_id": int(os.environ["GITHUB_RUN_ID"]),
        "scheduled_github_prelaunch_utc": os.environ["SHADOW_CRON_SLOT"],
        "collection_due": due.isoformat(), "collection_started": start.isoformat(),
        "report_ready": ready.isoformat(), "collection_delay_seconds": start_delay,
        "report_delay_seconds": report_delay, "test_threshold_start_seconds": 60,
        "test_threshold_report_seconds": 120, "punctual": punctual, "production_writes": False,
    })
    if not punctual:
        raise SystemExit("Valid shadow report missed the separate punctuality thresholds")


if __name__ == "__main__":
    main()
