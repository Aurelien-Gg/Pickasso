import io
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image
import pytest

from pickasso import processing as p
from pickasso.selection import SelectionStore
from pickasso.tasks import Cancelled
from pickasso.workspace import Workspace


@pytest.fixture
def fixture(tmp_path):
    source = np.indices((7, 9, 11))[2].astype(np.float32)
    path = tmp_path / "source.npy"
    np.save(path, source)
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.import_volume(path)
    project = workspace.update(project["id"], {"labels": project["labels"] + [
        {"id": 2, "name": "Second", "color": "#33aaff", "visible": True, "locked": False},
        {"id": 3, "name": "Locked", "color": "#ff4400", "visible": True, "locked": True},
    ]})
    yield workspace, project["id"], SelectionStore(workspace)
    workspace.close()


def assign(store, workspace, identity, mode="add", **settings):
    return store.apply(identity, {"label_id": 1, "mode": mode, "scope": "volume",
                                 "expected_revision": workspace.project(identity)["revision"],
                                 "selection_revision": store.status(identity)["revision"], **settings})


def selected(store, identity, axis="z", index=0):
    content = store.overlay(identity, {"axis": axis, "index": index})
    with Image.open(io.BytesIO(content)) as image:
        return np.array(image)[..., 3] > 0


def seed_mask(workspace, identity, values):
    workspace.commit_mask(identity, values, "Synthetic fixture")


@pytest.mark.parametrize("axis,index,point,xyz", [("z", 2, [4, 3], [4, 3, 2]),
                                                    ("y", 3, [4, 2], [4, 3, 2]),
                                                    ("x", 4, [3, 2], [4, 3, 2])])
def test_selection_is_independent_and_coordinates_follow_every_axis(fixture, axis, index, point, xyz):
    workspace, identity, store = fixture
    before = workspace.project(identity)
    original = workspace.volume(identity).copy()
    result = store.edit(identity, {"kind": "brush", "axis": axis, "index": index, "points": [point], "radius": .5})
    assert result["count"] == result["in_plane_count"] == 1
    assert result["bounds"] == [xyz, xyz]
    assert selected(store, identity, axis, index)[point[1], point[0]]
    assert workspace.project(identity)["revision"] == before["revision"]
    assert not workspace.mask(identity).any()
    np.testing.assert_array_equal(workspace.volume(identity), original)


def test_combination_modes_and_selection_history_survive_restart(fixture):
    workspace, identity, store = fixture
    base = {"kind": "rectangle", "index": 2, "points": [[1, 1], [3, 3]]}
    assert store.edit(identity, base)["count"] == 9
    assert store.edit(identity, {**base, "points": [[3, 1], [5, 3]], "combine": "add"})["count"] == 15
    assert store.edit(identity, {**base, "points": [[1, 1], [1, 3]], "combine": "subtract"})["count"] == 12
    assert store.edit(identity, {**base, "combine": "intersect"})["count"] == 6
    restarted = SelectionStore(workspace)
    assert restarted.status(identity, index=2)["count"] == 6
    assert restarted.edit(identity, {"kind": "undo", "index": 2})["count"] == 12
    assert restarted.edit(identity, {"kind": "redo", "index": 2})["count"] == 6
    assert not workspace.mask(identity).any()


def test_unmodified_selection_tiles_are_shared_across_history(fixture):
    _, identity, store = fixture
    store.edit(identity, {"kind": "brush", "index": 1, "points": [[2, 2]], "radius": .5})
    folder = store._folder(identity)
    original_name = store._read(folder)["state"]["planes"]["1"]
    store.edit(identity, {"kind": "brush", "index": 4, "points": [[5, 5]], "radius": .5})
    assert store._read(folder)["state"]["planes"]["1"] == original_name
    assert len(list((folder / "planes").glob("*.npy"))) == 2


def test_component_selection_distinguishes_2d_3d_and_connectivity(fixture):
    workspace, identity, store = fixture
    labels = np.zeros((7, 9, 11), np.uint16)
    labels[1:5, 3, 4] = 1
    labels[4, 4, 5] = 1
    labels[0, 8, 10] = 1
    seed_mask(workspace, identity, labels)
    base = {"kind": "component", "axis": "z", "index": 2, "point": [4, 3]}
    assert store.edit(identity, base)["count"] == 1
    assert store.edit(identity, {**base, "scope": "volume", "connectivity": 6})["count"] == 4
    assert store.edit(identity, {**base, "scope": "volume", "connectivity": 26})["count"] == 5
    assert store.edit(identity, {"kind": "label", "label_ids": [1], "scope": "volume"})["count"] == 6


def test_3d_grow_cannot_cross_locked_barrier(fixture):
    workspace, identity, store = fixture
    labels = np.zeros((7, 9, 11), np.uint16)
    labels[3] = 3
    seed_mask(workspace, identity, labels)
    result = store.edit(identity, {"kind": "grow", "scope": "volume", "index": 1,
                                   "point": [5, 4], "low": 0, "high": 10})
    assert result["count"] == 3 * 9 * 11
    assert result["bounds"] == [[0, 0, 0], [10, 8, 2]]
    np.testing.assert_array_equal(workspace.mask(identity), labels)


def test_slices_scope_processes_components_independently(fixture):
    workspace, identity, store = fixture
    labels = np.zeros((7, 9, 11), np.uint16)
    labels[1:5, 4, 5] = 1
    labels[1, 4, 6:9] = 1
    seed_mask(workspace, identity, labels)
    store.edit(identity, {"kind": "label", "label_ids": [1], "scope": "volume"})
    result = store.refine(identity, {"operation": "remove_small", "scope": "slices", "min_size": 2})
    assert result["count"] == 4
    store.edit(identity, {"kind": "undo"})
    result = store.refine(identity, {"operation": "remove_small", "scope": "volume", "min_size": 2})
    assert result["count"] == 7


def test_assignment_modes_respect_locks_scope_and_durable_label_undo(fixture):
    workspace, identity, store = fixture
    labels = np.zeros((7, 9, 11), np.uint16)
    labels[0, 0, 0] = 1
    labels[2, 0, 0] = 1
    labels[2, 3, 3] = 3
    labels[2, 3, 4] = 2
    seed_mask(workspace, identity, labels)
    store.edit(identity, {"kind": "rectangle", "index": 2, "points": [[2, 2], [4, 4]]})
    assign(store, workspace, identity, "replace", scope="slice", index=2)
    actual = workspace.mask(identity)
    assert actual[0, 0, 0] == 1 and actual[2, 0, 0] == 0
    assert actual[2, 3, 3] == 3 and actual[2, 3, 4] == 1
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), labels)
    assign(store, workspace, identity, "subtract", scope="slice", index=2)
    assert workspace.mask(identity)[2, 3, 4] == 2


def test_apply_requires_both_revisions_and_rejects_stale_or_locked_targets(fixture):
    workspace, identity, store = fixture
    store.edit(identity, {"kind": "all", "index": 0})
    with pytest.raises(ValueError, match="requires"):
        store.apply(identity, {"label_id": 1})
    with pytest.raises(ValueError, match="project changed"):
        assign(store, workspace, identity, expected_revision=0)
    with pytest.raises(ValueError, match="selection changed"):
        assign(store, workspace, identity, selection_revision=0)
    with pytest.raises(ValueError, match="Unlock"):
        assign(store, workspace, identity, label_id=3)


@pytest.mark.parametrize("kind", ["polygon", "lasso", "rectangle"])
def test_outline_tools_and_copy_neighbor(fixture, kind):
    _, identity, store = fixture
    points = [[2, 2], [4, 4]] if kind == "rectangle" else [[2, 2], [4, 2], [4, 4], [2, 4]]
    assert store.edit(identity, {"kind": kind, "index": 2, "points": points})["count"] == 9
    assert store.edit(identity, {"kind": "copy-neighbor", "index": 3, "from_index": 2})["count"] == 18
    assert store.edit(identity, {"kind": "erase", "index": 3, "points": [[3, 3]], "radius": .5})["count"] == 17


def test_interpolation_and_refinements_leave_labels_unchanged(fixture):
    workspace, identity, store = fixture
    for index in (1, 5):
        store.edit(identity, {"kind": "rectangle", "index": index, "points": [[2, 2], [6, 6]]})
    result = store.refine(identity, {"operation": "interpolate", "first": 1, "last": 5})
    assert result["count"] == 125
    store.edit(identity, {"kind": "erase", "index": 3, "points": [[4, 4]], "radius": .5})
    assert store.refine(identity, {"operation": "fill", "scope": "volume"})["count"] == 125
    store.edit(identity, {"kind": "brush", "index": 0, "points": [[0, 0]], "radius": .5, "combine": "add"})
    assert store.refine(identity, {"operation": "keep_largest", "scope": "volume"})["count"] == 125
    assert not workspace.mask(identity).any()


@pytest.mark.parametrize("operation", ["close", "open", "dilate", "erode", "smooth"])
def test_other_refinements_work_in_volume_and_preserve_locked_barriers(fixture, operation):
    workspace, identity, store = fixture
    labels = np.zeros((7, 9, 11), np.uint16)
    labels[:, :, 6] = 3
    seed_mask(workspace, identity, labels)
    store.edit(identity, {"kind": "rectangle", "scope": "slices", "first": 1, "last": 5,
                          "points": [[2, 2], [5, 6]]})
    store.refine(identity, {"operation": operation, "scope": "volume", "iterations": 2})
    assert not selected(store, identity, "x", 6).any()
    np.testing.assert_array_equal(workspace.mask(identity), labels)


def test_threshold_precision_invert_and_clear(fixture):
    _, identity, store = fixture
    result = store.edit(identity, {"kind": "threshold", "index": 0, "low": 1 + 2**-30, "high": 2})
    assert result["count"] == 9
    assert selected(store, identity)[:, 2].all() and not selected(store, identity)[:, 1].any()
    assert store.edit(identity, {"kind": "invert", "index": 0})["count"] == 9 * 10
    assert store.edit(identity, {"kind": "clear", "scope": "volume"})["count"] == 0


def test_cancelled_operation_keeps_selection_labels_and_history(fixture):
    workspace, identity, store = fixture
    old = store.edit(identity, {"kind": "brush", "points": [[2, 2]], "radius": .5})
    class Task:
        cancelled = False
        def check_cancel(self):
            if self.cancelled:
                raise Cancelled("cancelled")
        def progress(self, fraction, message):
            if message == "Building selection":
                self.cancelled = True
            self.check_cancel()
    with pytest.raises(Cancelled):
        store.edit(identity, {"kind": "all", "scope": "slices"}, task=Task())
    assert store.status(identity)["revision"] == old["revision"]
    assert store.status(identity)["count"] == 1
    assert not workspace.mask(identity).any()


def test_refinement_releases_workspace_lock_and_rejects_mid_calculation_changes(fixture):
    workspace, identity, store = fixture
    old = store.edit(identity, {"kind": "rectangle", "scope": "volume", "points": [[2, 2], [4, 4]]})
    class Task:
        changed = False
        def check_cancel(self):
            pass
        def progress(self, fraction, message):
            if message == "Refining selection" and not self.changed:
                self.changed = True
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(workspace.update, identity, {"notes": "Concurrent change"}).result(timeout=2)
    with pytest.raises(ValueError, match="project changed"):
        store.refine(identity, {"operation": "dilate", "scope": "volume"}, task=Task())
    assert store.status(identity)["revision"] == old["revision"]


def test_orthogonal_brush_does_not_materialize_selection_volume(fixture, monkeypatch):
    from pickasso.selection import _Planes
    _, identity, store = fixture
    monkeypatch.setattr(_Planes, "volume", lambda *args: pytest.fail("Ordinary painting must not copy the whole selection"))
    for axis, index, point in [("x", 4, [3, 2]), ("y", 3, [4, 2])]:
        assert store.edit(identity, {"kind": "brush", "axis": axis, "index": index, "points": [point], "radius": .5})["count"] == 1


def test_selection_controller_browser_assignment_and_background_scope(fixture):
    """Opt-in isolated module journey against the real local HTTP API."""
    import os
    if os.environ.get("PICKASSO_BROWSER_TESTS") != "1":
        pytest.skip("Opt-in browser acceptance suite")
    import threading
    from http.server import ThreadingHTTPServer
    from playwright.sync_api import sync_playwright, expect
    from pickasso.jobs import Jobs
    from pickasso.server import make_handler
    workspace, identity, store = fixture
    jobs = Jobs(workspace)
    workspace.selections = store
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, jobs, token="selection-test"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/selection-test", lambda route: route.fulfill(content_type="text/html", body='<style>.hidden{display:none}</style><div id="selection-controls"></div>'))
            page.goto(f"http://127.0.0.1:{server.server_port}/selection-test")
            page.evaluate("""async id => {
                const {SelectionController} = await import('/selection.js');
                window.calls=[]; window.messages=[];
                const api=async(path,data)=>{
                    calls.push({path,data});
                    const response=await fetch('/api'+path,{method:data===undefined?'GET':'POST',headers:data===undefined?{}:{'Content-Type':'application/json','X-Pickasso-Token':'selection-test'},body:data===undefined?undefined:JSON.stringify(data)});
                    const value=await response.json();if(!response.ok)throw Error(value.error);return value;
                };
                window.selectionState={workspace:'segment',project:await api('/projects/'+id),axis:'z',slices:{z:2,y:3,x:4},label:1,busy:false};
                window.controller=new SelectionController({state:selectionState,api,toast:(text,error)=>messages.push({text,error}),refreshCurrent:async()=>{selectionState.project=await api('/projects/'+id);},loadFrames:async()=>{},renderInspector:()=>{}});
                controller.render();await controller.refresh();await controller.poll();
            }""", identity)
            expect(page.locator("#selection-summary")).to_contain_text("0 voxels")
            page.evaluate("controller.edit({kind:'rectangle',points:[[2,2],[4,4]]})")
            expect(page.locator("#selection-summary")).to_contain_text("9 voxels")
            assert not workspace.mask(identity).any()
            page.click("#selection-assign-add")
            expect(page.locator("#selection-assign-add")).to_be_enabled()
            assert np.count_nonzero(workspace.mask(identity) == 1) == 9
            page.select_option("#selection-scope", "slices")
            page.fill("#selection-first", "2")
            page.locator("#selection-first").blur()
            page.fill("#selection-last", "4")
            page.locator("#selection-last").blur()
            page.click("#selection-options-details > summary")
            page.click("#selection-all")
            expect(page.locator("#selection-summary")).to_contain_text("297 voxels", timeout=15000)
            assert page.evaluate("selectionState.busy") is False
            submitted = page.evaluate("calls.filter(call=>call.path.endsWith('/selection/tasks')).at(-1).data")
            assert submitted["data"]["first"] == 1 and submitted["data"]["last"] == 3
            assert submitted["data"]["scope"] == "slices"
            page.click("#selection-assign-add")
            expect(page.locator("#selection-assign-add")).to_be_enabled(timeout=15000)
            assert np.count_nonzero(workspace.mask(identity) == 1) == 297
            page.fill("#selection-first", "0")
            page.locator("#selection-first").blur()
            assert page.locator("#selection-first").evaluate("input=>!input.checkValidity()")
            assert not [entry for entry in page.evaluate("messages") if entry.get("error")]
            before = store.status(identity)["revision"]
            page.evaluate("async()=>{selectionState.snapshot={id:'readonly'};await controller.refresh();await controller.edit({kind:'clear'});}")
            expect(page.locator("#selection-controls")).to_be_hidden()
            assert store.status(identity)["revision"] == before
            assert "Working labels" in page.evaluate("messages.at(-1).text")
            page.evaluate("async()=>{selectionState.snapshot=null;selectionState.workspace='explore';await controller.refresh();}")
            expect(page.locator("#selection-controls")).to_be_hidden()
            assert not errors
            browser.close()
    finally:
        if hasattr(workspace, "tasks"):
            workspace.tasks.close()
        jobs.close()
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("scope,connectivity", [("slice", 6), ("slices", 26), ("volume", 8)])
def test_connectivity_is_explicit_for_the_operation_dimension(fixture, scope, connectivity):
    _, identity, store = fixture
    with pytest.raises(ValueError, match="Connectivity"):
        store.edit(identity, {"kind": "grow", "scope": scope, "point": [2, 2], "connectivity": connectivity})
    assert store.status(identity)["revision"] == 0


def test_invalid_history_view_does_not_change_saved_selection(fixture):
    _, identity, store = fixture
    previous = store.edit(identity, {"kind": "all", "index": 2})
    with pytest.raises(ValueError, match="axis"):
        store.edit(identity, {"kind": "undo", "axis": "invalid"})
    assert store.status(identity)["revision"] == previous["revision"]
    assert store.status(identity)["count"] == previous["count"]
