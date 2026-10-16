"""3D cache and surface quality journeys through the application controls."""
import os
from urllib.parse import urlparse

import numpy as np
import pytest

from test_workbench_browser import workbench, quad


pytestmark = pytest.mark.skipif(
    os.environ.get("PICKASSO_BROWSER_TESTS") != "1",
    reason="Opt-in browser acceptance suite",
)


def test_surface_detail_reversal_publishes_only_the_latest_geometry(workbench):
    from playwright.sync_api import expect
    page, _, _, _, errors, _ = workbench
    quad(page)
    expect(page.locator('#scene-surface-detail')).to_have_value('256')
    page.evaluate('''()=>{
      const viewer=__workbenchViewer,load=viewer.load.bind(viewer);
      window.__surfaceLoads=[];
      viewer.load=async(...args)=>{
        const detail=args[1].requested_max_size;
        __surfaceLoads.push(detail);
        const result=await load(...args);
        if(detail===128)await new Promise(resolve=>window.__releaseStandard=resolve);
        return result;
      };
    }''')
    page.select_option('#scene-surface-detail', '128')
    page.wait_for_function('()=>Boolean(window.__releaseStandard)')
    # Standard geometry is installed, but its load promise has not completed.
    # Returning to High must rebuild High and supersede the older publication.
    page.select_option('#scene-surface-detail', '256')
    page.wait_for_function('()=>__surfaceLoads.length===2')
    expect(page.locator('#viewport-loading')).to_be_hidden()
    assert page.evaluate('__surfaceLoads') == [128, 256]
    assert page.evaluate('__workbenchViewer._surfaces.every(surface=>surface.visible)')
    page.evaluate('''async()=>{__releaseStandard();await new Promise(resolve=>setTimeout(resolve,0));}''')
    # Redraw consults the application's published mesh key. A stale completion
    # must not cause correct current surfaces to disappear on the next redraw.
    page.click('#toggle-overlay'); page.click('#toggle-overlay')
    assert page.evaluate('__workbenchViewer._surfaces.every(surface=>surface.visible)')
    expect(page.locator('#scene-surface-detail')).to_have_value('256')
    assert not errors


def test_loaded_tomogram_scrolls_in_three_dimensions_without_source_requests(workbench):
    from playwright.sync_api import expect
    page, workspace, pid, source, errors, _ = workbench
    page.click('#memory-load')
    expect(page.locator('#memory-load')).to_have_text('In RAM', timeout=30000)
    expect(page.locator('.memory-status')).to_contain_text('12/12')
    requests = []
    page.on('request', lambda request: requests.append(request.url)
            if urlparse(request.url).path.endswith(('/frame', '/image')) else None)
    quad(page)
    page.click('[data-layout="3d"]')
    expect(page.locator('#three-container .volume-3d-canvas')).to_be_visible()
    for axis, indices in [('z', [0, 1, 2, 10, 11]), ('y', [0, 1, 46, 47]), ('x', [0, 1, 62, 63])]:
        page.click(f'[data-axis="{axis}"]')
        for index in indices:
            page.locator('#slice-number').fill(str(index + 1))
            page.locator('#slice-number').dispatch_event('change')
            page.wait_for_function('''({axis,index})=>__workbenchViewer._planes[axis].userData.index===index''',
                                   arg={'axis': axis, 'index': index})
            assert page.evaluate('''axis=>__workbenchViewer._planes[axis].visible''', axis)
    assert requests == []
    np.testing.assert_array_equal(workspace.volume(pid), source)
    assert not errors


@pytest.fixture
def pooled_surface(workbench):
    from playwright.sync_api import expect
    page, workspace, other_id, _, errors, temporary = workbench
    source = np.arange(9 * 20 * 513, dtype=np.float32).reshape(9, 20, 513)
    path = temporary / 'Pooled surface.npy'
    np.save(path, source)
    project = workspace.import_volume(path, voxel_size=[.1, 3, 5])
    mask = np.zeros(source.shape, np.uint16)
    mask[2:7, 4:16, 7] = 1
    project = workspace.commit_mask(project['id'], mask, 'One voxel thick synthetic label')
    page.evaluate("id=>localStorage.setItem('pickasso-project',id)", project['id'])
    page.reload()
    expect(page.locator('#dataset-name')).to_have_text('Pooled surface')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '4')
    page.evaluate('''async()=>{
      const {Volume3D}=await import('/viewer3d.js'),load=Volume3D.prototype.load;
      Volume3D.prototype.load=function(...args){window.__workbenchViewer=this;return load.apply(this,args);};
      const {LabelSliceCache}=await import('/label-cache.js'),nearest=LabelSliceCache.prototype.nearestVoxel;
      window.__surfaceEvents=[];
      document.querySelector('#three-container').addEventListener('viewer3dselect',event=>__surfaceEvents.push(event.detail));
      LabelSliceCache.prototype.nearestVoxel=async function(...args){
        const result=await nearest.apply(this,args);
        window.__resolvedSurface={hit:args[1],radius:args[3],seed:result};
        if(window.__holdSurfaceSeed)await new Promise(resolve=>window.__releaseSurfaceSeed=resolve);
        return result;
      };
    }''')
    quad(page)
    expect(page.locator('#scene-surface-sampling')).to_contain_text('3-voxel blocks')
    page.click('[data-scene-view="yz"]')
    page.click('[data-tool="component"]')
    expect(page.locator('#selection-summary')).not_to_have_text('Loading selection…')
    yield page, workspace, project, mask, other_id, errors


def click_pooled_surface(page):
    """Actual renderer ray hit on the widened preview, outside the source label."""
    point = page.evaluate('''async()=>{
      const {Vector3}=await import('/vendor/three.module.js');
      const viewer=__workbenchViewer,volume=viewer._volume;
      viewer.screenshot();
      const world=[8.5,9,4].map((n,a)=>volume.origin[a]+n*volume.voxelSize[a]);
      const screen=new Vector3(...world.map((n,a)=>(n-volume.center[a])*volume.scale)).project(viewer.camera);
      const rect=viewer.renderer.domElement.getBoundingClientRect();
      return {x:rect.left+(screen.x+1)*rect.width/2,y:rect.top+(1-screen.y)*rect.height/2};
    }''')
    page.mouse.click(point['x'], point['y'])


@pytest.mark.parametrize('layout', ['quad', '3d'])
def test_pooled_surface_component_click_resolves_a_full_resolution_label_voxel(pooled_surface, layout):
    from playwright.sync_api import expect
    page, workspace, project, mask, _, errors = pooled_surface
    if layout == '3d':
        page.click('[data-layout="3d"]')
        expect(page.locator('#viewport-loading')).to_be_hidden()
    with page.expect_response(lambda response: response.request.method == 'POST' and
                              response.url.endswith('/selection/tasks')) as response_info:
        click_pooled_surface(page)
    request = response_info.value.request.post_data_json['data']
    resolved = page.evaluate('__resolvedSurface')
    hit = np.rint(resolved['hit']).astype(int)
    seed = resolved['seed']
    assert resolved['radius'] == 3
    assert mask[hit[2], hit[1], hit[0]] == 0
    assert mask[seed[2], seed[1], seed[0]] == 1
    assert seed[0] == 7
    assert request['kind'] == 'component' and request['scope'] == 'volume'
    assert request['axis'] == 'z' and request['index'] == seed[2]
    assert request['point'] == seed[:2]
    assert request['first'] == 0 and request['last'] == 8
    expect(page.locator('#selection-summary')).to_contain_text('60 voxels', timeout=15000)
    assert workspace.selections.status(project['id'])['count'] == 60
    np.testing.assert_array_equal(workspace.mask(project['id']), mask)
    assert len(page.evaluate('__surfaceEvents')) == 1
    assert not errors


@pytest.mark.parametrize('change', ['tool', 'project', 'revision'])
def test_obsolete_surface_seed_cannot_start_a_component_selection(pooled_surface, change):
    from playwright.sync_api import expect
    page, workspace, project, mask, other_id, errors = pooled_surface
    selection_requests = []
    page.on('request', lambda request: selection_requests.append(request.url)
            if request.method == 'POST' and '/selection' in request.url else None)
    page.evaluate('()=>window.__holdSurfaceSeed=true')
    click_pooled_surface(page)
    page.wait_for_function('()=>Boolean(window.__releaseSurfaceSeed)')
    if change == 'tool':
        page.click('[data-tool="pan"]')
    elif change == 'project':
        page.click(f'[data-project="{other_id}"]')
        expect(page.locator('#dataset-name')).to_have_text('Workbench phantom')
    else:
        with page.expect_response(lambda response: response.request.method == 'POST' and
                                  response.url.endswith('/update')):
            page.uncheck('[data-material-visibility="2d"][data-material-id="1"]')
        expect(page.locator('#save-status')).to_have_text('Saved')
        assert workspace.project(project['id'])['revision'] > project['revision']
    page.evaluate('''async()=>{__releaseSurfaceSeed();await new Promise(resolve=>setTimeout(resolve,0));}''')
    assert selection_requests == []
    assert workspace.selections.status(project['id'])['count'] == 0
    assert workspace.selections.status(other_id)['count'] == 0
    np.testing.assert_array_equal(workspace.mask(project['id']), mask)
    assert not errors
