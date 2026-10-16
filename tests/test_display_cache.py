"""Browser source residency, precision, cancellation, and display cache ownership."""
import os

import numpy as np
import pytest

from test_browser import browser_app

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser cache regressions')


def source_project(workspace, tmp, values, name='Source'):
    path = tmp / (name + '.npy')
    np.save(path, values)
    return workspace.import_volume(path)


def test_raw_browser_cache_matches_source_display_and_keeps_native_values(browser_app):
    page, workspace, _, tmp, errors = browser_app
    fixtures = [
        (np.arange(4 * 6 * 7).reshape(4, 6, 7) / 3).astype(np.float64),
        (np.arange(4 * 6 * 7).reshape(4, 6, 7) / 3).astype(np.float16),
        (np.arange(4 * 6 * 7).reshape(4, 6, 7) - 60).astype('>i2'),
        np.arange(4 * 6 * 7, dtype=np.uint64).reshape(4, 6, 7) + 2**53,
    ]
    projects = [source_project(workspace, tmp, values, str(i)) for i, values in enumerate(fixtures)]
    result = page.evaluate("""async projects => {
      const {RawSliceCache} = await import('/source-cache.js');
      const pixels = async bitmap => {
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height), context = canvas.getContext('2d');
        context.drawImage(bitmap, 0, 0); bitmap.close();
        return [...context.getImageData(0, 0, canvas.width, canvas.height).data];
      };
      const result = [];
      for (const project of projects) {
        const cache = new RawSliceCache(); cache.configure(project, {budget_bytes: 1024 * 1024}); await cache.loadAll(project.id);
        let maximumError = 0;
        for (const axis of ['z', 'y', 'x']) for (const settings of [
          'p_low=2&p_high=98', 'p_low=0&p_high=100&invert=true&gamma=1.4',
          'low=0&high=255', 'p_low=2&p_high=98&average=3']) {
          const url = `/api/projects/${project.id}/image?axis=${axis}&index=1&${settings}`;
          const local = await pixels(await cache.bitmap(url));
          const remote = await pixels(await createImageBitmap(await (await fetch(url)).blob()));
          maximumError = Math.max(maximumError, ...local.map((x, i) => Math.abs(x - remote[i])));
        }
        result.push({maximumError, frames: cache.status(project.id).frames,
          bytes: cache.status(project.id).total_bytes,
          type: cache.entries.get(project.id + ':z:0').pixels.constructor.name,
          first: String(cache.entries.get(project.id + ':z:0').pixels[0])});
      }
      return result;
    }""", projects)
    assert [entry['maximumError'] for entry in result] == [0, 0, 0, 0]
    assert [entry['type'] for entry in result] == ['Float64Array', 'Float32Array', 'Int16Array', 'BigUint64Array']
    assert [entry['bytes'] for entry in result] == [values.size * size for values, size in zip(fixtures, [8, 4, 2, 8])]
    assert result[3]['first'] == str(2**53)
    for project, values in zip(projects, fixtures):
        np.testing.assert_array_equal(workspace.volume(project['id']), values)
    assert errors == []


def test_loaded_browser_volume_scrolling_contrast_and_orthogonal_views_need_no_requests(browser_app):
    page, workspace, _, tmp, errors = browser_app
    values = np.random.default_rng(9).normal(size=(9, 32, 40)).astype(np.float32)
    project = source_project(workspace, tmp, values)
    result = page.evaluate("""async project => {
      const {RawSliceCache} = await import('/source-cache.js');
      const cache = new RawSliceCache(); cache.configure(project); await cache.loadAll(project.id);
      const original = fetch; let requests = 0;
      window.fetch = (...args) => { requests++; return original(...args); };
      try {
        for (const axis of ['z', 'x', 'y']) for (const index of [0, 1, 2, 1, 0]) {
          for (const settings of ['p_low=2&p_high=98', 'low=-2&high=2&gamma=2&invert=true', 'average=3&p_low=2&p_high=98']) {
            (await cache.bitmap(`/api/projects/${project.id}/image?axis=${axis}&index=${index}&${settings}`)).close();
          }
        }
        return {requests, frames: cache.status(project.id).frames, total: cache.status(project.id).total_frames};
      } finally { window.fetch = original; }
    }""", project)
    assert result == {'requests': 0, 'frames': 9, 'total': 9}
    assert errors == []


def test_float64_average_does_not_drift_and_clear_invalidates_pending_average(browser_app):
    page, workspace, _, tmp, errors = browser_app
    values = np.broadcast_to(np.array([1e16, 1, 1, 2], dtype=np.float64)[:, None, None], (4, 256, 256)).copy()
    project = source_project(workspace, tmp, values)
    result = page.evaluate("""async project => {
      const {RawSliceCache} = await import('/source-cache.js');
      const cache = new RawSliceCache(); cache.configure(project); await cache.loadAll(project.id);
      await cache.averaged(project.id, 'z', 1, 3);
      const second = await cache.averaged(project.id, 'z', 2, 3);
      cache.averages.clear();
      const originalNow = performance.now.bind(performance); let time = 0;
      performance.now = () => time += 20;
      try {
        const pending = cache.averaged(project.id, 'z', 1, 3);
        setTimeout(() => cache.clear(project.id), 0);
        const outcome = await pending.then(() => 'published', error => error.name);
        return {value: second.pixels[0], outcome, frames: cache.entries.size, averages: cache.averages.size};
      } finally { performance.now = originalNow; }
    }""", project)
    assert result == {'value': 4 / 3, 'outcome': 'AbortError', 'frames': 0, 'averages': 0}
    assert errors == []


def test_shared_requests_and_decoded_cache_keep_ownership_and_abort_independent(browser_app):
    page, workspace, _, tmp, errors = browser_app
    project = source_project(workspace, tmp, np.zeros((3, 16, 20), dtype=np.float32))
    result = page.evaluate("""async project => {
      const {DisplayCache} = await import('/memory.js');
      const originalFetch = fetch, originalDecode = createImageBitmap;
      let requests = 0, decodes = 0;
      window.fetch = async (...args) => { requests++; await new Promise(resolve => setTimeout(resolve, 20)); return originalFetch(...args); };
      window.createImageBitmap = (...args) => { if (args[0] instanceof Blob) decodes++; return originalDecode(...args); };
      try {
        const cache = new DisplayCache(), controller = new AbortController();
        const url = `/api/projects/${project.id}/overlay?axis=z&index=1&revision=0`;
        const first = cache.bitmap(url, controller.signal).then(() => 'resolved', e => e.name);
        const second = cache.bitmap(url); controller.abort();
        const owned = await second; const firstResult = await first;
        const third = await cache.bitmap(url); owned.close();
        const remainsOpen = third.width === 20; third.close();
        cache.clear(project.id);
        await new Promise(resolve => setTimeout(resolve, 5));
        return {firstResult, remainsOpen, requests, decodes, compressed: cache.bytes, decoded: cache.decodedBytes};
      } finally { window.fetch = originalFetch; window.createImageBitmap = originalDecode; }
    }""", project)
    assert result == {'firstResult': 'AbortError', 'remainsOpen': True, 'requests': 1, 'decodes': 1, 'compressed': 0, 'decoded': 0}
    assert errors == []


def test_browser_full_cache_reservations_survive_switches_and_oversized_planes_fall_back(browser_app):
    page, workspace, _, tmp, errors = browser_app
    values = np.zeros((4, 32, 32), dtype=np.float32)
    projects = [source_project(workspace, tmp, values, str(i)) for i in range(3)]
    result = page.evaluate("""async projects => {
      const {RawSliceCache} = await import('/source-cache.js');
      const cache = new RawSliceCache(), limit = 2 * 4 * 32 * 32 * 4;
      for (const project of projects) cache.configure(project, {budget_bytes: limit});
      await cache.loadAll(projects[0].id); await cache.loadAll(projects[1].id);
      const refused = await cache.loadAll(projects[2].id).then(() => false, () => true);
      const retained = projects.slice(0, 2).map(project => cache.status(project.id).status);
      const bounded = new RawSliceCache(); bounded.configure(projects[0], {budget_bytes: 100});
      const original = fetch, paths = [];
      window.fetch = (...args) => { paths.push(String(args[0])); return original(...args); };
      try {
        bounded.prefetch([`/api/projects/${projects[0].id}/image?axis=z&index=1`]);
        const bitmap = await bounded.bitmap(`/api/projects/${projects[0].id}/image?axis=z&index=1`);
        const width = bitmap.width; bitmap.close();
        return {refused, retained, bytes: cache.bytes, limit, width, paths};
      } finally { window.fetch = original; }
    }""", projects)
    assert result['refused'] and result['retained'] == ['ready', 'ready']
    assert result['bytes'] <= result['limit']
    assert result['width'] == 32
    assert len(result['paths']) == 1 and '/image?' in result['paths'][0]
    assert errors == []
