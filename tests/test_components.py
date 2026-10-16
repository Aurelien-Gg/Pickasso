from concurrent.futures import ThreadPoolExecutor
import threading

import numpy as np
import pytest

from pickasso.components import components


class Workspace:
    def __init__(self, root, mask):
        self.root = root
        self.lock = threading.RLock()
        self.labels = mask
        self.revision = 7

    def mask(self, _):
        return self.labels

    def project(self, _):
        return {"revision": self.revision, "shape": list(self.labels.shape),
                "voxel_size": [2, 3, 5], "origin": [10, -20, 30],
                "labels": [{"id": 1, "name": "Shell", "visible": False},
                           {"id": 2, "name": "Reference", "locked": True},
                           {"id": 3, "name": "Empty"}]}

    def volume(self, _):
        raise AssertionError("Connected components must not open intensity data")


@pytest.fixture
def workspace(tmp_path):
    mask = np.zeros((5, 8, 11), np.uint16)
    mask[1, 2:5, 3:6] = 1
    mask[1, 3, 4] = 0  # Ring centroid is unoccupied.
    mask[3, 6, 9] = 1
    mask[2:4, 1:3, 1:3] = 2
    return Workspace(tmp_path, mask)


def test_geometry_calibration_occupied_position_and_read_only(workspace):
    before = workspace.labels.copy()
    result = components(workspace, 'fixture')
    assert result['total'] == result['unfiltered_total'] == 3
    assert result['revision'] == 7
    assert [row['count'] for row in result['components']] == [8, 8, 1]
    ring = result['components'][0]
    assert ring['label_id'] == 1
    assert ring['bounds'] == {'min': [3, 2, 1], 'max': [6, 5, 2]}
    assert ring['centroidXYZ'] == [4, 3, 1]
    assert ring['centroid_nm'] == [18, -11, 35]
    assert ring['physical_volume_nm3'] == 240
    x, y, z = ring['positionXYZ']
    assert workspace.labels[z, y, x] == 1
    assert ring['positionXYZ'] != ring['centroidXYZ']
    np.testing.assert_array_equal(workspace.labels, before)
    assert workspace.revision == 7
    assert not list(workspace.root.iterdir())


@pytest.mark.parametrize('connectivity,expected', [(6, 3), (18, 2), (26, 1)])
def test_face_edge_corner_connectivity(tmp_path, connectivity, expected):
    mask = np.zeros((3, 4, 5), np.uint16)
    mask[0, 0, 0] = mask[0, 1, 1] = mask[1, 2, 2] = 1
    result = components(Workspace(tmp_path, mask), 'fixture', {'connectivity': connectivity})
    assert result['total'] == expected
    assert sum(row['count'] for row in result['components']) == 3


def test_pagination_search_size_and_empty_classes(workspace):
    full = components(workspace, 'fixture')
    page = components(workspace, 'fixture', {'offset': 1, 'limit': 1})
    assert page['total'] == 3
    assert page['components'] == full['components'][1:2]
    assert components(workspace, 'fixture', {'query': 'ReFeReNcE'})['total'] == 1
    assert components(workspace, 'fixture', {'query': '1:2'})['components'][0]['count'] == 1
    filtered = components(workspace, 'fixture', {'min_size': 2, 'label_id': 1})
    assert filtered['total'] == 1
    assert filtered['unfiltered_total'] == 2
    assert filtered['components'][0]['id'] == full['components'][0]['id']
    assert components(workspace, 'fixture', {'label_id': 3})['components'] == []
    assert components(workspace, 'fixture', {'offset': 100})['components'] == []
    assert components(workspace, 'fixture', {'query': 'missing'})['total'] == 0


def test_revisions_are_not_served_from_stale_cache(workspace):
    assert components(workspace, 'fixture', {'label_id': 1})['total'] == 2
    workspace.labels[3, 6, 9] = 0
    workspace.revision += 1
    result = components(workspace, 'fixture', {'label_id': 1})
    assert result['total'] == 1
    assert result['revision'] == 8


def test_component_statistics_cross_chunk_boundaries(workspace, monkeypatch):
    import pickasso.components as module
    expected = components(workspace, 'fixture')
    monkeypatch.setattr(module, 'CHUNK', 3)
    assert components(workspace, 'fixture') == expected
    assert components(workspace, 'fixture', {'offset': 10**30})['components'] == []


def test_disk_scratch_is_cropped_to_class_bounds(tmp_path, monkeypatch):
    from pickasso import processing
    path = tmp_path / 'mask.npy'
    mask = np.lib.format.open_memmap(path, mode='w+', dtype=np.uint16, shape=(70, 90, 110))
    mask[:] = 0
    mask[21:24, 32:37, 43:47] = 1
    allocated = []
    original = processing._Scratch.array
    def track(self, shape, dtype):
        allocated.append(tuple(shape))
        return original(self, shape, dtype)
    monkeypatch.setattr(processing._Scratch, 'array', track)
    result = components(Workspace(tmp_path, mask), 'fixture')
    assert result['components'][0]['count'] == 60
    assert (3, 5, 4) in allocated
    # One private uint16 capture decouples analysis from edits/deletion. The
    # heavier binary and component maps still use each class's cropped bounds.
    assert allocated.count(tuple(mask.shape)) == 1
    assert list(tmp_path.iterdir()) == [path]
    mask._mmap.close()


@pytest.mark.parametrize('params', [
    {'connectivity': 7}, {'connectivity': 'x'}, {'min_size': 0}, {'min_size': 1.5},
    {'offset': -1}, {'limit': 0}, {'limit': 501}, {'label_id': 65535}, {'query': 'a' * 201},
])
def test_invalid_parameters(workspace, params):
    with pytest.raises(ValueError):
        components(workspace, 'fixture', params)


def test_scratch_is_removed_after_failure(workspace, monkeypatch):
    from pickasso import processing
    def fail(*args, **kwargs):
        raise RuntimeError('injected label failure')
    monkeypatch.setattr(processing.ndi, 'label', fail)
    with pytest.raises(RuntimeError, match='injected'):
        components(workspace, 'fixture')
    assert not list(workspace.root.iterdir())


def test_analysis_releases_lock_and_preserves_captured_revision(workspace, monkeypatch):
    import pickasso.components as module
    entered, proceed = threading.Event(), threading.Event()
    original = module._analyze
    expected = components(workspace, 'fixture')

    def gated(*args):
        assert not args[3].flags.writeable
        entered.set()
        assert proceed.wait(5), 'Timed out waiting for the concurrent edit'
        return original(*args)

    monkeypatch.setattr(module, '_analyze', gated)
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(components, workspace, 'fixture')
        try:
            assert entered.wait(5)
            assert workspace.lock.acquire(timeout=1), 'Component analysis retained the workspace lock'
            try:
                workspace.labels[:] = 0
                workspace.revision += 1
            finally:
                workspace.lock.release()
        finally:
            proceed.set()
        assert task.result(timeout=5) == expected
    assert workspace.revision == 8
    assert not list(workspace.root.iterdir())


@pytest.mark.parametrize('frozen', [False, True])
def test_captured_analysis_survives_project_or_snapshot_deletion(tmp_path, monkeypatch, frozen):
    import pickasso.components as module
    from pickasso.workspace import Workspace as RealWorkspace
    ws = RealWorkspace(tmp_path / 'workspace')
    source = tmp_path / 'source.npy'
    np.save(source, np.ones((5, 8, 11), np.float32))
    project = ws.import_volume(source, voxel_size=[2, 3, 5])
    pid = project['id']
    mask = np.zeros((5, 8, 11), np.uint16)
    mask[1:3, 2:5, 3:7] = 1
    ws.commit_mask(pid, mask, 'Synthetic labels')
    params = {}
    if frozen:
        snapshot = ws.save_label_snapshot(pid, 'Frozen classes')
        params['snapshot_id'] = snapshot['id']
        ws.commit_mask(pid, np.zeros_like(mask), 'Clear working labels')
    expected = components(ws, pid, params)
    if frozen:
        assert expected['revision'] == snapshot['source_revision']
        assert expected['snapshot_id'] == snapshot['id']
    entered, proceed = threading.Event(), threading.Event()
    original = module._analyze

    def gated(*args):
        entered.set()
        assert proceed.wait(5), 'Timed out waiting for object deletion'
        return original(*args)

    monkeypatch.setattr(module, '_analyze', gated)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(components, ws, pid, params)
            try:
                assert entered.wait(5)
                assert ws.lock.acquire(timeout=1), 'Frozen analysis retained the workspace lock'
                try:
                    if frozen:
                        ws.remove_label_snapshot(pid, snapshot['id'])
                    else:
                        ws.remove(pid)
                finally:
                    ws.lock.release()
            finally:
                proceed.set()
            assert task.result(timeout=5) == expected
        assert not list(ws.root.glob('.processing-*'))
        assert not list(ws.root.glob('.component-index-*'))
    finally:
        ws.close()
