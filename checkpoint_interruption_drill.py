"""Run the two-runner recovery drill against the sealed December 4 shadow inputs."""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import sys
from types import SimpleNamespace
from zipfile import ZipFile

from cold_gated_inputs import REPO, TARGET, digest, download, gh, read
from factor_source_checkpoint import restore_checkpoint, verify_restored_checkpoint
from fixed_archive_cold import preserve_proxy_checkpoint, restore_proxy_inputs


PROXY_ID, FACTOR_ID = 16074023821, 16068015982
KILL_STEP = "Seal a local-only native checkpoint and kill the producer"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def artifact(spec, ident, name, destination):
    run = spec["run"]
    endpoint = f"repos/{REPO}/actions/runs/{run}"
    run_metadata = json.loads(gh("api", endpoint))
    require(run_metadata["head_sha"] == spec["head_sha"] and run_metadata["status"] == "completed",
            "checkpoint producer revision or state differs")
    artifacts = json.loads(gh("api", endpoint + "/artifacts"))["artifacts"]
    matches = [item for item in artifacts if item["name"] == name and not item["expired"]]
    require(len(matches) == 1 and matches[0]["id"] == ident, "checkpoint artifact identity differs")
    return download(str(run), name, destination)


def proxy_paths(receipt, root):
    def path(suffix):
        matches = [name for name in receipt["files"] if name.endswith(suffix)]
        require(len(matches) == 1, f"unexpected reviewed proxy inventory suffix: {suffix}")
        return root / matches[0]

    args = SimpleNamespace(index_csv=path("_16y_cached.csv"), costed_nav_csv=path("_base_costed_nav.csv"))
    paths = {key: path(suffix) for key, suffix in {
        "proxy_meta": "_base_proxy_meta.json", "proxy_members": "_base_proxy_members.csv",
        "proxy_effective_members": "_base_proxy_effective_members.csv",
        "proxy_turnover": "_base_proxy_turnover.csv", "panel_shadow": "_base_panel_refreshed.csv",
    }.items()}
    return args, paths


def main(mode, evidence):
    start = datetime.now(timezone.utc)
    runtime = Path(os.environ["RUNNER_TEMP"]) / "pre-upload-interruption"
    runtime.mkdir()
    spec = read(Path("cold-gated-workflow-inputs.json"))
    proxy_spec, factor_spec = spec["proxy_checkpoint"], spec["factor_checkpoint"]
    sealed = artifact(proxy_spec, PROXY_ID, "microcap-shadow-20261207-computed-proxy-checkpoint", runtime)
    receipt = read(sealed / "receipt.json")
    root, out = runtime / "isolated-base", runtime / "unpublished"
    root.mkdir()
    args, paths = proxy_paths(receipt, root)
    reused = restore_proxy_inputs(root, paths, args, date.fromisoformat(TARGET), sealed, proxy_spec["receipt_sha256"])
    require(reused == 6 and not args.costed_nav_csv.exists(), "continuation does not isolate failed costed NAV")
    if mode == "kill":
        shutil.copyfile(sealed / args.costed_nav_csv.relative_to(root), args.costed_nav_csv)
        preserve_proxy_checkpoint(root, paths, args, date.fromisoformat(TARGET), out)
        local_receipt = out / "computed-proxy-checkpoint" / "receipt.json"
        require(digest(local_receipt) == proxy_spec["receipt_sha256"], "local checkpoint seal differs")
        print(f"Native checkpoint sealed locally at {datetime.now(timezone.utc).isoformat()}, before any upload.", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    require(mode == "recover" and not out.exists(), "new runner inherited unpublished data")
    current = f"repos/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    jobs = json.loads(gh("api", current + "/jobs"))["jobs"]
    producers = [job for job in jobs if any(step["name"] == KILL_STEP and step["conclusion"] == "failure"
                                          for step in (job.get("steps") or []))]
    require(len(producers) == 1 and producers[0]["conclusion"] == "failure", "producer interruption is unproven")
    require(not json.loads(gh("api", current + "/artifacts"))["artifacts"], "interrupted run published a checkpoint")
    factors = artifact(factor_spec, FACTOR_ID, "microcap-shadow-20261207-native-factor-source-checkpoint", runtime)
    package = factors / "native-factor-sources.zip"
    with ZipFile(package) as archive:
        symbols = json.loads(archive.read("factor-checkpoint-manifest.json"))["symbols"]
    require(len(symbols) == len(set(symbols)) == 5439, "unexpected sealed factor universe")
    files = restore_checkpoint(root, runtime, package, factor_spec["sha256"], symbols, TARGET)
    verify_restored_checkpoint(root, files)
    result = {"status": "previous_durable_checkpoint_restored", "target": TARGET, "production_writes": False,
              "interrupted_job": producers[0]["id"], "interrupted_checkpoint_uploaded": False,
              "durable_proxy_artifact": PROXY_ID, "durable_factor_artifact": FACTOR_ID,
              "proxy_receipt_sha256": proxy_spec["receipt_sha256"], "factor_sha256": factor_spec["sha256"],
              "reused_proxy_files": reused, "verified_factor_files": len(files),
              "failed_costed_nav_reused": False, "start_utc": start.isoformat(),
              "finished_utc": datetime.now(timezone.utc).isoformat()}
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "pre-upload-recovery.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
