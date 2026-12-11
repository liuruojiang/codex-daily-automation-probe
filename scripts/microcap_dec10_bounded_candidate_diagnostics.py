"""Bounded diagnostic for the 2026-12-10 isolated candidate, never an approval."""
import json
import re
from pathlib import Path

ROOT = Path("scoped-source-state/runs/2026-12-10")
FIELDS = ("status", "error_type", "error", "reason", "message", "code",
          "failure_kind", "backup_reason", "transport")


def safe(value):
    s = str(value).replace("\r", " ").replace("\n", " ")
    s = re.sub(r"https?://[^ ]+", "[source URL]", s)
    s = re.sub(r"(?i)\b(?:authorization|token|secret|password|bearer|cookie|api_?key)"
               r"[\s=:]+[^ ,;]+", "[credential field]", s)
    s = re.sub(r"(?<![A-Za-z0-9])(?:[A-Za-z]:)?/(?:[^ /]+/){2,}[^ ]*",
               "[evidence path]", s)
    s = re.sub(r"[^A-Za-z0-9 _.,:;()?+=<>{}\[\]-]+", " ", s)
    return s[:240]


def summary(result):
    failed = result.get("failures") or {}
    if not isinstance(failed, dict):
        return
    for symbol, stages in list(sorted(failed.items()))[:15]:
        if not re.fullmatch(r"[0-9]{6}", symbol) or not isinstance(stages, dict):
            continue
        for stage in ("price", "share", "ratio"):
            if stage not in stages:
                continue
            record = stages[stage]
            details = {
                field: safe(record[field])
                for field in FIELDS
                if isinstance(record, dict) and record.get(field) is not None
                and isinstance(record[field], (str, int))
            }
            print(json.dumps(dict(symbol=symbol, stage=stage, detail=details),
                             ensure_ascii=True))


def main():
    path = ROOT / "result.json"
    if not path.is_file():
        path = ROOT / "progress.json"
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        return
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict) or value.get("target") != "2026-12-10":
        return
    summary(value)


if __name__ == "__main__":
    main()
