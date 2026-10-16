"""Opt-in real Chromium acceptance journeys. Run with PICKASSO_BROWSER_TESTS=1."""
import io
import json
import os
from pathlib import Path
import threading
from http.server import ThreadingHTTPServer

import mrcfile
import numpy as np
import pytest

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser acceptance suite')


@pytest.fixture
def browser_app(tmp_path):
    from playwright.sync_api import sync_playwright
    from pickasso.workspace import Workspace
    from pickasso.server import make_handler
    from pickasso.jobs import Jobs
    workspace = Workspace(tmp_path / 'workspace')
    jobs = Jobs(workspace)
    server = ThreadingHTTPServer(('127.0.0.1',0),make_handler(workspace,jobs,token='browser-token'))
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True,args=['--no-sandbox','--enable-unsafe-swiftshader'])
        context = browser.new_context(viewport={'width':1440,'height':1000},accept_downloads=True)
        page = context.new_page()
        errors = []
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto(f'http://127.0.0.1:{server.server_port}')
        yield page,workspace,jobs,tmp_path,errors
        browser.close()
    jobs.close()
    workspace.tasks.close()
    server.shutdown()
    server.server_close()
    workspace.close()
    thread.join()


def wait_saved(page):
    from playwright.sync_api import expect
    expect(page.locator('#save-status')).to_have_text('Saved',timeout=20000)


def snapshot(page):
    return page.request.get(page.url.rstrip('/')+'/api/state').json()['projects'][0]


def assign_selection(page, mode='add'):
    """Commit the preview explicitly and wait for the refreshed material UI."""
    from playwright.sync_api import expect
    button = page.locator('#selection-assign-' + mode)
    expect(button).to_be_enabled(timeout=20000)
    with page.expect_response(lambda response: '/selection/apply' in response.url and response.request.method == 'POST') as response_info:
        button.click()
    assert response_info.value.ok, response_info.value.text()
    expect(button).to_be_enabled(timeout=20000)
    wait_saved(page)


def open_details(page, text):
    summary = page.locator('summary').filter(has_text=text)
    if not summary.evaluate('element => element.parentElement.open'):
        summary.click()


def test_import_edit_undo_pick_measure_classify_export_reopen(browser_app):
    from playwright.sync_api import expect
    page,ws,jobs,tmp,errors = browser_app
    z,y,x=np.indices((9,40,48))
    source=(x+y*.2+np.random.default_rng(13).normal(0,.1,z.shape)).astype(np.float32)
    path=tmp/'Calibration phantom.mrc'
    with mrcfile.new(path) as m:
        m.set_data(source)
        m.voxel_size=(20,20,30)
        m.header.origin=(10,20,30)
    page.click('#import-btn')
    page.locator('#file-input').set_input_files(path)
    expect(page.locator('#dataset-name')).to_have_text('Calibration phantom',timeout=30000)
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=30000)
    project=snapshot(page);pid=project['id']
    assert project['voxel_size']==[2,2,3]
    np.testing.assert_array_equal(ws.volume(pid),source)
    page.click('#add-label');page.fill('#label-name','Reviewed feature');page.click('#save-label')
    expect(page.locator('#modal')).not_to_be_visible()
    page.click('[data-workspace=segment]')
    canvas=page.locator('.slice-view canvas');box=canvas.bounding_box()
    cx,cy=box['x']+box['width']/2,box['y']+box['height']/2
    revision = snapshot(page)['revision']
    with page.expect_response(lambda r:r.url.endswith('/selection') and r.request.method=='POST'):
        page.mouse.move(cx-30,cy);page.mouse.down();page.mouse.move(cx+30,cy,steps=5);page.mouse.up()
    assert not np.any(ws.mask(pid))
    assert snapshot(page)['revision'] == revision
    assign_selection(page)
    mask=np.array(ws.mask(pid));assert np.count_nonzero(mask==2)>0
    page.click('#undo-btn');wait_saved(page)
    assert not np.any(ws.mask(pid))
    page.click('#redo-btn');wait_saved(page)
    np.testing.assert_array_equal(ws.mask(pid),mask)
    # Paint a Y slice and verify the edited physical plane, not only screen color.
    page.click('[data-axis=y]')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice','20')
    before_y = np.array(ws.mask(pid))
    with page.expect_response(lambda r:r.url.endswith('/selection') and r.request.method=='POST'):
        page.mouse.click(cx,cy)
    np.testing.assert_array_equal(ws.mask(pid), before_y)
    assign_selection(page)
    assert np.count_nonzero(ws.mask(pid)[:,20,:]==2)>0
    np.testing.assert_array_equal(ws.mask(pid)[:,:20,:], before_y[:,:20,:])
    np.testing.assert_array_equal(ws.mask(pid)[:,21:,:], before_y[:,21:,:])
    page.click('[data-axis=z]')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice','4')
    page.click('[data-workspace=pick]')
    with page.expect_response(lambda r:'/update' in r.url and r.request.method=='POST'):
        page.mouse.click(cx,cy)
    wait_saved(page)
    assert len(snapshot(page)['picks'])==1
    pick=snapshot(page)['picks'][0]
    assert abs(pick['x']-23.5)<.1 and abs(pick['y']-19.5)<.1 and pick['z']==4
    page.select_option('#selected-pick-class','1');wait_saved(page)
    assert snapshot(page)['picks'][0]['class_id']==1
    page.click('[data-tool=measure]')
    with page.expect_response(lambda r:'/update' in r.url and r.request.method=='POST'):
        page.mouse.click(cx-30,cy);page.mouse.click(cx+30,cy)
    wait_saved(page)
    assert len(snapshot(page)['measurements'])==1
    page.click('[data-workspace=review]')
    page.fill('#project-notes','Reviewed in the browser acceptance test.')
    page.click('#save-notes');wait_saved(page)
    page.select_option('#classify-to','2');page.click('#classify-apply');wait_saved(page)
    assert snapshot(page)['picks'][0]['class_id']==2
    page.click('#compute-stats')
    expect(page.locator('#compute-stats')).to_have_text('Recalculate statistics',timeout=20000)
    page.click('#export-btn');page.click('[data-export=csv]')
    with page.expect_download() as download_info:page.click('#export-run')
    download=download_info.value;download.save_as(tmp/'picks.csv')
    assert 'Reviewed feature' in (tmp/'picks.csv').read_text()
    page.click('#export-btn');page.click('[data-export=project]')
    with page.expect_download() as download_info:page.click('#export-run')
    download_info.value.save_as(tmp/'saved.pickasso')
    before=np.array(ws.mask(pid))
    page.reload();expect(page.locator('#dataset-name')).to_have_text('Calibration phantom',timeout=20000)
    assert snapshot(page)['notes']=='Reviewed in the browser acceptance test.'
    page.click('#import-btn');page.locator('#file-input').set_input_files(tmp/'saved.pickasso')
    expect(page.locator('#dataset-name')).to_have_text('saved',timeout=30000)
    np.testing.assert_array_equal(ws.mask(snapshot(page)['id']),before)
    assert errors==[]


def test_demo_views_preview_3d_and_error_states(browser_app):
    from playwright.sync_api import expect
    page,ws,jobs,tmp,errors=browser_app
    page.click('#demo-btn')
    expect(page.locator('#dataset-name')).to_have_text('Synthetic microscopy phantom',timeout=30000)
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=30000)
    page.click('[data-workspace=segment]')
    page.locator('summary').filter(has_text='Intensity threshold').click()
    with page.expect_response(lambda r:'/threshold?' in r.url):
        page.check('#threshold-preview')
    # Region-preview does not mutate the labels or history.
    project=snapshot(page);revision=project['revision']
    original_labels = np.array(ws.mask(project['id']))
    page.uncheck('#threshold-preview')
    assert snapshot(page)['revision']==revision
    # Thresholding builds a selection; only explicit assignment changes labels.
    with page.expect_response(lambda response: response.url.endswith('/selection') and response.request.method == 'POST') as selected_info:
        page.click('#threshold-select')
    assert selected_info.value.ok, selected_info.value.text()
    settings = selected_info.value.request.post_data_json
    assert selected_info.value.json()['count'] > 0
    assert snapshot(page)['revision'] == revision
    np.testing.assert_array_equal(ws.mask(project['id']), original_labels)
    assign_selection(page, 'replace')
    raw = ws.volume(project['id'])[settings['index']]
    selected = np.isfinite(raw) & (raw >= np.float64(settings['low'])) & (raw <= np.float64(settings['high']))
    expected_labels = original_labels.copy()
    expected_plane = expected_labels[settings['index']]
    expected_plane[(expected_plane == settings['label_id']) & ~selected] = 0
    expected_plane[selected] = settings['label_id']
    np.testing.assert_array_equal(ws.mask(project['id']), expected_labels)
    page.click('#undo-btn');wait_saved(page)
    np.testing.assert_array_equal(ws.mask(project['id']), original_labels)
    page.click('[data-layout=quad]')
    expect(page.locator('.slice-view')).to_have_count(3)
    expect(page.locator('#three-container .volume-3d-canvas')).to_be_visible(timeout=30000)
    first=page.locator('.slice-view canvas').first.bounding_box()
    page.keyboard.down('Shift')
    page.mouse.click(first['x']+first['width']/2,first['y']+first['height']/2)
    page.keyboard.up('Shift')
    page.click('[data-layout="3d"]')
    expect(page.locator('#three-container .volume-3d-canvas')).to_be_visible(timeout=30000)
    expect(page.locator('#viewport-loading')).to_be_hidden(timeout=30000)
    page.click('[data-workspace=explore]')
    page.locator('#slice-number').fill('28');page.locator('#slice-number').press('Enter')
    page.check('#scene-wireframe')
    with page.expect_download() as info:page.click('#screenshot-btn')
    info.value.save_as(tmp/'scene.png')
    assert (tmp/'scene.png').stat().st_size>10000
    page.click('#import-btn');page.fill('#import-path','/missing/file.npy');page.click('#import-path-btn')
    expect(page.locator('#modal-error')).to_be_visible(timeout=10000)
    page.click('.modal-close')
    # Narrow desktop layout remains contained without horizontal overflow.
    page.set_viewport_size({'width':1000,'height':720})
    assert page.evaluate('() => document.documentElement.scrollWidth <= window.innerWidth')
    assert errors==[]


@pytest.mark.skipif(os.environ.get('PICKASSO_GPU_BROWSER') != '1', reason='Opt-in real GPU browser workflow')
def test_etsam_dialog_real_queue_result_apply_and_optional_seed(browser_app):
    from playwright.sync_api import expect
    page,ws,jobs,tmp,errors=browser_app
    source=np.zeros((9,48,64),np.float32)
    z,y,x=np.indices((9,40,56))
    source[:,4:44,4:60]=np.random.default_rng(81).normal(0,.12,(9,40,56))+.9*np.exp(-((np.sqrt((x-28)**2+(y-20)**2)-12)**2)/3)
    path=tmp/'Inference phantom.npy';np.save(path,source)
    page.click('#import-btn');page.locator('#file-input').set_input_files(path)
    expect(page.locator('#dataset-name')).to_have_text('Inference phantom',timeout=30000)
    expect(page.locator('#viewport-loading')).to_be_hidden()
    page.click('[data-workspace=segment]');open_details(page, 'ETSAM segmentation');page.click('#etsam-btn')
    expect(page.locator('#etsam-block')).to_have_value('64')
    expect(page.locator('#etsam-handoff')).to_have_value('-0.75')
    page.fill('#etsam-block','3')
    page.locator('summary').filter(has_text='Advanced settings').click()
    expect(page.locator('#etsam-seed')).to_have_value('')
    page.fill('#etsam-first','2');page.fill('#etsam-last','8')
    page.click('#etsam-run')
    expect(page.locator('.job-state.completed')).to_have_count(1,timeout=120000)
    pid=snapshot(page)['id']
    assert not ws.mask(pid).any()
    page.click('[data-job-apply]');page.click('#job-apply-confirm')
    expect(page.locator('#modal')).not_to_be_visible(timeout=20000)
    assert ws.mask(pid).any()
    assert ws.mask(pid)[4].any()
    open_details(page, 'ETSAM segmentation');page.click('#etsam-btn');page.fill('#etsam-block','3')
    page.locator('summary').filter(has_text='Advanced settings').click()
    page.select_option('#etsam-seed','1')
    expect(page.locator('#etsam-repair')).not_to_be_checked()
    page.click('#etsam-run')
    expect(page.locator('.job-state.completed')).to_have_count(2,timeout=120000)
    seeded=jobs.list()[0]
    assert seeded['settings']['seed_label']==1 and not seeded['applied']
    provenance=json.loads((jobs.root/seeded['id']/'provenance.json').read_text())
    assert provenance['seed']['class_id']==1
    assert provenance['start_repair']=='disabled: user seed'
    assert errors==[]
