import base64
import os
import threading

import numpy as np
import pytest

from pickasso.visualization import volume


class Workspace:
    def __init__(self, source):
        self.lock = threading.RLock()
        self.source = source

    def volume(self, _):
        return self.source

    def project(self, _):
        return {"shape": list(self.source.shape), "voxel_size": [2, 3, 7], "origin": [19, -31, 101]}


def decode(payload):
    return np.frombuffer(base64.b64decode(payload["data"]), np.uint8).reshape(payload["shapeZYX"])


def test_asymmetric_zyx_order_origin_and_anisotropic_spacing():
    source = np.arange(3 * 5 * 7, dtype=np.float32).reshape(3, 5, 7)
    original = source.copy()
    result = volume(Workspace(source), "fixture")
    assert result["shapeZYX"] == [3, 5, 7]
    assert result["spacingXYZ"] == [2, 3, 7]
    assert result["origin"] == [19, -31, 101]
    assert result["range"] == [0, 104]
    np.testing.assert_array_equal(decode(result), np.rint(source / 104 * 255).astype(np.uint8))
    np.testing.assert_array_equal(source, original)
    assert not result["sampled"]


def test_sampling_preserves_physical_cell_extent_and_end_axes(tmp_path):
    source = np.lib.format.open_memmap(tmp_path / "large.npy", mode="w+", dtype="float32", shape=(19, 11, 25))
    source[:] = np.arange(source.size).reshape(source.shape)
    result = volume(Workspace(source), "fixture", {"max_size": 8})
    assert max(result["shapeZYX"]) == 8
    assert result["bytes"] <= 8 ** 3
    assert result["sampled"]
    old_spacing = np.array([2, 3, 7])
    old_origin = np.array([19, -31, 101])
    new_spacing = np.array(result["spacingXYZ"])
    new_origin = np.array(result["origin"])
    np.testing.assert_allclose(new_origin - new_spacing / 2, old_origin - old_spacing / 2)
    np.testing.assert_allclose(new_spacing * result["shapeZYX"][::-1], old_spacing * np.array(source.shape[::-1]))
    indices = [np.floor((np.arange(m) + .5) * n / m).astype(int) for n, m in zip(source.shape, result["shapeZYX"])]
    samples = source[np.ix_(*indices)]
    expected = np.rint((samples - samples.min()) / (samples.max() - samples.min()) * 255).astype(np.uint8)
    np.testing.assert_array_equal(decode(result), expected)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_samples_are_transparent_background(value):
    data = np.array([[[0., 1., value]]])
    result = volume(Workspace(data), "fixture")
    assert result["finite_samples"] == 2
    np.testing.assert_array_equal(decode(result), [[[0, 255, 0]]])


def test_constant_and_empty_finite_ranges():
    constant = volume(Workspace(np.full((1, 2, 3), -4.)), "fixture")
    assert constant["range"] == [-4, -4]
    assert decode(constant).min() == 255
    empty = volume(Workspace(np.full((2, 1, 1), np.nan)), "fixture")
    assert empty["range"] == [0, 1]
    assert decode(empty).max() == 0


@pytest.mark.parametrize("invalid", [0, 7, 193, 12.5, "bad", None, float("inf")])
def test_preview_size_is_bounded(invalid):
    with pytest.raises(ValueError, match="max_size"):
        volume(Workspace(np.ones((2, 3, 4))), "fixture", {"max_size": invalid})


def test_large_finite_range_does_not_overflow():
    result = volume(Workspace(np.array([[[-1e308, 0, 1e308]]])), "fixture")
    np.testing.assert_array_equal(decode(result), [[[0, 128, 255]]])


@pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in Chromium visualization test')
def test_three_planes_cameras_clipping_scalar_modes_and_disposal(tmp_path):
    from http.server import ThreadingHTTPServer
    from playwright.sync_api import sync_playwright
    from pickasso.server import make_handler
    from pickasso.workspace import Workspace as DiskWorkspace

    workspace = DiskWorkspace(tmp_path / 'workspace')
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(workspace, token='visualization-test'))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    payload = volume(Workspace(np.arange(105).reshape(3, 5, 7)), 'fixture')
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True, args=['--no-sandbox', '--enable-unsafe-swiftshader'])
            page = browser.new_page(viewport={'width': 420, 'height': 360})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
            page.route('**/viewer-test', lambda route: route.fulfill(content_type='text/html', body='''
              <script type="importmap">{"imports":{"three":"/vendor/three.module.js"}}</script>
              <div id="viewer" style="position:relative;width:400px;height:320px;background:#111923"></div>'''))
            page.goto(f'http://127.0.0.1:{server.server_port}/viewer-test')
            result = page.evaluate('''async payload => {
              const {Volume3D}=await import('/viewer3d.js');
              const THREE=await import('three');
              const v=window.viewer=new Volume3D(document.querySelector('#viewer'));
              const project=window.project={id:'fixture',shape:[3,5,7],voxel_size:[2,3,7],origin:[19,-31,101],
                slices:{x:2,y:3,z:1},labels:[{id:1,color:'#ff8833',visible:false,visible3d:true,opacity3d:1}],picks:[]};
              const mesh=window.mesh={origin:project.origin,bounds:[14,15,21],meshes:[{label_id:1,
                vertices:[21,-28,108,29,-28,108,25,-19,108],faces:[0,1,2]}]};
              const c=document.createElement('canvas');c.width=7;c.height=5;
              const ctx=c.getContext('2d');ctx.fillStyle='#aabbcc';ctx.fillRect(0,0,7,5);
              const url=c.toDataURL();window.urls={x:url,y:url,z:url};
              await v.load(project,mesh,window.urls);
              v.screenshot();
              const selections=[];
              v.container.addEventListener('viewer3dselect',event=>selections.push(event.detail));
              const center=new THREE.Vector3(-1/21,-1.5/21,-3.5/21).project(v.camera);
              const rect=v.renderer.domElement.getBoundingClientRect();
              const click=()=>{const settings={clientX:rect.left+(center.x+1)*rect.width/2,clientY:rect.top+(1-center.y)*rect.height/2,button:0,pointerId:1};
                v.renderer.domElement.dispatchEvent(new PointerEvent('pointerdown',settings));
                v.renderer.domElement.dispatchEvent(new PointerEvent('pointerup',settings));};
              click();
              const selection=selections[0];
              await v.updateSlices({z:2});v.setClipping({enabled:true,axis:'z',side:'positive'});click();
              const clippedSelectionCount=selections.length;
              v.setClipping({enabled:false});await v.updateSlices({z:1});
              const planePositions=Object.fromEntries(Object.entries(v._planes).map(([a,p])=>[a,p.position.toArray()]));
              const visible3d=v._surfaces[0].visible;
              v.camera.position.set(2,-3,4);v.controls.target.set(.1,.2,.3);v.controls.update();
              const before=[v.camera.position.toArray(),v.controls.target.toArray()];
              await v.load(project,mesh,window.urls);
              const after=[v.camera.position.toArray(),v.controls.target.toArray()];
              v.setCameraMode('orthographic');v.setView('xy');
              const ortho=v.camera.isOrthographicCamera;
              const xy=v.camera.getWorldDirection(v.controls.target.clone()).toArray();
              v.setCameraMode('perspective');v.setView('iso');
              v.setClipping({enabled:true,axis:'x',side:'positive'});
              const clipping=v._clipPlanes.map(p=>({normal:p.normal.toArray(),constant:p.constant}));
              v.setPlaneOptions({x:{visible:false},y:{opacity:.2}});
              v.setVolume(payload);v.setRenderMode('mip');
              v.setClipping({enabled:false});
              v.setPlaneOptions({x:{visible:false},y:{visible:false},z:{visible:false}});
              v.setDecorations({bounds:false,grid:false,orientation:false});
              v.screenshot();
              const modes={mip:v._scalarMesh.visible,surface:v._surfaces[0].visible};
              const scalarBounds=[v._scalarMesh.material.uniforms.boxMin.value.toArray(),v._scalarMesh.material.uniforms.boxMax.value.toArray()];
              const memory=[];
              for(let i=0;i<5;i++) {await v.load(project,mesh,window.urls);v.setVolume(payload);v.screenshot();memory.push({...v.renderer.info.memory});}
              v.setRenderMode('volume');v.screenshot();
              return {selection,clippedSelectionCount,planePositions,visible3d,before,after,ortho,xy,clipping,modes,scalarBounds,memory};
            }''', payload)
            assert result['visible3d']
            assert result['selection']['label_id'] == 1
            np.testing.assert_allclose(result['selection']['worldXYZnm'], [25, -25, 108], atol=1e-4)
            np.testing.assert_allclose(result['selection']['voxelXYZ'], [3, 2, 1], atol=1e-4)
            assert result['clippedSelectionCount'] == 1
            np.testing.assert_allclose(result['before'], result['after'], atol=1e-6)
            assert result['ortho']
            np.testing.assert_allclose(result['xy'], [0, 0, -1], atol=1e-5)
            np.testing.assert_allclose(result['planePositions']['x'], [-3 / 21, -1.5 / 21, -3.5 / 21])
            np.testing.assert_allclose(result['planePositions']['y'], [-1 / 21, 1.5 / 21, -3.5 / 21])
            np.testing.assert_allclose(result['planePositions']['z'], [-1 / 21, -1.5 / 21, -3.5 / 21])
            assert result['clipping'][0]['normal'] == [1, 0, 0]
            assert result['clipping'][0]['constant'] == pytest.approx(3 / 21)
            assert result['modes'] == {'mip': True, 'surface': False}
            np.testing.assert_allclose(result['scalarBounds'], [[-8/21, -9/21, -14/21], [6/21, 6/21, 7/21]])
            assert result['memory'][-1] == result['memory'][0]
            # Verify the shader produced image data, not just a successfully
            # created GL program or the surrounding HTML background.
            image_data = page.evaluate('''() => {const v=window.viewer;const gl=v.renderer.getContext();const counts=[];
              for(const mode of ['volume','mip'])for(const camera of ['perspective','orthographic']){
                v.setRenderMode(mode);v.setCameraMode(camera);v.screenshot();
                const data=new Uint8Array(gl.drawingBufferWidth*gl.drawingBufferHeight*4);
                gl.readPixels(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight,gl.RGBA,gl.UNSIGNED_BYTE,data);
                let lit=0;for(let i=0;i<data.length;i+=4)if(data[i]>20&&data[i+3]>20)lit++;counts.push(lit);
              }return counts;}''')
            assert all(count > 100 for count in image_data)
            # Verify canonical material opacity combines with the overall
            # surface slider, including actual framebuffer transparency.
            opacity = page.evaluate('''async () => {
              const v=window.viewer,p=window.project;
              v.setRenderMode('surfaces');v.setCameraMode('orthographic');v.setView('xy');
              v.setVisibility({source:false,picks:false,labels:true});
              const capture=()=>{v.screenshot();const gl=v.renderer.getContext();
                const pixels=new Uint8Array(gl.drawingBufferWidth*gl.drawingBufferHeight*4);
                gl.readPixels(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
                let alpha=0;for(let i=3;i<pixels.length;i+=4)alpha=Math.max(alpha,pixels[i]);
                const mesh=v._surfaces[0],m=mesh.material;
                return {opacity:m.opacity,transparent:m.transparent,depthWrite:m.depthWrite,visible:mesh.visible,alpha};};
              v.setOpacity(.35);const overall=capture();
              p.labels[0].opacity3d=.5;await v.load(p,window.mesh);const material=capture();
              v.setLabelStyle(1,{opacity:.25});const override=capture();
              await v.load(p,window.mesh);const refreshed=capture();
              v.setOpacity(0);const hidden=capture();
              v.setOpacity(1);v.setLabelStyle(1,{opacity:1});const opaque=capture();
              v.setLabelStyle(1,{opacity:null});
              return {overall,material,override,refreshed,hidden,opaque};
            }''')
            for key, effective in [('overall', .35), ('material', .175), ('override', .0875), ('refreshed', .0875)]:
                assert opacity[key]['opacity'] == pytest.approx(effective)
                assert opacity[key]['transparent'] and not opacity[key]['depthWrite']
                assert opacity[key]['visible']
                assert opacity[key]['alpha'] == pytest.approx(effective * 255, abs=2)
            assert opacity['hidden']['alpha'] == 0
            assert not opacity['hidden']['visible']
            assert opacity['opaque'] == {'opacity': 1, 'transparent': False, 'depthWrite': True, 'visible': True, 'alpha': 255}
            # Frozen surface labels must not recolor or hide current picks,
            # including working materials that did not exist in the snapshot.
            picks = page.evaluate('''async () => {
              const v=window.viewer;
              const p={...window.project,labels:[
                {id:1,color:'#ff8833',visible3d:true,opacity3d:.5},
                {id:2,color:'#ff0000',visible3d:false},{id:3,color:'#ffff00',visible3d:true}],
                pickLabels:[{id:1,name:'Working blue',color:'#2266ff',visible3d:true},
                  {id:2,name:'Working green',color:'#22cc66',visible3d:true},
                  {id:3,color:'#ffffff',visible3d:false},
                  {id:4,name:'Added later',color:'#cc22ff',visible3d:true}],
                picks:[1,2,3,4].map(id=>({id:'p'+id,class_id:id,x:id,y:2,z:1}))};
              v.setVisibility({picks:true});await v.load(p,window.mesh);v.screenshot();
              const markers=v._content.children.filter(o=>o.isInstancedMesh).map(o=>({
                id:o.userData.classId,color:o.material.color.getHexString(),name:o.name,visible:o.visible}));
              return {markers,surfaceColor:v._surfaces[0].material.color.getHexString()};
            }''')
            assert picks['surfaceColor'] == 'ff8833'
            assert picks['markers'] == [
                {'id': '1', 'color': '2266ff', 'name': 'Picks: Working blue', 'visible': True},
                {'id': '2', 'color': '22cc66', 'name': 'Picks: Working green', 'visible': True},
                {'id': '4', 'color': 'cc22ff', 'name': 'Picks: Added later', 'visible': True}]
            assert not errors
            assert page.evaluate('''() => {window.viewer.dispose();return document.querySelector('#viewer').children.length;}''') == 0
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        workspace.close()
        thread.join()
