from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import microcap_local_workers as workers
from prepare_microcap_local import encode


def test_worker_status_permanent_access_failure_is_bounded(tmp_path, monkeypatch):
    calls = []
    def denied(path):
        calls.append(path)
        raise PermissionError(13, 'Access denied')
    monkeypatch.setattr(Path, 'read_bytes', denied)
    monkeypatch.setattr(workers.time, 'sleep', lambda _: None)
    with pytest.raises(PermissionError): workers.read_worker_status(tmp_path/'worker-0.json')
    assert len(calls) == 5


def test_worker_status_corrupt_bytes_are_not_retried(tmp_path, monkeypatch):
    import json
    path = tmp_path/'worker-0.json'; path.write_bytes(b'{')
    monkeypatch.setattr(workers.time, 'sleep', lambda _: pytest.fail('corruption retry'))
    with pytest.raises(json.JSONDecodeError): workers.read_worker_status(path)


@pytest.fixture
def another_writer(tmp_path):
    # Real separate native-data process, no model or market-data calls.
    code = ("import sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0,{str(SCRIPTS)!r})\n"
            "from prepare_microcap_local import writer_lock\n"
            "with writer_lock(Path(sys.argv[1])):\n"
            " print('locked',flush=True)\n sys.stdin.readline()\n")
    processes = []
    def start(path):
        process = subprocess.Popen([sys.executable, '-B', '-c', code, str(path)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert process.stdout.readline().strip() == 'locked'
        processes.append(process)
        return process
    yield start
    for process in processes:
        if process.poll() is None: process.communicate('\n', timeout=10)
        else: process.wait(timeout=10)
        assert process.returncode == 0


def test_price_queries_are_serialized_across_real_processes(tmp_path, another_writer):
    process = another_writer(tmp_path / 'price-worker.lock')
    with pytest.raises(TimeoutError, match='still busy'):
        with workers.price_slot(tmp_path, deadline_seconds=0.05): pass
    process.communicate('\n', timeout=10)
    with workers.price_slot(tmp_path, deadline_seconds=0.05): pass


def test_orphan_worker_prevents_new_parent_dispatch(tmp_path, another_writer, monkeypatch):
    another_writer(tmp_path / 'worker-slot-0.lock')
    monkeypatch.setattr(workers.subprocess, 'Popen', lambda *a,**k: pytest.fail('duplicate worker dispatch'))
    with pytest.raises(OSError): workers.run_workers(tmp_path / 'runtime', tmp_path, [], {'target':'2026-11-06'})
    assert not (tmp_path / 'runs/2026-11-06/worker-context.json').exists()


def test_worker_rejects_context_outside_dedicated_run(tmp_path):
    with pytest.raises(ValueError, match='escaped'):
        workers.worker(tmp_path / 'runtime', tmp_path / 'state', 0, tmp_path / 'outside.json')


def test_worker_rejects_changed_code_before_any_native_import(tmp_path):
    path = tmp_path / 'runs/2026-11-06/context.json';path.parent.mkdir(parents=True)
    path.write_bytes(encode({'context': {'target':'2026-11-06','orchestrator_sources':
                                       {'microcap_local_workers.py':'0'*64}},'symbols':['000001']}))
    with pytest.raises(ValueError, match='code changed'):
        workers.worker(tmp_path / 'absent-runtime', tmp_path, 0, path)


@pytest.mark.parametrize('transient_denial', [False, True])
def test_orderly_stop_persists_accurate_status_instead_of_stale_running(tmp_path,monkeypatch,transient_denial):
    import json
    context={'target':'2026-11-09','scope_sha256':'f'*64}
    def process(args,**kwargs):
        slot=int(args[-2]);directory=Path(args[-1]).parent
        dispatch=json.loads(Path(args[-1]).read_bytes())['dispatch_id']
        (directory/f'worker-{slot}.json').write_bytes(encode(dict(status='interrupted_after_symbol',context=context,dispatch_id=dispatch,
            processed=1,complete=1,failures={},reused_stages=3)))
        class Stopped:
            returncode=2
            def poll(self):return self.returncode
        return Stopped()
    monkeypatch.setattr(workers.subprocess,'Popen',process)
    original_read = Path.read_bytes
    denied = []
    def read(path):
        if transient_denial and path.name == 'worker-0.json' and not denied:
            denied.append(path)
            raise PermissionError(13, 'Sharing violation', str(path))
        return original_read(path)
    monkeypatch.setattr(Path, 'read_bytes', read)
    with pytest.raises(RuntimeError,match='worker stopped'):
        workers.run_workers(tmp_path/'runtime',tmp_path,[f'{n:06d}' for n in range(300)],context)
    result=json.loads((tmp_path/'runs/2026-11-09/progress.json').read_bytes())
    assert result['status']=='interrupted_after_symbol' and result['processed']==result['complete']==2
    assert result['worker_exit_codes']==[2,2] and result['reused_stages']==6


def test_worker_replace_retries_same_temp_without_rebuilding_receipt(tmp_path, monkeypatch):
    import prepare_microcap_local as store

    original_replace = store.os.replace
    attempts = []
    target = tmp_path / "worker-0.json"
    target.write_text("old", encoding="utf-8")

    def replace_once(source, destination):
        attempts.append((source, destination))
        if len(attempts) == 1:
            error = PermissionError("sharing conflict")
            error.winerror = 5
            raise error
        return original_replace(source, destination)

    monkeypatch.setattr(store.os, "replace", replace_once)
    monkeypatch.setattr(store.time, "sleep", lambda _delay: None)
    workers.write_worker_status(target, {"status": "complete"})
    assert attempts[0] == attempts[1]
    assert workers.read_worker_status(target) == {"status": "complete"}
    assert list(tmp_path.iterdir()) == [target]


def test_worker_replace_does_not_retry_posix_access_denied(tmp_path, monkeypatch):
    import prepare_microcap_local as store

    def denied(*_):
        raise PermissionError("permanent denial without Windows contention")

    monkeypatch.setattr(store.os, "replace", denied)
    monkeypatch.setattr(store.time, "sleep", lambda _: pytest.fail("unexpected access retry"))
    with pytest.raises(PermissionError, match="permanent denial"):
        workers.write_worker_status(tmp_path/"worker-0.json", {})


@pytest.mark.parametrize("second_attempt_fails", [False, True])
def test_worker_resumes_only_failed_slot_once_on_original_dispatch(tmp_path, monkeypatch, second_attempt_fails):
    import json

    context = {"target": "2026-12-04", "scope_sha256": "f"*64}
    spawned = []

    def process(args, **_):
        slot, path = int(args[-2]), Path(args[-1])
        dispatch = json.loads(path.read_bytes())["dispatch_id"]
        spawned.append((slot, dispatch))
        exit_code = (workers.PROGRESS_WRITE_CONTENDED
                     if slot == 0 and (len(spawned) == 1 or second_attempt_fails) else 0)
        finished = exit_code == 0
        (path.parent/f"worker-{slot}.json").write_bytes(encode(
            dict(status="complete" if finished else "running", context=context,
                 dispatch_id=dispatch, processed=150 if finished else 42,
                 complete=150 if finished else 42, failures={}, reused_stages=126 if slot == 0 else 0)))

        class Child:
            returncode = exit_code
            def poll(self):
                return self.returncode
        return Child()

    monkeypatch.setattr(workers.subprocess, "Popen", process)
    symbols = [f"{i:06d}" for i in range(300)]
    if second_attempt_fails:
        with pytest.raises(RuntimeError, match="worker stopped"):
            workers.run_workers(tmp_path/"runtime", tmp_path, symbols, context)
    else:
        final = workers.run_workers(tmp_path/"runtime", tmp_path, symbols, context)
        assert final["processed"] == final["complete"] == 300
    assert [slot for slot, _ in spawned] == [0, 1, 0]
    assert len({dispatch for _,dispatch in spawned}) == 1
    receipt = tmp_path / "runs" / context["target"] / f"worker-0-resume-{spawned[0][1]}.json"
    evidence = json.loads(receipt.read_bytes())
    assert evidence["reason"] == "progress_replace_contended"
    assert evidence["previous"]["processed"] == 42
