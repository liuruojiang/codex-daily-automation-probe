"""Check the native share provenance route independently of pending price coverage."""
from datetime import datetime
from hashlib import file_digest
from pathlib import Path
from zipfile import ZipFile
import json
import os
import sys
import tempfile

from stock_source_probe import ARCHIVE_SHA, TARGET


def main():
    strategy, source, evidence = (Path(value).resolve() for value in sys.argv[1:])
    sys.path.insert(0,str(strategy))
    from scripts.share_change_source import refresh_share_change, verify_share_cache
    from scripts.exchange_calendar import latest_completed_session

    if latest_completed_session().isoformat()!=TARGET:
        raise ValueError("Share proof target differs from latest completed session")
    with source.open("rb") as stream:
        if file_digest(stream,"sha256").hexdigest()!=ARCHIVE_SHA:
            raise ValueError("Sealed share source hash differs")
    symbols={"000001":TARGET,"000002":TARGET,"002731":"2026-11-12","300663":TARGET,"000877":TARGET}
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temporary:
        root=Path(temporary).resolve()
        cache=root/".microcap_index_cache"
        with ZipFile(source) as archive:
            names=[name for name in archive.namelist() if name.startswith(".microcap_index_cache/share_sources/")]
            names.extend(f".microcap_index_cache/share_change/{symbol}.csv" for symbol in symbols)
            for name in names:
                member=root/name
                if not member.resolve().is_relative_to(root):
                    raise ValueError("Sealed share path escapes its isolated proof")
                member.parent.mkdir(parents=True,exist_ok=True)
                member.write_bytes(archive.read(name))
        proof={"target":TARGET,"archived_source_sha256":ARCHIVE_SHA,"mode":"native_dated_window","results":[]}
        for symbol, cutoff in symbols.items():
            start=datetime.now().astimezone()
            original=json.loads((cache/"share_sources"/f"{symbol}.json").read_bytes())
            try:
                rows=refresh_share_change(root=root,symbol=symbol,cache_path=cache/"share_change"/f"{symbol}.csv",
                                          as_of=cutoff,allow_network=True)
                verify_share_cache(root=root,symbol=symbol,as_of=cutoff)
            except Exception as exc:
                record={"ok":False,"error":type(exc).__name__,"reason":str(exc).splitlines()[0][:200]}
            else:
                record={"ok":True,"rows":len(rows)}
            proof["results"].append(dict(record,symbol=symbol,source_cutoff=original["query_end"],verified_target=cutoff,
                                         started_at=start.isoformat(), finished_at=datetime.now().astimezone().isoformat()))
            evidence.write_text(json.dumps(proof,indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
