"""Prepare bounded share authority shards without coupling them to live publication."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from hashlib import file_digest, sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
import json
import os
import shutil
import sys
import tempfile
import time

import pandas as pd
ARCHIVE_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
TARGET = "2026-12-04"

SHARDS = 12


def open_sources(source, root, shard):
    with source.open("rb") as stream:
        if file_digest(stream,"sha256").hexdigest()!=ARCHIVE_SHA:
            raise ValueError("Share source archive identity differs")
    with ZipFile(source) as archive:
        manifest=json.loads(archive.read("top100_realtime_state_manifest.json"))
        old_hashes={item["path"]:item["sha256"] for item in manifest["files"]}
        prices={PurePosixPath(n).stem for n in old_hashes
                if n.startswith(".microcap_index_cache/prices_raw/") and n.endswith(".csv")}
        shares={PurePosixPath(n).stem for n in old_hashes
                if n.startswith(".microcap_index_cache/share_change/") and n.endswith(".csv")}
        master_name=".microcap_index_cache/security_master.csv"
        root.joinpath(master_name).parent.mkdir()
        root.joinpath(master_name).write_bytes(archive.read(master_name))
        master=pd.read_csv(root/master_name,dtype={"symbol":str}).set_index("symbol")
        population=sorted(s for s in prices & shares if s in master.index and master.loc[s,"exchange"]!="BSE"
                          and not s.startswith(("200","900")))
        if len(population)!=5439:
            raise ValueError("Sealed market population differs from the verified native scope")
        symbols=population[shard::SHARDS]
        names=[n for n in old_hashes if n.startswith(".microcap_index_cache/share_sources/")]
        names.extend(f".microcap_index_cache/share_change/{symbol}.csv" for symbol in symbols)
        for name in names:
            destination=root/name
            if not destination.resolve().is_relative_to(root):
                raise ValueError("Share source member escapes the sealed workspace")
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(archive.read(name))
    return old_hashes, master, symbols



def restore_verified_prior(root, shard, symbols):
    prior = Path(os.environ["RUNNER_TEMP"]) / "prior-share"
    archive = prior/"share-delta.zip"
    report = json.loads((prior/"share-report.json").read_bytes())
    with archive.open("rb") as stream:
        if file_digest(stream,"sha256").hexdigest()!=report["delta_sha256"]:
            raise ValueError("Prior share checkpoint artifact hash differs")
    with ZipFile(archive) as z:
        manifest_name="share-delta-manifest.json"
        manifest=json.loads(z.read(manifest_name))
        files=manifest["files"]
        verified=set(manifest["verified_symbols"])
        if (manifest["target"]!=TARGET or manifest["archive_sha256"]!=ARCHIVE_SHA
                or manifest["shard"]!=shard or manifest["expected_symbols"]!=symbols
                or len(verified)!=report["verified_symbols"] or not verified<=set(symbols)
                or len(z.namelist())!=len(files)+1 or set(z.namelist())!={*files,manifest_name}):
            raise ValueError("Prior share checkpoint does not bind this exact partition")
        for name,digest in sorted(files.items()):
            path=PurePosixPath(name)
            if (path.is_absolute() or ".." in path.parts or path.parts[:2] not in {
                    (".microcap_index_cache","share_sources"),(".microcap_index_cache","share_change")
                }):
                raise ValueError("Prior share checkpoint file escapes the native source paths")
            raw=z.read(name)
            if sha256(raw).hexdigest()!=digest:
                raise ValueError("Prior share checkpoint member hash differs")
            target=root/name
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(raw)
    return verified


def continue_share(root, symbol, share, cutoff):
    from scripts.share_change_source import refresh_share_change
    from scripts.share_unchanged_tail import QuoteRecoveryPending

    if symbol != "603282":
        return refresh_share_change(root=root, symbol=symbol, cache_path=share, as_of=cutoff, allow_network=True)
    first = datetime.fromisoformat("2026-12-07T05:11:34.659116+00:00")
    for attempt in range(3):
        delay = (first - datetime.now(timezone.utc)).total_seconds()
        if delay > 0:
            time.sleep(delay + 0.5)
        try:
            return refresh_share_change(root=root, symbol=symbol, cache_path=share, as_of=cutoff, allow_network=True)
        except QuoteRecoveryPending as pending:
            if attempt == 2 or pending.retry_after <= first:
                raise
            first = pending.retry_after
            print(f"Native retry-after for {symbol}: {first.isoformat()}", flush=True)


def verify_issuer(strategy, root, symbol, last, target):
    from scripts.share_change_source import refresh_share_change, verify_share_cache

    share=root/".microcap_index_cache/share_change"/f"{symbol}.csv"
    state=root/".microcap_index_cache/share_sources"/f"{symbol}.json"
    cutoff=min(target,last) if last else target
    try:
        previous=json.loads(state.read_bytes())["query_end"]
        if previous < cutoff:
            continue_share(root, symbol, share, cutoff)
        current=json.loads(state.read_bytes())["query_end"]
        if current < cutoff:
            raise ValueError("Native share proof did not reach the issuer's required cutoff")
        verified=verify_share_cache(root=root,symbol=symbol,as_of=current)
        return dict(ok=True,symbol=symbol,required_cutoff=cutoff,proof=verified)
    except Exception as exc:
        return dict(ok=False,symbol=symbol,required_cutoff=cutoff,error=type(exc).__name__,
                    reason=str(exc).splitlines()[0].split("https://")[0][:190])


def publish_delta(root, evidence, previous, completed, symbols, shard, target):
    selected={}
    for item in completed:
        symbol=item["symbol"]
        proof=item["proof"]
        selected[f".microcap_index_cache/share_change/{symbol}.csv"]=proof["candidate_sha256"]
        selected.update({f".microcap_index_cache/share_sources/{name}":checksum
                         for name,checksum in proof["source_files"].items()})
    changes={name:digest for name,digest in selected.items() if previous.get(name)!=digest}
    bundle=evidence/"share-delta.zip"
    with ZipFile(bundle,"w",compression=ZIP_DEFLATED) as z:
        for name,digest in sorted(changes.items()):
            raw=(root/name).read_bytes()
            if sha256(raw).hexdigest()!=digest:
                raise ValueError("Share checkpoint member changed after native verification")
            z.writestr(name,raw)
        identity={"target":target,"archive_sha256":ARCHIVE_SHA,"shard":shard,"shard_count":SHARDS,
                  "expected_symbols":symbols,"verified_symbols":[i["symbol"] for i in completed],"files":changes}
        z.writestr("share-delta-manifest.json",json.dumps(identity,sort_keys=True))
    with bundle.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest(),len(changes)


def main():
    strategy, source, evidence = [Path(value).resolve() for value in sys.argv[1:4]]
    shard=int(sys.argv[4])
    if not 0<=shard<SHARDS:
        raise ValueError("Share shard index outside the configured partition")
    sys.path.insert(0,str(strategy))
    from scripts.exchange_calendar import sessions_for_day
    from scripts.scoped_cap_boundary import missing_active_coverage

    sessions=sessions_for_day(date.fromisoformat(TARGET))
    if date.fromisoformat(TARGET) not in sessions or datetime.now(timezone.utc)<datetime.fromisoformat(TARGET+"T15:00:00+08:00"):
        raise ValueError("Share checkpoint target is not an independently closed session")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
        root=Path(temp).resolve()
        previous,master,symbols=open_sources(source,root,shard)
        shutil.copytree(strategy/"data",root/"data")
        restored=restore_verified_prior(root,shard,symbols)
        delists={}
        for symbol in symbols:
            current=master.loc[symbol,"delist_date"]
            if pd.notna(current):
                delists[symbol]=max(day.isoformat() for day in sessions if day<date.fromisoformat(str(current)))
        if "002731" in symbols:
            universe=set(master.index)-{"002731"}
            missing,reviewed=missing_active_coverage(strategy,master.reset_index(),TARGET,universe,set())
            if "002731" in missing or not reviewed:
                raise ValueError("Confirmed 002731 delisting evidence does not match the archived master")
            delists["002731"]="2026-11-12"
        proof={"shard":shard,"shards":SHARDS,"target":TARGET,"expected_symbols":len(symbols),
               "verified_symbols":0,"restored_checkpoint_symbols":len(restored),"unresolved":[],"started_at":datetime.now().astimezone().isoformat()}
        completed=[]
        deadline=time.monotonic()+165*60
        with ThreadPoolExecutor(max_workers=2) as pool:
            for offset in range(0,len(symbols),2):
                if time.monotonic()>=deadline:
                    break
                pair=symbols[offset:offset+2]
                futures=[pool.submit(verify_issuer,strategy,root,symbol,delists.get(symbol),TARGET) for symbol in pair]
                current=[future.result() for future in futures]
                completed.extend(item for item in current if item["ok"])
                proof["unresolved"].extend(item for item in current if not item["ok"])
                proof["verified_symbols"]=len(completed)
                if (offset%20==0 or proof["unresolved"]):
                    (evidence/"share-report.json").write_text(json.dumps(proof,indent=2))
                last=proof["unresolved"][-3:]
                if len(last)==3 and all("429" in x["reason"] or "403" in x["reason"] for x in last):
                    break
        if any(item["symbol"] == "603282" for item in proof["unresolved"]):
            from scripts.share_unchanged_tail import _backup_query_directory, typed_quote_urls
            native = root / ".microcap_index_cache/share_sources"
            failure = native / "quote_failover" / "603282" / TARGET
            chosen = [failure]
            for url, purpose in zip(typed_quote_urls(["603282"]), ("tencent_quote", "sina_quote"), strict=True):
                chosen.append(_backup_query_directory(native, url=url, end=TARGET, purpose=purpose))
            ledger = failure / "primary_failure.json"
            if ledger.is_file():
                record = json.loads(ledger.read_bytes())
                observation = (native / record["observation_directory"]).resolve()
                if observation.is_relative_to(native.resolve()):
                    chosen.append(observation)
                endpoint = record.get("original_failure", {}).get("path")
                if endpoint:
                    path = (native / endpoint).resolve()
                    if path.is_relative_to(native.resolve()):
                        chosen.append(path.parent)
            for folder in chosen:
                if folder.is_dir():
                    shutil.copytree(folder, evidence / "pending-603282" / folder.relative_to(native), dirs_exist_ok=True)
        digest, files=publish_delta(root,evidence,previous,completed,symbols,shard,TARGET)
        proof.update(delta_sha256=digest,changed_files=files,
                     status="verified" if len(completed)==len(symbols) else "partial",
                     unattempted_symbols=len(symbols)-len(completed)-len(proof["unresolved"]),
                     finished_at=datetime.now().astimezone().isoformat())
        (evidence/"share-report.json").write_text(json.dumps(proof,indent=2))
    return 0 if proof["status"]=="verified" else 1


if __name__ == "__main__":
    sys.exit(main())
