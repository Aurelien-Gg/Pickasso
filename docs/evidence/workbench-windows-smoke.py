"""Native Windows smoke; every dataset and workspace is synthetic and temporary."""
from __future__ import annotations

import http.client
import importlib.metadata
import io
import json
import platform
from pathlib import Path
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import zipfile

# Launching a script below docs/ must still resolve the current checkout.
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import numpy as np
import mrcfile
import tifffile
from PIL import Image
from pickasso import __version__, processing
from pickasso.display import display_view, probe
from pickasso.selection import SelectionStore
from pickasso.server import make_handler
from pickasso.tasks import Tasks
from pickasso.workspace import Workspace

EVIDENCE = ROOT / "docs" / "evidence" / "workbench-windows.json"
REPORT = {
    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    "command": ".venv-windows/Scripts/python.exe docs/evidence/workbench-windows-smoke.py",
    "platform": platform.platform(), "python": sys.version, "python_executable": sys.executable,
    "pickasso": __version__,
    "dependencies": {name: importlib.metadata.version(name) for name in ("numpy", "scipy", "scikit-image", "Pillow", "mrcfile", "tifffile")},
    "fixture": "Synthetic arrays only; disposable Windows tempfile workspace; live app not accessed",
    "checks": [],
}


def check(name, callback):
    start = time.monotonic()
    try:
        details = callback()
    except Exception as error:
        REPORT["checks"].append({"name": name, "status": "failed", "error": repr(error), "seconds": round(time.monotonic()-start, 4)})
        raise
    REPORT["checks"].append({"name": name, "status": "passed", "seconds": round(time.monotonic()-start, 4), **(details or {})})
    print("PASS", name, flush=True)


def wait_terminal(tasks, identity, timeout=15):
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        record = tasks.status(identity, include_result=True)
        if record["status"] not in {"queued", "running"}:
            return record
        time.sleep(.01)
    raise AssertionError("Task did not finish: " + str(tasks.status(identity)))


def main():
    assert platform.system() == "Windows", "This evidence must run under native Windows Python"
    with tempfile.TemporaryDirectory(prefix="pickasso-workbench-native-") as temporary:
        folder = Path(temporary)
        REPORT["temporary_workspace"] = str(folder / "workspace")
        z, y, x = np.indices((7, 9, 11))
        source = (10000*z + 100*y + x).astype(np.float32)
        source_path = folder / "synthetic.npy"
        np.save(source_path, source)
        workspace = Workspace(folder / "workspace")
        tasks = None
        server = None
        try:
            project = workspace.import_volume(source_path, voxel_size=[2, 3, 5])
            identity = project["id"]
            store = SelectionStore(workspace)
            tasks = Tasks(workspace)
            workspace.tasks, workspace.selections = tasks, store

            def imports():
                np.testing.assert_array_equal(workspace.volume(identity), source)
                assert project["voxel_size"] == [2, 3, 5]
                path = folder / "synthetic.mrc"
                with mrcfile.new(path) as file:
                    file.set_data(source)
                    file.voxel_size = (20, 30, 50)
                imported = workspace.import_volume(path)
                np.testing.assert_array_equal(workspace.volume(imported["id"]), source)
                assert imported["voxel_size"] == [2, 3, 5]
                path = folder / "synthetic.tiff"
                tifffile.imwrite(path, source, photometric="minisblack", metadata={"axes": "ZYX"})
                imported = workspace.import_volume(path)
                np.testing.assert_array_equal(workspace.volume(imported["id"]), source)
                return {"formats": ["NPY", "MRC", "TIFF"], "shape_zyx": list(source.shape)}
            check("source imports and geometry", imports)

            def coordinates():
                revision = workspace.project(identity)["revision"]
                for axis, index, point in [("z", 2, [4, 3]), ("y", 3, [4, 2]), ("x", 4, [3, 2])]:
                    store.edit(identity, {"kind": "clear", "scope": "volume"})
                    status = store.edit(identity, {"kind": "brush", "axis": axis, "index": index, "points": [point], "radius": .5})
                    assert status["count"] == status["in_plane_count"] == 1
                    assert status["bounds"] == [[4, 3, 2], [4, 3, 2]]
                    with Image.open(io.BytesIO(store.overlay(identity, {"axis": axis, "index": index}))) as image:
                        assert np.asarray(image)[point[1], point[0], 3] > 0
                    assert not workspace.mask(identity).any()
                    assert workspace.project(identity)["revision"] == revision
                store.edit(identity, {"kind": "undo"})
                assert store.status(identity)["count"] == 0
                store.edit(identity, {"kind": "redo"})
                assert SelectionStore(workspace).status(identity)["count"] == 1
                project = workspace.project(identity)
                store.apply(identity, {"label_id": 1, "scope": "volume", "mode": "add", "expected_revision": project["revision"], "selection_revision": store.status(identity)["revision"]})
                assert workspace.mask(identity)[2, 3, 4] == 1 and np.count_nonzero(workspace.mask(identity)) == 1
                np.testing.assert_array_equal(workspace.volume(identity), source)
                return {"axes": ["z", "y", "x"], "selected_xyz": [4, 3, 2], "independent_history": True}
            check("selection XYZ, immutability, history, explicit assignment", coordinates)

            def materials():
                labels = workspace.project(identity)["labels"] + [
                    {"id": 2, "name": "Second", "color": "#22aa66", "visible2d": False, "visible3d": True, "opacity3d": .4},
                    {"id": 3, "name": "Protected", "color": "#dd7733"},
                ]
                workspace.update(identity, {"labels": labels})
                mask = np.array(workspace.mask(identity))
                mask[1, 1, 1], mask[2, 3, 5] = 2, 3
                workspace.commit_mask(identity, mask, "Synthetic material assignments")
                labels = workspace.project(identity)["labels"]
                labels[2]["locked"] = True
                workspace.update(identity, {"labels": labels, "picks": [{"id": "synthetic", "x": 1, "y": 1, "z": 1, "class_id": 2}]})
                assert not workspace.project(identity)["labels"][1]["visible2d"]
                assert workspace.project(identity)["labels"][1]["visible3d"]
                store.edit(identity, {"kind": "label", "scope": "volume", "label_ids": [3]})
                before = np.array(workspace.mask(identity))
                store.apply(identity, {"label_id": 1, "scope": "volume", "mode": "add", "expected_revision": workspace.project(identity)["revision"], "selection_revision": store.status(identity)["revision"]})
                np.testing.assert_array_equal(workspace.mask(identity), before)
                merged = workspace.merge_materials(identity, [2], 1)
                assert workspace.mask(identity)[1, 1, 1] == 1
                assert merged["picks"][0]["class_id"] == 1 and 2 not in [label["id"] for label in merged["labels"]]
                workspace.undo(identity)
                np.testing.assert_array_equal(workspace.mask(identity), before)
                assert workspace.project(identity)["picks"][0]["class_id"] == 2
                return {"independent_visibility": True, "locked_assignment_preserved": True, "merge_and_undo": True}
            check("material visibility, locks, atomic merge and undo", materials)

            frozen = workspace.save_label_snapshot(identity, "Native frozen labels")
            frozen_mask = np.array(workspace.mask(identity))
            def snapshots_and_exports():
                workspace.clear_material(identity, 1)
                workspace.update(identity, {"voxel_size": [9, 8, 7]})
                mapped = workspace.snapshot_mask(identity, frozen["id"])
                try:
                    assert not mapped.flags.writeable
                    np.testing.assert_array_equal(mapped, frozen_mask)
                finally:
                    mapped._mmap.close()
                exported = {fmt: workspace.export(identity, fmt, {"snapshot_id": frozen["id"]}) for fmt in ("npy", "json", "mrc", "tiff", "project")}
                np.testing.assert_array_equal(np.load(exported["npy"]), frozen_mask)
                metadata = json.loads(exported["json"].read_text())
                assert metadata["labels"] == frozen["labels"] and metadata["voxel_size"] == [2, 3, 5]
                with mrcfile.open(exported["mrc"]) as file:
                    np.testing.assert_array_equal(file.data, frozen_mask)
                    assert [float(file.voxel_size[a]) for a in "xyz"] == [20, 30, 50]
                with tifffile.TiffFile(exported["tiff"]) as file:
                    np.testing.assert_array_equal(file.asarray(), frozen_mask)
                    assert 'PhysicalSizeZ="5.0"' in file.ome_metadata
                with zipfile.ZipFile(exported["project"]) as archive:
                    np.testing.assert_array_equal(np.load(io.BytesIO(archive.read("mask.npy"))), frozen_mask)
                imported = workspace.import_volume(exported["project"])
                np.testing.assert_array_equal(workspace.mask(imported["id"]), frozen_mask)
                with display_view(workspace, identity, frozen["id"]) as view:
                    result = probe(view, identity, {"x": 4, "y": 3, "z": 2})
                    assert result["physical_nm"] == [8, 9, 10] and result["label_id"] == 1
                return {"formats": list(exported), "frozen_voxel_size_xyz_nm": [2, 3, 5], "portable_reimport": True}
            check("immutable snapshot geometry, exports, portable reimport", snapshots_and_exports)

            def cache():
                workspace.cache_control(identity, {"action": "configure", "frames": 3, "budget_mib": 8})
                plane = workspace.source_plane(identity, "z", 2)
                assert not plane.flags.writeable and plane is workspace.source_plane(identity, "z", 2)
                np.testing.assert_array_equal(plane, source[2])
                workspace.cache_control(identity, {"action": "load"})
                until = time.monotonic() + 10
                while workspace.cache_status(identity)["status"] != "ready" and time.monotonic() < until:
                    time.sleep(.01)
                status = workspace.cache_status(identity)
                assert status["status"] == "ready" and status["frames"] == source.shape[0]
                np.testing.assert_array_equal(workspace.source_plane(identity, "x", 4, stride=2), source[::2, ::2, 4])
                np.testing.assert_array_equal(workspace.source_plane(identity, "y", 3), source[:, 3, :])
                return {"frames": status["frames"], "bytes": status["bytes"], "immutable_and_strided_reads": True}
            check("source LRU, full preload, orthogonal and bounded reads", cache)

            def background_tasks():
                before = np.array(workspace.mask(identity))
                submitted = tasks.submit(workspace.project(identity), "Native volume threshold", lambda task: store.edit(identity, {"kind": "threshold", "scope": "volume", "low": 60000, "high": 70000}, task=task))
                completed = wait_terminal(tasks, submitted["id"])
                assert completed["status"] == "completed" and completed["result"]["count"] == 99
                assert completed["elapsed_seconds"] > 0 and completed["started"] and completed["finished"]
                previous = store.status(identity)
                entered, release = threading.Event(), threading.Event()
                class DelayedCheckpoint:
                    def __init__(self, task): self.task = task
                    def check_cancel(self): self.task.check_cancel()
                    def progress(self, fraction=None, message=""):
                        self.task.progress(fraction, message)
                        if message == "Building volume selection":
                            entered.set()
                            if not release.wait(10): raise AssertionError("Cancellation checkpoint timed out")
                            self.task.check_cancel()
                submitted = tasks.submit(workspace.project(identity), "Native cancellable selection", lambda task: store.edit(identity, {"kind": "all", "scope": "volume"}, task=DelayedCheckpoint(task)))
                assert entered.wait(10)
                assert tasks.cancel(submitted["id"])["cancel_requested"]
                release.set()
                cancelled = wait_terminal(tasks, submitted["id"])
                assert cancelled["status"] == "cancelled" and cancelled["elapsed_seconds"] > 0
                assert store.status(identity)["revision"] == previous["revision"]
                np.testing.assert_array_equal(workspace.mask(identity), before)
                try:
                    store.apply(identity, {"label_id": 1, "scope": "volume", "expected_revision": 0, "selection_revision": previous["revision"]})
                except ValueError as error:
                    assert "changed" in str(error)
                else:
                    raise AssertionError("Stale assignment was not rejected")
                return {"completed_seconds": completed["elapsed_seconds"], "cancelled_seconds": cancelled["elapsed_seconds"], "selection_retained_on_cancel": True, "stale_assignment_rejected": True}
            check("background duration, cancellation before commit, revision guards", background_tasks)

            def tall_volume():
                tall = np.broadcast_to(np.arange(513, dtype=np.float32)[:, None, None], (513, 4, 5)).copy()
                path = folder / "axis-513.npy"
                np.save(path, tall)
                current = workspace.import_volume(path)
                pid = current["id"]
                status = store.edit(pid, {"kind": "threshold", "scope": "volume", "low": 512, "high": 512})
                assert status["count"] == 20 and status["bounds"] == [[0, 0, 512], [4, 3, 512]]
                status = store.refine(pid, {"operation": "dilate", "scope": "volume", "connectivity": 6})
                assert status["count"] == 40
                store.apply(pid, {"label_id": 1, "scope": "volume", "mode": "replace", "expected_revision": current["revision"], "selection_revision": status["revision"]})
                statistics = processing.statistics(workspace, pid)
                assert statistics["labels"][0]["count"] == 40 and statistics["labels"][0]["components"] == 1
                return {"shape_zyx": [513, 4, 5], "selected_after_3d_dilation": 40, "note": "Exercises an axis beyond 512; deliberately not a large RAM stress test"}
            check("axis beyond 512, 3D threshold/dilation/assignment/statistics", tall_volume)

            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, token="native-smoke"))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def http_smoke():
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    for route in ("/api/health", f"/api/projects/{identity}/selection?axis=x&index=4", f"/api/projects/{identity}/snapshots", "/api/tasks", f"/api/projects/{identity}/probe?x=4&y=3&z=2&snapshot_id={frozen['id']}"):
                        connection.request("GET", route)
                        response = connection.getresponse()
                        value = json.loads(response.read())
                        assert response.status == 200, value
                    assert value["physical_nm"] == [8, 9, 10] and value["label_id"] == 1
                finally:
                    connection.close()
                return {"routes": ["health", "selection", "snapshots", "tasks", "snapshot probe"], "server": "isolated ephemeral localhost port"}
            check("native HTTP workbench routes", http_smoke)
            server.shutdown(); server.server_close(); thread.join(); server = None
            tasks.close(); tasks = None
            saved_selection = store.status(identity)
            workspace.close()
            workspace = Workspace(folder / "workspace")
            def reopened():
                status = SelectionStore(workspace).status(identity)
                assert status["revision"] == saved_selection["revision"] and status["count"] == saved_selection["count"]
                assert workspace.label_snapshots(identity)[0]["id"] == frozen["id"]
                np.testing.assert_array_equal(workspace.volume(identity), source)
                return {"selection_count": status["count"], "selection_revision": status["revision"], "snapshot_persisted": True}
            check("native close/reopen persists selection, snapshots, source", reopened)
        finally:
            if server is not None:
                server.shutdown(); server.server_close()
            if tasks is not None:
                tasks.close()
            workspace.close()
    REPORT["temporary_workspace_removed"] = True


started = time.monotonic()
try:
    main()
except Exception as error:
    REPORT["status"] = "failed"
    REPORT["error"] = repr(error)
    raise
else:
    REPORT["status"] = "passed"
finally:
    REPORT["total_seconds"] = round(time.monotonic()-started, 4)
    EVIDENCE.write_text(json.dumps(REPORT, indent=2) + "\n", encoding="utf-8")
    print("Evidence:", EVIDENCE, flush=True)
