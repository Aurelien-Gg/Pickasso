"""HTTP review of saved numeric scores without running a model worker."""
import http.client
import io
import json
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import numpy as np
from PIL import Image
import pytest

from pickasso.jobs import Jobs, validate_settings
from pickasso.processing import plane
from pickasso.server import make_handler
from pickasso.workspace import Workspace


@pytest.fixture
def review(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    source = tmp_path / "source.npy"
    shape = (4, 6, 8)
    np.save(source, np.zeros(shape, np.float32))
    project = workspace.import_volume(source)
    identity = project["id"]
    labels = [
        {"id": 1, "name": "Target", "color": "#123456", "visible": True, "locked": False},
        {"id": 2, "name": "Protected", "color": "#abcdef", "visible": True, "locked": False},
        {"id": 3, "name": "Other", "color": "#ff00ff", "visible": True, "locked": False},
    ]
    workspace.update(identity, {"labels": labels})
    original = np.zeros(shape, np.uint16)
    original[0, 0, 0] = 1
    original[2, 3, 4] = 2
    original[1, 0, 0] = 3
    workspace.commit_mask(identity, original, "Existing edits")
    labels[1]["locked"] = True
    workspace.update(identity, {"labels": labels})
    scores = np.full(shape, -1e6, np.float32)
    scores[2, 2, 3], scores[2, 3, 4], scores[2, 4, 5] = .25, .75, 2
    scores[1, 2, :3] = [np.nan, np.inf, -np.inf]
    job_id = uuid.uuid4().hex
    directory = workspace.root / "jobs" / job_id
    directory.mkdir(parents=True)
    np.save(directory / "scores.npy", scores)
    np.save(directory / "result.npy", (np.isfinite(scores) & (scores > 0)).astype(np.uint8))
    record = {"id": job_id, "project_id": identity, "project_name": project["name"],
              "kind": "etsam", "status": "completed", "settings": validate_settings({}, shape),
              "shape": list(shape), "created": "2026-01-01T00:00:00Z", "applied": False,
              "message": "Synthetic saved-score fixture", "progress": 1}
    (directory / "job.json").write_text(json.dumps(record), encoding="utf-8")
    jobs = Jobs(workspace, worker_python=sys.executable, etsam_repo=tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, jobs, token="review-token"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None, token="review-token", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        connection.request("POST" if body is not None else "GET", path,
                           body=json.dumps(body) if body is not None else None,
                           headers={"X-Pickasso-Token": token, **(headers or {})})
        response = connection.getresponse()
        payload = response.read()
        if response.getheader("Content-Type") == "application/json":
            payload = json.loads(payload)
        status = response.status
        connection.close()
        return status, payload

    yield {"request": request, "workspace": workspace, "jobs": jobs, "id": identity,
           "job_id": job_id, "scores": scores, "original": original, "directory": directory}
    server.shutdown()
    server.server_close()
    thread.join()
    jobs.close()
    workspace.close()


def preview(review, **params):
    return review["request"](f"/api/jobs/{review['job_id']}/preview?{urlencode(params)}")


def apply(review, **data):
    return review["request"](f"/api/jobs/{review['job_id']}/apply", data)


def test_preview_http_axis_selection_rgba_and_no_mutation(review):
    workspace, identity, scores = review["workspace"], review["id"], review["scores"]
    revision = workspace.project(identity)["revision"]
    selected = np.isfinite(scores) & (scores != -1e6) & (scores > .5)
    for axis, index in (("z", 2), ("y", 3), ("x", 4)):
        status, png = preview(review, axis=axis, index=index, threshold=.5, label_id=1)
        assert status == 200 and png.startswith(b"\x89PNG")
        pixels = np.asarray(Image.open(io.BytesIO(png)))
        expected = plane(selected, axis, index)
        assert pixels.shape == (*expected.shape, 4)
        np.testing.assert_array_equal(pixels[..., 3] > 0, expected)
        np.testing.assert_array_equal(pixels[expected], np.tile([18, 52, 86, 255], (expected.sum(), 1)))
    assert workspace.project(identity)["revision"] == revision
    np.testing.assert_array_equal(workspace.mask(identity), review["original"])
    assert not review["jobs"].list()[0]["applied"]


def test_preview_http_bounds_invalid_values_and_request_boundary(review):
    for params in ({"axis": "bad"}, {"axis": "z", "index": -1}, {"axis": "z", "index": .5},
                   {"axis": "z", "index": 4}, {"threshold": "nan"}, {"label_id": 9},
                   {"label_id": 1.5}, {"max_size": 0}):
        assert preview(review, **params)[0] == 400
    path = f"/api/jobs/{review['job_id']}/preview"
    assert review["request"](path, headers={"Host": "evil.example"})[0] == 403
    assert review["request"](path, headers={"Origin": "https://evil.example"})[0] == 403
    status, png = preview(review, axis="z", index=2, max_size=4)
    assert status == 200 and Image.open(io.BytesIO(png)).size == (4, 3)


def test_apply_http_requires_token_and_rejects_fractional_target_without_mutation(review):
    workspace, identity = review["workspace"], review["id"]
    path = f"/api/jobs/{review['job_id']}/apply"
    before = workspace.project(identity)["revision"]
    assert review["request"](path, {"label_id": 1, "threshold": .5}, token="bad")[0] == 403
    assert apply(review, label_id=1.5, threshold=.5)[0] == 400
    assert apply(review, label_id=2, threshold=.5)[0] == 400
    assert apply(review, label_id=1, threshold="nan")[0] == 400
    assert apply(review, label_id=1, threshold=.5, replace="false")[0] == 400
    assert apply(review, label_id=1, replace=True)[0] == 400
    assert workspace.project(identity)["revision"] == before
    np.testing.assert_array_equal(workspace.mask(identity), review["original"])


def test_apply_and_explicit_replace_protect_locked_classes_and_are_undoable(review):
    workspace, identity, scores = review["workspace"], review["id"], review["scores"]
    expected = review["original"].copy()
    selected = np.isfinite(scores) & (scores != -1e6) & (scores > .5)
    selected &= expected != 2
    expected[selected] = 1
    response = apply(review, label_id=1, threshold=.5)
    assert response[0] == 200
    np.testing.assert_array_equal(workspace.mask(identity), expected)
    assert review["jobs"].list()[0]["applied_threshold"] == .5
    assert apply(review, label_id=1, threshold=.5)[0] == 400
    replaced = expected.copy()
    replaced[replaced == 1] = 0
    replaced[np.isfinite(scores) & (scores != -1e6) & (scores > 1.0) & (replaced != 2)] = 1
    response = apply(review, label_id=1, threshold=1.0, replace=True)
    assert response[0] == 200
    np.testing.assert_array_equal(workspace.mask(identity), replaced)
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), expected)
    workspace.undo(identity)
    np.testing.assert_array_equal(workspace.mask(identity), review["original"])


def test_extreme_threshold_never_selects_unprocessed_or_nonfinite_scores(review):
    status, png = preview(review, axis="z", index=1, threshold=-1e9)
    assert status == 200
    assert not np.asarray(Image.open(io.BytesIO(png)))[..., 3].any()
    response = apply(review, label_id=1, threshold=-1e9)
    assert response[0] == 200
    mask = review["workspace"].mask(review["id"])
    assert np.count_nonzero(mask == 1) == 3  # Two usable scores plus existing manual target.
    assert mask[2, 3, 4] == 2


def test_threshold_comparison_preserves_requested_double_precision(review):
    scores = np.full(review["scores"].shape, -1e6, np.float32)
    scores[2, 2, 3] = np.float32(.2)
    np.save(review["directory"] / "scores.npy", scores)
    threshold = float(scores[2, 2, 3]) - 1e-10
    status, png = preview(review, axis="z", index=2, threshold=threshold)
    assert status == 200
    assert np.asarray(Image.open(io.BytesIO(png)))[2, 3, 3] == 255
    assert apply(review, label_id=1, threshold=threshold)[0] == 200
    assert review["workspace"].mask(review["id"])[2, 2, 3] == 1
    assert review["jobs"].list()[0]["applied_threshold"] == threshold


def test_changed_label_color_is_reflected_and_score_handles_are_released(review):
    workspace, identity = review["workspace"], review["id"]
    labels = workspace.project(identity)["labels"]
    labels[0]["color"] = "#ee4488"
    workspace.update(identity, {"labels": labels})
    status, png = preview(review, axis="z", index=2, threshold=1, label_id=1)
    assert status == 200
    np.testing.assert_array_equal(np.asarray(Image.open(io.BytesIO(png)))[4, 5], [238, 68, 136, 255])
    # On Windows an open mapping would prevent this rename. This also verifies
    # the API reopens the artifact and reports its absence, rather than reusing it.
    path = review["directory"] / "scores.npy"
    renamed = path.with_name("saved-scores.npy")
    path.rename(renamed)
    assert preview(review, axis="z", index=2)[0] == 400
    renamed.rename(path)
    assert apply(review, label_id=1, threshold=1)[0] == 200
    path.rename(renamed)
    assert not (review["directory"] / "merge.npy").exists()


def mesh_preview(review, **params):
    return review['request'](f"/api/jobs/{review['job_id']}/preview-mesh?{urlencode(params)}")


def test_score_surface_changes_threshold_without_changing_working_data(review, monkeypatch):
    from pickasso.processing import _mesh_surfaces
    ws, pid, scores = review['workspace'], review['id'], review['scores']
    project = ws.project(pid)
    revision = project['revision']
    for threshold in [.5, 1., 3., -1e9]:
        status, result = mesh_preview(review, threshold=threshold, label_id=1)
        assert status == 200
        selected = np.isfinite(scores) & (scores != -1e6) & (scores > np.float64(threshold))
        expected = _mesh_surfaces({**project, 'labels': [project['labels'][0]]}, scores.shape,
                                  lambda _label, _step: selected, 256)
        assert result['meshes'] == expected['meshes']
        assert result['threshold'] == threshold and result['preview']
    # Subsequent thresholds reuse pooled scores without reopening the volume.
    monkeypatch.setattr(review['jobs'], '_scores', lambda _: pytest.fail('Unnecessary score reload'))
    assert mesh_preview(review, threshold=.75)[0] == 200
    np.testing.assert_array_equal(ws.mask(pid), review['original'])
    assert ws.project(pid)['revision'] == revision
    assert not review['jobs'].list()[0]['applied']


def test_score_surface_pooling_geometry_invalid_scores_and_cache_invalidation(review):
    from pickasso.processing import _mesh_occupancy, _mesh_surfaces
    scores = np.full((13, 17, 23), -1e6, np.float32)
    scores[2, 2:16, 1:22] = .2  # A one-voxel-thick surface between sampled centers.
    scores[-1, -1, -1] = .8
    scores[0, 0, :3] = [np.nan, np.inf, -np.inf]
    import mrcfile
    source = review['directory'] / 'surface-source.mrc'
    with mrcfile.new(source) as handle:
        handle.set_data(np.zeros(scores.shape, np.float32))
        handle.voxel_size = (20, 30, 50)
        handle.header.origin = (110, -200, 300)
    project = review['workspace'].import_volume(source)
    with review['jobs']._condition:
        record = review['jobs']._records[review['job_id']]
        record.update(project_id=project['id'], shape=list(scores.shape))
    path = review['directory'] / 'scores.npy'
    np.save(path, scores)
    threshold = float(np.float32(.2)) - 1e-10
    selected = (np.isfinite(scores) & (scores != -1e6) & (scores > np.float64(threshold))).astype(np.uint16)
    status, result = mesh_preview(review, threshold=threshold, max_size=8)
    assert status == 200 and result['step'] == 3
    expected = _mesh_surfaces(project, scores.shape, lambda label, step: _mesh_occupancy(selected, label, step), 8)
    assert result['meshes'] == expected['meshes']
    assert result['bounds'] == [46, 51, 65]
    assert result['origin'] == [11, -20, 30]
    scores[:] = -1e6
    np.save(path, scores)
    assert mesh_preview(review, threshold=-1e9, max_size=8)[1]['meshes'] == []
    renamed = path.with_name('renamed.npy')
    path.rename(renamed)  # No score mapping remains open, including on Windows.
    assert mesh_preview(review, max_size=8)[0] == 400


@pytest.mark.parametrize('params', [{'threshold': 'nan'}, {'threshold': 'inf'}, {'label_id': 9},
                                    {'max_size': 0}, {'max_size': 257}, {'max_size': 8.5}])
def test_score_surface_invalid_requests(review, params):
    assert mesh_preview(review, **params)[0] == 400


@pytest.mark.parametrize('axis,index', [('z', 2), ('y', 3), ('x', 4)])
def test_resident_score_frames_are_exact_read_only_and_exclude_unprocessed_values(review, axis, index):
    from test_label_cache import decode_labels
    ws, pid = review['workspace'], review['id']
    revision = ws.project(pid)['revision']
    for threshold in [.5, -1e9, 3]:
        params = {'axis': axis, 'index': index, 'threshold': threshold}
        payload, metadata = review['jobs'].preview_frame(review['job_id'], params)
        status, served = review['request'](f"/api/jobs/{review['job_id']}/preview-frame?{urlencode(params)}")
        assert status == 200 and served == payload
        selected = np.isfinite(review['scores']) & (review['scores'] != -1e6) & (review['scores'] > np.float64(threshold))
        np.testing.assert_array_equal(decode_labels(payload, metadata), plane(selected, axis, index))
        assert metadata['threshold'] == threshold and metadata['job_id'] == review['job_id']
        assert metadata['revision'] == 0 and metadata['snapshot_id'] is None
    assert ws.project(pid)['revision'] == revision
    np.testing.assert_array_equal(ws.mask(pid), review['original'])


@pytest.mark.parametrize('params', [{'axis': 'bad'}, {'index': -1}, {'index': 1.5}, {'threshold': 'nan'}, {'threshold': 'inf'}])
def test_resident_score_frames_reject_invalid_requests(review, params):
    assert review['request'](f"/api/jobs/{review['job_id']}/preview-frame?{urlencode(params)}")[0] == 400
