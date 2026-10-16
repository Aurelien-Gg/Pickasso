"""Integrated workbench journeys against an isolated local HTTP server.

Run with PICKASSO_BROWSER_TESTS=1. No user workspace or model worker is used.
"""
import os
import re
import threading
from http.server import ThreadingHTTPServer

import mrcfile
import numpy as np
import pytest

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser acceptance suite')


@pytest.fixture
def workbench(tmp_path):
    from playwright.sync_api import sync_playwright, expect
    from pickasso.workspace import Workspace
    from pickasso.server import make_handler
    from pickasso.jobs import Jobs

    ws = Workspace(tmp_path / 'workspace')
    z, y, x = np.indices((12, 48, 64))
    source = (x * .2 + y * .1 + z + np.sin(x / 3)).astype(np.float32)
    path = tmp_path / 'Workbench phantom.mrc'
    with mrcfile.new(path) as handle:
        handle.set_data(source)
        handle.voxel_size = (20, 30, 50)
        handle.header.origin = (100, -200, 300)
    project = ws.import_volume(path)
    pid = project['id']
    labels = [{'id': i, 'name': name, 'color': color, 'visible': True, 'locked': False}
              for i, name, color in [(1, 'Block A', '#60a5fa'), (2, 'Block B', '#34d399'), (3, 'Painted', '#fbbf24')]]
    picks = [{'id': f'pick-{i:03d}', 'x': i % 40 + 2.16071339416504, 'y': 3.2, 'z': 1., 'class_id': 1}
             for i in range(201)]
    ws.update(pid, {'labels': labels, 'picks': picks})
    mask = np.zeros(source.shape, np.uint16)
    mask[2:6, 8:16, 10:18] = 1
    mask[9:11, 5:7, 54:58] = 1
    mask[6:10, 26:36, 42:52] = 2
    ws.commit_mask(pid, mask, 'Synthetic test labels')
    jobs = Jobs(ws, worker_python='/missing/python', etsam_repo='/missing/repo')
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(ws, jobs, token='workbench-test'))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True, args=['--no-sandbox', '--enable-unsafe-swiftshader'])
            page = browser.new_page(viewport={'width': 1440, 'height': 960})
            page.set_default_timeout(15000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            page.goto(f'http://127.0.0.1:{server.server_port}')
            expect(page.locator('#dataset-name')).to_have_text('Workbench phantom', timeout=30000)
            expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '6')
            # Observe the actual renderer instance without modifying its behavior.
            # Interactions below still go through the application's visible UI.
            page.evaluate('''async()=>{const {Volume3D}=await import('/viewer3d.js');const original=Volume3D.prototype.load;
              Volume3D.prototype.load=function(...args){window.__workbenchViewer=this;return original.apply(this,args);};}''')
            yield page, ws, pid, source, errors, tmp_path
            browser.close()
    finally:
        jobs.close()
        server.shutdown()
        server.server_close()
        ws.close()
        thread.join()


def voxel_point(page, axis, u, v):
    """Pixel center in the initially fitted, physically proportioned plane."""
    shape = {'z': (64, 48), 'y': (64, 12), 'x': (48, 12)}[axis]
    spacing = {'z': (2, 3), 'y': (2, 5), 'x': (3, 5)}[axis]
    box = page.locator(f'.slice-view[data-axis="{axis}"] canvas').bounding_box()
    scale = min((box['width'] - 24) / (shape[0] * spacing[0]), (box['height'] - 34) / (shape[1] * spacing[1]))
    if axis == 'z':
        v = shape[1] - 1 - v
    return (box['x'] + (box['width'] - shape[0] * spacing[0] * scale) / 2 + (u + .5) * spacing[0] * scale,
            box['y'] + (box['height'] - shape[1] * spacing[1] * scale) / 2 + (v + .5) * spacing[1] * scale)


def quad(page):
    from playwright.sync_api import expect
    page.click('[data-layout="quad"]')
    expect(page.locator('.slice-view')).to_have_count(3)
    expect(page.locator('#three-container .volume-3d-canvas')).to_be_visible()
    page.wait_for_function('()=>window.__workbenchViewer && Object.keys(__workbenchViewer._planes).length===3')
    expect(page.locator('#viewport-loading')).to_be_hidden()


def test_quad_planes_slice_controls_crosshair_maximize_and_layout_reuse(workbench):
    from playwright.sync_api import expect
    page, ws, pid, source, errors, _ = workbench
    quad(page)
    assert page.evaluate('Object.keys(__workbenchViewer._planes).sort()') == ['x', 'y', 'z']
    assert page.evaluate('__workbenchViewer.camera.isOrthographicCamera')
    slider = page.locator('.slice-view[data-axis="z"] .pane-slider')
    slider.focus(); slider.press('Home')
    for _ in range(3):
        slider.press('ArrowRight')
    expect(page.locator('.slice-view[data-axis="z"]')).to_have_attribute('data-loaded-slice', '3')
    page.wait_for_function('()=>__workbenchViewer._planes.z.userData.index===3')
    start, end = voxel_point(page, 'z', 32, 14), voxel_point(page, 'z', 38, 14)
    page.mouse.move(*start); page.mouse.down(); page.mouse.move(*end, steps=6); page.mouse.up()
    expect(page.locator('.slice-view[data-axis="x"]')).to_have_attribute('data-loaded-slice', '38')
    page.wait_for_function('()=>__workbenchViewer._planes.x.userData.index===38')
    page.locator('.slice-view[data-axis="z"] .pane-maximize').click()
    expect(page.locator('.slice-view[data-axis="z"]')).to_have_class(re.compile('maximized-pane'))
    expect(page.locator('#three-container')).to_be_hidden()
    page.locator('.slice-view[data-axis="z"] .pane-maximize').click()
    expect(page.locator('#three-container')).to_be_visible()
    page.click('#maximize-3d')
    expect(page.locator('#three-container')).to_have_class(re.compile('maximized-pane'))
    page.click('#maximize-3d')
    before = page.evaluate('''()=>{window.__originalViewer=__workbenchViewer;return __workbenchViewer.camera.position.toArray();}''')
    page.click('[data-layout="single"]'); page.click('[data-layout="quad"]')
    page.wait_for_function('()=>__workbenchViewer._planes.x.userData.index===38')
    assert page.evaluate('__originalViewer===__workbenchViewer')
    np.testing.assert_allclose(page.evaluate('__workbenchViewer.camera.position.toArray()'), before)
    np.testing.assert_array_equal(ws.volume(pid), source)
    assert not errors


def test_selection_assignment_snapshot_readonly_and_restore(workbench):
    from playwright.sync_api import expect
    page, ws, pid, source, errors, _ = workbench
    initial = np.array(ws.mask(pid))
    revision = ws.project(pid)['revision']
    page.click('[data-workspace="segment"]')
    page.click('[data-material-name="3"]')
    expect(page.locator('#selection-summary')).not_to_have_text('Loading selection…')
    brush = page.locator('#brush-size'); brush.focus(); brush.press('Home'); brush.press('ArrowRight'); brush.press('ArrowRight')
    point = voxel_point(page, 'z', 38, 18)
    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/selection')) as operation:
        page.mouse.click(*point)
    assert operation.value.ok
    expect(page.locator('#selection-assign-add')).to_be_enabled()
    assert operation.value.json()['count'] > 0
    np.testing.assert_array_equal(ws.mask(pid), initial)
    assert ws.project(pid)['revision'] == revision
    with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/selection/apply')):
        page.click('#selection-assign-add')
    expect(page.locator('#selection-assign-add')).to_be_enabled()
    assigned = np.array(ws.mask(pid))
    assert np.count_nonzero(assigned == 3) > 0
    page.click('[data-snapshot-save]')
    page.fill('#material-snapshot-name', 'Verified labels')
    page.click('[data-snapshot-save-confirm]')
    expect(page.locator('#modal')).not_to_be_visible()
    snapshots = page.request.get(page.url.rstrip('/') + f'/api/projects/{pid}/snapshots').json()
    saved = next(item for item in snapshots if item['name'] == 'Verified labels')
    page.click('#undo-btn')
    expect(page.locator('#save-status')).to_have_text('Saved')
    np.testing.assert_array_equal(ws.mask(pid), initial)
    page.select_option('#material-object-select', saved['id'])
    expect(page.locator('.snapshot-readonly')).to_contain_text('read only')
    expect(page.locator('[data-tool="brush"]')).to_be_disabled()
    expect(page.locator('#selection-controls')).to_be_hidden()
    np.testing.assert_array_equal(ws.mask(pid), initial)
    frozen = ws.snapshot_mask(pid, saved['id'])
    try:
        np.testing.assert_array_equal(frozen, assigned)
    finally:
        frozen._mmap.close()
    page.click('[data-snapshot-restore]'); page.click('[data-snapshot-restore-confirm]')
    expect(page.locator('#modal')).not_to_be_visible()
    expect(page.locator('#material-object-select')).to_have_value('')
    np.testing.assert_array_equal(ws.mask(pid), assigned)
    np.testing.assert_array_equal(ws.volume(pid), source)
    assert not errors


def test_volume_mip_camera_planes_and_clipping_controls(workbench):
    from playwright.sync_api import expect
    page, _, _, _, errors, _ = workbench
    quad(page)
    page.select_option('#scene-render-mode', 'volume')
    page.wait_for_function('()=>__workbenchViewer._scalarMesh?.visible && __workbenchViewer._renderMode==="volume"')
    for axis in 'xyz':
        page.uncheck(f'[data-scene-plane="{axis}"]')
    assert page.evaluate('Object.values(__workbenchViewer._planes).every(plane=>!plane.visible)')
    page.select_option('#scene-camera', 'perspective')
    page.click('[data-scene-view="xy"]')
    assert page.evaluate('__workbenchViewer.camera.isPerspectiveCamera')
    page.check('#scene-clip-enabled')
    page.select_option('#scene-clip-axis', 'z'); page.select_option('#scene-clip-side', 'slab')
    page.fill('#scene-clip-thickness', '10'); page.locator('#scene-clip-thickness').dispatch_event('change')
    assert page.evaluate('__workbenchViewer._scalarMesh.material.uniforms.clipAxis.value') == 2
    assert page.evaluate('__workbenchViewer._clipPlanes.length') == 2
    page.select_option('#scene-render-mode', 'mip')
    page.wait_for_function('()=>__workbenchViewer._scalarMesh.material.uniforms.mip.value===true')
    assert page.evaluate('''()=>{const v=__workbenchViewer;v.screenshot();const gl=v.renderer.getContext(),data=new Uint8Array(gl.drawingBufferWidth*gl.drawingBufferHeight*4);gl.readPixels(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight,gl.RGBA,gl.UNSIGNED_BYTE,data);let count=0;for(let i=3;i<data.length;i+=4)if(data[i]>0)count++;return count;}''') > 100
    page.select_option('#scene-render-mode', 'slices')
    page.check('[data-scene-plane="z"]')
    expect(page.locator('#scene-render-mode')).to_have_value('slices')
    assert page.evaluate('!__workbenchViewer._scalarMesh.visible && __workbenchViewer._planes.z.visible')
    assert not errors


def test_component_and_complete_pick_tables(workbench):
    from playwright.sync_api import expect
    page, _, _, _, errors, _ = workbench
    page.click('[data-workspace="review"]')
    expect(page.locator('.objects-status')).to_have_text('1–3 of 3', timeout=30000)
    page.select_option('[data-object-label]', '1')
    expect(page.locator('.objects-status')).to_have_text('1–2 of 2')
    page.fill('[data-object-query]', '1:2')
    expect(page.locator('.objects-status')).to_have_text('1–1 of 1')
    page.locator('[data-object-locate]').click()
    expect(page.locator('#slice-number')).to_have_value('10')
    page.click('[data-workspace="pick"]')
    expect(page.locator('.objects-status')).to_have_text('1–25 of 201')
    page.click('[data-object-next]')
    expect(page.locator('.objects-status')).to_have_text('26–50 of 201')
    page.fill('[data-object-query]', 'pick-200')
    expect(page.locator('.objects-status')).to_have_text('1–1 of 1')
    page.locator('[data-object-select]').click()
    expect(page.locator('#pick-position-x')).to_be_visible()
    assert float(page.locator('#pick-position-x').get_attribute('data-numeric-original')) == pytest.approx(2.16071339416504)
    assert len(page.locator('#pick-position-x').input_value()) < 12
    assert not errors


def test_snapshot_components_use_frozen_labels_and_allow_readonly_navigation(workbench):
    from playwright.sync_api import expect
    page, ws, pid, _, errors, _ = workbench
    page.click('[data-snapshot-save]')
    page.fill('#material-snapshot-name', 'Component reference')
    page.click('[data-snapshot-save-confirm]')
    expect(page.locator('#modal')).not_to_be_visible()
    saved = next(item for item in ws.label_snapshots(pid) if item['name'] == 'Component reference')
    labels = [{**label, 'name': 'Working ' + label['name']} for label in ws.project(pid)['labels']]
    ws.update(pid, {'labels': labels})
    ws.commit_mask(pid, np.zeros_like(ws.mask(pid)), 'Synthetic later edit')
    page.reload()
    expect(page.locator('#dataset-name')).to_have_text('Workbench phantom')
    page.click('[data-workspace="review"]')
    expect(page.locator('.objects-status')).to_have_text('0 objects')
    page.select_option('#material-object-select', saved['id'])
    expect(page.locator('.objects-status')).to_have_text('1–3 of 3')
    expect(page.locator('[data-object-select]').first).to_be_disabled()
    expect(page.locator('[data-object-locate]').first).to_be_enabled()
    expect(page.locator('[data-object-query]')).to_be_enabled()
    assert 'Working Block' not in page.locator('[data-object-label]').inner_text()
    with page.expect_response(lambda response: '/components?' in response.url and 'snapshot_id=' in response.url):
        page.fill('[data-object-query]', 'Block A')
    expect(page.locator('.objects-status')).to_have_text('1–2 of 2')
    page.locator('[data-object-locate]').first.click()
    expect(page.locator('#slice-number')).to_have_value('3')
    assert not np.any(ws.mask(pid))
    assert not errors


@pytest.mark.parametrize('width,height', [(1440, 960), (1000, 720), (390, 844)])
def test_layout_accessibility_and_horizontal_fit(workbench, width, height):
    from playwright.sync_api import expect
    page, _, _, _, errors, _ = workbench
    page.set_viewport_size({'width': width, 'height': height})
    expect(page.get_by_role('button', name='Export', exact=False)).to_be_visible()
    expect(page.get_by_role('button', name='Display settings', exact=True)).to_be_visible()
    layout = page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,overflow:[...document.querySelectorAll('body *')].filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.right>innerWidth+1&&getComputedStyle(e).position!=='fixed';}).slice(0,8).map(e=>({tag:e.tagName,id:e.id,class:e.className,right:e.getBoundingClientRect().right}))})''')
    assert layout['scroll'] <= width, layout
    export = page.locator('#export-btn').bounding_box()
    assert export['x'] >= 0 and export['x'] + export['width'] <= width
    if width >= 790:
        separator = page.get_by_role('separator', name='Resize tool dock')
        expect(separator).to_be_visible()
        separator.focus(); separator.press('ArrowRight')
        assert page.evaluate('document.activeElement.id') == 'dock-resize'
    else:
        page.click('#mobile-workspace')
        expect(page.locator('.left-sidebar')).to_be_visible()
        page.click('#panel-backdrop', position={'x': width - 5, 'y': 30})
        expect(page.locator('.left-sidebar')).to_be_hidden()
    assert not errors
