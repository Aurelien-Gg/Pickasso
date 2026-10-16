"""Real cooperative CPU-task lifecycle and durable restart recovery."""
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import pytest

from pickasso.tasks import Tasks
from pickasso.workspace import Workspace


TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
PROJECT = {"id": "a" * 32, "name": "Synthetic project"}
OTHER = {"id": "b" * 32, "name": "Other project"}


def wait_for(manager, identity, predicate=lambda state: state["status"] in TERMINAL, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = manager.status(identity)
        if predicate(record):
            return record
        time.sleep(.005)
    raise AssertionError(f"Task did not reach expected state: {manager.status(identity)}")


@pytest.fixture
def tasks(tmp_path):
    manager = Tasks(SimpleNamespace(root=tmp_path))
    yield manager
    manager.close()


def test_progress_completion_result_isolation_and_durable_status(tasks):
    entered, release = threading.Event(), threading.Event()

    def callback(context):
        context.progress(.25, "First quarter")
        entered.set()
        if not release.wait(3):
            raise RuntimeError("Test did not release callback")
        context.progress(.75, "Final pass")
        return {"project": {"labels": [{"name": "Completed"}]}, "changed": 12}

    task = tasks.submit(PROJECT, "Material calculation", callback)
    try:
        assert entered.wait(2)
        status = tasks.status(task["id"])
        assert status["status"] == "running" and status["progress"] == .25
        assert status["message"] == "First quarter" and status["started"]
        assert "result" not in tasks.list()[0]
    finally:
        release.set()
    completed = wait_for(tasks, task["id"])
    assert completed["status"] == "completed" and completed["progress"] == 1
    assert completed["finished"] and completed["elapsed_seconds"] >= 0
    result = tasks.status(task["id"], include_result=True)["result"]
    result["project"]["labels"][0]["name"] = "Caller mutation"
    assert tasks.status(task["id"], include_result=True)["result"]["project"]["labels"][0]["name"] == "Completed"
    saved = json.loads((tasks.root / (task["id"] + ".json")).read_text())
    assert saved["status"] == "completed" and "result" not in saved


def test_running_cancellation_is_cooperative_and_does_not_publish_result(tasks):
    entered = threading.Event()

    def callback(context):
        entered.set()
        for _ in range(1000):
            context.check_cancel()
            time.sleep(.002)
        raise AssertionError("Cancellation was not delivered")

    task = tasks.submit(PROJECT, "Cancellable calculation", callback)
    assert entered.wait(2)
    requested = tasks.cancel(task["id"])
    assert requested["cancel_requested"]
    status = wait_for(tasks, task["id"])
    assert status["status"] == "cancelled" and status["error"] is None
    assert "result" not in tasks.status(task["id"], include_result=True)
    assert not tasks.active(PROJECT["id"])
    assert tasks.cancel(task["id"])["status"] == "cancelled"


def test_queued_cancellation_never_calls_callback(tasks):
    entered, release, second_called = threading.Event(), threading.Event(), threading.Event()

    def first(context):
        entered.set()
        release.wait(3)
        context.check_cancel()
        return "first"

    first_task = tasks.submit(PROJECT, "First", first)
    try:
        assert entered.wait(2)
        second = tasks.submit(OTHER, "Queued", lambda context: second_called.set())
        assert second["status"] == "queued"
        assert tasks.cancel(second["id"])["cancel_requested"]
    finally:
        release.set()
    assert wait_for(tasks, first_task["id"])["status"] == "completed"
    assert wait_for(tasks, second["id"])["status"] == "cancelled"
    assert not second_called.is_set()


def test_only_one_active_task_per_project_and_new_task_after_completion(tasks):
    entered, release = threading.Event(), threading.Event()

    def callback(context):
        entered.set()
        release.wait(3)
        context.check_cancel()
        return {}

    first = tasks.submit(PROJECT, "First", callback)
    try:
        assert entered.wait(2)
        with pytest.raises(ValueError, match="already"):
            tasks.submit(PROJECT, "Conflicting", lambda context: {})
        queued = tasks.submit(OTHER, "Other", lambda context: {})
        with pytest.raises(ValueError, match="already"):
            tasks.submit(OTHER, "Also conflicting", lambda context: {})
        assert tasks.active(PROJECT["id"]) and tasks.active(OTHER["id"])
    finally:
        release.set()
    wait_for(tasks, first["id"])
    wait_for(tasks, queued["id"])
    another = tasks.submit(PROJECT, "New calculation", lambda context: {})
    assert another["id"] != first["id"]
    assert wait_for(tasks, another["id"])["status"] == "completed"


def test_callback_failure_reports_error_and_releases_project(tasks):
    def failing(context):
        context.progress(.3, "Processing")
        raise ValueError("Invalid synthetic operation")

    task = tasks.submit(PROJECT, "Failure", failing)
    failed = wait_for(tasks, task["id"])
    assert failed["status"] == "failed" and failed["error"] == "Invalid synthetic operation"
    assert failed["finished"] and not tasks.active(PROJECT["id"])
    assert "result" not in tasks.status(task["id"], include_result=True)
    with pytest.raises(ValueError, match="not found"):
        tasks.status("missing")
    with pytest.raises(ValueError, match="not found"):
        tasks.cancel("missing")


def test_startup_persistence_failure_is_terminal_not_stuck_running(tasks):
    save = tasks._save
    injected = threading.Event()

    def fail_once(record):
        if record["status"] == "running" and not injected.is_set():
            injected.set()
            raise OSError("Synthetic running-status disk failure")
        return save(record)

    called = threading.Event()
    with patch.object(tasks, "_save", side_effect=fail_once):
        task = tasks.submit(PROJECT, "Status failure", lambda context: called.set())
        failed = wait_for(tasks, task["id"])
    assert failed["status"] == "failed" and "disk failure" in failed["error"]
    assert failed["finished"] and not tasks.active(PROJECT["id"])
    assert not called.is_set()


def test_submission_persistence_failure_does_not_reserve_project(tasks):
    with patch.object(tasks, "_save", side_effect=OSError("Disk full")):
        with pytest.raises(OSError, match="Disk full"):
            tasks.submit(PROJECT, "Cannot queue", lambda context: {})
    assert tasks.list() == [] and not tasks.active(PROJECT["id"])
    task = tasks.submit(PROJECT, "Queue after recovery", lambda context: {})
    assert wait_for(tasks, task["id"])["status"] == "completed"


def test_terminal_persistence_failure_keeps_committed_result_available(tasks):
    save = tasks._save

    def failing(record):
        if record["status"] == "completed":
            raise OSError("Terminal record unavailable")
        return save(record)

    with patch.object(tasks, "_save", side_effect=failing):
        task = tasks.submit(PROJECT, "Committed operation", lambda context: {"committed": True})
        finished = wait_for(tasks, task["id"])
    assert finished["status"] == "completed" and finished["finished"]
    assert finished["persistence_error"] == "Terminal record unavailable"
    assert tasks.status(task["id"], include_result=True)["result"] == {"committed": True}
    assert not tasks.active(PROJECT["id"])


def test_result_and_terminal_record_retention_are_bounded_on_disk_and_restart(tasks):
    tasks.result_limit, tasks.record_limit = 2, 3
    completed = []
    for index in range(6):
        task = tasks.submit(PROJECT, "Recent result", lambda context, index=index: {"number": index})
        wait_for(tasks, task["id"])
        completed.append(task["id"])
    assert {record["id"] for record in tasks.list()} == set(completed[-3:])
    assert {path.stem for path in tasks.root.glob("*.json")} == set(completed[-3:])
    assert len(tasks.results) == 2
    assert tasks.status(completed[-3], include_result=True)["result_available"] is False
    assert tasks.status(completed[-1], include_result=True)["result"] == {"number": 5}
    entered, release = threading.Event(), threading.Event()

    def running(context):
        entered.set()
        release.wait(3)
        context.check_cancel()

    first = tasks.submit(PROJECT, "Active", running)
    try:
        assert entered.wait(2)
        second = tasks.submit(OTHER, "Queued", lambda context: {})
        with tasks.lock:
            tasks._prune()
        assert len(tasks.list()) == 5
        assert tasks.status(first["id"])["status"] == "running"
        assert tasks.status(second["id"])["status"] == "queued"
    finally:
        release.set()
    wait_for(tasks, first["id"])
    wait_for(tasks, second["id"])
    tasks.close()
    with patch.object(Tasks, "record_limit", 2):
        restarted = Tasks(SimpleNamespace(root=tasks.root.parent))
    try:
        assert len(restarted.list()) == 2
        assert len(list(tasks.root.glob("*.json"))) == 2
        assert restarted.results == {}
    finally:
        restarted.close()


def test_restart_interrupts_unfinished_work_and_preserves_terminal_records(tmp_path):
    root = tmp_path / "processing-tasks"
    root.mkdir()
    identities = {}
    for status in ("queued", "running", "completed", "cancelled", "failed"):
        identity = uuid.uuid4().hex
        identities[status] = identity
        record = {"id": identity, "project_id": PROJECT["id"], "project_name": PROJECT["name"],
                  "status": status, "created": "2026-01-01T00:00:00Z", "progress": .5,
                  "finished": None, "message": "Saved before restart"}
        (root / (identity + ".json")).write_text(json.dumps(record))
    (root / "corrupt.json").write_text("not valid JSON")
    manager = Tasks(SimpleNamespace(root=tmp_path))
    try:
        assert len(manager.list()) == 5
        for original, identity in identities.items():
            expected = "interrupted" if original in ("queued", "running") else original
            assert manager.status(identity)["status"] == expected
            if expected == "interrupted":
                assert manager.status(identity)["finished"]
                assert json.loads((root / (identity + ".json")).read_text())["status"] == expected
        assert not manager.active(PROJECT["id"])
        new = manager.submit(PROJECT, "After restart", lambda context: {"ok": True})
        assert wait_for(manager, new["id"])["status"] == "completed"
    finally:
        manager.close()


@pytest.mark.parametrize("bad", [None, [], "unexpected scalar", 8])
def test_restart_skips_nonobject_json_without_crashing(tmp_path, bad):
    root = tmp_path / "processing-tasks"
    root.mkdir()
    (root / "invalid.json").write_text(json.dumps(bad))
    manager = Tasks(SimpleNamespace(root=tmp_path))
    try:
        assert manager.list() == []
    finally:
        manager.close()


def test_cancellation_after_callback_commit_does_not_mislabel_completion(tasks):
    committed, return_result = threading.Event(), threading.Event()

    def callback(context):
        context.check_cancel()  # Last check before a hypothetical atomic commit.
        committed.set()
        return_result.wait(3)
        return {"committed": True}

    task = tasks.submit(PROJECT, "Atomic operation", callback)
    try:
        assert committed.wait(2)
        tasks.cancel(task["id"])
    finally:
        return_result.set()
    assert wait_for(tasks, task["id"])["status"] == "completed"


def test_workspace_close_cancels_and_joins_before_taking_workspace_lock(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    workspace.tasks = Tasks(workspace)
    entered, finish, closed = threading.Event(), threading.Event(), threading.Event()

    def callback(context):
        entered.set()
        finish.wait(3)
        with workspace.lock:
            context.check_cancel()
        return {}

    task = workspace.tasks.submit(PROJECT, "Shutdown", callback)
    assert entered.wait(2)
    closer = threading.Thread(target=lambda: (workspace.close(), closed.set()), daemon=True)
    closer.start()
    deadline = time.monotonic() + 2
    while not workspace.tasks.closed and time.monotonic() < deadline:
        time.sleep(.002)
    assert workspace.tasks.closed
    finish.set()
    assert closed.wait(2), "Workspace held its lock while joining a task that needed that lock"
    closer.join()
    assert workspace.tasks.status(task["id"])["status"] == "cancelled"
    with pytest.raises(ValueError, match="shutting down"):
        workspace.tasks.submit(PROJECT, "Too late", lambda context: {})
    workspace.close()
