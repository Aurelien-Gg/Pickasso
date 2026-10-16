"""Browser coverage of caching, interactive contrast and saved result review."""
import os
import uuid
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest

from test_browser import browser_app, snapshot, wait_saved

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser acceptance suite')


def open_source(page, tmp):
    from playwright.sync_api import expect
    source = np.linspace(-1, 1, 18 * 40 * 48, dtype=np.float32).reshape(18, 40, 48)
    path = tmp / 'Viewer test.npy'
    np.save(path, source)
    page.click('#import-btn')
    page.locator('#file-input').set_input_files(path)
    expect(page.locator('#dataset-name')).to_have_text('Viewer test', timeout=20000)
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=20000)
    return source


def test_cache_histogram_navigation_and_compact_layout(browser_app):
    from playwright.sync_api import expect
    page, ws, jobs, tmp, errors = browser_app
    open_source(page, tmp)
    pid = snapshot(page)['id']
    assert page.locator('#viewport-stage').bounding_box()['height'] >= 780
    assert page.locator('#slice-controls').bounding_box()['y'] < page.locator('#viewport-stage').bounding_box()['y']
    requests = []
    page.on('request', lambda request: requests.append(request.url) if '/image?' in request.url or '/frame?' in request.url else None)
    page.click('#slice-next')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '10')
    count = len(requests)
    # Nearby raw planes may already be prefetched. Source navigation no longer
    # asks the server to render and encode a contrast-specific PNG.
    assert not any('/image?' in url for url in requests)
    page.click('#slice-prev')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '9')
    assert not any(parse_qs(urlparse(url).query).get('index') == ['9'] for url in requests[count:])
    expect(page.locator('#memory-load')).to_be_enabled(timeout=10000)
    page.click('#memory-load')
    expect(page.locator('#memory-load')).to_have_text('In RAM', timeout=15000)
    assert ws.cache_status(pid)['frames'] == 18
    requests.clear()
    page.click('#memory-settings')
    page.fill('#memory-budget', '0.0625')
    page.click('#memory-apply')
    expect(page.locator('#memory-details')).to_contain_text('64 MiB', timeout=10000)
    page.click('.modal-close')
    page.click('#memory-settings')
    page.click('#memory-apply')
    assert ws.cache_status(pid)['budget_bytes'] == 64 * 1024 ** 2
    page.click('.modal-close')
    expect(page.locator('[data-histogram-handle=low]')).to_be_visible(timeout=15000)
    before = float(page.locator('#display-low').input_value())
    rect = page.locator('#histogram').bounding_box()
    page.mouse.move(rect['x'] + rect['width'] * .2, rect['y'] + rect['height'] / 2)
    page.mouse.down()
    page.mouse.move(rect['x'] + rect['width'] * .35, rect['y'] + rect['height'] / 2, steps=4)
    page.mouse.up()
    assert float(page.locator('#display-low').input_value()) > before
    expect(page.locator('[data-contrast=manual]')).to_have_class('active')
    # Zoom does not navigate; Shift+wheel does. Cached source data is retained.
    canvas = page.locator('.slice-view canvas')
    canvas.hover()
    current = page.locator('#slice-number').input_value()
    page.mouse.wheel(0, -120)
    assert page.locator('#slice-number').input_value() == current
    page.keyboard.down('Shift'); page.mouse.wheel(0, 120); page.keyboard.up('Shift')
    expect(page.locator('#slice-number')).to_have_value(str(int(current) + 1))
    page.locator('#average').fill('10'); page.locator('#average').press('Tab')
    expect(page.locator('#average')).to_have_value('10')
    page.click('[data-workspace=segment]')
    page.click('[data-tool=grow]')
    value = page.locator('#grow-tolerance').input_value()
    assert len(value.split('.')[-1]) <= 4
    page.click('#done-editing')
    expect(page.locator('[data-tool=pan]')).to_have_class('active')
    page.click('#toggle-panels')
    expect(page.locator('#inspector')).not_to_be_visible()
    assert page.locator('#viewport-stage').bounding_box()['width'] >= 1400
    page.click('#toggle-panels')
    assert ws.cache_status(pid)['frames'] == 18
    assert requests == [], 'Loaded source slices, contrast and averaging should render locally'
    assert errors == []


def test_job_duration_threshold_preview_replace_and_undo(browser_app):
    from playwright.sync_api import expect
    from pickasso.jobs import validate_settings
    page, ws, jobs, tmp, errors = browser_app
    source = open_source(page, tmp)
    project = snapshot(page)
    identity = uuid.uuid4().hex
    directory = jobs.root / identity
    directory.mkdir()
    np.save(directory / 'scores.npy', source)
    np.save(directory / 'result.npy', (source > 0).astype(np.uint8))
    record = dict(id=identity, project_id=project['id'], project_name=project['name'],
                  shape=project['shape'], settings=validate_settings({}, source.shape),
                  status='completed', progress=1, applied=False, message='Completed',
                  created='2026-01-01T12:00:00+00:00', started='2026-01-01T12:00:05+00:00',
                  finished='2026-01-01T12:02:19+00:00', updated='2026-01-01T12:02:19+00:00')
    with jobs._condition:
        jobs._records[identity] = record
        jobs._save(record)
    page.click('#jobs-toggle')
    expect(page.locator('.job-timing')).to_contain_text('Duration 2m 14s', timeout=15000)
    page.click('[data-job-review]')
    expect(page.locator('#result-preview')).to_be_checked()
    assert not ws.mask(project['id']).any()
    page.fill('#result-threshold', '.2'); page.locator('#result-threshold').press('Tab')
    page.click('#result-apply'); page.click('#result-confirm')
    expect(page.locator('#modal')).not_to_be_visible(timeout=15000)
    wait_saved(page)
    np.testing.assert_array_equal(ws.mask(project['id']) > 0, source > np.float64(.2))
    expect(page.locator('#result-apply')).to_have_text('Replace label…')
    previous = np.array(ws.mask(project['id']))
    page.fill('#result-threshold', '.8'); page.locator('#result-threshold').press('Tab')
    page.click('#result-apply')
    expect(page.locator('#modal')).to_contain_text('including any manual edits')
    page.click('#result-confirm')
    expect(page.locator('#modal')).not_to_be_visible(timeout=15000)
    np.testing.assert_array_equal(ws.mask(project['id']) > 0, source > np.float64(.8))
    page.click('#undo-btn'); wait_saved(page)
    np.testing.assert_array_equal(ws.mask(project['id']), previous)
    assert errors == []


@pytest.fixture
def result_preview_app(browser_app):
    from playwright.sync_api import expect
    from pickasso.jobs import validate_settings
    page, ws, jobs, tmp, errors = browser_app
    source = open_source(page, tmp)
    project = snapshot(page)
    scores = np.broadcast_to(np.linspace(-1, 1, source.shape[-1], dtype=np.float32), source.shape).copy()
    original = (scores > .9).astype(np.uint16)
    ws.commit_mask(project['id'], original, 'Existing labels')
    identity = uuid.uuid4().hex
    directory = jobs.root / identity
    directory.mkdir()
    np.save(directory / 'scores.npy', scores)
    np.save(directory / 'result.npy', (scores > 0).astype(np.uint8))
    record = dict(id=identity, project_id=project['id'], project_name=project['name'],
                  shape=project['shape'], settings=validate_settings({}, source.shape),
                  status='completed', progress=1, applied=False, message='Completed',
                  created='2026-01-01T12:00:00+00:00')
    with jobs._condition:
        jobs._records[identity] = record
        jobs._save(record)
    page.reload()
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=20000)
    page.evaluate('''async()=>{
      const {Volume3D}=await import('/viewer3d.js'), load=Volume3D.prototype.load;
      window.__previewLoads=[];
      Volume3D.prototype.load=function(...args){
        window.__previewViewer=this;
        window.__lastMesh=args[1];
        if(args[1].preview)__previewLoads.push(args[1].threshold);
        return load.apply(this,args);
      };
      const fetch=window.fetch.bind(window);
      window.fetch=async(...args)=>{
        const response=await fetch(...args);
        if(String(args[0]).includes('/preview-mesh?') && window.__holdMesh){
          window.__holdMesh=false;
          await new Promise(resolve=>window.__releaseMesh=resolve);
        }
        return response;
      };
    }''')
    yield page, ws, project['id'], scores, original, errors


def test_live_threshold_in_3d_latest_value_status_and_restore(result_preview_app):
    from playwright.sync_api import expect
    page, ws, pid, scores, original, errors = result_preview_app
    page.click('[data-layout=quad]')
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=20000)
    revision = ws.project(pid)['revision']
    page.evaluate('window.__holdMesh=true')
    page.click('#jobs-toggle')
    page.click('[data-job-review]')
    page.wait_for_function('()=>Boolean(window.__releaseMesh)')
    indicator = page.locator('#result-preview-indicator')
    expect(indicator).to_have_attribute('data-status', 'calculating')
    # No blur, Done editing, or Apply is needed for the typed value.
    page.fill('#result-threshold', '.8')
    expect(page.locator('#result-threshold')).to_be_focused()
    page.evaluate('__releaseMesh()')
    expect(indicator).to_have_attribute('data-status', 'ready', timeout=20000)
    assert page.evaluate('__previewLoads') == [.8]
    assert page.evaluate('__lastMesh.threshold') == .8
    assert page.evaluate('__previewViewer._surfaces.some(s=>s.visible)')
    assert not page.locator('#done-editing').is_hidden()
    before_camera = page.evaluate('__previewViewer.camera.position.toArray()')
    page.click('[data-layout="3d"]')
    expect(indicator).to_have_attribute('data-status', 'ready')
    page.fill('#result-threshold', '2')
    expect(indicator).to_have_attribute('data-status', 'ready', timeout=20000)
    page.wait_for_function('()=>__lastMesh.threshold===2')
    assert page.evaluate('__previewViewer._surfaces.length') == 0
    np.testing.assert_allclose(page.evaluate('__previewViewer.camera.position.toArray()'), before_camera, atol=1e-12)
    expect(page.locator('[data-layout="3d"]')).to_have_class('active')
    page.uncheck('#result-preview')
    expect(indicator).to_be_hidden()
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=20000)
    page.wait_for_function('()=>!__lastMesh.preview && __previewViewer._surfaces.length>0')
    np.testing.assert_array_equal(ws.mask(pid), original)
    assert ws.project(pid)['revision'] == revision
    assert errors == []


@pytest.mark.parametrize('route_pattern', ['**/preview-mesh?*', '**/preview-frame?*'])
def test_preview_failure_is_visible_and_retry_recovers(result_preview_app, route_pattern):
    from playwright.sync_api import expect
    page, ws, pid, scores, original, errors = result_preview_app
    page.click('[data-layout=quad]')
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=20000)
    page.route(route_pattern, lambda route: route.abort('failed'))
    page.click('#jobs-toggle')
    page.click('[data-job-review]')
    indicator = page.locator('#result-preview-indicator')
    expect(indicator).to_have_attribute('data-status', 'error', timeout=20000)
    expect(indicator).to_contain_text('Cannot reach Pickasso')
    page.unroute(route_pattern)
    indicator.locator('[data-preview-retry]').click()
    expect(indicator).to_have_attribute('data-status', 'ready', timeout=20000)
    assert page.evaluate('__previewViewer._surfaces.some(s=>s.visible)')
    np.testing.assert_array_equal(ws.mask(pid), original)
    assert errors == []


def test_resident_result_cache_matches_png_and_recolors_without_network(result_preview_app):
    page, ws, pid, scores, original, errors = result_preview_app
    jobs = page.request.get(page.url.rstrip('/') + '/api/jobs').json()
    project = ws.project(pid)
    result = page.evaluate('''async({project,job})=>{
      const {ResultSliceCache}=await import('/result-cache.js'),cache=new ResultSliceCache();
      let context={project,job,threshold:.35,label:project.labels[0]};
      cache.configure(context);await cache.loadAll(project.id);
      const originalFetch=fetch,requests=[];
      const pixels=async image=>{const canvas=new OffscreenCanvas(image.width,image.height),ctx=canvas.getContext('2d');ctx.drawImage(image,0,0);image.close();return ctx.getImageData(0,0,canvas.width,canvas.height).data;};
      window.fetch=(url,...args)=>{requests.push(String(url));return originalFetch(url,...args);};
      try{
        let identical=true;
        for(const axis of ['z','y','x'])for(const index of [0,3,6])for(const max_size of [1536,19]){
          const url=`/api/jobs/${job.id}/preview?${new URLSearchParams({axis,index,threshold:.35,label_id:project.labels[0].id,max_size})}`;
          const local=await pixels(await cache.bitmap(url));
          const remote=await pixels(await createImageBitmap(await(await originalFetch(url)).blob()));
          identical&&=local.length===remote.length&&local.every((value,i)=>value===remote[i]);
        }
        const url=`/api/jobs/${job.id}/preview?axis=z&index=3&threshold=.35&label_id=1`;
        cache.configure({...context,label:{...context.label,color:'#ff0000'}});
        const colored=await pixels(await cache.bitmap(url)),foreground=[];
        for(let i=0;i<colored.length;i+=4)if(colored[i+3])foreground.push([...colored.slice(i,i+4)]);
        const ready=cache.status(project.id).status;
        cache.configure(null);cache.clear(project.id);
        const clearedWhileHidden=cache.cache.bytes===0;
        cache.configure(null,{budget_bytes:64});
        const inactiveLimit=cache.cache.limit;
        cache.configure({...context,threshold:2});
        const obsolete=await cache.bitmap(url).then(()=>false,error=>error.name==='AbortError');
        return {identical,requests,ready,obsolete,clearedWhileHidden,inactiveLimit,recolored:foreground.length>0&&foreground.every(pixel=>pixel.join(',')==='255,0,0,255'),retained:cache.cache.bytes};
      }finally{window.fetch=originalFetch;cache.clear(project.id);}
    }''', {'project': project, 'job': jobs[0]})
    assert result == {'identical': True, 'requests': [], 'ready': 'ready', 'obsolete': True, 'clearedWhileHidden': True, 'inactiveLimit': 64, 'recolored': True, 'retained': 0}
    np.testing.assert_array_equal(ws.mask(pid), original)
    assert errors == []
