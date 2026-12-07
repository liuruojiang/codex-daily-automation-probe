"""Run the native market-wide trade-data gate independently of ST metadata production."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
import json
import os
import traceback

from reviewed_lifecycle import bounded_daily_request, confirmed_delist_cutoff, with_vetted_alternative
from stock_delta_restore import restore_stock_delta


def save_completed_stock_delta(strategy, scratch, evidence, results, target, prior_checkpoint):
    """Retain only bytes that differ from the sealed source, including new source evidence."""
    original_path = scratch / "original.zip"
    cache = strategy / ".microcap_index_cache"
    selected = set()
    if prior_checkpoint:
        with ZipFile(prior_checkpoint) as preserved:
            manifest = json.loads(preserved.read("stock-delta-manifest.json"))
            selected.update(strategy / name for name in manifest["files"])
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
    prior_checkpoint = os.environ.get("MICROCAP_STOCK_DELTA")
    if prior_checkpoint:
        restore_stock_delta(strategy,scratch,Path(prior_checkpoint),
                            os.environ["MICROCAP_STOCK_DELTA_SHA256"],target)
    lifecycle = confirmed_delist_cutoff(strategy, target)
    (evidence / "reviewed-lifecycle-source.json").write_text(json.dumps(lifecycle,indent=2))
    active = {}
    unresolved = {}
    recovered_alternate = set()
    started = datetime.now().astimezone()
    origin = stock_daily_inputs._one
    first_failure = {}

    def observe(root, symbol, *args):
        supplied = (root,symbol,*args)
        try:
            try:
                result = bounded_daily_request(origin, symbol, supplied, lifecycle)
            except ValueError as primary:
                if symbol == lifecycle["symbol"]:
                    raise
                result = with_vetted_alternative(origin,supplied,primary)
                recovered_alternate.add(symbol)
        except Exception as error:
            frames = traceback.extract_tb(error.__traceback__)
            issue = {
                "symbol":symbol,"error":type(error).__name__,
                "reason":str(error).splitlines()[0][:260],
                "frames":[{"file":Path(frame.filename).name,"line":frame.lineno,"method":frame.name}
                          for frame in frames if Path(frame.filename).name.startswith(("stock_","trade_","reviewed_life"))],
            }
            if "login failed" in issue["reason"].lower():
                first_failure.update(issue)
                raise
            unresolved[symbol] = issue
            return {"symbol":symbol,"status":"unresolved","target":target}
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
        "alternate_provider_symbols": sorted(recovered_alternate),
        "unresolved": list(unresolved.values()), "reviewed_lifecycle": lifecycle,
        "status":"native_full_stock_inputs_verified" if len(active)==len(universe) else "blocked",
    }
    (evidence / "stock-market-stage.json").write_text(json.dumps(proof,indent=2))
    if first_failure:
        proof["verified_pairs_before_failure"]=sum(row["status"]=="daily_pair_verified" for row in active.values())
    proof["delta_files"] = save_completed_stock_delta(strategy,scratch,evidence,active,target,prior_checkpoint)
    (evidence / "stock-market-stage.json").write_text(json.dumps(proof,indent=2))
    return len(active) == len(universe)
