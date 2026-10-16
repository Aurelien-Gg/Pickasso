"""Thin-label continuity and calibrated, bounded occupancy surface previews."""
import numpy as np
import pytest
from scipy import ndimage as ndi, sparse
from scipy.sparse.csgraph import connected_components

from pickasso import processing as p
from test_processing import MemoryWorkspace


def topology(surface):
    vertices = np.asarray(surface["vertices"]).reshape(-1, 3)
    faces = np.asarray(surface["faces"]).reshape(-1, 3)
    edges = np.unique(np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1), axis=0)
    graph = sparse.coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(vertices), len(vertices)))
    components = connected_components(graph, directed=False)[0]
    return components, len(vertices) - len(edges) + len(faces)


def test_single_voxel_membrane_between_old_sample_planes_is_not_erased():
    workspace = MemoryWorkspace(shape=(132, 9, 11))
    workspace.labels[1] = 1
    original = workspace.labels.copy()
    assert not workspace.labels[::2, ::2, ::2].any()
    result = p.mesh(workspace, "fixture", {"max_size": 128})
    assert result["step"] == 2 and result["sampling"] == "occupancy"
    assert len(result["meshes"]) == 1
    assert topology(result["meshes"][0]) == (1, 2)
    np.testing.assert_array_equal(workspace.labels, original)
    assert not workspace.history


@pytest.mark.parametrize("slanted_z", [False, True])
def test_diagonal_thin_membrane_remains_one_surface_above_128_voxels(slanted_z):
    workspace = MemoryWorkspace(shape=(7, 260, 260))
    z, y = np.indices(workspace.labels.shape[:2])
    x = y // 4 + (z // 3 if slanted_z else 0) + 20
    workspace.labels[z, y, x] = 1
    old = workspace.labels[::3, ::3, ::3] == 1
    assert ndi.label(old)[1] > 20  # Point sampling produced regularly spaced strips.
    pooled = p._mesh_occupancy(workspace.labels, 1, 3)
    assert ndi.label(pooled)[1] == 1
    result = p.mesh(workspace, "fixture", {"max_size": 128})
    assert result["step"] == 3
    assert topology(result["meshes"][0])[0] == 1


def test_resolvable_hole_in_thin_membrane_remains_a_hole():
    workspace = MemoryWorkspace(shape=(5, 260, 260))
    workspace.labels[2, 20:240, 20:240] = 1
    workspace.labels[2, 100:160, 100:160] = 0
    result = p.mesh(workspace, "fixture", {"max_size": 128})
    # One closed surface with one handle: the actual opening is still present.
    assert topology(result["meshes"][0]) == (1, 0)
    assert not p._mesh_occupancy(workspace.labels, 1, result["step"])[0, 40:50, 40:50].any()


def test_pooling_preserves_independent_materials_in_the_same_preview_block():
    workspace = MemoryWorkspace(shape=(132, 9, 11))
    workspace.labels[0, 0, 0] = 1
    workspace.labels[1, 1, 1] = 2
    workspace.labels[3, 3, 3] = 3  # Hidden in both the old and new material tables.
    result = p.mesh(workspace, "fixture", {"max_size": 128})
    assert {surface["label_id"] for surface in result["meshes"]} == {1, 2}


def test_partial_blocks_use_actual_physical_extent_and_outward_winding():
    workspace = MemoryWorkspace(shape=(11, 17, 23))
    workspace.labels[:] = 1
    result = p.mesh(workspace, "fixture", {"max_size": 8})
    assert result["step"] == 3 and result["requested_max_size"] == 8
    assert result["preview_shape"] == [4, 6, 8]
    surface = result["meshes"][0]
    vertices = np.asarray(surface["vertices"]).reshape(-1, 3)
    spacing = np.asarray(workspace.metadata["voxel_size"])
    origin = np.asarray(workspace.metadata["origin"])
    np.testing.assert_allclose(vertices.min(axis=0), origin - .5 * spacing)
    np.testing.assert_allclose(vertices.max(axis=0), origin + (np.asarray(workspace.labels.shape[::-1]) - .5) * spacing)
    faces = np.asarray(surface["faces"]).reshape(-1, 3)
    triangles = vertices[faces]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    assert np.all(np.sum(normals * (triangles.mean(axis=1) - vertices.mean(axis=0)), axis=1) > 0)


def test_triangle_budget_coarsens_without_omitting_a_thin_material(monkeypatch):
    workspace = MemoryWorkspace(shape=(65, 65, 65))
    workspace.labels[1, :, :] = 1
    workspace.labels[63, :, :] = 2
    monkeypatch.setattr(p, "MAX_MESH_FACES", 1200)
    result = p.mesh(workspace, "fixture")
    assert result["step"] > 1
    assert {surface["label_id"] for surface in result["meshes"]} == {1, 2}
    assert sum(len(surface["faces"]) // 3 for surface in result["meshes"]) <= 1200
    assert all(topology(surface)[0] == 1 for surface in result["meshes"])


def test_dense_noise_is_coarsened_before_allocating_an_oversized_mesh(monkeypatch):
    workspace = MemoryWorkspace(shape=(65, 65, 65))
    workspace.labels[(np.indices(workspace.labels.shape).sum(axis=0) % 2) == 0] = 1
    assert p._mesh_edge_crossings(workspace.labels == 1) > p.MAX_MESH_FACES
    original = p.marching_cubes
    calls = []
    def bounded(binary, *args, **kwargs):
        crossings = p._mesh_edge_crossings(binary[1:-1, 1:-1, 1:-1] > 0)
        assert crossings <= p.MAX_MESH_FACES
        calls.append(crossings)
        return original(binary, *args, **kwargs)
    monkeypatch.setattr(p, "marching_cubes", bounded)
    result = p.mesh(workspace, "fixture")
    assert result["step"] > 1 and calls
    assert sum(len(surface["faces"]) // 3 for surface in result["meshes"]) <= p.MAX_MESH_FACES


@pytest.mark.parametrize("invalid", [0, 7, 513, 128.5, "bad"])
def test_invalid_surface_detail_is_rejected(invalid):
    with pytest.raises(ValueError, match="surface detail"):
        p.mesh(MemoryWorkspace(), "fixture", {"max_size": invalid})
