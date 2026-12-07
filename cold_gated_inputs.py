"""Resolve independently successful GitHub checkpoint artifacts for the final cold run."""
from hashlib import file_digest
from pathlib import Path
import json
import os
import subprocess
import time

REPO = "liuruojiang/codex-daily-automation-probe"
TARGET = "2026-12-04"
STOCK_RUN = "47745742750"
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
    if (stock_proof["status"]!="native_full_stock_inputs_verified" or stock_proof["target"]!=TARGET
            or stock_proof["verified_symbols"]!=5439 or stock_proof.get("unresolved")):
        raise ValueError("Native stock prices and trade status did not pass all 5439 issuers")
    stock_path = download(STOCK_RUN,"microcap-shadow-20261207-raw-stock-continuation-delta",temp)/"stock-input-delta.zip"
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
        "MICROCAP_METADATA_CHECKPOINT_SHA256":meta["sha256"],
        "MICROCAP_STOCK_DELTA":stock_path,
        "MICROCAP_STOCK_DELTA_SHA256":digest(stock_path),
        "MICROCAP_SHARE_CHECKPOINTS":shares_manifest,
    }
    with Path(os.environ["GITHUB_ENV"]).open("a",encoding="utf-8") as stream:
        for key,value in variables.items():
            stream.write(f"{key}={value}\n")
    out=Path("evidence")
    out.mkdir(exist_ok=True)
    (out/"accepted-stage-inputs.json").write_text(json.dumps({
        "closed_target":TARGET,"metadata_sha256":meta["sha256"],"stock_checkpoint_sha256":variables["MICROCAP_STOCK_DELTA_SHA256"],
        "verified_price_symbols":stock_proof["verified_symbols"],"share_partitions":len(shares),
        "approved_issuer_packet_sha256":meta["approved_packet_sha256"],
    },indent=2))


if __name__=="__main__":
    main()
