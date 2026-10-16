"""Keep the last valid 3D slice visible while its replacement is prepared."""
import os

import numpy as np
import pytest

from test_browser import browser_app


pytestmark = pytest.mark.skipif(
    os.environ.get("PICKASSO_BROWSER_TESTS") != "1",
    reason="Opt-in browser acceptance suite",
)


def test_pending_slice_retains_pixels_and_position_until_atomic_replacement(browser_app):
    page, workspace, jobs, temporary, errors = browser_app
    page.route("**/slice-viewer-test", lambda route: route.fulfill(content_type="text/html", body='''
      <script type="importmap">{"imports":{"three":"/vendor/three.module.js"}}</script>
      <div id="viewer" style="position:relative;width:400px;height:320px"></div>'''))
    page.goto(page.url + "slice-viewer-test")
    result = page.evaluate('''async () => {
      const {Volume3D}=await import('/viewer3d.js');
      const canvas=document.createElement('canvas');canvas.width=24;canvas.height=20;
      const context=canvas.getContext('2d'), calls=[], waiting=new Map(), produced=new Map();
      const makeBitmap=async url=>{
        const index=Number(new URL(url,location.href).searchParams.get('index'));
        context.fillStyle=['#444444','#dddddd','#888888','#3366cc','#ee8833','#669955'][index];
        context.fillRect(0,0,24,20);
        context.fillStyle='#ffffff';context.fillRect(2,3,5,4);
        const image=await createImageBitmap(canvas);produced.set(url,image);return image;
      };
      const loader=(url,signal)=>{
        calls.push(url);
        if(url==='/slice?index=1')return makeBitmap(url);
        // Deliberately ignore cancellation here: publication must still reject
        // an obsolete bitmap whose decoder completes after a newer request.
        return new Promise((resolve,reject)=>waiting.set(url,{signal,reject,
          release:async()=>resolve(await makeBitmap(url))}));
      };
      const viewer=new Volume3D(document.querySelector('#viewer'),{loadSliceBitmap:loader});
      const warnings=[];viewer.container.addEventListener('viewer3dwarning',e=>warnings.push(e.detail.message));
      try{
        await viewer.load({id:'fixture',shape:[6,20,24],voxel_size:[2,3,5],origin:[11,-5,29],
          slices:{z:1},labels:[],picks:[]},{bounds:[48,60,30],meshes:[]},{z:'/slice?index=1'});
        viewer.setDecorations({bounds:false,grid:false,orientation:false});
        viewer.setCameraMode('orthographic');viewer.setView('xy');
        viewer.setPlaneOptions({z:{opacity:1}});viewer.controls.enableDamping=false;
        const capture=()=>{
          viewer.screenshot();const gl=viewer.renderer.getContext();
          const pixels=new Uint8Array(gl.drawingBufferWidth*gl.drawingBufferHeight*4);
          gl.readPixels(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
          let checksum=0,lit=0;for(let i=0;i<pixels.length;i++){checksum=(checksum+pixels[i]*(i%31+1))>>>0;
            if(i%4===3&&pixels[i]>20)lit++;}
          const plane=viewer._planes.z;
          return {visible:plane.visible,index:plane.userData.index,position:plane.position.toArray(),
            texture:plane.material.map.uuid,sourceKey:plane.userData.sourceKey,checksum,lit};
        };
        const before=capture();
        const pendingTwo=viewer.updateSlices({z:2},{z:'/slice?index=2'});
        await viewer.updateSlices({z:2},{z:'/slice?index=2'});
        const during=capture();
        const pendingThree=viewer.updateSlices({z:3},{z:'/slice?index=3'});
        const superseded=waiting.get('/slice?index=2').signal.aborted;
        const duringNewer=capture();
        await waiting.get('/slice?index=3').release();await pendingThree;
        const after=capture();
        await waiting.get('/slice?index=2').release();await pendingTwo;
        const afterObsolete=capture(),obsoleteClosed=produced.get('/slice?index=2').width===0;
        const contrast=viewer.updateSlices({z:3},{z:'/slice?index=3&gamma=2'});
        await viewer.updateSlices({z:3},{z:'/slice?index=3'});
        const contrastAborted=waiting.get('/slice?index=3&gamma=2').signal.aborted;
        await waiting.get('/slice?index=3&gamma=2').release();await contrast;
        const afterContrast=capture(),contrastClosed=produced.get('/slice?index=3&gamma=2').width===0;
        const failing=viewer.updateSlices({z:4},{z:'/slice?index=4'});
        waiting.get('/slice?index=4').reject(new Error('Unavailable test slice'));await failing;
        const afterFailure=capture();
        const disposing=viewer.updateSlices({z:5},{z:'/slice?index=5'});
        viewer.dispose();await waiting.get('/slice?index=5').release();await disposing;
        return {before,during,duringNewer,after,afterObsolete,afterContrast,afterFailure,calls,
          superseded,obsoleteClosed,contrastAborted,contrastClosed,warnings,
          disposeClosed:produced.get('/slice?index=5').width===0,
          children:document.querySelector('#viewer').children.length};
      }finally{viewer.dispose();}
    }''')
    assert result["before"]["lit"] > 1000
    assert result["before"]["visible"]
    assert result["during"] == result["before"]
    assert result["duringNewer"] == result["before"]
    assert result["after"]["visible"] and result["after"]["index"] == 3
    assert result["after"]["lit"] > 1000
    assert result["after"]["texture"] != result["before"]["texture"]
    assert result["after"]["checksum"] != result["before"]["checksum"]
    np.testing.assert_allclose(result["before"]["position"], [-1 / 60, -1.5 / 60, -10 / 60])
    np.testing.assert_allclose(result["after"]["position"], [-1 / 60, -1.5 / 60, 0])
    assert result["afterObsolete"] == result["after"]
    assert result["afterContrast"] == result["after"]
    assert result["afterFailure"] == result["after"]
    assert result["superseded"] and result["obsoleteClosed"]
    assert result["contrastAborted"] and result["contrastClosed"]
    assert result["disposeClosed"] and result["children"] == 0
    assert result["calls"] == ["/slice?index=1", "/slice?index=2", "/slice?index=3",
                               "/slice?index=3&gamma=2", "/slice?index=4", "/slice?index=5"]
    assert len(result["warnings"]) == 1 and "Unavailable test slice" in result["warnings"][0]
    assert not errors


def test_three_dimensional_planes_use_the_loaded_browser_source_without_http(browser_app):
    page, workspace, jobs, temporary, errors = browser_app
    source = np.arange(9 * 20 * 24, dtype=np.float32).reshape(9, 20, 24)
    path = temporary / "cached-plane-fixture.npy"
    np.save(path, source)
    project = workspace.import_volume(path, voxel_size=[2, 3, 5])
    page.route("**/slice-cache-test", lambda route: route.fulfill(content_type="text/html", body='''
      <script type="importmap">{"imports":{"three":"/vendor/three.module.js"}}</script>
      <div id="viewer" style="position:relative;width:400px;height:320px"></div>'''))
    page.goto(page.url + "slice-cache-test")
    result = page.evaluate('''async project => {
      const [{Volume3D},{RawSliceCache}]=await Promise.all([import('/viewer3d.js'),import('/source-cache.js')]);
      const cache=new RawSliceCache();cache.configure(project);await cache.loadAll(project.id);
      const requests=[],fetch=window.fetch;
      window.fetch=(url,options)=>{requests.push(String(url));return fetch(url,options);};
      const viewer=new Volume3D(document.querySelector('#viewer'),{loadSliceBitmap:(url,signal)=>cache.bitmap(url,signal)});
      const slices={x:12,y:10,z:4};
      const url=(axis,index,extra='')=>`/api/projects/${project.id}/image?axis=${axis}&index=${index}&p_low=2&p_high=98&revision=0${extra}`;
      try{
        const image2d=await cache.bitmap(url('z',4));
        await viewer.load({...project,slices},{bounds:[48,60,45],meshes:[]},
          Object.fromEntries(Object.entries(slices).map(([axis,index])=>[axis,url(axis,index)])));
        image2d.close();
        const initialIntact=viewer._planes.z.material.map.image.width===24;
        const positions=[];
        for(const [axis,count] of [['z',9],['y',20],['x',24]]){
          for(const index of [0,1,2,count-1,Math.floor(count/2)]){
            await viewer.updateSlices({[axis]:index},{[axis]:url(axis,index)});
            const plane=viewer._planes[axis],a={x:0,y:1,z:2}[axis];
            positions.push({axis,index,loaded:plane.userData.index,visible:plane.visible,
              actual:plane.position.getComponent(a),
              expected:(project.origin[a]+index*project.voxel_size[a]-viewer._volume.center[a])*viewer._volume.scale});
          }
        }
        await viewer.updateSlices({z:4},{z:url('z',4,'&low=100&high=3000&gamma=1.5&average=3')});
        viewer.screenshot();
        const status=cache.status(project.id);viewer.dispose();
        const retained=await cache.bitmap(url('z',4)),retainedWidth=retained.width;retained.close();
        return {requests,positions,initialIntact,retainedWidth,status:{frames:status.frames,status:status.status}};
      }finally{viewer.dispose();window.fetch=fetch;cache.clear(project.id);}
    }''', project)
    assert result["requests"] == []
    assert result["status"] == {"frames": 9, "status": "ready"}
    assert result["initialIntact"] and result["retainedWidth"] == 24
    assert len(result["positions"]) == 15
    for position in result["positions"]:
        assert position["visible"] and position["loaded"] == position["index"]
        assert position["actual"] == pytest.approx(position["expected"])
    assert not errors
