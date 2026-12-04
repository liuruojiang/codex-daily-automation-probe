from base64 import b64encode
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
import json
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

import read_preopen_status as reader
import run_preopen_dispatch as launcher


DAY = date(2026, 12, 7)
BEIJING = ZoneInfo("Asia/Shanghai")
LOCAL_PIN = "a" * 40
NEXT_PIN = "b" * 40


def response(text):
    return SimpleNamespace(stdout=json.dumps({
        "type": "file", "path": launcher.WORKFLOW_PATH, "encoding": "base64",
        "content": b64encode(text.encode()).decode(),
    }))


def workflow(pin):
    return f"          repository: liuruojiang/ic-im-rolling-arbitrage\n          ref: {pin}\n"


def request(out, clock, run, pin=LOCAL_PIN):
    source = SimpleNamespace(GH="gh.exe", REPOSITORY="liuruojiang/codex-daily-automation-probe",
                             WORKFLOW="ic-im-v1-4-daily-digest.yml", BEIJING=BEIJING)
    observation = dict(execution_day=DAY.isoformat(), strategy_sha=pin,
                       started_at=f"{DAY}T09:00:00+08:00", finished_at=f"{DAY}T09:00:05+08:00")
    payload = dict(dispatch_key=f"icim-preopen-{DAY}", publication_mode="close_confirmed",
                   preopen=True, preopen_observation=json.dumps(observation))
    argv = ["gh.exe", "workflow", "run", source.WORKFLOW, "--repo", source.REPOSITORY, "--ref", "main", "--json"]
    return launcher.workflow_transport(source, out, argv, now=clock, run=run, input=json.dumps(payload))


def instant(minute, second=0):
    return datetime.combine(DAY, datetime.min.time(), BEIJING).replace(hour=9, minute=minute, second=second)


@pytest.mark.parametrize(
    ("time_text", "intent", "expected"),
    [
        ("08:59:59", False, "outside_preopen_window"),
        ("09:00:00", False, "finished"),
        ("09:20:00", True, "prior_dispatch_intent_present"),
        ("09:29:59.999999", False, "finished"),
        ("09:30:00", False, "outside_preopen_window"),
        ("09:43:43", True, "outside_preopen_window"),
    ],
)
def test_launcher_window_and_unknown_dispatch(tmp_path, monkeypatch, time_text, intent, expected):
    candidate = tmp_path / "checkout" / "run_icim_preopen_fear.py"
    candidate.parent.mkdir()
    candidate.write_text("collector", encoding="utf8")
    root = tmp_path / "evidence"
    folder = root / DAY.isoformat()
    folder.mkdir(parents=True)
    if intent:
        (folder / "dispatch-intent.json").write_text("uncertain", encoding="utf8")

    imports = []
    source = SimpleNamespace(__file__=str(candidate), dispatch_receipt=lambda: None, main=lambda: 0)

    def load_module(name):
        imports.append(name)
        return source

    monkeypatch.setattr(launcher, "OUTPUT", root)
    # Only the scratch output represents the registered E-drive root on
    # hosted runners. Keep normal Path resolution and all launcher checks.
    class TestOutputPath:
        drive = "E:"

        def resolve(self):
            return self

        def __eq__(self, other):
            return root.resolve() == other

        def __truediv__(self, name):
            return root.resolve() / name

    def path_for_launcher(value):
        path = Path(value)
        return TestOutputPath() if path == root else path

    monkeypatch.setattr(launcher, "Path", path_for_launcher)
    monkeypatch.setattr(launcher, "__file__", str(tmp_path / "run_preopen_dispatch.py"))
    monkeypatch.setattr(launcher.importlib, "import_module", load_module)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", ["launcher", "--collector", str(candidate), "--dispatch-sha",
                                    "a" * 40, "--dispatch-manifest", "manifest.json", "--out", str(root)])
    instant = datetime.fromisoformat(f"{DAY}T{time_text}+08:00")
    assert launcher.main(now=lambda tz: instant.astimezone(tz)) == 0
    result_path, = folder.glob("*.result.json")
    assert json.loads(result_path.read_bytes())["status"] == expected
    assert imports == (["run_icim_preopen_fear"] if expected == "finished" else [])


def test_receiver_reports_boot_and_cutoff_separately_from_dispatch():
    no_collection = {"collection_status": "no_collection_receipt", "launchers": []}
    late_boot = {"last_boot": "2026-12-07T01:40:29Z"}
    assert reader.missed_window_reason(no_collection, late_boot, DAY) == (
        "boot_after_cutoff_without_collection_receipt"
    )
    assert reader.missed_window_reason(no_collection, late_boot, DAY.replace(day=8)) is None
    assert reader.missed_window_reason(
        {**no_collection, "collection_status": "captured_on_time"}, late_boot, DAY
    ) is None
    late_launch = {**no_collection, "launchers": [{"status": "outside_preopen_window"}]}
    assert reader.missed_window_reason(late_launch, {}, DAY) == (
        "launcher_outside_window_without_collection_receipt"
    )


def test_stale_local_strategy_leaves_second_slot_available(tmp_path):
    day = tmp_path / DAY.isoformat()
    day.mkdir()
    calls = []
    def transport(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "api":
            assert argv[2:4] == ["--method", "GET"] and argv[-1].endswith("?ref=main")
            assert not (day / "dispatch-intent.json").exists()
            return response(workflow(NEXT_PIN))
        assert json.loads(kwargs["input"])["preopen"] == "true"
        assert json.loads((day / "dispatch-intent.json").read_bytes())["strategy_sha"] == NEXT_PIN
        return SimpleNamespace(stdout="")
    with pytest.raises(ValueError, match="differs from the official workflow"):
        request(tmp_path, lambda zone: instant(1), transport)
    assert [call[1] for call in calls] == ["api"]
    assert launcher.launch_disposition(day, instant(20)) is None
    assert not list(day.iterdir())
    request(tmp_path, lambda zone: instant(20), transport, NEXT_PIN)
    assert [call[1] for call in calls] == ["api", "api", "workflow"]
    assert (day / "dispatch-launch.json").is_file()


@pytest.mark.parametrize("source_text", [None, workflow("main"), workflow(LOCAL_PIN) + workflow(NEXT_PIN),
                                           workflow(LOCAL_PIN) + "  repository: liuruojiang/ic-im-rolling-arbitrage\n"])
def test_unavailable_or_unpinned_workflow_has_no_write(tmp_path, source_text):
    day = tmp_path / DAY.isoformat()
    day.mkdir()
    def transport(argv, **kwargs):
        assert argv[1] == "api"
        if source_text is None:
            raise subprocess.CalledProcessError(1, argv)
        return response(source_text)
    with pytest.raises((subprocess.CalledProcessError, ValueError)):
        request(tmp_path, lambda zone: instant(1), transport)
    assert not list(day.iterdir())
    assert launcher.launch_disposition(day, instant(20)) is None


def test_workflow_check_crossing_cutoff_cannot_reserve_intent(tmp_path):
    day = tmp_path / DAY.isoformat()
    day.mkdir()
    clocks = iter((instant(29, 55), instant(30)))
    def transport(argv, **kwargs):
        assert argv[1] == "api"
        return response(workflow(LOCAL_PIN))
    with pytest.raises(ValueError, match="window during workflow verification"):
        request(tmp_path, lambda zone: next(clocks), transport)
    assert not list(day.iterdir())


def test_unknown_original_dispatch_still_blocks_second_write(tmp_path):
    day = tmp_path / DAY.isoformat()
    day.mkdir()
    calls = []
    def transport(argv, **kwargs):
        calls.append(argv[1])
        if argv[1] == "api":
            return response(workflow(LOCAL_PIN))
        raise subprocess.TimeoutExpired(argv, 20)
    with pytest.raises(subprocess.TimeoutExpired):
        request(tmp_path, lambda zone: instant(1), transport)
    assert launcher.launch_disposition(day, instant(20)) == "prior_dispatch_intent_present"
    assert (day / "dispatch-launch.json").is_file()
    with pytest.raises(FileExistsError):
        request(tmp_path, lambda zone: instant(20), transport)
    assert calls == ["api", "workflow", "api"]
