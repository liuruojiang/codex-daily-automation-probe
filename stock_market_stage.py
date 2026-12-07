"""Run the native market-wide trade-data gate independently of ST metadata production."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
import json
import traceback


def save_completed_stock_delta(strategy, scratch, evidence, results, target):
    """Retain only bytes that differ from the sealed source, including new source evidence."""
    original_path = scratch / "original.zip"
    cache = strategy / ".microcap_index_cache"
    selected = set()
    with ZipFile(original_path) as source:
        original = json.loads(source.read("top100_realtime_state_manifest.json"))
        old_hashes = {member["path"]: member["sha256"] for member in original["files"]}
        for row in results.values():
            if row["status"] != "daily_pair_verified":
                continue
            symbol = row["symbol"]
            sidecar = cache / "trade_status" / f"{symbol}.json"
            selected.update((sidecar, cache / "prices_raw" / f"{symbol}.csv"))
            record = json.loads(sidecar.read_bytes())
            for query in record["provider_queries"]:
                for key in ("path", "receipt_path"):
                    if key in query:
                        part = PurePosixPath(query[key])
                        path = cache / "trade_status" / part
                        if not path.resolve().is_relative_to(cache / "trade_status"):
                            raise ValueError("Prepared stock receipt escaped its custody")
                        selected.add(path)
    members = {}
    with ZipFile(evidence / "stock-input-delta.zip","w",compression=ZIP_DEFLATED) as z:
        for path in sorted(selected):
            relative = path.relative_to(strategy).as_posix()
            data = path.read_bytes()
            digest = sha256(data).hexdigest()
            if old_hashes.get(relative) == digest:
                continue
            members[relative] = digest
            z.writestr(relative,data)
        z.writestr("stock-delta-manifest.json",json.dumps({"target":target,"files":members},sort_keys=True))
    return len(members)


def prepare_native_stock_sources(strategy, scratch, evidence, target):
    import microcap_top100_mom16_biweekly_live_v2_0 as v20
    from scripts import stock_daily_inputs

    v20._sync_embedded_base_config()
    universe = v20.base_mod.freq_mod.load_universe()
    active = {}
    started = datetime.now().astimezone()
    origin = stock_daily_inputs._one
    first_failure = {}

    def observe(root, symbol, *args):
        try:
            result = origin(root, symbol, *args)
        except Exception as exc:
            if not first_failure:
                first_failure.update(
                    symbol=symbol, error=type(exc).__name__, reason=str(exc).splitlines()[0][:260],
                    frames=[{"file":Path(frame.filename).name,"line":frame.lineno,"method":frame.name}
                            for frame in traceback.extract_tb(exc.__traceback__)
                            if Path(frame.filename).name.startswith(("stock_", "trade_"))],
                )
            raise
        active[symbol] = result
        return result

    stock_daily_inputs._one = observe
    try:
        stock_daily_inputs.refresh_daily_inputs(root=strategy,symbols=universe,as_of=target,allow_network=True)
    except Exception as exc:
        if not first_failure:
            first_failure.update(error=type(exc).__name__,reason=str(exc).splitlines()[0][:260])
    finally:
        stock_daily_inputs._one = origin
    proof = {
        "requested_symbols":len(universe),"verified_symbols":len(active),"first_failure":first_failure,
        "target":target,"started_at":started.isoformat(),"finished_at":datetime.now().astimezone().isoformat(),
        "status":"blocked" if first_failure else "native_full_stock_inputs_verified",
    }
    (evidence / "stock-market-stage.json").write_text(json.dumps(proof,indent=2))
    if first_failure:
        proof["verified_pairs_before_failure"]=sum(row["status"]=="daily_pair_verified" for row in active.values())
    proof["delta_files"] = save_completed_stock_delta(strategy,scratch,evidence,active,target)
    (evidence / "stock-market-stage.json").write_text(json.dumps(proof,indent=2))
    return not first_failure
