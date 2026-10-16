"""Exact compact segmentation caching, independent palettes, and frozen revisions."""
import io
import json
import os

import numpy as np
import pytest

from pickasso.label_frames import label_frame
from pickasso.processing import plane
from test_processing import MemoryWorkspace
from test_server import host, import_fixture
from test_browser import browser_app


def decode_labels(payload, metadata):
    if metadata['encoding'] == 'uint16':
        values = np.frombuffer(payload, dtype='<u2')
    else:
        count = metadata['runs']
        ends = np.frombuffer(payload, dtype='<u4', count=count)
        labels = np.frombuffer(payload, dtype='<u2', offset=count * 4)
        values = np.repeat(labels, np.diff(np.r_[0, ends]))
    return values.reshape(metadata['shape'])


@pytest.mark.parametrize('sparse', [True, False])
@pytest.mark.parametrize('axis', ['z', 'y', 'x'])
def test_compact_label_frames_preserve_every_id_and_axis(sparse, axis):
    workspace = MemoryWorkspace(shape=(7, 23, 29))
    if sparse:
        workspace.labels[:, 4:20, 6:25] = 65535
    else:
        workspace.labels[:] = np.random.default_rng(123).integers(0, 65536, workspace.labels.shape, dtype=np.uint16)
    before = workspace.labels.copy()
    encoded, metadata = label_frame(workspace, 'fixture', {'axis': axis, 'index': 3, 'revision': 0})
    np.testing.assert_array_equal(decode_labels(encoded, metadata), plane(before, axis, 3))
    assert metadata['encoding'] == ('rle16' if sparse else 'uint16')
    assert len(encoded) <= plane(before, axis, 3).nbytes
    np.testing.assert_array_equal(workspace.labels, before)
    assert workspace.metadata['revision'] == 0


def test_label_http_rejects_stale_working_revisions_and_keeps_snapshots_frozen(host):
    request, workspace = host
    project = import_fixture(host)
    identity = project['id']
    labels = np.zeros(project['shape'], dtype=np.uint16)
    labels[:, 3:8, 4:10] = 1
    first = workspace.commit_mask(identity, labels, 'Fixture')
    snapshot = workspace.save_label_snapshot(identity, 'Frozen')
    labels[:] = 0
    current = workspace.commit_mask(identity, labels, 'Clear')
    assert request(f'/api/projects/{identity}/label-frame?revision={first["revision"]}')[0] == 400
    status, content, headers = request(f'/api/projects/{identity}/label-frame?axis=z&index=1&revision={current["revision"]}')
    assert status == 200
    assert not decode_labels(content, json.loads(headers['X-Pickasso-Labels'])).any()
    status, content, headers = request(f'/api/projects/{identity}/label-frame?axis=z&index=1&snapshot_id={snapshot["id"]}&revision={first["revision"]}')
    assert status == 200
    metadata = json.loads(headers['X-Pickasso-Labels'])
    assert metadata['snapshot_id'] == snapshot['id']
    assert decode_labels(content, metadata).sum() == 30
    for query in ('axis=z&index=-1', 'axis=no', 'revision=-1', 'snapshot_id=missing'):
        assert request(f'/api/projects/{identity}/label-frame?{query}')[0] == 400
    assert workspace.project(identity)['revision'] == current['revision']
    assert not workspace.mask(identity).any()


def test_label_encoding_runs_outside_workspace_lock(monkeypatch):
    from test_scroll_rendering import _while_another_thread_owns_lock
    workspace = MemoryWorkspace()
    find = np.flatnonzero
    def unlocked_find(*args, **kwargs):
        _while_another_thread_owns_lock(workspace.lock)
        return find(*args, **kwargs)
    monkeypatch.setattr(np, 'flatnonzero', unlocked_find)
    label_frame(workspace, 'fixture', {})


browser = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in label cache browser tests')


def make_project(workspace, tmp, shape=(9, 32, 40), random=False, name='Labels'):
    path = tmp / (name + '.npy')
    np.save(path, np.zeros(shape, dtype=np.float32))
    project = workspace.import_volume(path)
    values = np.zeros(shape, dtype=np.uint16)
    if random:
        values[:] = np.random.default_rng(9).integers(0, 2, shape, dtype=np.uint16)
    else:
        values[:, 3:18, 4:25] = 1
        values[2:6, 21:25, 5:18] = 1
    return workspace.commit_mask(project['id'], values, 'Fixture labels')


@browser
@pytest.mark.parametrize('random', [False, True])
def test_resident_label_cache_matches_png_for_all_axes_without_network(browser_app, random):
    page, workspace, _, tmp, errors = browser_app
    project = make_project(workspace, tmp, random=random)
    result = page.evaluate("""async project => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const cache = new LabelSliceCache(); cache.configure(project); await cache.loadAll(project.id);
      const pixels = async bitmap => {
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height), context = canvas.getContext('2d');
        context.drawImage(bitmap, 0, 0); bitmap.close();
        return [...context.getImageData(0, 0, canvas.width, canvas.height).data];
      };
      let maximumError = 0, requests = 0; const differences = [];
      const original = fetch;
      window.fetch = (...args) => { requests++; return original(...args); };
      try {
        for (const axis of ['z', 'y', 'x']) for (const index of [0, 1, 2, 1, 0]) for (const maxSize of [1536, 19]) {
          const url = `/api/projects/${project.id}/overlay?axis=${axis}&index=${index}&revision=${project.revision}&max_size=${maxSize}`;
          const local = await pixels(await cache.bitmap(url));
          const remote = await pixels(await createImageBitmap(await (await original(url)).blob()));
          maximumError = Math.max(maximumError, ...local.map((value, i) => Math.abs(value - remote[i])));
          if (local.some((v,i)=>v!==remote[i])) differences.push({axis,index,maxSize,pixels:local.flatMap((v,i)=>i%4===3&&v!==remote[i]?[i/4]:[]).slice(0,20)});
        }
        const ready = cache.status(project.id);
        return {requests, maximumError, differences, frames: ready.frames, total: ready.total_frames, bytes: ready.bytes};
      } finally { window.fetch = original; }
    }""", project)
    assert result['requests'] == 0 and result['maximumError'] == 0, result
    assert result['frames'] == result['total'] == project['shape'][0]
    assert result['bytes'] <= 128 * 1024**2
    assert errors == []


@browser
def test_label_cache_tracks_revision_snapshot_and_palette_changes(browser_app):
    page, workspace, _, tmp, errors = browser_app
    first = make_project(workspace, tmp)
    snapshot = workspace.save_label_snapshot(first['id'], 'Frozen')
    current = workspace.commit_mask(first['id'], np.zeros(first['shape'], dtype=np.uint16), 'Clear')
    result = page.evaluate("""async ({first, current, snapshot}) => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const cache = new LabelSliceCache(); cache.configure(first, snapshot); await cache.loadAll(first.id);
      const colored = async url => {
        const bitmap = await cache.bitmap(url), canvas = new OffscreenCanvas(bitmap.width, bitmap.height), context = canvas.getContext('2d');
        context.drawImage(bitmap, 0, 0); bitmap.close();
        return [...context.getImageData(0, 0, canvas.width, canvas.height).data].filter((v, i) => i % 4 === 3 && v).length;
      };
      const frozenURL = `/api/projects/${first.id}/overlay?axis=z&index=1&snapshot_id=${snapshot.id}&revision=${first.revision}`;
      const frozen = await colored(frozenURL);
      const hidden = structuredClone(snapshot); hidden.labels.forEach(label => label.visible2d = false);
      cache.configure(first, hidden);
      const original = fetch; let requests = 0;
      window.fetch = (...args) => { requests++; return original(...args); };
      const hiddenCount = await colored(frozenURL); window.fetch = original;
      cache.configure(current); await cache.loadAll(current.id);
      const working = await colored(`/api/projects/${first.id}/overlay?axis=z&index=1&revision=${current.revision}`);
      const obsolete = await cache.bitmap(frozenURL).then(() => 'published', e => e.name);
      return {frozen, hiddenCount, requests, working, obsolete, status: cache.status(current.id).status};
    }""", {'first': first, 'current': current, 'snapshot': snapshot})
    assert result == {'frozen': 315, 'hiddenCount': 0, 'requests': 0, 'working': 0, 'obsolete': 'AbortError', 'status': 'ready'}
    assert errors == []


@browser
def test_label_cache_budget_does_not_evict_fully_loaded_projects(browser_app):
    page, workspace, _, tmp, errors = browser_app
    projects = [make_project(workspace, tmp, shape=(4, 32, 40), random=True, name=str(i)) for i in range(2)]
    result = page.evaluate("""async projects => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const limit = 4 * 32 * 40 * 2, cache = new LabelSliceCache(limit);
      for (const project of projects) cache.configure(project);
      await cache.loadAll(projects[0].id);
      const refused = await cache.loadAll(projects[1].id).then(() => false, () => true);
      const firstReady = cache.hasAll(projects[0].id), bytes = cache.bytes;
      cache.clear(projects[0].id); await cache.loadAll(projects[1].id);
      return {refused, firstReady, bounded: bytes <= limit && cache.bytes <= limit, secondReady: cache.hasAll(projects[1].id)};
    }""", projects)
    assert result == {'refused': True, 'firstReady': True, 'bounded': True, 'secondReady': True}
    assert errors == []


@browser
def test_label_requests_share_fetch_and_revision_switch_aborts_pending_frame(browser_app):
    page, workspace, _, tmp, errors = browser_app
    project = make_project(workspace, tmp)
    result = page.evaluate("""async project => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const cache = new LabelSliceCache(); cache.configure(project);
      const original = fetch; let requests = 0, release;
      window.fetch = async (...args) => { requests++; await new Promise(resolve => release = resolve); return original(...args); };
      const url = `/api/projects/${project.id}/overlay?axis=z&index=0&revision=${project.revision}`;
      try {
        const controller = new AbortController();
        const first = cache.bitmap(url, controller.signal).then(b => {b.close();return 'resolved'}, e => e.name);
        const second = cache.bitmap(url).then(b => {b.close();return 'resolved'}, e => e.name);
        await new Promise(resolve => setTimeout(resolve, 0)); controller.abort(); release();
        const outcomes = await Promise.all([first, second]);
        const late = cache.bitmap(url.replace('index=0', 'index=1')).then(b => {b.close();return 'resolved'}, e => e.name);
        await new Promise(resolve => setTimeout(resolve, 0));
        cache.configure({...project, revision: project.revision + 1}); release();
        return {outcomes, late: await late, requests, retained: cache.entries.size};
      } finally { window.fetch = original; }
    }""", project)
    assert result == {'outcomes': ['AbortError', 'resolved'], 'late': 'AbortError', 'requests': 2, 'retained': 0}
    assert errors == []


def test_unaddressable_label_plane_is_rejected_before_allocating(monkeypatch):
    from pickasso import label_frames
    workspace = MemoryWorkspace()
    workspace.labels = np.lib.stride_tricks.as_strided(
        np.zeros(1, dtype=np.uint16), shape=(1, 65536, 65536), strides=(0, 0, 0))
    def prohibit_allocation(*args, **kwargs):
        raise AssertionError('The browser address limit must be checked before copying a giant plane')
    monkeypatch.setattr(label_frames.np, 'array', prohibit_allocation)
    with pytest.raises(ValueError, match='addressable pixel count'):
        label_frame(workspace, 'fixture', {'axis': 'z', 'index': 0})


@browser
def test_label_plane_larger_than_budget_uses_bounded_png_without_prefetch(browser_app):
    page, workspace, _, tmp, errors = browser_app
    project = make_project(workspace, tmp)
    result = page.evaluate("""async project => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const cache = new LabelSliceCache(64); cache.configure(project);
      const original = fetch, paths = [];
      window.fetch = (...args) => { paths.push(String(args[0])); return original(...args); };
      try {
        const url = `/api/projects/${project.id}/overlay?axis=z&index=0&revision=${project.revision}&max_size=16`;
        cache.prefetch([url]);
        const refused = await cache.loadAll(project.id).then(() => '', error => error.message);
        const image = await cache.bitmap(url), dimensions = [image.width, image.height]; image.close();
        return {refused, dimensions, paths, resident: cache.has(url), bytes: cache.bytes, queued: cache.prefetchQueue.length};
      } finally { window.fetch = original; }
    }""", project)
    assert 'label RAM limit' in result['refused']
    assert result['dimensions'] == [16, 13]
    assert len(result['paths']) == 1 and '/overlay?' in result['paths'][0]
    assert result['resident'] is False and result['bytes'] == result['queued'] == 0
    assert errors == []


@browser
def test_nearest_occupied_voxel_uses_exact_cached_labels_and_physical_distance(browser_app):
    page, workspace, _, tmp, errors = browser_app
    path = tmp / 'thin-labels.npy'
    values = np.zeros((12, 20, 24), dtype=np.float32)
    np.save(path, values)
    project = workspace.import_volume(path)
    labels = np.zeros(values.shape, dtype=np.uint16)
    labels[4, :, 7] = 1  # A one-voxel-thick membrane near a coarse surface hit.
    labels[4, 8, 13] = 1
    labels[4, 10, 12] = 1
    labels[8, 15, 17] = 1
    workspace.commit_mask(project['id'], labels, 'Thin labels')
    project = workspace.update(project['id'], {'voxel_size': [10, 1, 2]})
    result = page.evaluate("""async project => {
      const {LabelSliceCache} = await import('/label-cache.js');
      const cache = new LabelSliceCache(); cache.configure(project); await cache.loadAll(project.id);
      const original = fetch; let requests = 0;
      window.fetch = (...args) => { requests++; return original(...args); };
      try {
        const nearMembrane = await cache.nearestVoxel(project.id, [5, 8, 4], 1, 3);
        const exact = await cache.nearestVoxel(project.id, [7, 8, 4], 1, 3);
        const fractional = await cache.nearestVoxel(project.id, [6.6, 8.1, 4.2], 1, 3);
        const physicalNearest = await cache.nearestVoxel(project.id, [12, 8, 4], 1, 3);
        const fullResolution = await cache.nearestVoxel(project.id, [16, 15, 8], 1, 2);
        const absent = await cache.nearestVoxel(project.id, [20, 17, 9], 1, 1);
        const zeroRadius = await cache.nearestVoxel(project.id, [5, 8, 4], 1, 0);
        const controller = new AbortController(); controller.abort();
        const cancelled = await cache.nearestVoxel(project.id, [5, 8, 4], 1, 3, {signal: controller.signal}).then(() => 'published', error => error.name);
        return {nearMembrane, exact, fractional, physicalNearest, fullResolution, absent, zeroRadius, cancelled, requests};
      } finally { window.fetch = original; }
    }""", project)
    assert result == {
        'nearMembrane': [7, 8, 4], 'exact': [7, 8, 4], 'fractional': [7, 8, 4],
        'physicalNearest': [12, 10, 4], 'fullResolution': [17, 15, 8],
        'absent': None, 'zeroRadius': None, 'cancelled': 'AbortError', 'requests': 0,
    }
    assert errors == []
