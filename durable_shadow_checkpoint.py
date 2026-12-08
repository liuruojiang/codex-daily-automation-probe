"""Preserve exact, previously earned shadow checkpoints beyond Actions retention."""
import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from checkpoint_interruption_drill import proxy_paths
from cold_gated_inputs import REPO, TARGET, digest, read
from factor_source_checkpoint import restore_checkpoint, verify_restored_checkpoint
from fixed_archive_cold import restore_proxy_inputs


TAG = "shadow-checkpoint-20261204-factors-10bb5cd5"
SPEC = {
    "proxy": {"run": 47826946501, "head": "f4cddb7bbd6f463193564ac5ff6dda15eb47a96d",
              "id": 16074023821, "archive_bytes": 1327507,
              "archive_sha256": "4e303e3f27c48396455eb4dca4226be1da9e8819a1733dc3503a93ac1960aa50"},
    "factor": {"run": 47801298640, "head": "9430605926073aad86560a63948c0c23508ae3d9",
               "id": 16068015982, "archive_bytes": 10741948,
               "archive_sha256": "10bb5cd564151f4dde7fe5c1883455fc5560cf3ce4e378aec4060a658aae6f98"},
}


def require(condition, code):
    if not condition:
        raise ValueError(code)


def call(*args, stdout=subprocess.PIPE):
    return subprocess.run(["gh", *args], stdout=stdout, stderr=subprocess.PIPE, timeout=120)


def api_json(suffix):
    result = call("api", f"repos/{REPO}" + (f"/{suffix}" if suffix else ""))
    require(result.returncode == 0, f"GitHub read failed for {suffix}")
    return json.loads(result.stdout)


def release_or_none():
    result = call("api", f"repos/{REPO}/releases/tags/{TAG}")
    if result.returncode:
        require(b"HTTP 404" in result.stderr, "release state could not be determined")
        return None
    release = json.loads(result.stdout)
    require(release["tag_name"] == TAG and release["prerelease"] is True and release["draft"] is False,
            "unexpected checkpoint release identity")
    return release


def asset_name(kind, spec):
    return f"{kind}-{spec['archive_sha256']}.zip"


def valid_asset(metadata, spec):
    return (metadata["state"] == "uploaded" and metadata["size"] == spec["archive_bytes"]
            and metadata["digest"] == "sha256:" + spec["archive_sha256"])


def release_asset(release, kind, spec):
    matches = [asset for asset in release["assets"] if asset["name"] == asset_name(kind, spec)]
    require(len(matches) <= 1, "ambiguous release assets")
    if matches:
        require(valid_asset(matches[0], spec), "unverified or partial release asset")
        return matches[0]
    return None


def download(path, asset_endpoint, *, header=False):
    args = ["api", f"repos/{REPO}/{asset_endpoint}"]
    if header:
        args.extend(["-H", "Accept: application/octet-stream"])
    with path.open("wb") as output:
        result = call(*args, stdout=output)
    require(result.returncode == 0, "artifact download failed")


def check_bytes(path, spec):
    require(path.stat().st_size == spec["archive_bytes"] and digest(path) == spec["archive_sha256"],
            "downloaded archive differs from the original byte identity")


def validate_original_metadata(meta, build, spec):
    require(build["head_sha"] == spec["head"] and build["status"] == "completed"
            and meta["workflow_run"]["id"] == spec["run"] and meta["id"] == spec["id"],
            "unexpected original producer identity")
    require(meta["expired"] is False and meta["size_in_bytes"] == spec["archive_bytes"]
            and meta["digest"] == "sha256:" + spec["archive_sha256"], "expired or mismatched original")


def preserve(work):
    require(api_json("")["private"] is True, "shadow checkpoint requires private storage")
    release = release_or_none()
    missing = [(kind, spec) for kind, spec in SPEC.items() if release is None or not release_asset(release, kind, spec)]
    for kind, spec in missing:
        build = api_json(f"actions/runs/{spec['run']}")
        meta = api_json(f"actions/artifacts/{spec['id']}")
        validate_original_metadata(meta, build, spec)
        download(work / asset_name(kind, spec), f"actions/artifacts/{spec['id']}/zip")
        check_bytes(work / asset_name(kind, spec), spec)
    if release is None:
        result = call("release", "create", TAG, "--repo", REPO, "--target", os.environ["GITHUB_SHA"],
                      "--prerelease", "--latest=false", "--title", "Isolated recovery checkpoints for 2026-12-04",
                      "--notes", "Exact private copies of previously validated shadow artifacts. "
                      "Only for isolated recovery. No live strategy state or formal promotion.")
        release = release_or_none()
        require(release is not None, f"release creation unconfirmed: command exit {result.returncode}")
    for kind, spec in missing:
        if release_asset(release, kind, spec) is None:
            result = call("release", "upload", TAG, "--repo", REPO, str(work / asset_name(kind, spec)))
            release = release_or_none()
            require(release is not None and release_asset(release, kind, spec) is not None,
                    f"upload unconfirmed for {kind}: command exit {result.returncode}")
    return {"release_id": release["id"], "release_url": release["html_url"], "retained": {
        kind: release_asset(release, kind, spec)["id"] for kind, spec in SPEC.items()
    }, "originals_copied": len(missing)}


def extract(path, target):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        seen = set()
        total = 0
        for entry in entries:
            name = PurePosixPath(entry.filename)
            require(not name.is_absolute() and ".." not in name.parts and "\\" not in entry.filename
                    and name.parts and name not in seen and not stat.S_ISLNK(entry.external_attr >> 16),
                    "invalid archive inventory")
            seen.add(name)
            total += entry.file_size
        require(total <= 40 * 1024 * 1024, "unexpected expanded outer archive size")
        archive.extractall(target)


def restore(work):
    release = release_or_none()
    require(release is not None, "missing retained checkpoint release")
    assets = {}
    for kind, spec in SPEC.items():
        asset = release_asset(release, kind, spec)
        require(asset is not None, f"missing retained {kind} asset")
        assets[kind] = {"release_asset": asset["id"], "source_artifact": spec["id"],
                        "bytes": asset["size"], "sha256": spec["archive_sha256"]}
        archive = work / asset_name(kind, spec)
        download(archive, f"releases/assets/{asset['id']}", header=True)
        check_bytes(archive, spec)
        extract(archive, work / kind)
    config = read(Path(__file__).with_name("cold-gated-workflow-inputs.json"))
    root = work / "isolated-base"
    root.mkdir()
    proxy = work / "proxy"
    args, paths = proxy_paths(read(proxy / "receipt.json"), root)
    count = restore_proxy_inputs(root, paths, args, date.fromisoformat(TARGET), proxy,
                                 config["proxy_checkpoint"]["receipt_sha256"])
    require(count == 6 and not args.costed_nav_csv.exists(), "failed costed NAV was reused")
    factor = work / "factor" / "native-factor-sources.zip"
    with ZipFile(factor) as archive:
        symbols = json.loads(archive.read("factor-checkpoint-manifest.json"))["symbols"]
    require(len(symbols) == len(set(symbols)) == 5439, "unexpected factor universe")
    files = restore_checkpoint(root, work, factor, config["factor_checkpoint"]["sha256"], symbols, TARGET)
    verify_restored_checkpoint(root, files)
    return {"release_id": release["id"], "release_url": release["html_url"], "assets": assets,
            "proxy_inputs_reused": count, "factor_files_verified": len(files),
            "failed_costed_nav_reused": False, "actions_source_downloads": 0}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["preserve", "restore"])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    start = datetime.now(timezone.utc)
    record = {"mode": args.mode, "status": "incomplete", "target": TARGET, "production_writes": False,
              "start": start.isoformat()}
    try:
        with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="shadow-retention-") as folder:
            record.update({"preserve": preserve, "restore": restore}[args.mode](Path(folder)))
        record["status"] = "verified"
    except Exception as error:
        record.update(status="blocked", reason=str(error))
        raise
    finally:
        record["finish"] = datetime.now(timezone.utc).isoformat()
        (args.out / f"{args.mode}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
