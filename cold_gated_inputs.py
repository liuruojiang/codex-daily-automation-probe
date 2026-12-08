"""Resolve independently successful GitHub checkpoint artifacts for the final cold run."""
from hashlib import file_digest
from pathlib import Path
import json
import os
import subprocess
import time

from approved_suspension import ARCHIVE_SHA, SUSPENSION_PROOF_SHA, SYMBOL, verify_documents

REPO = "liuruojiang/codex-daily-automation-probe"
TARGET = "2026-12-04"
STOCK_RUN = "47745742750"
STOCK_SHA = "96a8e30f1ce35c2efb4603f645740aa2663d141f5d0d893db646e87b7e98bd49"
SHARE_RUN = "47748713053"


def gh(*args):
    for delay in (0, 2, 6):
        if delay:
            time.sleep(delay)
        result = subprocess.run(["gh",*args], text=True, capture_output=True)
        if result.returncode == 0:
            return result.stdout
    raise RuntimeError("Could not read the exact source artifact after bounded retries")


def download(run, artifact, root):
    destination = root / artifact
    destination.mkdir(parents=True, exist_ok=True)
    gh("run","download",run,"--repo",REPO,"--name",artifact,"--dir",str(destination))
    return destination


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()


def main():
    temp = Path(os.environ["RUNNER_TEMP"]) / "cold-gated-checkpoints"
    temp.mkdir()
    spec = read(Path("cold-gated-workflow-inputs.json"))
    metadata = download("47743341252","microcap-shadow-20261207-raw-approved-checkpoint-evidence",temp)
    meta = read(metadata/"metadata-checkpoint.json")
    metadata_path = metadata/"approved-metadata-checkpoint.zip"
    if meta["metadata_symbols"] != 5439 or meta["target"] != TARGET or digest(metadata_path) != meta["sha256"]:
        raise ValueError("Whole-market metadata checkpoint is incomplete")
    stock = download(STOCK_RUN,"microcap-shadow-20261207-raw-stock-continuation-evidence",temp)
    stock_proof = read(stock/"stock-market-stage.json")
    if (stock_proof["target"] != TARGET or stock_proof["requested_symbols"] != 5439
            or stock_proof["verified_symbols"] != 5438
            or [item["symbol"] for item in stock_proof["unresolved"]] != [SYMBOL]):
        raise ValueError("The bulk price checkpoint must have precisely the one documented suspension exception")
    stock_path = download(STOCK_RUN, "microcap-shadow-20261207-raw-stock-continuation-delta", temp) / "stock-input-delta.zip"
    if digest(stock_path) != STOCK_SHA:
        raise ValueError("Whole-market stock delta identity differs from the reviewed checkpoint")
    suspension = download("47752830939", "microcap-shadow-20261207-688121-native-suspension", temp)
    suspension_path = suspension / "native-suspension-proof.json"
    official = read(suspension_path)
    if (digest(suspension_path) != SUSPENSION_PROOF_SHA or official["target"] != TARGET
            or official["symbol"] != SYMBOL or not official["raw_prices_unchanged"]
            or official["source_archive_sha256"] != ARCHIVE_SHA
            or official["status"] != "native_official_suspension_verified"):
        raise ValueError("The standalone 688121 native check differs from the published receipt")
    verify_documents(suspension / "issuer-documents")
    shares = []
    for index in range(12):
        if str(index) in spec["reviewed_replacements"]:
            replacement=spec["reviewed_replacements"][str(index)]
            run,prefix=str(replacement["run"]),replacement["artifact_prefix"]
        else:
            run,prefix=SHARE_RUN,"microcap-shadow-20261207-share-resumed"
        report=read(download(run,f"{prefix}-report-{index}",temp)/"share-report.json")
        if (report["shard"]!=index or report["target"]!=TARGET
                or report["status"]!="verified" or report["verified_symbols"]!=report["expected_symbols"]
                or report["unresolved"]):
            raise ValueError("Native share-source checkpoint remains incomplete for partition "+str(index))
        path=download(run,f"{prefix}-delta-{index}",temp)/"share-delta.zip"
        if digest(path)!=report["delta_sha256"]:
            raise ValueError("Verified share-source package hash differs")
        shares.append(dict(path=str(path),sha256=report["delta_sha256"]))
    shares_manifest=temp/"verified-share-inputs.json"
    shares_manifest.write_text(json.dumps(shares,indent=2))
    variables={
        "MICROCAP_METADATA_CHECKPOINT":metadata_path,
        "MICROCAP_SUSPENSION_CHECKPOINT":suspension_path,
        "MICROCAP_METADATA_CHECKPOINT_SHA256":meta["sha256"],
        "MICROCAP_STOCK_DELTA":stock_path,
        "MICROCAP_STOCK_DELTA_SHA256":STOCK_SHA,
        "MICROCAP_SHARE_CHECKPOINTS":shares_manifest,
    }
    factor_origin = None
    if spec.get("factor_checkpoint"):
        source = spec["factor_checkpoint"]
        if "head_sha" in source:
            run = json.loads(gh("run", "view", str(source["run"]), "--repo", REPO, "--json", "headSha"))
            if run["headSha"] != source["head_sha"]:
                raise ValueError("Ratio source checkpoint is outside the pinned cloud producer commit")
        folder = download(str(source["run"]), "microcap-shadow-20261207-native-factor-source-checkpoint", temp)
        package = folder / "native-factor-sources.zip"
        proof = read(folder / "native-factor-sources.json")
        expected_sha = source["sha256"] if "sha256" in source else proof["sha256"]
        if ("sha256" not in source and "head_sha" not in source
                or proof["target"] != TARGET or proof["symbols"] != 5439 or proof["files"] != 5439 * 4
                or package.stat().st_size != proof["bytes"] or proof["sha256"] != expected_sha
                or digest(package) != expected_sha):
            raise ValueError("Previously verified ratio-source checkpoint does not match its receipt")
        variables["MICROCAP_FACTOR_CHECKPOINT"] = package
        variables["MICROCAP_FACTOR_CHECKPOINT_SHA256"] = expected_sha
        factor_origin = {**source, "sha256": expected_sha, "bytes": proof["bytes"]}
    proxy_origin = spec.get("proxy_checkpoint")
    if proxy_origin:
        run_id = str(proxy_origin["run"])
        run = json.loads(gh("run", "view", run_id, "--repo", REPO, "--json", "headSha,status"))
        if run["headSha"] != proxy_origin["head_sha"] or run["status"] != "completed":
            raise ValueError("Computed proxy checkpoint is outside the completed isolated replay")
        proxy = download(run_id, "microcap-shadow-20261207-computed-proxy-checkpoint", temp)
        if digest(proxy / "receipt.json") != proxy_origin["receipt_sha256"]:
            raise ValueError("Computed proxy checkpoint receipt differs from the pinned replay")
        variables["MICROCAP_PROXY_CHECKPOINT"] = proxy
        variables["MICROCAP_PROXY_RECEIPT_SHA256"] = proxy_origin["receipt_sha256"]
    with Path(os.environ["GITHUB_ENV"]).open("a",encoding="utf-8") as stream:
        for key,value in variables.items():
            stream.write(f"{key}={value}\n")
    out=Path("evidence")
    out.mkdir(exist_ok=True)
    (out/"accepted-stage-inputs.json").write_text(json.dumps({
        "closed_target":TARGET,"source_scope":"original_frozen_archived_universe",
        "exchange_coverage_audit_run":47754736541,"live_market_coverage_attested":False,"metadata_sha256":meta["sha256"],"stock_checkpoint_sha256":variables["MICROCAP_STOCK_DELTA_SHA256"],
        "verified_price_symbols":stock_proof["verified_symbols"] + 1,"share_partitions":len(shares),
        "official_suspension_run":47752830939,"official_suspension_sha256":SUSPENSION_PROOF_SHA,
        "approved_issuer_packet_sha256":meta["approved_packet_sha256"],
        "ratio_factor_checkpoint": factor_origin,
        "computed_proxy_checkpoint": proxy_origin,
    },indent=2))


if __name__=="__main__":
    main()
