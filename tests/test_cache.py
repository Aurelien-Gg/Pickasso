"""Source-only LRU, full-volume loading, shared budgets and HTTP controls."""
import json
import http.client
from http.server import ThreadingHTTPServer
import threading
import time
from unittest.mock import patch

import numpy as np
import pytest

from pickasso.cache import SourceCache, DEFAULT_BUDGET
from pickasso.server import make_handler
from pickasso.workspace import Workspace


def wait_for(cache, identity, predicate, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        status = cache.status(identity)
        if predicate(status):
            return status
        time.sleep(.003)
    raise AssertionError(f"Cache did not reach expected state: {cache.status(identity)}")


@pytest.fixture
def volume(tmp_path):
    array = np.arange(200 * 4 * 6, dtype=np.float32).reshape(200, 4, 6)
    path = tmp_path / "source.npy"
    np.save(path, array)
    return path, array


def test_lru_reuses_immutable_planes_and_enforces_frame_and_byte_limits(volume):
    path, data = volume
    with_cache = SourceCache(budget_bytes=data[0].nbytes * 2)
    try:
        with_cache.register("a", path)
        with_cache.configure("a", frames=2)
        first = with_cache.plane("a", "z", 0)
        second = with_cache.plane("a", "z", 1)
        assert first is with_cache.plane("a", "z", 0)
        assert not first.flags.writeable
        with pytest.raises(ValueError):
            first[0, 0] = 7
        with_cache.plane("a", "z", 2)
        assert first is with_cache.plane("a", "z", 0)
        assert second is not with_cache.plane("a", "z", 1)
        status = with_cache.status("a")
        assert status["frames"] == 2 and status["bytes"] == status["budget_bytes"]
        np.testing.assert_array_equal(first, data[0])
    finally:
        with_cache.close()


def test_full_load_pause_resume_reuses_retained_frames(volume):
    path, data = volume
    cache = SourceCache(budget_bytes=data.nbytes)
    try:
        cache.register("a", path)
        first = cache.plane("a", "z", 0)
        cache.load("a")
        progress = wait_for(cache, "a", lambda status: status["frames"] >= 5)
        assert progress["eta_seconds"] is not None
        paused = cache.pause("a")
        assert paused["status"] == "paused" and 5 <= paused["frames"] < 200
        time.sleep(.015)
        assert cache.status("a")["frames"] == paused["frames"]
        assert cache.plane("a", "z", 0) is first
        cache.load("a")
        ready = wait_for(cache, "a", lambda status: status["status"] == "ready")
        assert ready["frames"] == 200 and ready["bytes"] == data.nbytes
        assert ready["progress"] == 1 and ready["full_requested"]
        assert cache.plane("a", "z", 0) is first
        for axis, expected in (("x", data[:, :, 2]), ("y", data[:, 2, :])):
            result = cache.plane("a", axis, 2)
            np.testing.assert_array_equal(result, expected)
            assert not result.flags.writeable
        cleared = cache.clear("a")
        assert cleared["frames"] == 0 and cleared["reserved_bytes"] == 0
        assert cleared["status"] == "idle" and not cleared["full_requested"]
        cache.configure("a", frames=1)
        cache.plane("a", "z", 1)
        cache.plane("a", "z", 2)
        assert cache.status("a")["frames"] == 1
    finally:
        cache.close()


def test_budget_shared_between_projects_and_full_reservations(volume):
    path, data = volume
    cache = SourceCache(budget_bytes=data[0].nbytes * 3)
    try:
        cache.register("a", path)
        cache.register("b", path)
        for identity in ("a", "b"):
            cache.plane(identity, "z", 0)
            cache.plane(identity, "z", 1)
        assert cache.status("a")["frames"] == 1
        assert cache.status("b")["frames"] == 2
        assert cache.status("a")["global_bytes"] == cache.status("a")["budget_bytes"]
        with pytest.raises(ValueError, match="shared budget"):
            cache.load("a")
        assert not cache.status("a")["full_requested"]
        cache.configure("a", budget_bytes=data.nbytes)
        cache.load("a")
        wait_for(cache, "a", lambda status: status["frames"] >= 4)
        cache.pause("a")
        assert not cache.status("b")["can_load"]
        with pytest.raises(ValueError, match="shared budget"):
            cache.load("b")
        with pytest.raises(ValueError, match="reservations"):
            cache.configure("b", budget_bytes=data.nbytes - 1)
        cache.load("a")
        wait_for(cache, "a", lambda status: status["status"] == "ready")
        assert cache.status("b")["frames"] == 0
        # Browsing an unpinned project must not evict a fully loaded source.
        np.testing.assert_array_equal(cache.plane("b", "z", 10), data[10])
        assert cache.status("b")["frames"] == 0
        assert cache.status("a")["bytes"] == data.nbytes
        cache.clear("a")
        assert cache.status("b")["can_load"]
    finally:
        cache.close()


def test_bounds_orthogonal_reads_and_configuration_are_nonmutating(volume):
    path, data = volume
    cache = SourceCache()
    try:
        cache.register("a", path)
        for axis, expected in (("x", data[:, :, 2]), ("y", data[:, 2, :])):
            result = cache.plane("a", axis, 2)
            np.testing.assert_array_equal(result, expected)
            assert not result.flags.writeable
        for axis, index in (("q", 0), ("z", -1), ("z", 200), ("x", True), ("y", .5)):
            with pytest.raises(ValueError):
                cache.plane("a", axis, index)
        for options in ({"frames": 0}, {"frames": True}, {"budget_bytes": float("nan")}, {"budget_bytes": -1}):
            with pytest.raises(ValueError):
                cache.configure("a", **options)
        assert cache.status("a")["limit_frames"] == 64
        assert cache.status("a")["budget_bytes"] == DEFAULT_BUDGET
    finally:
        cache.close()


def test_subsampled_reads_copy_only_displayed_pixels_and_reuse_full_cache(volume):
    path, data = volume
    cache = SourceCache()
    try:
        cache.register("a", path)
        # A subsampled uncached frame must not trigger full-plane loading.
        with patch.object(cache, "_read_frame", side_effect=AssertionError("Copied an unsampled plane")):
            for axis, expected in (("z", data[2]), ("y", data[:, 2]), ("x", data[:, :, 2])):
                result = cache.plane("a", axis, 2, stride=3)
                np.testing.assert_array_equal(result, expected[::3, ::3])
                assert not result.flags.writeable
        assert cache.status("a")["frames"] == 0
        full = cache.plane("a", "z", 2)
        reduced = cache.plane("a", "z", 2, stride=2)
        assert np.shares_memory(full, reduced)
        cache.load("a")
        wait_for(cache, "a", lambda value: value["status"] == "ready")
        for axis, expected in (("y", data[:, 2]), ("x", data[:, :, 2])):
            np.testing.assert_array_equal(cache.plane("a", axis, 2, stride=3), expected[::3, ::3])
        for stride in (0, -1, .5, True):
            with pytest.raises(ValueError):
                cache.plane("a", "z", 0, stride=stride)
    finally:
        cache.close()


def test_remove_and_close_stop_loader_and_release_mapping(volume):
    path, data = volume
    cache = SourceCache()
    cache.register("a", path)
    cache.register("b", path)
    mapping_a = cache._sources["a"]["array"]._mmap
    mapping_b = cache._sources["b"]["array"]._mmap
    returned = cache.plane("a", "y", 2)
    cache.load("a")
    cache.load("b")
    cache.remove("a")
    assert mapping_a.closed
    with pytest.raises(KeyError):
        cache.status("a")
    cache.close()
    assert mapping_b.closed and not cache._threads and not cache._frames
    np.testing.assert_array_equal(returned, data[:, 2, :])
    cache.close()
    with pytest.raises(ValueError, match="closed"):
        cache.register("c", path)


def test_loader_error_retains_progress_and_can_resume(volume):
    path, data = volume
    cache = SourceCache()
    try:
        cache.register("a", path)
        first = cache.plane("a", "z", 0)
        read_frame = cache._read_frame

        def fail(source, index):
            if index == 3:
                raise MemoryError("Example memory pressure")
            return read_frame(source, index)

        with patch.object(cache, "_read_frame", side_effect=fail):
            cache.load("a")
            status = wait_for(cache, "a", lambda value: value["status"] == "error")
        assert status["frames"] == 3 and status["message"] == "Example memory pressure"
        assert cache.plane("a", "z", 0) is first
        cache.load("a")
        wait_for(cache, "a", lambda value: value["status"] == "ready")
        assert cache.status("a")["bytes"] == data.nbytes
    finally:
        cache.close()


def test_workspace_cache_survives_edits_and_configuration_reopens(tmp_path, volume):
    path, data = volume
    workspace = Workspace(tmp_path / "workspace")
    try:
        project = workspace.import_volume(path)
        identity = project["id"]
        first = workspace.source_plane(identity, "z", 1)
        workspace.cache_control(identity, {"action": "configure", "frames": 7, "budget_mib": 8})
        workspace.cache_control(identity, {"action": "load"})
        workspace.update(identity, {"notes": "Editing labels must not restart source loading"})
        workspace.commit_patch(identity, "z", 1, np.ones(data.shape[1:], np.uint16), "Brush")
        assert workspace.source_plane(identity, "z", 1) is first
        assert workspace.cache_status(identity)["full_requested"]
        wait_for(workspace._source_cache, identity, lambda status: status["status"] == "ready")
        assert workspace.project(identity)["revision"] == 3
        workspace.close()
        workspace = Workspace(tmp_path / "workspace")
        status = workspace.cache_status(identity)
        assert status["frames"] == 0 and status["status"] == "idle"
        assert status["limit_frames"] == 7 and status["budget_bytes"] == 8 * 1024**2
        workspace.cache_control(identity, {"action": "load"})
        workspace.remove(identity)
        assert not workspace._source_cache._sources
        with pytest.raises(KeyError):
            workspace.cache_status(identity)
        np.testing.assert_array_equal(np.load(path), data)
    finally:
        workspace.close()


def test_http_cache_configuration_is_token_protected_and_revision_independent(tmp_path, volume):
    path, _ = volume
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.import_volume(path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, token="test-token"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(body=None, token="test-token"):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        connection.request("POST" if body is not None else "GET", f"/api/projects/{project['id']}/cache",
                           body=json.dumps(body) if body is not None else None,
                           headers={"X-Pickasso-Token": token})
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    try:
        assert request()[1]["limit_frames"] == 64
        assert request({"action": "configure", "frames": 3}, token="wrong")[0] == 403
        status, result = request({"action": "configure", "frames": 3, "budget_mib": 2})
        assert status == 200 and result["limit_frames"] == 3 and result["budget_scope"] == "workspace"
        assert request({"action": "load"})[0] == 200
        assert request({"action": "pause"})[0] == 200
        assert request({"action": "clear"})[1]["frames"] == 0
        assert request({"action": "configure", "budget_mib": 0})[0] == 400
        assert request({"action": "unknown"})[0] == 400
        assert workspace.project(project["id"])["revision"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        workspace.close()
