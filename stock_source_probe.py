"""Exercise the real native provider against a narrow immutable raw-price seed."""
from datetime import datetime
from hashlib import file_digest
from pathlib import Path
from zipfile import ZipFile
import json
import os
import shutil
import sys
import tempfile
import traceback

ARCHIVE_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
SYMBOLS = ["000001", "000002", "000004", "000005", "000006"]
TARGET = "2026-12-04"


def probe(mode, seed_root, scratch):
    from scripts.stock_daily_inputs import refresh_daily_inputs

    mode_root = scratch / mode
    shutil.copytree(seed_root, mode_root)
    start = datetime.now().astimezone()
    os.environ["MICROCAP_DAILY_STOCK_PROVIDER"] = mode
    try:
        observations = refresh_daily_inputs(root=mode_root, symbols=SYMBOLS, as_of=TARGET, allow_network=True)
    except Exception as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        result = dict(ok=False, error=type(exc).__name__, reason=str(exc).splitlines()[0][:220],
                      frames=[dict(file=Path(frame.filename).name, line=frame.lineno, method=frame.name)
                              for frame in frames if Path(frame.filename).name.startswith(("stock_", "trade_"))])
    else:
        result = dict(ok=True, observations=[{"symbol": row["symbol"],"status": row["status"],
                                             "target": row["target"]} for row in observations])
    return dict(result, provider=mode, started_at=start.isoformat(), finished_at=datetime.now().astimezone().isoformat())


def main():
    strategy, source, evidence = map(lambda path: Path(path).resolve(), sys.argv[1:])
    sys.path.insert(0, str(strategy))
    from scripts.exchange_calendar import latest_completed_session
    if latest_completed_session().isoformat() != TARGET:
        raise ValueError("Probe target differs from the independently completed session")
    with source.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA:
            raise ValueError("Stock probe source archive differs")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temporary:
        scratch = Path(temporary)
        seed = scratch / "approved-stock-inputs"
        with ZipFile(source) as archive:
            cache = ".microcap_index_cache"
            names = [name for name in archive.namelist() if name.startswith(f"{cache}/trade_status/")]
            names += [f"{cache}/security_master.csv"] + [f"{cache}/prices_raw/{symbol}.csv" for symbol in SYMBOLS]
            for name in names:
                target = seed / name
                if not target.resolve().is_relative_to(seed):
                    raise ValueError("Archival trade evidence path escapes the probe")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))
        output = {"target": TARGET, "sample": SYMBOLS, "source_archive_sha256": ARCHIVE_SHA, "results": []}
        for provider in ("baostock","tencent"):
            output["results"].append(probe(provider,seed,scratch))
            evidence.write_text(json.dumps(output,indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
