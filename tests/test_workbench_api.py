"""HTTP acceptance for selections, material objects, and bounded inspection."""
import base64
import http.client
import io
import json
import os
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import mrcfile
import numpy as np
from PIL import Image
import pytest
import tifffile

from pickasso.server import make_handler
from pickasso.workspace import Workspace


@pytest.fixture
def workbench(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    # A completed-result stub verifies the server's concurrency boundary
    # without loading an inference runtime or starting an external worker.
    jobs = SimpleNamespace(records=[], applied=[])
    jobs.list = lambda: jobs.records

    def apply(identity, label_id, threshold=None, replace=False):
        jobs.applied.append(identity)
        project_id = next(item["project_id"] for item in jobs.records if item["id"] == identity)
        return workspace.project(project_id)

    jobs.apply = apply
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, jobs, token="workbench-token"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, data=None, *, raw=None, token="workbench-token", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=8)
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        connection.request("POST" if payload is not None else "GET", path, body=payload,
                           headers={"X-Pickasso-Token": token, **(headers or {})})
        try:
            response = connection.getresponse()
            content, info = response.read(), dict(response.getheaders())
            if info.get("Content-Type") == "application/json":
                content = json.loads(content)
            return response.status, content, info
        finally:
            connection.close()

    request.base_url = f"http://127.0.0.1:{server.server_port}"

    source = np.indices((7, 9, 11))
    source = (100 * source[0] + 10 * source[1] + source[2]).astype(np.float32)
    status, project, _ = request("/api/upload?name=coordinates.npy", raw=npy(source))
    assert status == 200, project
    labels = [{"id": 1, "name": "Primary", "color": "#123456", "visible": True, "locked": False},
              {"id": 2, "name": "Reference", "color": "#f08020", "visible": True, "locked": False},
              {"id": 3, "name": "Spare", "color": "#22aabb", "visible": True, "locked": False}]
    assert request(f'/api/projects/{project["id"]}/update', {"labels": labels, "voxel_size": [2, 3, 5]})[0] == 200
    try:
        yield request, workspace, project["id"], source, jobs
    finally:
        server.shutdown()
        server.server_close()
        workspace.close()
        thread.join()


def npy(array):
    stream = io.BytesIO()
    np.save(stream, array)
    return stream.getvalue()


def get_ok(request, path, data=None, **kwargs):
    status, response, _ = request(path, data, **kwargs)
    assert status == 200, response
    return response


def png(data):
    with Image.open(io.BytesIO(data)) as image:
        return np.asarray(image).copy()


def seeded(workbench):
    request, _, identity, source, _ = workbench
    labels = np.zeros(source.shape, np.uint16)
    labels[1:3, 2:5, 3:6] = 1
    labels[5, 7, 9] = 1
    labels[3:5, 1:3, 1:3] = 2
    get_ok(request, f"/api/upload?name=labels.npy&mask_for={identity}", raw=npy(labels))
    return labels


def task_result(request, identity):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        result = get_ok(request, f"/api/tasks/{identity}?result=1")
        if result["status"] in {"completed", "cancelled", "failed", "interrupted"}:
            return result
        time.sleep(.005)
    raise AssertionError(f"Processing task did not finish: {result}")


@pytest.mark.parametrize("axis,index,point,shape", [("z", 2, [4, 3], (9, 11)),
                                                    ("y", 3, [4, 2], (7, 11)),
                                                    ("x", 4, [3, 2], (7, 9))])
def test_direct_selection_status_overlay_and_revision_are_independent(workbench, axis, index, point, shape):
    request, workspace, identity, source, _ = workbench
    base = f"/api/projects/{identity}"
    before = get_ok(request, base)
    selection = get_ok(request, base + "/selection", {"kind": "brush", "axis": axis, "index": index,
                                                      "points": [point], "radius": .5})
    status = get_ok(request, base + f"/selection?axis={axis}&index={index}")
    assert status == selection
    assert status["count"] == status["in_plane_count"] == 1
    assert status["bounds"] == [[4, 3, 2], [4, 3, 2]] and status["revision"] == 1
    rgba = png(get_ok(request, base + f"/selection-overlay?axis={axis}&index={index}"))
    assert rgba.shape == (*shape, 4)
    assert np.count_nonzero(rgba[..., 3]) == 1 and rgba[point[1], point[0], 3] > 0
    assert get_ok(request, base)["revision"] == before["revision"]
    assert not workspace.mask(identity).any()
    np.testing.assert_array_equal(workspace.volume(identity), source)
    undone = get_ok(request, base + "/selection/edit", {"kind": "undo", "axis": axis, "index": index})
    assert undone["count"] == 0 and undone["can_redo"]


def test_async_refinement_apply_polling_and_label_undo(workbench):
    request, workspace, identity, _, _ = workbench
    base = f"/api/projects/{identity}"
    get_ok(request, base + "/selection", {"kind": "brush", "index": 3, "points": [[4, 4]], "radius": .5})
    before = get_ok(request, base)
    status, queued, _ = request(base + "/selection/tasks", {"action": "refine", "data": {
        "operation": "dilate", "scope": "volume", "iterations": 1, "connectivity": 6}})
    assert status == 202, queued
    completed = task_result(request, queued["id"])
    assert completed["status"] == "completed" and completed["result"]["count"] == 7
    assert completed["progress"] == 1 and completed["elapsed_seconds"] >= 0 and completed["finished"]
    assert all("result" not in record for record in get_ok(request, "/api/tasks"))
    assert get_ok(request, base)["revision"] == before["revision"] and not workspace.mask(identity).any()
    selection = get_ok(request, base + "/selection?axis=z&index=3")
    assignment = {"label_id": 1, "mode": "add", "scope": "volume", "expected_revision": before["revision"],
                  "selection_revision": selection["revision"]}
    assert request(base + "/selection/apply", {**assignment, "selection_revision": 0})[0] == 400
    status, queued, _ = request(base + "/selection/tasks", {"action": "apply", "data": assignment})
    assert status == 202, queued
    applied = task_result(request, queued["id"])
    assert applied["status"] == "completed", applied
    assert applied["result"]["revision"] == before["revision"] + 1
    assert np.count_nonzero(workspace.mask(identity) == 1) == 7
    assert get_ok(request, base + "/selection")["revision"] == selection["revision"]
    assert get_ok(request, base + "/undo", {})["can_redo"]
    assert not workspace.mask(identity).any()


def test_running_task_guards_every_label_import_and_result_path_then_cancels(workbench, monkeypatch):
    request, workspace, identity, source, jobs = workbench
    base = f"/api/projects/{identity}"
    selection = get_ok(request, base + "/selection", {"kind": "brush", "index": 3, "points": [[4, 4]], "radius": .5})
    before = get_ok(request, base)
    entered, release = threading.Event(), threading.Event()
    original = workspace.selections._refine_array

    def pause(*args, **kwargs):
        context = kwargs.get("task") or args[-1]
        context.progress(.4, "Paused at refinement boundary")
        entered.set()
        while not release.wait(.01):
            context.check_cancel()
        context.check_cancel()
        return original(*args, **kwargs)

    monkeypatch.setattr(workspace.selections, "_refine_array", pause)
    jobs.records = [{"id": "saved-result", "project_id": identity, "status": "completed"}]
    status, queued, _ = request(base + "/selection/tasks", {"action": "refine", "data": {"operation": "dilate", "scope": "volume"}})
    assert status == 202, queued
    try:
        assert entered.wait(3)
        running = get_ok(request, f'/api/tasks/{queued["id"]}')
        assert running["status"] == "running" and running["progress"] == .4
        for route, body in [(base + "/update", {"notes": "conflicting edit"}),
                            (base + "/selection", {"kind": "clear"}),
                            (base + "/edit", {"kind": "brush", "points": [[1, 1]], "radius": 1, "label_id": 1}),
                            (base + "/materials/clear", {"label_id": 1}),
                            (base + "/snapshots", {"name": "During processing"}),
                            (base + "/selection/tasks", {"action": "refine", "data": {"operation": "dilate"}}),
                            (base + "/import-mask", {"path": "not-read.npy"}),
                            ("/api/jobs/saved-result/apply", {"label_id": 1})]:
            status, error, _ = request(route, body)
            assert status == 400 and "processing task" in error["error"], (route, status, error)
        status, error, _ = request(f"/api/upload?name=mask.npy&mask_for={identity}", raw=npy(np.zeros(source.shape, np.uint16)))
        assert status == 400 and "processing task" in error["error"]
        assert not list((workspace.root / "uploads").iterdir()) and not jobs.applied
        assert get_ok(request, base + "/selection")["count"] == 1
        assert png(get_ok(request, base + "/image?axis=z&index=3")).shape == source.shape[1:]
        get_ok(request, base + "/cache", {"action": "configure", "frames": 2})
        get_ok(request, base + "/export", {"format": "npy"})
        assert request(f'/api/tasks/{queued["id"]}/cancel', {}, token="wrong")[0] == 403
        assert get_ok(request, f'/api/tasks/{queued["id"]}/cancel', {})["cancel_requested"]
        assert task_result(request, queued["id"])["status"] == "cancelled"
    finally:
        release.set()
    assert get_ok(request, base)["revision"] == before["revision"]
    assert get_ok(request, base + "/selection")["revision"] == selection["revision"]
    assert not workspace.mask(identity).any()
    assert not list(workspace.root.glob(".processing-*"))
    assert get_ok(request, "/api/jobs/saved-result/apply", {"label_id": 1})["id"] == identity
    assert jobs.applied == ["saved-result"]


def test_failed_background_operation_is_reported_and_leaves_selection_intact(workbench):
    request, workspace, identity, _, _ = workbench
    base = f"/api/projects/{identity}"
    before = get_ok(request, base + "/selection", {"kind": "all", "index": 2})
    status, queued, _ = request(base + "/selection/tasks", {"action": "refine", "data": {"operation": "invalid", "scope": "volume"}})
    assert status == 202
    result = task_result(request, queued["id"])
    assert result["status"] == "failed" and "Unknown selection refinement" in result["error"]
    assert not result["result_available"] and result["finished"]
    assert get_ok(request, base + "/selection")["revision"] == before["revision"]
    assert not workspace.mask(identity).any()
    assert request(base + "/selection/tasks", {"action": "unknown"})[0] == 400
    assert request(base + "/selection/tasks", {"data": []})[0] == 400
    assert request(base + "/selection/tasks", {"data": {"kind": 7}})[0] == 400


def test_frozen_overlay_mesh_statistics_probe_and_mapping_cleanup(workbench, monkeypatch):
    request, workspace, identity, source, _ = workbench
    original = seeded(workbench)
    base = f"/api/projects/{identity}"
    old_overlay = get_ok(request, base + "/overlay?axis=z&index=1")
    old_mesh = get_ok(request, base + "/mesh")
    old_stats = get_ok(request, base + "/statistics")
    old_volume = get_ok(request, base + "/volume?max_size=8")
    snapshot = get_ok(request, base + "/snapshots", {"name": "Frozen labels"})
    assert get_ok(request, base + "/snapshots") == [snapshot]
    project = get_ok(request, base)
    project["labels"][0].update(name="Working material", color="#ffeedd")
    get_ok(request, base + "/update", {"labels": project["labels"], "voxel_size": [9, 8, 7]})
    get_ok(request, base + "/materials/clear", {"label_id": 1})
    before = get_ok(request, base)
    mappings = []
    open_mask = workspace.snapshot_mask

    def tracked(*args):
        array = open_mask(*args)
        mappings.append((array._mmap, array.flags.writeable))
        return array

    monkeypatch.setattr(workspace, "snapshot_mask", tracked)
    sid = snapshot["id"]
    assert get_ok(request, base + f"/overlay?axis=z&index=1&snapshot_id={sid}") == old_overlay
    assert get_ok(request, base + f"/mesh?snapshot_id={sid}") == old_mesh
    assert get_ok(request, base + f"/statistics?snapshot_id={sid}") == old_stats
    assert get_ok(request, base + f"/volume?max_size=8&snapshot_id={sid}") == old_volume
    assert get_ok(request, base + "/volume?max_size=8")["spacingXYZ"] != old_volume["spacingXYZ"]
    frozen = get_ok(request, base + f"/probe?x=4&y=3&z=2&snapshot_id={sid}")
    working = get_ok(request, base + "/probe?x=4&y=3&z=2")
    assert frozen == {"voxel": [4, 3, 2], "physical_nm": [8, 9, 10], "intensity": float(source[2, 3, 4]),
                      "label_id": 1, "label_name": "Primary"}
    assert working["physical_nm"] == [36, 24, 14] and working["label_id"] == 0
    assert not png(get_ok(request, base + "/overlay?axis=z&index=1"))[..., 3].any()
    assert get_ok(request, base + "/statistics")["labels"][0]["count"] == 0
    assert request(base + f"/overlay?axis=z&index=999&snapshot_id={sid}")[0] == 400
    assert len(mappings) == 6 and all(mapping.closed and not writable for mapping, writable in mappings)
    assert get_ok(request, base)["revision"] == before["revision"]
    assert get_ok(request, base + "/snapshots")[0]["labels"] == snapshot["labels"]
    np.testing.assert_array_equal(workspace.volume(identity), source)
    assert np.count_nonzero(original == 1) == 19


def test_snapshot_downloads_preserve_frozen_labels_geometry_and_portable_data(workbench, tmp_path):
    request, _, identity, _, _ = workbench
    original = seeded(workbench)
    base = f"/api/projects/{identity}"
    snapshot = get_ok(request, base + "/snapshots", {"name": "Export reference"})
    get_ok(request, base + "/materials/clear", {"label_id": 1})
    get_ok(request, base + "/update", {"voxel_size": [9, 8, 7]})
    outputs = {}
    for format in ("npy", "json", "mrc", "tiff", "project"):
        exported = get_ok(request, base + "/export", {"format": format, "options": {"snapshot_id": snapshot["id"]}})
        status, content, headers = request(exported["url"])
        assert status == 200 and "attachment" in headers["Content-Disposition"]
        outputs[format] = content
    np.testing.assert_array_equal(np.load(io.BytesIO(outputs["npy"])), original)
    # application/json downloads are decoded by the HTTP fixture.
    metadata = outputs["json"]
    assert metadata["labels"] == snapshot["labels"] and metadata["voxel_size"] == [2, 3, 5]
    assert metadata["name"] == "Export reference"
    path = tmp_path / "frozen.mrc"
    path.write_bytes(outputs["mrc"])
    with mrcfile.open(path) as file:
        np.testing.assert_array_equal(file.data, original)
        assert [float(file.voxel_size[axis]) for axis in "xyz"] == [20, 30, 50]
    with tifffile.TiffFile(io.BytesIO(outputs["tiff"])) as file:
        np.testing.assert_array_equal(file.asarray(), original)
        assert 'PhysicalSizeZ="5.0"' in file.ome_metadata
    with zipfile.ZipFile(io.BytesIO(outputs["project"])) as archive:
        np.testing.assert_array_equal(np.load(io.BytesIO(archive.read("mask.npy"))), original)
        assert json.loads(archive.read("metadata.json"))["labels"] == snapshot["labels"]
    status, error, _ = request(base + "/export", {"format": "csv", "options": {"snapshot_id": snapshot["id"]}})
    assert status == 400 and "current picks" in error["error"]


def test_snapshot_restore_is_undoable_keeps_current_annotations_and_remove_is_explicit(workbench):
    request, workspace, identity, _, _ = workbench
    original = seeded(workbench)
    base = f"/api/projects/{identity}"
    snapshot = get_ok(request, base + "/snapshots", {"name": "Keep"})
    get_ok(request, base + "/materials/clear", {"label_id": 1})
    project = get_ok(request, base)
    extra = {"id": 4, "name": "New pick class", "color": "#abcdef", "visible": True, "locked": False}
    picks = [{"id": "kept-pick", "x": 4, "y": 3, "z": 2, "class_id": 4}]
    measurements = [{"name": "Kept measurement", "points": [[1, 2, 3], [4, 5, 6]]}]
    get_ok(request, base + "/update", {"labels": project["labels"] + [extra], "picks": picks,
                                      "measurements": measurements, "voxel_size": [9, 8, 7]})
    status, error, _ = request(base + "/snapshots/restore", {"snapshot_id": snapshot["id"]})
    assert status == 400 and "Reclassify" in error["error"]
    picks[0]["class_id"] = 1
    updated = get_ok(request, base + "/update", {"picks": picks})
    before_mask = np.array(workspace.mask(identity))
    restored = get_ok(request, base + "/snapshots/restore", {"snapshot_id": snapshot["id"]})
    assert restored["labels"] == snapshot["labels"] and restored["voxel_size"] == [9, 8, 7]
    assert restored["picks"] == updated["picks"] and restored["measurements"] == measurements
    np.testing.assert_array_equal(workspace.mask(identity), original)
    undone = get_ok(request, base + "/undo", {})
    assert undone["labels"] == updated["labels"]
    np.testing.assert_array_equal(workspace.mask(identity), before_mask)
    assert get_ok(request, base + "/snapshots") == [snapshot]
    assert get_ok(request, base + "/snapshots/remove", {"snapshot_id": snapshot["id"]}) == {"ok": True}
    assert get_ok(request, base + "/snapshots") == []
    assert request(base + f'/mesh?snapshot_id={snapshot["id"]}')[0] == 400


def test_independent_per_view_visibility_is_reflected_in_pixels_and_meshes(workbench):
    request, _, identity, _, _ = workbench
    seeded(workbench)
    base = f"/api/projects/{identity}"
    project = get_ok(request, base)
    project["labels"][0].update(visible2d=False, visible3d=True, opacity3d=.123456789)
    changed = get_ok(request, base + "/update", {"labels": project["labels"]})
    assert changed["labels"][0]["visible"] is False and changed["labels"][0]["visible3d"] is True
    assert not png(get_ok(request, base + "/overlay?axis=z&index=1"))[..., 3].any()
    assert 1 in {mesh["label_id"] for mesh in get_ok(request, base + "/mesh")["meshes"]}
    changed["labels"][0].update(visible2d=True, visible3d=False)
    get_ok(request, base + "/update", {"labels": changed["labels"]})
    rgba = png(get_ok(request, base + "/overlay?axis=z&index=1"))
    assert np.count_nonzero(rgba[..., 3]) == 9
    assert rgba[3, 4].tolist() == [0x12, 0x34, 0x56, 255]
    assert 1 not in {mesh["label_id"] for mesh in get_ok(request, base + "/mesh")["meshes"]}
    assert get_ok(request, base)["labels"][0]["opacity3d"] == .123456789


def test_volume_preview_is_bounded_quantized_and_keeps_physical_extent(workbench):
    request, workspace, identity, source, _ = workbench
    base = f"/api/projects/{identity}"
    before = get_ok(request, base)["revision"]
    volume = get_ok(request, base + "/volume?max_size=8")
    assert volume["dtype"] == "uint8" and volume["order"] == "ZYX" and volume["sampled"]
    assert max(volume["shapeZYX"]) == 8 and volume["bytes"] <= 8**3
    actual = np.frombuffer(base64.b64decode(volume["data"]), np.uint8).reshape(volume["shapeZYX"])
    indices = [np.floor((np.arange(m) + .5) * n / m).astype(int) for n, m in zip(source.shape, volume["shapeZYX"])]
    samples = source[np.ix_(*indices)].astype(np.float64)
    expected = np.rint((samples - samples.min()) / (samples.max() - samples.min()) * 255).astype(np.uint8)
    np.testing.assert_array_equal(actual, expected)
    spacing = np.array(volume["spacingXYZ"])
    np.testing.assert_allclose(spacing * volume["shapeZYX"][::-1], np.array([2, 3, 5]) * source.shape[::-1])
    np.testing.assert_allclose(np.array(volume["origin"]) - spacing / 2, -np.array([2, 3, 5]) / 2)
    assert get_ok(request, base)["revision"] == before
    assert get_ok(request, base + "/cache")["bytes"] == 0
    np.testing.assert_array_equal(workspace.volume(identity), source)


def test_component_paging_filtering_and_frozen_geometry_are_consistent(workbench):
    request, workspace, identity, _, _ = workbench
    original = seeded(workbench)
    base = f"/api/projects/{identity}"
    snapshot = get_ok(request, base + "/snapshots", {"name": "Components"})
    all_rows = get_ok(request, base + "/components?limit=10")
    assert all_rows["total"] == 3 and [row["count"] for row in all_rows["components"]] == [18, 8, 1]
    page = get_ok(request, base + "/components?limit=1&offset=1")
    assert page["components"] == all_rows["components"][1:2] and page["total"] == 3
    row = page["components"][0]
    assert row["label_name"] == "Reference" and row["physical_volume_nm3"] == 240
    x, y, z = row["positionXYZ"]
    assert original[z, y, x] == row["label_id"]
    assert get_ok(request, base + "/components?query=REFERENCE")["total"] == 1
    filtered = get_ok(request, base + "/components?label_id=1&min_size=2")
    assert filtered["total"] == 1 and filtered["unfiltered_total"] == 2
    assert get_ok(request, base + "/components?offset=100")["components"] == []
    get_ok(request, base + "/materials/clear", {"label_id": 1})
    get_ok(request, base + "/update", {"voxel_size": [9, 8, 7]})
    frozen = get_ok(request, base + f'/components?limit=1&offset=1&snapshot_id={snapshot["id"]}')
    assert frozen["components"] == page["components"] and frozen["total"] == 3
    assert get_ok(request, base + "/components")["total"] == 1
    assert not list(workspace.root.glob(".component-index-*")) and not list(workspace.root.glob(".processing-*"))


@pytest.mark.parametrize("frozen", [False, True])
def test_components_release_render_lock_and_keep_owned_revision_when_data_changes(workbench, monkeypatch, frozen):
    from pickasso import components as module

    request, workspace, identity, _, _ = workbench
    seeded(workbench)
    base = f"/api/projects/{identity}"
    revision = get_ok(request, base)["revision"]
    snapshot = get_ok(request, base + "/snapshots", {"name": "Concurrent reference"}) if frozen else None
    original = module._maps
    entered, release = threading.Event(), threading.Event()

    @contextmanager
    def pause(*args, **kwargs):
        entered.set()
        if not release.wait(5):
            raise RuntimeError("Component test did not release calculation")
        with original(*args, **kwargs) as values:
            yield values

    monkeypatch.setattr(module, "_maps", pause)
    url = base + "/components" + ("?snapshot_id=" + snapshot["id"] if snapshot else "")
    with ThreadPoolExecutor(max_workers=2) as executor:
        computation = executor.submit(request, url)
        try:
            assert entered.wait(3)
            render = executor.submit(request, base + "/image?axis=z&index=2")
            status, image, _ = render.result(timeout=2)
            assert status == 200 and png(image).shape == (9, 11)
            if frozen:
                # The original snapshot mapping must already be closed, which
                # also permits deletion on Windows while its private copy runs.
                changed = executor.submit(request, base + "/snapshots/remove", {"snapshot_id": snapshot["id"]})
            else:
                changed = executor.submit(request, base + "/materials/clear", {"label_id": 1})
            assert changed.result(timeout=2)[0] == 200
        finally:
            release.set()
        status, result, _ = computation.result(timeout=5)
    assert status == 200, result
    assert result["revision"] == revision and result["total"] == 3
    assert [record["count"] for record in result["components"]] == [18, 8, 1]
    if frozen:
        assert result["snapshot_id"] == snapshot["id"]
    else:
        assert not (workspace.mask(identity) == 1).any()
    assert not list(workspace.root.glob(".processing-*"))
    assert not list(workspace.root.glob(".component-index-*"))


@pytest.mark.parametrize("suffix", ["selection?axis=no", "selection?index=1.5", "selection-overlay?max_size=0",
                                   "probe?x=0&y=0&z=9", "probe?x=1.5&y=0&z=0", "volume?max_size=193",
                                   "components?limit=501", "components?offset=-1", "components?connectivity=4",
                                   "mesh?snapshot_id=missing"])
def test_new_read_endpoints_reject_invalid_parameters(workbench, suffix):
    request, _, identity, _, _ = workbench
    status, error, _ = request(f"/api/projects/{identity}/{suffix}")
    assert status == 400 and error["error"]


def test_new_mutation_routes_require_token_before_any_state_change(workbench):
    request, workspace, identity, _, _ = workbench
    base = f"/api/projects/{identity}"
    before = get_ok(request, base)
    for route in ("selection", "selection/edit", "selection/refine", "selection/apply", "selection/tasks",
                  "snapshots", "snapshots/restore", "snapshots/remove", "materials/merge", "materials/clear"):
        assert request(base + "/" + route, {}, token="wrong")[0] == 403
    assert request("/api/tasks/missing/cancel", {}, token="wrong")[0] == 403
    assert request(base + "/volume", headers={"Host": "external.example"})[0] == 403
    assert get_ok(request, base)["revision"] == before["revision"]
    assert not workspace.mask(identity).any() and get_ok(request, base + "/snapshots") == []


def test_unknown_extra_path_segments_never_alias_mutating_routes(workbench):
    request, _, identity, _, _ = workbench
    base = f"/api/projects/{identity}"
    before = get_ok(request, base)
    assert request(base + "/update/unrecognized", {"notes": "must not commit"})[0] == 404
    assert request(base + "/snapshots/save/unrecognized", {"name": "must not save"})[0] == 404
    assert request(base + "/selection/edit/unrecognized", {"kind": "all"})[0] == 404
    assert request(base + "/overlay/unrecognized")[0] == 404
    assert get_ok(request, base)["revision"] == before["revision"]
    assert get_ok(request, base + "/snapshots") == []


@pytest.mark.skipif(os.environ.get("PICKASSO_BROWSER_TESTS") != "1", reason="Opt-in real browser cache regression")
def test_browser_display_cache_keeps_snapshot_overlays_distinct(workbench):
    from playwright.sync_api import sync_playwright

    request, _, identity, _, _ = workbench
    seeded(workbench)
    base = f"/api/projects/{identity}"
    snapshot = get_ok(request, base + "/snapshots", {"name": "Cached reference"})
    current = get_ok(request, base + "/materials/clear", {"label_id": 1})
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.goto(request.base_url + "/api/health")
            result = page.evaluate("""async ({base, revision, snapshot}) => {
                const {DisplayCache} = await import('/memory.js');
                const cache = new DisplayCache();
                const working = `${base}/overlay?axis=z&index=1&revision=${revision}`;
                const frozen = working + '&snapshot_id=' + snapshot;
                const count = async url => {
                    const bitmap = await cache.bitmap(url);
                    try {
                        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
                        const context = canvas.getContext('2d');
                        context.drawImage(bitmap, 0, 0);
                        const pixels = context.getImageData(0, 0, bitmap.width, bitmap.height).data;
                        let count = 0;
                        for (let i = 3; i < pixels.length; i += 4) if (pixels[i]) count++;
                        return count;
                    } finally { bitmap.close(); }
                };
                return {working: await count(working), frozen: await count(frozen),
                    workingAgain: await count(working), entries: cache.entries.size,
                    distinct: cache.key(working) !== cache.key(frozen),
                    sourceReuse: cache.key(base + '/image?revision=1&axis=z') === cache.key(base + '/image?revision=2&axis=z')};
            }""", {"base": base, "revision": current["revision"], "snapshot": snapshot["id"]})
            assert result == {"working": 0, "frozen": 9, "workingAgain": 0, "entries": 2,
                              "distinct": True, "sourceReuse": True}
        finally:
            browser.close()
