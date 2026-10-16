"""Synthetic fixtures verify geometry, source immutability, and edit semantics."""

import copy
import errno
import io
import threading

import numpy as np
import pytest
from PIL import Image
from scipy import ndimage as ndi
from skimage.feature import peak_local_max

from pickasso import processing as p


class MemoryWorkspace:
    """Exercise processing independently from disk import and persistence."""

    def __init__(self, source=None, shape=(5, 9, 11)):
        self.lock = threading.RLock()
        self.source = np.asarray(source) if source is not None else np.arange(np.prod(shape)).reshape(shape).astype(np.float32)
        self.source.flags.writeable = False
        self.labels = np.zeros(self.source.shape, dtype=np.uint16)
        self.metadata = {
            "id": "fixture", "shape": list(self.source.shape), "voxel_size": [2, 3, 5],
            "origin": [10, 20, 30], "revision": 0,
            "stats": {"p2": float(np.nanmin(self.source)), "p98": float(np.nanmax(self.source))},
            "labels": [{"id": 1, "name": "Structure", "color": "#ff8000", "visible": True, "locked": False},
                       {"id": 2, "name": "Reference", "color": "#00ff00", "visible": True, "locked": True},
                       {"id": 3, "name": "Hidden", "color": "#0080ff", "visible": False, "locked": False}],
            "picks": [],
        }
        self.history = []
        self.patches = 0
        self.commits = 0

    def project(self, _):
        return copy.deepcopy(self.metadata)

    def volume(self, _):
        return self.source

    def mask(self, _):
        return self.labels

    def commit_mask(self, _, values, description):
        self.history.append(self.labels.copy())
        self.labels[:] = values
        self.metadata["revision"] += 1
        self.commits += 1
        return self.project(None)

    def commit_patch(self, _, axis, index, values, description):
        self.history.append(self.labels.copy())
        p.plane(self.labels, axis, index)[:] = values
        self.metadata["revision"] += 1
        self.patches += 1
        return self.project(None)

    def update(self, _, values):
        self.metadata.update(copy.deepcopy(values))
        self.metadata["revision"] += 1
        return self.project(None)


def decode(content):
    with Image.open(io.BytesIO(content)) as value:
        return np.array(value)


@pytest.mark.parametrize("axis,index,expected", [
    ("z", 2, lambda a: a[2, :, :]), ("y", 3, lambda a: a[:, 3, :]),
    ("x", 4, lambda a: a[:, :, 4]),
])
def test_plane_views_preserve_axis_mapping(axis, index, expected):
    volume = np.arange(5 * 6 * 7).reshape(5, 6, 7)
    view = p.plane(volume, axis, index)
    np.testing.assert_array_equal(view, expected(volume))
    assert np.shares_memory(volume, view)


@pytest.mark.parametrize("axis,index", [("q", 0), ("z", -1), ("x", 11), ("y", 1.2)])
def test_plane_rejects_invalid_coordinates(axis, index):
    with pytest.raises(ValueError):
        p.plane(np.zeros((5, 9, 11)), axis, index)


def test_contrast_averaging_gamma_and_invert_are_real_pixels():
    source = np.array([[[0, 1, 2]], [[2, 3, 4]], [[4, 5, 6]]], dtype=np.float32)
    workspace = MemoryWorkspace(source)
    result = decode(p.image(workspace, "fixture", {"index": 1, "average": 3, "low": 0, "high": 6}))
    np.testing.assert_array_equal(result, [[85, 128, 170]])
    gamma = decode(p.image(workspace, "fixture", {"index": 1, "low": 0, "high": 4, "gamma": 2}))
    np.testing.assert_array_equal(gamma, [[180, 221, 255]])
    inverted = decode(p.image(workspace, "fixture", {"index": 1, "low": 0, "high": 4, "invert": "true"}))
    np.testing.assert_array_equal(inverted, [[128, 64, 0]])
    np.testing.assert_array_equal(workspace.source, source)


@pytest.mark.parametrize("axis,index,shape", [("z", 1, (9, 11)), ("y", 1, (5, 11)), ("x", 1, (5, 9))])
def test_image_dimensions_follow_original_axes(axis, index, shape):
    workspace = MemoryWorkspace()
    result = decode(p.image(workspace, "fixture", {"axis": axis, "index": index}))
    assert result.shape == shape


def test_png_resize_preserves_full_plane_aspect():
    workspace = MemoryWorkspace(shape=(3, 60, 100))
    result = decode(p.image(workspace, "fixture", {"max_size": 25}))
    assert result.shape == (15, 25)


def test_nonfinite_values_render_without_crashing():
    source = np.array([[[0, np.nan], [np.inf, 1]]], dtype=np.float32)
    workspace = MemoryWorkspace(source)
    result = decode(p.image(workspace, "fixture", {"low": 0, "high": 1}))
    np.testing.assert_array_equal(result, [[0, 0], [0, 255]])


def test_overlay_colors_visibility_and_transparency():
    workspace = MemoryWorkspace()
    workspace.labels[2, 3, 4:7] = [1, 2, 3]
    result = decode(p.image(workspace, "fixture", {"index": 2}, overlay=True))
    assert tuple(result[3, 4]) == (255, 128, 0, 255)
    assert tuple(result[3, 5]) == (0, 255, 0, 255)
    assert tuple(result[3, 6]) == (0, 0, 0, 0)
    assert tuple(result[0, 0]) == (0, 0, 0, 0)


@pytest.mark.parametrize("axis,index,point,zyx", [
    ("z", 2, [4, 3], (2, 3, 4)), ("y", 3, [4, 2], (2, 3, 4)),
    ("x", 4, [3, 2], (2, 3, 4)),
])
def test_brush_coordinate_mapping_and_patch_commit(axis, index, point, zyx):
    workspace = MemoryWorkspace()
    source = workspace.source.copy()
    p.edit(workspace, "fixture", {"kind": "brush", "axis": axis, "index": index,
                                 "points": [point], "radius": 0.5, "label_id": 1})
    assert workspace.labels[zyx] == 1
    assert np.count_nonzero(workspace.labels) == 1
    assert workspace.patches == 1 and workspace.commits == 0
    assert not workspace.history[0].any()
    np.testing.assert_array_equal(workspace.source, source)


def test_brush_stroke_is_continuous_and_round_capped():
    workspace = MemoryWorkspace()
    p.edit(workspace, "fixture", {"index": 0, "points": [[2, 4], [8, 4]], "radius": 1})
    assert (workspace.labels[0, 4, 1:10] == 1).all()
    assert (workspace.labels[0, 3:6, 2:9] == 1).all()
    assert workspace.labels[0, 2, 2] == 0


def test_locked_labels_are_protected_and_erase_only_affects_active_class():
    workspace = MemoryWorkspace()
    workspace.labels[0, 4, 4] = 2
    p.edit(workspace, "fixture", {"index": 0, "points": [[4, 4]], "radius": 2})
    assert workspace.labels[0, 4, 4] == 2
    assert workspace.labels[0, 4, 3] == 1
    workspace.labels[0, 4, 3] = 3
    p.edit(workspace, "fixture", {"kind": "erase", "index": 0, "points": [[4, 4]], "radius": 3})
    assert workspace.labels[0, 4, 4] == 2 and workspace.labels[0, 4, 3] == 3
    assert (workspace.labels != 1).all()
    with pytest.raises(ValueError, match="locked"):
        p.edit(workspace, "fixture", {"label_id": 2, "points": [[1, 1]]})


def test_polygon_fills_interior_and_not_outside():
    workspace = MemoryWorkspace()
    p.edit(workspace, "fixture", {"kind": "polygon", "index": 1,
                                 "points": [[2, 2], [7, 2], [7, 6], [2, 6]]})
    assert workspace.labels[1, 3, 4] == 1
    assert workspace.labels[1, 1, 4] == 0
    assert np.count_nonzero(workspace.labels) == 30


def test_slice_and_volume_threshold_replace_active_label_only():
    workspace = MemoryWorkspace(np.arange(24).reshape(2, 3, 4))
    workspace.labels[0, 0, 0] = 1
    workspace.labels[0, 1, 2] = 2
    p.edit(workspace, "fixture", {"kind": "threshold", "index": 0, "low": 4, "high": 8})
    assert workspace.labels[0, 0, 0] == 0
    assert workspace.labels[0, 1, 2] == 2
    assert np.count_nonzero(workspace.labels == 1) == 4
    assert not workspace.labels[1].any()
    p.edit(workspace, "fixture", {"kind": "threshold", "scope": "volume", "low": 10, "high": 23})
    assert np.count_nonzero(workspace.labels == 1) == 14
    assert workspace.labels[0, 1, 2] == 2
    assert workspace.commits == 1 and workspace.patches == 1


@pytest.mark.parametrize("scope", ["slice", "volume"])
@pytest.mark.parametrize("low,high", [(1 + 2**-30, 2), (0, 1 - 2**-30)])
def test_threshold_preserves_numeric_bounds_finer_than_float32(scope, low, high):
    workspace = MemoryWorkspace(np.ones((2, 2, 2), dtype=np.float32))
    workspace.labels[:] = 1
    settings = {"kind": "threshold", "axis": "z", "index": 0, "label_id": 1,
                "scope": scope, "low": low, "high": high}
    preview = decode(p.threshold_image(workspace, "fixture", settings))
    assert not preview[..., 3].any()
    assert (workspace.labels == 1).all()
    p.edit(workspace, "fixture", settings)
    assert not workspace.labels[0].any()
    assert np.all(workspace.labels[1] == (1 if scope == "slice" else 0))


def test_region_grow_preserves_tolerance_finer_than_float32():
    workspace = MemoryWorkspace(np.array([[[0, 1]]], dtype=np.float32))
    p.edit(workspace, "fixture", {"kind": "grow", "point": [0, 0], "tolerance": 1 - 2**-30})
    np.testing.assert_array_equal(workspace.labels, [[[1, 0]]])


def test_region_grow_stays_connected_and_locked_labels_block_it():
    source = np.zeros((1, 7, 9), dtype=np.float32)
    source[0, 1:6, 1:4] = 5
    source[0, 1:6, 5:8] = 5
    workspace = MemoryWorkspace(source)
    workspace.labels[0, 3, 1:4] = 2
    p.edit(workspace, "fixture", {"kind": "grow", "point": [2, 2], "tolerance": 0.1})
    assert (workspace.labels[0, 1:3, 1:4] == 1).all()
    assert (workspace.labels[0, 4:6, 1:4] == 0).all()
    assert (workspace.labels[0, 1:6, 5:8] == 0).all()


@pytest.mark.parametrize("operation", ["close", "open", "dilate", "erode", "fill", "remove_small"])
def test_morphology_preserves_locked_voxels(operation):
    workspace = MemoryWorkspace()
    workspace.labels[2, 2:7, 2:7] = 1
    workspace.labels[2, 4, 4] = 2
    p.edit(workspace, "fixture", {"kind": "morphology", "operation": operation, "index": 2})
    assert workspace.labels[2, 4, 4] == 2


def test_remove_small_uses_connectivity_and_component_size():
    workspace = MemoryWorkspace()
    workspace.labels[0, 1, 1] = 1
    workspace.labels[0, 4:6, 4:6] = 1
    p.edit(workspace, "fixture", {"kind": "morphology", "index": 0,
                                 "operation": "remove_small", "min_size": 3})
    assert workspace.labels[0, 1, 1] == 0
    assert np.count_nonzero(workspace.labels == 1) == 4


def test_interpolation_fills_between_endpoints_and_preserves_locked_regions():
    workspace = MemoryWorkspace()
    workspace.labels[0, 2:7, 2:7] = 1
    workspace.labels[4, 2:7, 2:7] = 1
    workspace.labels[2, 4, 4] = 2
    p.edit(workspace, "fixture", {"kind": "interpolate", "first": 0, "last": 4})
    assert (workspace.labels[:, 3, 3] == 1).all()
    assert workspace.labels[2, 4, 4] == 2
    assert np.count_nonzero(workspace.labels == 1) == 124
    assert workspace.commits == 1


@pytest.mark.parametrize("axis", ["x", "y", "z"])
def test_interpolation_handles_every_axis_and_full_slice_edges(axis):
    workspace = MemoryWorkspace(shape=(7, 7, 7))
    p.plane(workspace.labels, axis, 0)[:] = 1
    p.plane(workspace.labels, axis, 6)[:] = 1
    p.edit(workspace, "fixture", {"kind": "interpolate", "axis": axis, "first": 0, "last": 6})
    assert (workspace.labels == 1).all()


def test_volume_morphology_reaches_adjacent_slices_and_remains_reversible():
    workspace = MemoryWorkspace()
    workspace.labels[2, 4, 5] = 1
    p.edit(workspace, "fixture", {"kind": "morphology", "scope": "volume", "operation": "dilate"})
    assert np.count_nonzero(workspace.labels == 1) == 7
    assert workspace.labels[1, 4, 5] == 1 and workspace.labels[3, 4, 5] == 1
    assert np.count_nonzero(workspace.history[0]) == 1
    assert workspace.commits == 1


def test_failed_scratch_allocation_preserves_annotations_and_history(monkeypatch):
    workspace = MemoryWorkspace()
    def fail(*args, **kwargs):
        raise MemoryError("synthetic allocation failure")
    monkeypatch.setattr(p._Scratch, "array", fail)
    with pytest.raises(ValueError, match="available RAM"):
        p.edit(workspace, "fixture", {"kind": "threshold", "scope": "volume", "low": 0, "high": 99})
    assert not workspace.labels.any() and not workspace.history
    p.edit(workspace, "fixture", {"kind": "brush", "points": [[1, 1]], "radius": 1})
    assert workspace.labels.any()


def test_histogram_uses_raw_averaged_values_and_returns_percentiles():
    workspace = MemoryWorkspace(np.array([[[0, 2]], [[2, 4]], [[4, 6]], [[6, 8]]], dtype=np.float32))
    result = p.histogram(workspace, "fixture", {"index": 1, "average": 2, "bins": 96,
                                               "low": -100, "high": -50, "gamma": 20, "invert": True})
    assert len(result["counts"]) == 96 and sum(result["counts"]) == 2
    assert (result["min"], result["max"]) == (3, 5)
    np.testing.assert_allclose([result["p2"], result["p98"]], [3.04, 4.96])
    assert result["samples"] == 2 and result["sampled"] is False


def test_histogram_constant_and_empty_finite_planes():
    workspace = MemoryWorkspace(np.full((1, 2, 3), 5, dtype=np.float32))
    result = p.histogram(workspace, "fixture", {})
    assert result["min"] < 5 < result["max"]
    assert result["p2"] == result["p98"] == 5
    assert sum(result["counts"]) == 6
    workspace.source = np.full((1, 2, 3), np.nan, dtype=np.float32)
    result = p.histogram(workspace, "fixture", {})
    assert result["counts"] == [0] * 64 and result["samples"] == 0


def test_renderer_and_histogram_sample_before_source_cache_allocation():
    workspace = MemoryWorkspace(shape=(2, 1, 4000))
    calls = []
    def source_plane(identity, axis, index, stride=1):
        calls.append((axis, index, stride))
        return p.plane(workspace.source, axis, index)[::stride, ::stride]
    workspace.source_plane = source_plane
    p.image(workspace, "fixture", {"axis": "z", "index": 1})
    p.histogram(workspace, "fixture", {"axis": "z", "index": 1})
    assert calls and all(call[2] == 3 for call in calls)


def test_averaging_accepts_more_than_101_slices_and_clips_even_counts():
    workspace = MemoryWorkspace(np.arange(130, dtype=np.float32).reshape(130, 1, 1))
    result = p.histogram(workspace, "fixture", {"index": 64, "average": 130})
    assert result["p2"] == result["p98"] == 64.5
    result = p.histogram(workspace, "fixture", {"index": 0, "average": 4})
    assert result["p2"] == 1  # Even extra plane is on +Z; clipped indices are 0,1,2.


@pytest.mark.parametrize("operation", ["close", "open", "dilate", "erode", "fill", "remove_small"])
def test_chunked_volume_morphology_matches_global_scipy_at_slab_boundaries(monkeypatch, operation):
    rng = np.random.default_rng(4)
    workspace = MemoryWorkspace(shape=(13, 12, 11))
    selected = rng.random(workspace.labels.shape) > 0.55
    selected[2:11, 2:10, 2:9] = True
    selected[5:7, 5:7, 5:7] = False
    workspace.labels[selected] = 1
    workspace.labels[6, 4, 4] = 2
    initial = workspace.labels.copy()
    settings = {"kind": "morphology", "operation": operation, "scope": "volume", "iterations": 2, "min_size": 4}
    expected = p._morphology(initial == 1, settings)
    monkeypatch.setattr(p, "CHUNK_VOXELS", 2 * 12 * 11)
    p.edit(workspace, "fixture", settings)
    np.testing.assert_array_equal(workspace.labels == 1, expected & (initial != 2))
    assert workspace.labels[6, 4, 4] == 2


def test_chunked_component_picks_match_global_centroids_and_intensity_scores(monkeypatch):
    workspace = MemoryWorkspace(shape=(11, 9, 8))
    workspace.labels[1:8, 1:4, 2:6] = 1
    workspace.labels[8:11, 6:9, 0:2] = 1
    workspace.labels[0, 0, 0] = 1
    components, count = ndi.label(workspace.labels == 1)
    sizes = np.bincount(components.ravel())
    ids = sorted(range(1, count + 1), key=lambda value: (-sizes[value], value))
    centers = ndi.center_of_mass(workspace.labels == 1, components, ids)
    means = ndi.mean(workspace.source, components, ids)
    monkeypatch.setattr(p, "CHUNK_VOXELS", 9 * 8)
    result = p.pick(workspace, "fixture", {"method": "components"})["picks"]
    np.testing.assert_allclose([[item["z"], item["y"], item["x"]] for item in result], centers)
    np.testing.assert_allclose([item["score"] for item in result], means)
    assert p.statistics(workspace, "fixture")["labels"][0]["components"] == count


def test_chunked_peaks_match_global_isolated_maxima_across_boundaries(monkeypatch):
    rng = np.random.default_rng(8)
    source = rng.normal(size=(17, 13, 11)).astype(np.float32)
    source[7, 6, 5] = 20
    source[8, 6, 5] = 15
    workspace = MemoryWorkspace(source)
    expected = peak_local_max(source, min_distance=2, threshold_abs=2, exclude_border=False, num_peaks=25)
    monkeypatch.setattr(p, "CHUNK_VOXELS", 2 * 13 * 11)
    result = p.pick(workspace, "fixture", {"method": "peaks", "min_distance": 2,
                                          "threshold": 2, "max_count": 25})["picks"]
    assert {(item["z"], item["y"], item["x"]) for item in result} == {tuple(point) for point in expected}


def test_disk_full_processing_failure_is_actionable_and_cleans_scratch(tmp_path, monkeypatch):
    workspace = MemoryWorkspace()
    workspace.root = tmp_path
    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "synthetic disk allocation failure")
    monkeypatch.setattr(p._Scratch, "array", fail)
    with pytest.raises(ValueError, match="disk space"):
        p.edit(workspace, "fixture", {"kind": "threshold", "scope": "volume", "low": 0, "high": 100})
    assert not workspace.labels.any() and not workspace.history
    assert list(tmp_path.iterdir()) == []


def test_sparse_volume_above_previous_512_cubed_cap_threshold_statistics_and_picks(tmp_path):
    shape = (513, 512, 512)
    workspace = MemoryWorkspace(shape=(1, 1, 1))
    workspace.root = tmp_path
    workspace.source = np.memmap(tmp_path / "source.bin", dtype=np.uint8, mode="w+", shape=shape)
    workspace.labels = np.memmap(tmp_path / "labels.bin", dtype=np.uint16, mode="w+", shape=shape)
    workspace.source[-1, -1, -1] = 7
    workspace.source.flush()
    workspace.source.flags.writeable = False
    workspace.metadata["shape"] = list(shape)
    workspace.metadata["stats"] = {"p2": 0, "p98": 7}
    def commit(identity, values, description):
        assert isinstance(values, np.memmap)
        for start, stop in p._slabs(shape):
            workspace.labels[start:stop] = values[start:stop]
        workspace.metadata["revision"] += 1
        return workspace.project(identity)
    workspace.commit_mask = commit
    try:
        p.edit(workspace, "fixture", {"kind": "threshold", "scope": "volume", "low": 7, "high": 7})
        assert workspace.labels[-1, -1, -1] == 1
        stats = p.statistics(workspace, "fixture")["labels"][0]
        assert stats["count"] == stats["components"] == 1
        assert stats["centroid"] == [511, 511, 512]
        picked = p.pick(workspace, "fixture", {"method": "components"})["picks"]
        assert len(picked) == 1 and picked[0]["z"] == 512 and picked[0]["score"] == 7
        assert not list(tmp_path.glob(".processing-*"))
    finally:
        workspace.source._mmap.close()
        workspace.labels._mmap.close()


def test_mesh_physical_xyz_coordinates_and_hidden_labels():
    workspace = MemoryWorkspace()
    workspace.labels[1:4, 2:6, 3:8] = 1
    workspace.labels[0, 0, 0] = 3
    result = p.mesh(workspace, "fixture")
    assert result["bounds"] == [22, 27, 25]
    assert result["origin"] == [10, 20, 30]
    assert len(result["meshes"]) == 1
    surface = result["meshes"][0]
    vertices = np.array(surface["vertices"]).reshape(-1, 3)
    np.testing.assert_allclose(vertices.min(axis=0), [15, 24.5, 32.5])
    np.testing.assert_allclose(vertices.max(axis=0), [25, 36.5, 47.5])
    faces = np.array(surface["faces"]).reshape(-1, 3)
    assert len(faces) > 0 and faces.min() >= 0 and faces.max() < len(vertices)
    triangles = vertices[faces]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    from_center = triangles.mean(axis=1) - vertices.mean(axis=0)
    assert ((normals * from_center).sum(axis=1) > 0).all()


def test_mesh_empty_and_edge_touching_labels_are_valid():
    workspace = MemoryWorkspace(shape=(1, 6, 6))
    assert p.mesh(workspace, "fixture")["meshes"] == []
    workspace.labels[:] = 1
    assert p.mesh(workspace, "fixture")["meshes"][0]["faces"]


def test_component_picks_have_centroids_classes_scores_and_no_duplicates():
    workspace = MemoryWorkspace()
    workspace.labels[1:3, 2:4, 4:6] = 1
    workspace.labels[4, 8, 10] = 1
    result = p.pick(workspace, "fixture", {"method": "components", "label_id": 1})
    assert len(result["picks"]) == 2
    large = result["picks"][0]
    assert (large["x"], large["y"], large["z"]) == (4.5, 2.5, 1.5)
    assert large["class_id"] == 1 and large["size"] == 8
    assert large["score"] == np.mean(workspace.source[1:3, 2:4, 4:6])
    assert len(p.pick(workspace, "fixture", {"method": "components"})["picks"]) == 2


def test_peak_picks_respect_distance_threshold_and_maximum():
    source = np.zeros((12, 12, 12), dtype=np.float32)
    source[2, 3, 4] = 10
    source[8, 7, 6] = 9
    source[2, 3, 5] = 8
    workspace = MemoryWorkspace(source)
    result = p.pick(workspace, "fixture", {"method": "peaks", "min_distance": 2,
                                          "threshold": 5, "max_count": 1})
    assert len(result["picks"]) == 1
    assert result["picks"][0]["x"] == 4
    assert result["picks"][0]["y"] == 3
    assert result["picks"][0]["z"] == 2
    assert result["picks"][0]["score"] == 10


def test_statistics_count_connectivity_centroid_and_physical_volume():
    workspace = MemoryWorkspace()
    workspace.labels[1:3, 2:4, 4:6] = 1
    workspace.labels[4, 8, 10] = 1
    results = p.statistics(workspace, "fixture")["labels"]
    first = results[0]
    assert first["count"] == 9 and first["components"] == 2
    assert first["volume_nm3"] == 270
    np.testing.assert_allclose(first["centroid"], [(4.5 * 8 + 10) / 9, (2.5 * 8 + 8) / 9, (1.5 * 8 + 4) / 9])
    np.testing.assert_allclose(first["centroid_nm"], np.array(first["centroid"]) * [2, 3, 5] + [10, 20, 30])
    assert results[1]["centroid"] is None and results[1]["count"] == 0


@pytest.mark.parametrize("data", [
    {"radius": -1, "points": [[1, 1]]}, {"points": [[float("nan"), 1]]},
    {"points": [[1, 1]], "label_id": 99}, {"kind": "unknown"},
    {"kind": "threshold", "low": 10, "high": 1},
    {"kind": "interpolate", "first": 0, "last": 1},
    {"kind": "grow", "point": [100, 100]},
])
def test_invalid_edits_leave_labels_and_history_untouched(data):
    workspace = MemoryWorkspace()
    with pytest.raises(ValueError):
        p.edit(workspace, "fixture", data)
    assert not workspace.labels.any()
    assert not workspace.history


def test_unchanged_edit_does_not_create_history():
    workspace = MemoryWorkspace()
    p.edit(workspace, "fixture", {"kind": "erase", "points": [[2, 2]], "radius": 2})
    assert not workspace.history
