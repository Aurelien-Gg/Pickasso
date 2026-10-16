"""Real HTTP workflows, file round-trips, and localhost request boundaries."""
import http.client
import io
import json
from pathlib import Path
import threading
import subprocess
import sys
from http.server import ThreadingHTTPServer

import numpy as np
from PIL import Image
import pytest

from pickasso.server import make_handler
from pickasso.workspace import Workspace


@pytest.fixture
def host(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace, token="test-token"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None, token="test-token", headers=None, raw=None):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        payload = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        opts = {"X-Pickasso-Token": token, **(headers or {})}
        connection.request("POST" if payload is not None else "GET", path, body=payload, headers=opts)
        response = connection.getresponse()
        result = response.read()
        info = dict(response.getheaders())
        connection.close()
        if info.get("Content-Type") == "application/json": result = json.loads(result)
        return response.status, result, info

    yield request, workspace
    server.shutdown()
    server.server_close()
    workspace.close()
    thread.join()


def import_fixture(host):
    request, workspace = host
    source = np.arange(4 * 20 * 24, dtype=np.float32).reshape(4, 20, 24)
    stream = io.BytesIO()
    np.save(stream, source)
    status, project, _ = request('/api/upload?name=test.npy', raw=stream.getvalue())
    assert status == 200
    return project


def test_http_edit_undo_pick_export_and_reopen(host):
    request, workspace = host
    project = import_fixture(host)
    pid = project['id']
    assert project['shape'] == [4, 20, 24]
    status, changed, _ = request(f'/api/projects/{pid}/edit', {'kind':'brush','axis':'z','index':2,'label_id':1,'points':[[5,6],[9,6]],'radius':2})
    assert status == 200 and changed['can_undo']
    assert workspace.mask(pid)[2,6,7] == 1
    assert request(f'/api/projects/{pid}/undo', {})[0] == 200
    assert workspace.mask(pid)[2,6,7] == 0
    assert request(f'/api/projects/{pid}/redo', {})[0] == 200
    assert workspace.mask(pid)[2,6,7] == 1
    picked = request(f'/api/projects/{pid}/pick', {'method':'components','label_id':1})
    assert picked[0] == 200 and len(picked[1]['picks']) == 1
    status, result, _ = request(f'/api/projects/{pid}/export', {'format':'project'})
    assert status == 200
    status, archive, headers = request(result['url'])
    assert status == 200 and archive[:2] == b'PK'
    assert 'attachment' in headers['Content-Disposition']
    path = workspace.root / 'roundtrip.pickasso'
    path.write_bytes(archive)
    restored = request('/api/import', {'path':str(path)})
    assert restored[0] == 200
    np.testing.assert_array_equal(workspace.mask(pid), workspace.mask(restored[1]['id']))
    assert restored[1]['picks'] == picked[1]['picks']


def test_orthogonal_images_and_exact_threshold_preview(host):
    request, workspace = host
    pid = import_fixture(host)['id']
    for axis, index, dimensions in [('z',1,(24,20)),('y',1,(24,4)),('x',1,(20,4))]:
        status, image, _ = request(f'/api/projects/{pid}/image?axis={axis}&index={index}&gamma=1.3')
        assert status == 200 and Image.open(io.BytesIO(image)).size == dimensions
    before = workspace.project(pid)['revision']
    status, image, _ = request(f'/api/projects/{pid}/threshold?axis=z&index=0&low=25&high=27&label_id=1')
    assert status == 200
    rgba = np.asarray(Image.open(io.BytesIO(image)))
    assert np.count_nonzero(rgba[...,3]) == 3
    assert workspace.project(pid)['revision'] == before


def test_request_boundaries_and_errors(host):
    request, _ = host
    status, html, _ = request('/')
    assert status == 200 and b'test-token' in html
    assert '‹' in html.decode('utf-8') and '›' in html.decode('utf-8')
    assert 'â€' not in html.decode('utf-8')
    assert request('/api/demo', {}, token='wrong')[0] == 403
    assert request('/api/state', headers={'Host':'evil.example'})[0] == 403
    assert request('/api/demo', {}, headers={'Origin':'https://evil.example'})[0] == 403
    assert request('/api/upload?name=unsafe.exe', raw=b'anything')[0] == 400
    assert request('/api/download/..%2Fsecret')[0] == 400
    assert request('/%2e%2e/requirements.txt')[0] == 404
    assert request('/api/import', {'path':'/no-such-volume.npy'})[0] == 400
    assert request('/api/demo', raw=b'null')[0] == 400


def test_locked_label_mask_import_does_not_replace_voxels(host):
    request, workspace = host
    p = import_fixture(host)
    pid = p['id']
    request(f'/api/projects/{pid}/edit', {'kind':'brush','axis':'z','index':0,'label_id':1,'points':[[5,6]],'radius':2})
    p['labels'][0]['locked'] = True
    assert request(f'/api/projects/{pid}/update', {'labels':p['labels']})[0] == 200
    empty = io.BytesIO()
    np.save(empty, np.zeros(p['shape'], np.uint16))
    response = request(f'/api/upload?name=mask.npy&mask_for={pid}', raw=empty.getvalue())
    assert response[0] == 400 and 'locked' in response[1]['error']
    assert workspace.mask(pid)[0,6,5] == 1


def test_unicode_metadata_survives_undo_and_redo(host):
    request, workspace = host
    project = import_fixture(host)
    pid = project['id']
    response = request(f'/api/projects/{pid}/update', {'name':'Échantillon μ', 'notes':'Mesure · 20 Å → 2 nm'})
    assert response[0] == 200
    request(f'/api/projects/{pid}/update', {'notes':'changed'})
    undone = request(f'/api/projects/{pid}/undo', {})
    assert undone[1]['name'] == 'Échantillon μ'
    assert undone[1]['notes'] == 'Mesure · 20 Å → 2 nm'
    redone = request(f'/api/projects/{pid}/redo', {})
    assert redone[1]['name'] == 'Échantillon μ'


def test_relaunch_reuses_same_workspace_but_rejects_different_workspace(tmp_path):
    workspace = Workspace(tmp_path/'workspace')
    server = ThreadingHTTPServer(('127.0.0.1',0),make_handler(workspace,token='test'))
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        command=[sys.executable,'-m','pickasso','--port',str(server.server_port),'--workspace']
        same=subprocess.run(command+[str(workspace.root)],capture_output=True,text=True,timeout=15)
        assert same.returncode==0 and 'already running' in same.stdout
        other=subprocess.run(command+[str(tmp_path/'another')],capture_output=True,text=True,timeout=15)
        assert other.returncode==1 and 'another workspace' in other.stderr
    finally:
        server.shutdown();server.server_close();workspace.close();thread.join()
