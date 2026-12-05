"""One hosted-runner replay of the approved Microcap historical state."""
import csv
from datetime import date, datetime, timezone
from hashlib import file_digest
from itertools import zip_longest
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from zipfile import ZipFile

DAY = "2026-12-02"
STRATEGY = "1c67da62445f1252deeffe5e1ed887f8625e2096"
AUTOMATION = "0f31ab856c6c57ab5caa3600e06eeba6815eef47"
ORIGINAL_SHA = "7b9aafe2c8550c64ee6b203cd82702e95283c8d1ef01242c0d53ec8aeef0b01d"
ORIGINAL_SIZE = 824640774
ORIGINAL_URL = ("https://github.com/liuruojiang/codex-daily-automation-probe/releases/download/"
                "microcap-scoped-whole-20261202-1c67da62/microcap-whole-delivery-state-20261202-1c67da62.zip")
MANIFEST = "outputs/top100_delivery_manifest.json"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def checked(report):
    require(report.get("ok") is True, str(report.get("errors", report.get("error", report))))
    return report


def csv_parity(archive, root, before, after):
    require(before.keys() == after.keys() and len(before) == 16, "Expected all 16 original stream identities")
    differences = []
    exact = []
    numerically_equal = []
    for filename, old in before.items():
        if old == after[filename]:
            exact.append(filename)
            continue
        relative = "outputs/" + filename
        max_error = 0.0
        first_error = None
        count = 0
        with (archive.open(relative) as saved,
              io.TextIOWrapper(saved, encoding="utf-8-sig", newline="") as original,
              (root / relative).open(encoding="utf-8-sig", newline="") as new):
            old_rows, new_rows = csv.reader(original), csv.reader(new)
            if next(old_rows) != next(new_rows):
                first_error = "CSV column schema differs"
            else:
                for index, (left, right) in enumerate(zip_longest(old_rows, new_rows), start=2):
                    if left is None or right is None or len(left) != len(right):
                        first_error = f"Row width or count differs at row {index}"
                        break
                    count += 1
                    for column, (one, two) in enumerate(zip(left, right), start=1):
                        if one == two:
                            continue
                        if any(mark in one for mark in ".eE") and any(mark in two for mark in ".eE"):
                            try:
                                a, b = float(one), float(two)
                            except ValueError:
                                pass
                            else:
                                if math.isfinite(a) and math.isfinite(b):
                                    max_error = max(max_error, abs(a - b))
                                    if math.isclose(a, b, rel_tol=0.0, abs_tol=1e-10):
                                        continue
                        first_error = f"Non-equivalent value at row {index}, column {column}"
                        break
                    if first_error:
                        break
        result = {"stream": filename, "rows_compared": count, "absolute_error_max": max_error}
        if first_error:
            differences.append({**result, "first_difference": first_error})
        else:
            numerically_equal.append(result)
    return {"original_streams": 16, "exact_streams": exact, "numerically_equal": numerically_equal,
            "different_streams": differences, "absolute_tolerance": 1e-10, "ok": not differences}


def worker(operation, work, evidence, root, automation):
    sys.path[:0] = [str(automation / "scripts"), str(root)]
    os.chdir(root)
    from scripts import top100_delivery as delivery, top100_cloud_delivery as native
    from microcap_scoped_whole_recovery import restore_bundle

    source = work / "approved.zip"
    result = work / "repacked.zip"
    if operation == "restore":
        logs = evidence / "restore"
        logs.mkdir()
        report = restore_bundle(root, source, STRATEGY, DAY, logs, expected=(ORIGINAL_SHA, DAY),
                                verify_installed_files=True)
        installed = report["native_restore"]
        require(report["restored"] and report["seed_date"] == DAY and installed["ok"],
                "Original native restore did not complete")
        require(installed["installed_file_readback"]["method"] == "sha256", "Missing installed byte proof")
        with ZipFile(source) as original:
            require((root / MANIFEST).read_bytes() == original.read(MANIFEST), "Restored manifest changed")
        dump(evidence / "restored.json", report)
    elif operation == "recompute":
        with ZipFile(source) as original:
            saved = json.loads(original.read(MANIFEST))
            tracked = {name: (root / "outputs" / name).stat().st_mtime_ns for name in saved["streams"]}
            current = checked(delivery.evaluate_archive(root, DAY, STRATEGY))
            require(current["archive_session"] == DAY and current["sending"] == "skipped", "Wrong archive mode")
            proof = csv_parity(original, root, saved["streams"], current["streams"])
            proof["streams_rewritten"] = [name for name, stamp in tracked.items()
                                           if (root / "outputs" / name).stat().st_mtime_ns != stamp]
            require(len(proof["streams_rewritten"]) > 0, "No output streams were rewritten")
            dump(evidence / "parity.json", proof)
            dump(evidence / "evaluated.json", {key: current[key] for key in
                 ("ok", "status", "expected_date", "release_sha", "scope", "sending", "orders_placed", "streams")})
    elif operation == "pack":
        result_report = checked(native.pack({version: root for version in native.delivery.COSTED},
                                          result, DAY, archive_only=True))
        with ZipFile(result) as archive:
            packed = json.loads(archive.read(MANIFEST))
            calculated = json.loads((evidence / "evaluated.json").read_bytes())
            require(packed["streams"] == calculated["streams"], "Packed streams differ from actual recompute")
            require(packed["expected_date"] == DAY and not packed["current_signal_ready"], "Wrong packed date or mode")
        dump(evidence / "packed.json", {**result_report, "bundle_sha256": digest(result), "bundle_bytes": result.stat().st_size})
    elif operation == "independent":
        # A fresh checkout independently consumes the new ZIP, not the producer directory.
        from microcap_native_staged_validation import REVIEWED_FORWARD_DELISTING, REVIEWED_FORWARD_DELISTING_SHA256
        from microcap_streamed_native_restore import stage_payload, verify_installed_bytes

        package = json.loads((evidence / "packed.json").read_bytes())
        require(digest(result) == package["bundle_sha256"], "New ZIP changed between production and consumption")
        stage = work / "archive-staging"
        stage.mkdir()
        files, manifest, _ = stage_payload(native, result, stage, root, REVIEWED_FORWARD_DELISTING,
                                            REVIEWED_FORWARD_DELISTING_SHA256, {})
        for name in files:
            rel = PurePosixPath(name)
            target = root / name
            require(rel.parts[0] in ("outputs", ".microcap_index_cache") and target.resolve() == target
                    and name not in native.SOURCE_FILES, "Payload escapes archive data boundary")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / name, target)
        verify_installed_bytes(native.state, root, files)
        require(manifest["expected_date"] == DAY, "Wrong installed archive session")
        delivery._verify_release_files(root, manifest["release_sha"])
        whole = checked(delivery.validate_manifest(root, delivery.inspect_outputs(root, DAY)))
        dump(evidence / "independent-delivery-gate.json", {"ok": True, "streams": len(whole["streams"]), "installed_files": len(files)})
        checked(native.state.validate_archive_state(root, date.fromisoformat(DAY)))
        require(whole["streams"] == manifest["streams"] and len(whole["streams"]) == 16,
                "Independent stream identity differs from repacked manifest")
        dump(evidence / "independent.json", {"ok": True, "archive_session": DAY, "streams": whole["streams"],
            "bundle_sha256": digest(result), "installed_files": len(files), "sending": "skipped", "orders_placed": False})
    else:
        raise RuntimeError("Unsupported operation " + operation)


def series():
    evidence = Path(sys.argv[1]).resolve()
    producer = Path(sys.argv[2]).resolve()
    automation = Path(sys.argv[3]).resolve()
    base = Path(os.environ["RUNNER_TEMP"]).resolve()
    report = {"historical_only": True, "date": DAY, "strategy": STRATEGY, "automation": AUTOMATION,
              "source_sha256": ORIGINAL_SHA, "sending": "skipped", "orders_placed": False,
              "started_at": datetime.now(timezone.utc).isoformat(), "phases": {}}
    started = time.monotonic()
    initial = shutil.disk_usage(base)
    report["filesystem_total_bytes"] = initial.total
    report["initial_free_bytes"] = initial.free
    report["status"] = "incomplete"
    current_phase = "setup"
    samples = {}
    stop = threading.Event()

    def record():
        phase = current_phase
        free = shutil.disk_usage(base).free
        state = samples.setdefault(phase, {"count": 0, "min_free_bytes": free})
        state["count"] += 1
        state["min_free_bytes"] = min(state["min_free_bytes"], free)

    def sample():
        while not stop.is_set():
            record()
            stop.wait(1.0)

    sampler = threading.Thread(target=sample)
    sampler.start()

    def phase(name, action):
        nonlocal current_phase
        current_phase = name
        start = time.monotonic()
        report["phases"][name] = {"start_free_bytes": shutil.disk_usage(base).free}
        print("START " + name, flush=True)
        try:
            action()
            report["phases"][name]["passed"] = True
        finally:
            free = shutil.disk_usage(base).free
            report["phases"][name].update(seconds=time.monotonic() - start, end_free_bytes=free,
                                           **samples.get(name, {"count": 0, "min_free_bytes": free}))
            dump(evidence / "capacity.json", report)
            print("END " + name + " " + json.dumps(report["phases"][name]), flush=True)

    def command(args, log):
        with log.open("wb") as output:
            subprocess.run(args, stdout=output, stderr=subprocess.STDOUT, check=True)

    try:
        with tempfile.TemporaryDirectory(prefix="microcap-full-replay-", dir=base) as scratch:
            path = Path(scratch)
            receiver = path / "independent-receiver"
            for checkout, pin in ((producer, STRATEGY), (automation, AUTOMATION)):
                sha = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
                require(sha == pin, "Immutable repo checkout differs")

            def download():
                bundle = path / "approved.zip"
                command(["curl", "--fail", "--location", "--retry", "2", "--max-time", "900",
                         "--output", str(bundle), ORIGINAL_URL], evidence / "download.log")
                require(bundle.stat().st_size == ORIGINAL_SIZE and digest(bundle) == ORIGINAL_SHA,
                        "Original public release ZIP bytes differ from the approved pin")

            def invoke(step, root):
                command([sys.executable, "-B", str(Path(__file__).resolve()), "--worker",
                         step, str(path), str(evidence), str(root), str(automation)], evidence / (step + ".log"))

            phase("1_download_verify", download)
            phase("2_native_restore", lambda: invoke("restore", producer))
            phase("3_three_version_history_recompute", lambda: invoke("recompute", producer))
            phase("4_native_archive_pack", lambda: invoke("pack", producer))

            def independent():
                subprocess.run(["git", "-C", str(producer), "worktree", "add", "--detach", str(receiver), STRATEGY], check=True)
                try:
                    invoke("independent", receiver)
                finally:
                    subprocess.run(["git", "-C", str(producer), "worktree", "remove", "--force", str(receiver)], check=True)

            phase("5_independent_new_zip_acceptance", independent)
            current_phase = "6_cleanup"
            parity = json.loads((evidence / "parity.json").read_bytes())
            report["status"] = "passed" if parity["ok"] else "ran_all_stages_with_baseline_parity_differences"
    except Exception as error:
        report["error"] = str(error)
        for log in sorted(evidence.rglob("*.log")):
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 2400))
                print(f"--- tail {log.relative_to(evidence)} ---\n" + stream.read().decode("utf-8", "replace"), flush=True)
        raise
    finally:
        stop.set()
        sampler.join()
        free = shutil.disk_usage(base).free
        min_free = min([initial.free, free] + [x["min_free_bytes"] for x in samples.values()]
                       + [x["end_free_bytes"] for x in report["phases"].values() if "end_free_bytes" in x])
        report.update(measured_seconds=time.monotonic() - started, minimum_free_bytes=min_free,
                      peak_additional_bytes=initial.free - min_free, sampled_phases=samples,
                      free_after_run_scratch_cleanup_bytes=free)
        dump(evidence / "capacity.json", report)
        print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        worker(sys.argv[2], *(Path(arg).resolve() for arg in sys.argv[3:]))
    else:
        series()
