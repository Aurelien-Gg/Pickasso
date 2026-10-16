"""Material operations and immutable label snapshots, independent of undo."""
import copy
import json
import os
import zipfile
from unittest.mock import patch

import mrcfile
import numpy as np
import pytest
import tifffile

from pickasso.workspace import Workspace, MAX_HISTORY, _validate_labels


@pytest.fixture
def materials(tmp_path):
    source = tmp_path / "source.npy"
    data = np.arange(5 * 8 * 11, dtype=np.float32).reshape(5, 8, 11)
    np.save(source, data)
    workspace = Workspace(tmp_path / "workspace")
    project = workspace.import_volume(source, voxel_size=[2, 3, 4])
    identity = project["id"]
    labels = [{"id": number, "name": name, "color": color, "visible": True, "locked": False}
              for number, name, color in ((1, "First", "#123456"), (2, "Second", "#789abc"), (3, "Empty", "#aabbcc"))]
    mask = np.zeros(data.shape, np.uint16)
    mask[0, 1, 2] = 1
    mask[4, 6, 8] = 1
    mask[1:3, 2:5, 3:7] = 2
    workspace.commit_materials(identity, mask, labels, "Initial material fixture")
    yield workspace, identity, mask, tmp_path
    workspace.close()


def read_snapshot(workspace, identity, snapshot_id):
    result = workspace.snapshot_mask(identity, snapshot_id)
    try:
        assert not result.flags.writeable
        return np.array(result)
    finally:
        result._mmap.close()


def test_legacy_and_independent_visibility_and_opacity(materials):
    workspace, identity, _, _ = materials
    legacy = _validate_labels([{"id": 1, "name": "Legacy", "visible": False}])[0]
    assert not legacy["visible2d"] and not legacy["visible3d"] and legacy["opacity3d"] == 1
    labels = workspace.project(identity)["labels"]
    labels[0]["visible"] = False  # An old client sends only the original changed property.
    project = workspace.update(identity, {"labels": labels})
    assert not project["labels"][0]["visible2d"] and not project["labels"][0]["visible3d"]
    labels = project["labels"]
    labels[0].update(visible3d=True, opacity3d=.35)
    project = workspace.update(identity, {"labels": labels})
    assert project["labels"][0]["visible"] is False
    assert project["labels"][0]["visible3d"] is True
    assert project["labels"][0]["opacity3d"] == .35
    workspace.undo(identity)
    assert not workspace.project(identity)["labels"][0]["visible3d"]
    for invalid in ({"visible3d": 1}, {"opacity3d": float("nan")}, {"opacity3d": -1}, {"opacity3d": 1.1}, {"opacity3d": True}, {"opacity3d": ".5"}):
        with pytest.raises(ValueError):
            _validate_labels([{"id": 1, "name": "Invalid", **invalid}])


def test_material_merge_is_atomic_with_pick_classes_and_undo(materials):
    workspace, identity, original, _ = materials
    workspace.update(identity, {"picks": [{"id": "pick", "x": 4, "y": 3, "z": 2, "class_id": 2}]})
    before = workspace.project(identity)
    merged = workspace.merge_materials(identity, [2], 1)
    expected = original.copy()
    expected[expected == 2] = 1
    np.testing.assert_array_equal(workspace.mask(identity), expected)
    assert [label["id"] for label in merged["labels"]] == [1, 3]
    assert merged["picks"][0]["class_id"] == 1
    assert merged["revision"] == before["revision"] + 1
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), original)
    assert workspace.project(identity)["labels"] == before["labels"]
    assert workspace.project(identity)["picks"] == before["picks"]
    workspace.redo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), expected)


def test_locked_merge_and_locked_new_assignment_are_nonmutating(materials):
    workspace, identity, original, _ = materials
    labels = workspace.project(identity)["labels"]
    labels[1]["locked"] = True
    project = workspace.update(identity, {"labels": labels})
    for sources, target in (([2], 1), ([1], 2)):
        with pytest.raises(ValueError, match="Unlock"):
            workspace.merge_materials(identity, sources, target)
    changed = original.copy()
    changed[0, 0, 0] = 2
    with pytest.raises(ValueError, match="locked"):
        workspace.commit_materials(identity, changed, labels, "Cannot grow a locked class")
    with pytest.raises(ValueError, match="Unlock"):
        workspace.clear_material(identity, 2)
    assert workspace.project(identity)["revision"] == project["revision"]
    np.testing.assert_array_equal(workspace.mask(identity), original)


@pytest.mark.parametrize("axis,dimension", [("z", 0), ("y", 1), ("x", 2)])
def test_clear_material_range_preserves_other_voxels_and_undo(materials, axis, dimension):
    workspace, identity, original, _ = materials
    source = np.ones(original.shape, np.uint16)
    source[2, 2, 3] = 2
    workspace.commit_mask(identity, source, "Full fixture")
    labels = workspace.project(identity)["labels"]
    labels[1]["locked"] = True
    workspace.update(identity, {"labels": labels})
    expected = source.copy()
    region = [slice(None)] * 3
    region[dimension] = slice(1, 4)
    expected[tuple(region)][expected[tuple(region)] == 1] = 0
    workspace.clear_material(identity, 1, scope="range", axis=axis, first=1, last=3)
    np.testing.assert_array_equal(workspace.mask(identity), expected)
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), source)


def test_clear_slice_and_locate_material_bounds_and_occupied_position(materials):
    workspace, identity, original, _ = materials
    located = workspace.locate_material(identity, 1)
    assert located["count"] == 2
    assert located["bounds"] == {"min": [2, 1, 0], "max": [9, 7, 5]}
    assert located["centroid"] == [5, 3.5, 2]
    x, y, z = located["position"]
    assert original[z, y, x] == 1
    assert workspace.locate_material(identity, 3)["position"] is None
    workspace.clear_material(identity, 1, scope="slice", axis="z", index=0)
    assert workspace.mask(identity)[0, 1, 2] == 0
    assert workspace.mask(identity)[4, 6, 8] == 1
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), original)


def test_snapshot_is_immutable_independent_of_history_and_restart(materials):
    workspace, identity, original, _ = materials
    revision = workspace.project(identity)["revision"]
    snapshot = workspace.save_label_snapshot(identity, "Reviewed labels")
    assert snapshot["source_revision"] == revision
    assert workspace.project(identity)["revision"] == revision
    readonly = workspace.snapshot_mask(identity, snapshot["id"])
    try:
        with pytest.raises(ValueError):
            readonly[0, 0, 0] = 6
    finally:
        readonly._mmap.close()
    workspace.clear_material(identity, 2)
    for number in range(MAX_HISTORY + 3):
        workspace.update(identity, {"notes": f"Later edit {number}"})
    np.testing.assert_array_equal(read_snapshot(workspace, identity, snapshot["id"]), original)
    assert workspace.label_snapshots(identity) == [snapshot]
    workspace.close()
    reopened = Workspace(workspace.root)
    try:
        assert reopened.label_snapshots(identity) == [snapshot]
        np.testing.assert_array_equal(read_snapshot(reopened, identity, snapshot["id"]), original)
        reopened.remove_label_snapshot(identity, snapshot["id"])
        assert reopened.label_snapshots(identity) == []
        with pytest.raises(KeyError):
            reopened.snapshot_mask(identity, snapshot["id"])
    finally:
        reopened.close()


def test_restore_snapshot_keeps_current_geometry_and_picks_and_is_undoable(materials):
    workspace, identity, original, _ = materials
    snapshot = workspace.save_label_snapshot(identity, "Before review")
    labels = workspace.project(identity)["labels"]
    labels[0].update(name="Changed", color="#ffffff", visible3d=False)
    picks = [{"id": "pick", "x": 2, "y": 3, "z": 1, "class_id": 1}]
    workspace.update(identity, {"labels": labels, "picks": picks, "voxel_size": [9, 8, 7]})
    workspace.clear_material(identity, 2)
    before = workspace.project(identity)
    before_mask = np.array(workspace.mask(identity))
    restored = workspace.restore_label_snapshot(identity, snapshot["id"])
    assert restored["labels"] == snapshot["labels"]
    assert restored["voxel_size"] == [9, 8, 7]
    assert restored["picks"] == before["picks"]
    np.testing.assert_array_equal(workspace.mask(identity), original)
    workspace.undo(identity)
    assert workspace.project(identity)["labels"] == before["labels"]
    np.testing.assert_array_equal(workspace.mask(identity), before_mask)


def test_snapshot_restore_rejects_conflicting_locks_or_pick_classes(materials):
    workspace, identity, _, _ = materials
    snapshot = workspace.save_label_snapshot(identity, "Earlier")
    labels = workspace.project(identity)["labels"]
    labels[0]["locked"] = True
    before = workspace.update(identity, {"labels": labels})
    with pytest.raises(ValueError, match="locked"):
        workspace.restore_label_snapshot(identity, snapshot["id"])
    assert workspace.project(identity)["revision"] == before["revision"]
    labels[0]["locked"] = False
    labels.append({"id": 4, "name": "Later class", "color": "#ffffff"})
    before = workspace.update(identity, {"labels": labels, "picks": [{"x": 1, "y": 1, "z": 1, "class_id": 4}]})
    with pytest.raises(ValueError, match="Reclassify"):
        workspace.restore_label_snapshot(identity, snapshot["id"])
    assert workspace.project(identity)["revision"] == before["revision"]


def test_snapshot_exports_use_frozen_geometry_labels_and_data(materials):
    workspace, identity, original, _ = materials
    snapshot = workspace.save_label_snapshot(identity, "Frozen result")
    labels = workspace.project(identity)["labels"]
    labels[0].update(name="Working name", color="#ffffff")
    workspace.update(identity, {"labels": labels, "voxel_size": [9, 8, 7]})
    workspace.clear_material(identity, 2)
    options = {"snapshot_id": snapshot["id"]}
    np.testing.assert_array_equal(np.load(workspace.export(identity, "npy", options)), original)
    with mrcfile.open(workspace.export(identity, "mrc", options)) as file:
        np.testing.assert_array_equal(file.data, original)
        assert [float(file.voxel_size[key]) for key in "xyz"] == [20, 30, 40]
    with tifffile.TiffFile(workspace.export(identity, "tiff", options)) as file:
        np.testing.assert_array_equal(file.asarray(), original)
        assert 'PhysicalSizeX="2.0"' in file.ome_metadata
    metadata = json.loads(workspace.export(identity, "json", options).read_text())
    assert metadata["labels"] == snapshot["labels"]
    assert metadata["voxel_size"] == [2, 3, 4]
    assert metadata["name"] == "Frozen result"
    with pytest.raises(ValueError, match="current picks"):
        workspace.export(identity, "csv", options)
    restored = workspace.import_volume(workspace.export(identity, "project", options))
    np.testing.assert_array_equal(workspace.mask(restored["id"]), original)
    assert restored["labels"] == snapshot["labels"] and restored["voxel_size"] == [2, 3, 4]


def test_portable_project_preserves_all_label_snapshots(materials):
    workspace, identity, original, _ = materials
    first = workspace.save_label_snapshot(identity, "First snapshot")
    workspace.clear_material(identity, 2)
    changed = np.array(workspace.mask(identity))
    second = workspace.save_label_snapshot(identity, "Second snapshot")
    exported = workspace.export(identity, "project")
    with zipfile.ZipFile(exported) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["label_snapshots"]) == {first["id"], second["id"]}
    restored = workspace.import_volume(exported)
    assert workspace.label_snapshots(restored["id"]) == workspace.label_snapshots(identity)
    np.testing.assert_array_equal(workspace.mask(restored["id"]), changed)
    np.testing.assert_array_equal(read_snapshot(workspace, restored["id"], first["id"]), original)
    np.testing.assert_array_equal(read_snapshot(workspace, restored["id"], second["id"]), changed)


def test_material_mask_and_definitions_recover_as_one_transaction(materials):
    workspace, identity, original, _ = materials
    labels = workspace.project(identity)["labels"]
    labels.append({"id": 4, "name": "New selection", "color": "#ffffff"})
    new = original.copy()
    new[0, 0, 0] = 4
    replace = os.replace

    def interrupt(source, target):
        from pathlib import Path
        if Path(source).parent.name == ".transaction" and Path(source).name == "metadata.json":
            raise RuntimeError("Simulated interrupted material commit")
        return replace(source, target)

    with patch("pickasso.workspace.os.replace", side_effect=interrupt):
        with pytest.raises(RuntimeError):
            workspace.commit_materials(identity, new, labels, "Atomic new material")
    workspace.close()
    reopened = Workspace(workspace.root)
    try:
        assert reopened.mask(identity)[0, 0, 0] == 4
        assert reopened.project(identity)["labels"][-1]["id"] == 4
        reopened.undo(identity)
        np.testing.assert_array_equal(reopened.mask(identity), original)
        assert [label["id"] for label in reopened.project(identity)["labels"]] == [1, 2, 3]
    finally:
        reopened.close()


def test_failed_snapshot_is_not_published_and_incomplete_save_is_cleaned(materials):
    workspace, identity, _, _ = materials
    with patch("pickasso.workspace._copy_array", side_effect=OSError("Simulated full disk")):
        with pytest.raises(OSError):
            workspace.save_label_snapshot(identity, "Incomplete")
    assert workspace.label_snapshots(identity) == []
    root = workspace.projects_dir / identity / "label-snapshots"
    assert list(root.iterdir()) == []
    (root / ".saving-abandoned").mkdir()
    workspace.close()
    reopened = Workspace(workspace.root)
    try:
        assert list(root.iterdir()) == []
    finally:
        reopened.close()


def test_invalid_snapshot_archive_does_not_publish_a_partial_project(materials):
    workspace, identity, _, tmp_path = materials
    snapshot = workspace.save_label_snapshot(identity, "Portable")
    exported = workspace.export(identity, "project")
    with zipfile.ZipFile(exported) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    descriptor_path = f"label-snapshots/{snapshot['id']}/snapshot.json"
    descriptor = json.loads(contents[descriptor_path])
    descriptor["shape"] = [1, 2, 3]
    contents[descriptor_path] = json.dumps(descriptor).encode()
    bad = tmp_path / "invalid.pickasso"
    with zipfile.ZipFile(bad, "w") as archive:
        for name, content in contents.items():
            archive.writestr(name, content)
    with pytest.raises(ValueError, match="shape"):
        workspace.import_volume(bad)
    assert len(workspace.state()["projects"]) == 1
    assert not list(workspace.projects_dir.glob(".import-*"))
    assert not list(workspace.projects_dir.glob(".archive-*"))
