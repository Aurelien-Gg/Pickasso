"""Real subprocess lifecycle tests with a tiny synthetic-volume worker."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pytest

from pickasso.jobs import Jobs, TERMINAL, _process_identity, validate_settings
from pickasso.workspace import Workspace


WORKER = r'''
import json, os, subprocess, sys, time
from pathlib import Path
import numpy as np
request = json.loads(Path(sys.argv[1]).read_text())
mode = sys.argv[2]
folder = Path(sys.argv[1]).parent
volume = np.load(request["source"], mmap_mode="r", allow_pickle=False)
def progress(value, message):
    path = Path(request["progress"])
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"progress":value,"message":message}))
    os.replace(temporary, path)
print("Synthetic worker started", flush=True)
progress(0.2, "Synthetic progress")
if mode == "fail":
    print("Intentional worker failure for test", flush=True)
    sys.exit(7)
if mode == "child":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    (folder / "child.pid").write_text(str(child.pid))
if mode in ("slow", "child"):
    time.sleep(30)
if mode == "missing":
    sys.exit(0)
if mode == "wrong_shape":
    np.save(request["output"], np.zeros((1, 2, 3), dtype=np.uint8))
elif mode == "bad_values":
    np.save(request["output"], np.full(volume.shape, 2, dtype=np.uint8))
else:
    result = np.zeros(volume.shape, dtype=np.uint8)
    result[:, 1, 1] = 1
    np.save(request["output"], result)
progress(1, "Synthetic result saved")
print("Synthetic worker finished", flush=True)
'''


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "source.npy"
    np.save(source, np.arange(3 * 5 * 7, dtype=np.float32).reshape(3, 5, 7))
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.import_volume(source)
    repo = tmp_path / "fake-repo"
    repo.mkdir()
    worker = tmp_path / "mock_worker.py"
    worker.write_text(WORKER)
    managers = []

    def create(mode="success"):
        manager = Jobs(workspace, worker_python=sys.executable, etsam_repo=repo)
        manager.test_mode = mode
        manager._command = lambda request: [sys.executable, "-u", str(worker), str(request), manager.test_mode]
        managers.append(manager)
        return manager

    yield workspace, project, create, repo
    for manager in managers:
        manager.close()
    workspace.close()


def wait_for(manager, identity, predicate=lambda job: job["status"] in TERMINAL, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = next(item for item in manager.list() if item["id"] == identity)
        if predicate(record):
            return record
        time.sleep(0.03)
    raise AssertionError(f"Job did not reach expected state: {record}")


def test_defaults_preserve_expected_settings_and_validate_ranges():
    result = validate_settings({}, (9, 20, 30))
    assert result["p_low"] == 2 and result["p_high"] == 98
    assert result["block"] == 64 and result["handoff"] == -0.75
    assert result["start"] == "middle" and result["direction"] == "center-out"
    assert result["first"] == 0 and result["last"] == 8
    assert result["seed_label"] is None
    assert result["repair_start"] is True and result["crop_borders"] is True


def test_seed_is_snapshotted_at_submission_and_sent_to_worker(setup):
    workspace, project, create, _ = setup
    mask = np.zeros(project['shape'], np.uint16)
    mask[1, 2, 3] = 1
    workspace.commit_mask(project['id'], mask, 'Draw seed')
    manager = create()
    job = manager.submit(project['id'], {'seed_label':1})
    workspace.commit_mask(project['id'], np.zeros_like(mask), 'Erase after submission')
    record = wait_for(manager, job['id'])
    assert record['status'] == 'completed'
    request = json.loads((manager.root / job['id'] / 'request.json').read_text())
    seed = np.load(request['seed'])
    assert seed.shape == (5,7) and seed[2,3] == 1 and seed.sum() == 1


def test_empty_or_incompatible_user_seed_is_rejected(setup):
    workspace, project, create, _ = setup
    manager = create()
    with pytest.raises(ValueError, match='empty'):
        manager.submit(project['id'], {'seed_label':1})
    with pytest.raises(ValueError, match='center-out'):
        manager.submit(project['id'], {'seed_label':1,'direction':'forward'})
    with pytest.raises(ValueError, match='does not exist'):
        manager.submit(project['id'], {'seed_label':999})


@pytest.mark.parametrize("settings", [
    {"block": 1}, {"block": 513}, {"block": 2.5}, {"handoff": -11},
    {"p_low": 99, "p_high": 98}, {"p_high": float("nan")},
    {"first": 4, "last": 2}, {"last": 3}, {"start": 3},
    {"direction": "unknown"}, {"repair_start": "true"}, {"seed": "not_supported"},
])
def test_invalid_settings_do_not_queue_a_job(setup, settings):
    workspace, project, create, _ = setup
    manager = create()
    with pytest.raises(ValueError):
        manager.submit(project["id"], settings)
    assert manager.list() == []


def test_capabilities_report_paths_without_claiming_gpu_readiness(setup, tmp_path):
    workspace, _, create, _ = setup
    manager = create()
    result = manager.capabilities()
    assert result["etsam"] is True
    assert "when it starts" in result["message"]
    manager.worker_python = tmp_path / "absent-python"
    manager.repo = tmp_path / "absent-repo"
    result = manager.capabilities()
    assert result["etsam"] is False
    assert "worker Python" in result["message"] and "source checkout" in result["message"]


def test_real_subprocess_completes_without_mutating_labels_or_source(setup):
    workspace, project, create, _ = setup
    manager = create()
    before = np.array(workspace.volume(project["id"]), copy=True)
    job = manager.submit(project["id"], {})
    completed = wait_for(manager, job["id"])
    assert completed["status"] == "completed" and completed["progress"] == 1
    assert completed["applied"] is False and completed["result_pending"] is True
    assert "Synthetic worker finished" in completed["log_tail"]
    assert not workspace.mask(project["id"]).any()
    np.testing.assert_array_equal(workspace.volume(project["id"]), before)
    saved = json.loads((manager.root / job["id"] / "job.json").read_text())
    request = json.loads((manager.root / job["id"] / "request.json").read_text())
    assert saved["status"] == "completed"
    assert Path(request["source"]).name == "volume.npy"
    assert request["parent_pid"] == os.getpid()


def test_apply_merges_into_latest_labels_protects_locks_and_is_undoable(setup):
    workspace, project, create, _ = setup
    manager = create()
    labels = project["labels"] + [{"id": 2, "name": "Locked", "color": "#00ff00", "visible": True, "locked": True}]
    workspace.update(project["id"], {"labels": labels})
    job = manager.submit(project["id"], {})
    wait_for(manager, job["id"])
    mask = np.array(workspace.mask(project["id"]), copy=True)
    mask[1, 1, 1] = 2
    mask[2, 3, 4] = 1  # A manual edit made after submission must survive merging.
    workspace.commit_mask(project["id"], mask, "Manual edit after submission")
    result = manager.apply(job["id"], 1)
    assert result["can_undo"] is True
    applied = workspace.mask(project["id"])
    assert applied[0, 1, 1] == 1 and applied[2, 1, 1] == 1
    assert applied[1, 1, 1] == 2 and applied[2, 3, 4] == 1
    assert manager.list()[0]["applied"] is True
    assert not manager.list()[0]["result_pending"]
    workspace.undo(project["id"])
    np.testing.assert_array_equal(workspace.mask(project["id"]), mask)
    with pytest.raises(ValueError, match="already"):
        manager.apply(job["id"], 1)


def test_apply_rejects_locked_target_and_missing_label(setup):
    workspace, project, create, _ = setup
    manager = create()
    job = manager.submit(project["id"], {})
    wait_for(manager, job["id"])
    labels = project["labels"]
    labels[0]["locked"] = True
    workspace.update(project["id"], {"labels": labels})
    with pytest.raises(ValueError, match="Unlock"):
        manager.apply(job["id"], 1)
    with pytest.raises(ValueError, match="existing label"):
        manager.apply(job["id"], 999)
    assert not workspace.mask(project["id"]).any()


def test_saved_score_preview_and_threshold_application_are_consistent(setup):
    import io
    from PIL import Image

    workspace, project, create, _ = setup
    manager = create()
    job = manager.submit(project["id"], {})
    wait_for(manager, job["id"])
    scores = np.full(project['shape'], -1e6, np.float32)
    scores[:, 2, 2:5] = [-0.5, 0.25, 0.75]
    np.save(manager.root / job['id'] / 'scores.npy', scores)
    assert manager.list()[0]['scores_available']
    for axis, index in [('z', 1), ('y', 2), ('x', 3)]:
        image = np.array(Image.open(io.BytesIO(manager.preview(job['id'], {
            'axis': axis, 'index': index, 'threshold': 0.2, 'label_id': 1,
        }))))
        from pickasso.processing import plane
        np.testing.assert_array_equal(image[..., 3] > 0, plane(scores > 0.2, axis, index))
    assert not workspace.mask(project['id']).any()
    manager.apply(job['id'], 1, threshold=0.2)
    np.testing.assert_array_equal(workspace.mask(project['id']) == 1, scores > 0.2)
    assert manager.list()[0]['applied_threshold'] == 0.2
    previous = np.array(workspace.mask(project['id']))
    manager.apply(job['id'], 1, threshold=0.5, replace=True)
    np.testing.assert_array_equal(workspace.mask(project['id']) == 1, scores > 0.5)
    workspace.undo(project['id'])
    np.testing.assert_array_equal(workspace.mask(project['id']), previous)
    workspace.undo(project['id'])
    assert not workspace.mask(project['id']).any()


def test_saved_score_preview_rejects_invalid_values_and_missing_artifact(setup):
    workspace, project, create, _ = setup
    manager = create()
    job = manager.submit(project['id'], {})
    wait_for(manager, job['id'])
    with pytest.raises(ValueError, match='no saved scores'):
        manager.preview(job['id'], {'threshold': 0})
    with pytest.raises(ValueError, match='finite'):
        manager.apply(job['id'], 1, threshold=float('nan'))
    assert not workspace.mask(project['id']).any()


def test_failure_exposes_log_tail_and_retry_creates_new_record(setup):
    _, project, create, _ = setup
    manager = create("fail")
    first = manager.submit(project["id"], {"block": 32})
    failed = wait_for(manager, first["id"])
    assert failed["status"] == "failed"
    assert "code 7" in failed["error"] and "Intentional worker failure" in failed["error"]
    manager.test_mode = "success"
    second = manager.retry(first["id"])
    completed = wait_for(manager, second["id"])
    assert completed["status"] == "completed" and second["id"] != first["id"]
    assert completed["retry_of"] == first["id"] and completed["settings"]["block"] == 32


@pytest.mark.parametrize("mode,reason", [
    ("missing", "without a valid result"), ("wrong_shape", "matching the source shape"),
    ("bad_values", "non-binary"),
])
def test_invalid_worker_artifacts_never_become_applicable(setup, mode, reason):
    _, project, create, _ = setup
    manager = create(mode)
    job = manager.submit(project["id"], {})
    failed = wait_for(manager, job["id"])
    assert failed["status"] == "failed" and reason in failed["error"]
    with pytest.raises(ValueError, match="successfully completed"):
        manager.apply(job["id"], 1)


def test_queue_runs_sequentially_and_cancels_queued_work(setup):
    _, project, create, _ = setup
    manager = create("slow")
    first = manager.submit(project["id"], {})
    wait_for(manager, first["id"], lambda item: item["progress"] == 0.2)
    second = manager.submit(project["id"], {})
    assert next(item for item in manager.list() if item["id"] == second["id"])["status"] == "queued"
    assert not (manager.root / second["id"] / "worker.log").exists()
    cancelled = manager.cancel(second["id"])
    assert cancelled["status"] == "cancelled"
    manager.cancel(first["id"])
    assert wait_for(manager, first["id"])["status"] == "cancelled"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group verification")
def test_running_cancellation_stops_the_process_group(setup):
    _, project, create, _ = setup
    manager = create("child")
    job = manager.submit(project["id"], {})
    child_file = manager.root / job["id"] / "child.pid"
    wait_for(manager, job["id"], lambda item: child_file.exists())
    child_pid = int(child_file.read_text())
    manager.cancel(job["id"])
    assert wait_for(manager, job["id"])["status"] == "cancelled"
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            state = Path(f"/proc/{child_pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            if state == "Z":  # Reaped by init asynchronously; no longer executing.
                break
        except FileNotFoundError:
            break
        time.sleep(0.03)
    else:
        raise AssertionError("Worker child survived cancellation")


def test_close_interrupts_running_and_queued_jobs_and_persists(setup):
    _, project, create, _ = setup
    manager = create("slow")
    first = manager.submit(project["id"], {})
    wait_for(manager, first["id"], lambda item: item["progress"] == 0.2)
    second = manager.submit(project["id"], {})
    manager.close()
    assert {item["status"] for item in manager.list()} == {"interrupted"}
    replacement = create()
    assert len(replacement.list()) == 2
    assert {item["status"] for item in replacement.list()} == {"interrupted"}
    retried = replacement.retry(second["id"])
    assert wait_for(replacement, retried["id"])["status"] == "completed"


def test_restart_marks_stale_running_records_interrupted_without_killing_reused_pid(setup):
    _, project, create, _ = setup
    manager = create()
    job = manager.submit(project["id"], {})
    wait_for(manager, job["id"])
    manager.close()
    path = manager.root / job["id"] / "job.json"
    record = json.loads(path.read_text())
    record.update(status="running", pid=os.getpid(), process_identity="stale-identity")
    path.write_text(json.dumps(record))
    replacement = create()
    restored = replacement.list()[0]
    assert restored["status"] == "interrupted"
    assert "restarted" in restored["message"]


def test_missing_worker_executable_fails_job_without_stranding_the_queue(setup, tmp_path):
    _, project, create, _ = setup
    manager = create()
    original = manager._command
    manager._command = lambda request: [str(tmp_path / "missing-executable"), str(request)]
    job = manager.submit(project["id"], {})
    assert wait_for(manager, job["id"])["status"] == "failed"
    manager._command = original
    retry = manager.retry(job["id"])
    assert wait_for(manager, retry["id"])["status"] == "completed"


def test_process_identity_is_stable_for_a_living_process():
    if sys.platform.startswith("linux") or os.name == "nt":
        identity = _process_identity(os.getpid())
        assert identity and _process_identity(os.getpid()) == identity
