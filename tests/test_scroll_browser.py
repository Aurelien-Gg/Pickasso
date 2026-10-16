"""Actual canvas regressions for responsive navigation of RAM-cached volumes."""
import json
import os
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest

from test_browser import browser_app

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser acceptance suite')


@pytest.fixture
def scroll_app(browser_app):
    from playwright.sync_api import expect
    page, workspace, jobs, temporary, errors = browser_app
    workspace._scroll_test_jobs = jobs
    path = temporary / 'Scroll phantom.npy'
    z, y, x = np.indices((24, 160, 192))
    np.save(path, (z * 7 + x * .3 + y * .4).astype(np.float32))
    project = workspace.import_volume(path)
    mask = np.zeros(project['shape'], np.uint16)
    mask[:, 50:100, 60:120] = 1
    project = workspace.commit_mask(project['id'], mask, 'Visible labels on each slice')
    workspace.selections.edit(project['id'], {'kind': 'all', 'scope': 'volume'})
    workspace.cache_control(project['id'], {'action': 'load'})
    source = (Path(__file__).parents[1] / 'pickasso' / 'static' / 'app.js').read_text()
    source += '\nwindow.__scroll={state,selection,sourceCache,labelCache,displayCache,memoryControls,bitmap,imageURL,loadFrames,setSlice,setLayout,selectProject,resultCache,resultReview,pollJobs};\n'
    page.route('**/app.js', lambda route: route.fulfill(content_type='text/javascript', body=source))
    page.reload()
    expect(page.locator('#dataset-name')).to_have_text('Scroll phantom')
    page.wait_for_function('()=>window.__scroll?.state.views[0]?.img!=null')
    page.wait_for_function('()=>__scroll.state.views[0].overlay!=null&&__scroll.state.views[0].selectionImage!=null')
    yield page, workspace, project, errors
    assert not errors
    assert page.locator('#toasts .error').all_text_contents() == []


def test_source_paints_while_overlays_wait_without_drawing_old_slice_labels(scroll_app):
    from playwright.sync_api import expect
    page, workspace, project, errors = scroll_app
    held = []
    page.evaluate('''()=>{
      // Start with a cold label frame while retaining cached source slices.
      clearInterval(__scroll.memoryControls.timer);
      __scroll.labelCache.clear(__scroll.state.project.id);
    }''')

    def hold_overlay(route):
        query = parse_qs(urlparse(route.request.url).query)
        if query.get('axis') == ['z'] and query.get('index') == ['19']:
            response = route.fetch()
            held.append((route, response.body(), response.headers))
        else:
            route.continue_()

    page.route(f'**/api/projects/{project["id"]}/label-frame?*', hold_overlay)
    page.route(f'**/api/projects/{project["id"]}/selection-overlay?*', hold_overlay)
    page.evaluate('''()=>{
      const view=__scroll.state.views[0], original=view.ctx.drawImage.bind(view.ctx);
      const previous=new Set([view.overlay,view.selectionImage]);
      window.__oldSliceLabelPaints=0;
      view.ctx.drawImage=(image,...rest)=>{
        if(view.loadedSlice===19&&previous.has(image))window.__oldSliceLabelPaints++;
        return original(image,...rest);
      };
      __scroll.setSlice(19,'z');
    }''')
    # These responses remain held: a Promise.all over source+overlays cannot pass.
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '19', timeout=3000)
    page.wait_for_timeout(100)
    assert len(held) == 2
    assert page.evaluate('window.__oldSliceLabelPaints') == 0
    for route, body, headers in held:
        route.fulfill(headers=headers, body=body)
    page.wait_for_function("()=>__scroll.state.views[0].overlayKey?.endsWith(':z:19')")
    assert page.evaluate('window.__oldSliceLabelPaints') == 0


def test_late_source_bitmap_is_closed_after_last_project_is_removed(scroll_app):
    from playwright.sync_api import expect
    page, workspace, project, errors = scroll_app
    page.evaluate('''()=>{
      const cache=__scroll.sourceCache,render=cache.bitmap.bind(cache);
      // Complete real native-source decoding, then delay delivery to the view.
      // This reaches the narrow window after decoding but before consumption,
      // even if removing the project aborts the original request's signal.
      cache.bitmap=async(url,signal)=>{
        const image=await render(url,signal),query=new URL(url,location.href).searchParams;
        if(query.get('axis')==='z'&&query.get('index')==='19'){
          window.__lateSourceBitmap=image;
          return new Promise(resolve=>{window.__releaseSource=()=>{cache.bitmap=render;resolve(image);};});
        }
        return image;
      };
      __scroll.state.slices.z=19;
      window.__lateScrollFrame=__scroll.loadFrames();
    }''')
    page.wait_for_function('()=>typeof window.__releaseSource==="function"&&window.__lateSourceBitmap.width>0')
    page.locator('.app-menus summary').filter(has_text='File').click()
    page.click('[data-command=details]')
    page.click('#remove-dataset')
    page.click('#confirm-remove')
    expect(page.locator('#dataset-name')).to_have_text('No dataset selected')
    result = page.evaluate('''async()=>{
      const before=[__lateSourceBitmap.width,__lateSourceBitmap.height];
      __releaseSource();await __lateScrollFrame;
      return {before,after:[__lateSourceBitmap.width,__lateSourceBitmap.height],project:__scroll.state.project};
    }''')
    assert min(result['before']) > 0, 'The view must receive a live decoded bitmap for this regression'
    assert result['project'] is None
    assert result['after'] == [0, 0], 'A bitmap delivered after project removal must be closed'
    assert page.locator('#toasts .error').all_text_contents() == []


def test_continuous_cached_shift_wheel_is_not_limited_to_ten_updates_per_second(scroll_app):
    page, workspace, project, errors = scroll_app
    page.evaluate('''async()=>{
      const {state,bitmap,imageURL,selection}=__scroll;
      for(let index=0;index<24;index++){
        state.slices.z=index;
        for(const url of [imageURL('z'),imageURL('z',true),selection.overlayURL('z')]){
          const image=await bitmap(url);image.close();
        }
      }
      state.slices.z=2;await __scroll.loadFrames();
    }''')
    result = page.evaluate('''async()=>{
      const view=__scroll.state.views[0],original=view.ctx.drawImage.bind(view.ctx),painted=[];
      let previous=view.loadedSlice;
      view.ctx.drawImage=(image,...rest)=>{
        if(image===view.img&&view.loadedSlice!==previous){
          previous=view.loadedSlice;painted.push({slice:previous,time:performance.now()});
        }
        return original(image,...rest);
      };
      const start=performance.now();
      for(let index=0;index<30;index++){
        view.canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:index<15?1:-1,shiftKey:true,cancelable:true}));
        await new Promise(resolve=>setTimeout(resolve,40));
      }
      const end=performance.now(),during=painted.filter(paint=>paint.time<=end);
      await new Promise(resolve=>setTimeout(resolve,200));
      view.ctx.drawImage=original;
      return {count:during.length,duration:end-start,displayed:view.loadedSlice,requested:__scroll.state.slices.z};
    }''')
    # Actual changed source-image paints, not calls to setSlice or drawAll.
    # A generous two-thirds of 25 Hz inputs allows loaded CI browser timing jitter.
    assert result['count'] >= 20, result
    assert result['displayed'] == result['requested'] == 2, result


def test_quad_reuses_unchanged_planes_when_one_slice_moves(scroll_app):
    page, workspace, project, errors = scroll_app
    page.evaluate("()=>__scroll.setLayout('quad')")
    page.wait_for_function('()=>__scroll.state.views.length===3&&__scroll.state.views.every(view=>view.img&&view.overlay&&view.selectionImage)')
    page.wait_for_timeout(300)
    result = page.evaluate('''async()=>{
      const {state,displayCache}=__scroll;
      const unchanged=state.views.filter(view=>view.axis!=='z').map(view=>({view,img:view.img,overlay:view.overlay,selection:view.selectionImage,previousKeys:Object.fromEntries(Object.entries(view.frameRequests||{}).map(([name,item])=>[name,item.key]))}));
      const requested=[],original=displayCache.bitmap.bind(displayCache);
      displayCache.bitmap=(url,...rest)=>{requested.push(url);return original(url,...rest);};
      state.slices.z=18;await __scroll.loadFrames();
      displayCache.bitmap=original;
      return {
        requested,
        planes:unchanged.map(({view,img,overlay,selection,previousKeys})=>({axis:view.axis,source:view.img===img,labels:view.overlay===overlay,selection:view.selectionImage===selection,previousKeys,keys:Object.fromEntries(Object.entries(view.frameRequests||{}).map(([name,item])=>[name,item.key]))})),
        reused:unchanged.every(({view,img,overlay,selection})=>view.img===img&&view.overlay===overlay&&view.selectionImage===selection),
        loaded:state.views.find(view=>view.axis==='z').loadedSlice
      };
    }''')
    assert result['loaded'] == 18
    assert result['reused'], json.dumps(result, indent=2)
    unrelated = [url for url in result['requested'] if parse_qs(urlparse(url).query).get('axis', [''])[0] in ('x', 'y')]
    assert unrelated == [], unrelated


@pytest.mark.parametrize('location', ['source', 'margin'])
@pytest.mark.parametrize('tool', ['brush', 'erase', 'polygon'])
def test_edit_cursor_has_visible_edges_on_black_and_white_sources(scroll_app, location, tool):
    page, workspace, project, errors = scroll_app
    result = page.evaluate('''async ({location,tool})=>{
      const {state}=__scroll,view=state.views[0];
      const saved={img:view.img,selection:view.selectionImage,tool:state.tool,overlay:state.overlay,picks:state.showPicks,cursor:view.cursor,zoom:view.zoom,brush:state.brush};
      state.tool=tool;state.overlay=false;state.showPicks=false;view.selectionImage=null;
      state.brush=9;view.cursor=location==='margin'?[-20,80]:[96,80];
      if(location==='margin')view.zoom=.6;
      const colors={},created=[];
      for(const [name,color] of [['black','#000'],['white','#fff']]){
        const source=document.createElement('canvas');source.width=4;source.height=4;
        const context=source.getContext('2d');context.fillStyle=color;context.fillRect(0,0,4,4);
        view.img=await createImageBitmap(source);created.push(view.img);view.draw();
        const transform=view.transform(),dpr=devicePixelRatio||1;
        const cx=(transform.x+(view.cursor[0]+.5)*transform.sx)*dpr;
        const cy=(transform.y+(view.cursor[1]+.5)*transform.sy)*dpr;
        const brush=['brush','erase'].includes(tool);
        const rx=(brush?state.brush*transform.sx:9)*dpr,ry=(brush?state.brush*Math.abs(transform.sy):9)*dpr;
        const pixels=view.ctx.getImageData(0,0,view.canvas.width,view.canvas.height);
        let black=0,white=0;
        for(let y=Math.floor(cy-ry-5);y<=Math.ceil(cy+ry+5);y++)for(let x=Math.floor(cx-rx-5);x<=Math.ceil(cx+rx+5);x++){
          if(brush&&Math.abs(Math.hypot((x-cx)/rx,(y-cy)/ry)-1)*Math.min(rx,ry)>4)continue;
          const index=(y*pixels.width+x)*4,channels=Array.from(pixels.data.slice(index,index+3));
          // A 1.5 CSS-pixel crosshair may straddle device pixels; allow its
          // antialiased edge while still requiring strong background contrast.
          if(pixels.data[index+3]>180&&channels.every(value=>value<(brush?20:110)))black++;
          if(pixels.data[index+3]>180&&channels.every(value=>value>(brush?235:145)))white++;
        }
        colors[name]={black,white,center:[cx,cy],size:[pixels.width,pixels.height],radii:[rx,ry],cursor:view.cursor,tool:state.tool};
      }
      Object.assign(view,{img:saved.img,selectionImage:saved.selection,cursor:saved.cursor,zoom:saved.zoom});
      Object.assign(state,{tool:saved.tool,overlay:saved.overlay,showPicks:saved.picks,brush:saved.brush});view.draw();
      created.forEach(image=>image.close());
      return colors;
    }''', {'location': location, 'tool': tool})
    minimum = 10 if tool == 'polygon' else 20
    assert result['black']['white'] > minimum, json.dumps(result, indent=2)
    assert result['white']['black'] > minimum, json.dumps(result, indent=2)


def test_loaded_segmentation_is_present_on_every_cached_source_paint(scroll_app):
    page, workspace, project, errors = scroll_app
    result = page.evaluate('''async()=>{
      const {state,sourceCache,labelCache,memoryControls}=__scroll;
      await Promise.all([sourceCache.loadAll(state.project.id),labelCache.loadAll(state.project.id)]);
      const fetchBefore=window.fetch,requests=[];
      window.fetch=(url,...args)=>{if(/\\/(frame|image|label-frame|overlay)\\?/.test(String(url)))requests.push(String(url));return fetchBefore(url,...args);};
      const view=state.views[0],draw=view.ctx.drawImage.bind(view.ctx),render=labelCache.bitmap.bind(labelCache),paints=[];
      // Even a slower local overlay conversion must arrive in the same presented
      // source frame; its raw values are already resident and require no HTTP.
      labelCache.bitmap=async(...args)=>{const image=await render(...args);await new Promise(resolve=>setTimeout(resolve,20));return image;};
      let previous=view.loadedSlice;
      view.ctx.drawImage=(image,...args)=>{
        if(image===view.img&&view.loadedSlice!==previous){
          previous=view.loadedSlice;
          const expected=[state.project.id,state.project.revision,'','z',previous].join(':');
          paints.push({slice:previous,overlayReady:!!view.overlay&&view.overlayKey===expected});
        }
        return draw(image,...args);
      };
      for(const index of [4,5,6,7,8,7,6,5]){state.slices.z=index;await __scroll.loadFrames();}
      view.ctx.drawImage=draw;labelCache.bitmap=render;window.fetch=fetchBefore;
      return {paints,requests,source:sourceCache.status(state.project.id),labels:labelCache.status(state.project.id)};
    }''')
    assert len(result['paints']) == 8, result
    assert all(frame['overlayReady'] for frame in result['paints']), result
    assert result['requests'] == [], result
    assert result['source']['status'] == result['labels']['status'] == 'ready'


@pytest.mark.parametrize('cached', [False, True])
def test_xy_is_y_up_while_xz_yz_and_slice_order_are_preserved(scroll_app, cached):
    page, workspace, project, errors = scroll_app
    result = page.evaluate('''async cached=>{
      const {state,sourceCache,labelCache}=__scroll;
      clearInterval(__scroll.memoryControls.timer);
      if(cached)await Promise.all([sourceCache.loadAll(state.project.id),labelCache.loadAll(state.project.id)]);
      Object.assign(state,{contrast:'manual',low:0,high:512,gamma:1,invert:false,overlay:false,showPicks:false});
      const frames=[];
      for(const axis of ['z','y','x']){
        document.querySelector(`[data-axis="${axis}"]`).click();
        const size=state.project.shape[{z:0,y:1,x:2}[axis]];
        for(const index of [0,Math.floor(size/2),size-1]){
          state.slices[axis]=index;await __scroll.loadFrames();
          const view=state.views[0],selection=view.selectionImage;view.selectionImage=null;view.draw();
          const t=view.transform(),dpr=devicePixelRatio||1;
          // Sample positions from the top-left bounding box, independently
          // of the signed voxel transform used by drawing and hit testing.
          const top=Math.min(t.y,t.y+t.h*t.sy),dy=Math.abs(t.sy);
          const sample=(u,v)=>Array.from(view.ctx.getImageData(
            Math.floor((t.x+(u+.5)*t.sx)*dpr),Math.floor((top+(v+.5)*dy)*dpr),1,1).data);
          const samples=[];
          for(const u of [Math.floor(t.w/4),Math.floor(3*t.w/4)]){
            for(const v of [Math.floor(t.h/4),Math.floor(3*t.h/4)])samples.push({u,v,pixel:sample(u,v)});
          }
          frames.push({axis,index,loaded:view.loadedSlice,samples});
          view.selectionImage=selection;
        }
      }
      return frames;
    }''', cached)
    volume = workspace.volume(project['id'])
    for frame in result:
        assert frame['loaded'] == frame['index']
        for sample in frame['samples']:
            u, v, index = sample['u'], sample['v'], frame['index']
            zyx = {'z': (index, 159-v, u), 'y': (v, index, u), 'x': (v, u, index)}[frame['axis']]
            expected = round(float(volume[zyx]) * 255 / 512)
            np.testing.assert_allclose(sample['pixel'][:3], expected, atol=1)
            assert sample['pixel'][3] == 255
    np.testing.assert_array_equal(volume, np.load(workspace._source_path(project['source'])))


def test_y_up_painting_picks_overlays_and_cursor_zoom_stay_aligned(scroll_app):
    from playwright.sync_api import expect
    from test_browser import assign_selection, wait_saved

    page, workspace, project, errors = scroll_app
    page.click('[data-workspace=segment]')
    with page.expect_response(lambda r: r.url.endswith('/selection') and r.request.method == 'POST'):
        page.click('#selection-clear')
    expect(page.locator('#selection-clear')).to_be_enabled()
    page.wait_for_function('()=>!__scroll.selection.busy')
    # Upper-left screen position maps to a high Y voxel, away from existing labels.
    point = page.evaluate('''()=>{
      const view=__scroll.state.views[0],t=view.transform(),box=view.canvas.getBoundingClientRect();
      const top=Math.min(t.y,t.y+t.h*t.sy);
      return {x:box.left+t.x+35.5*t.sx,y:box.top+top+29.5*Math.abs(t.sy)};
    }''')
    with page.expect_response(lambda r: r.url.endswith('/selection') and r.request.method == 'POST') as selected:
        page.mouse.click(point['x'], point['y'])
    np.testing.assert_allclose(selected.value.request.post_data_json['points'][0], [35, 130], atol=.05)
    page.wait_for_function('''()=>{
      const {state}=__scroll,view=state.views[0];
      return view.selectionImage&&view.selectionRevision===state.selection.revision;
    }''')
    # Check the actual preview at the clicked position and at its vertical mirror.
    read_overlay = '''kind=>{
      const {state}=__scroll,view=state.views[0],t=view.transform(),dpr=devicePixelRatio||1;
      const saved={source:state.source,overlay:state.overlay,opacity:state.opacity,cursor:view.cursor,selection:view.selectionImage};
      state.source=false;state.overlay=kind==='labels';state.opacity=1;view.cursor=null;
      if(kind==='labels')view.selectionImage=null;
      view.draw();
      const top=Math.min(t.y,t.y+t.h*t.sy),sample=v=>Array.from(view.ctx.getImageData(
        Math.floor((t.x+35.5*t.sx)*dpr),Math.floor((top+(v+.5)*Math.abs(t.sy))*dpr),1,1).data);
      const result={hit:sample(29),mirror:sample(130)};
      Object.assign(state,{source:saved.source,overlay:saved.overlay,opacity:saved.opacity});
      Object.assign(view,{cursor:saved.cursor,selectionImage:saved.selection});view.draw();return result;
    }'''
    preview = page.evaluate(read_overlay, 'selection')
    assert preview['hit'][3] > 0 and preview['mirror'][3] == 0
    assign_selection(page)
    assert workspace.mask(project['id'])[12, 130, 35] == 1
    assert workspace.mask(project['id'])[12, 29, 35] == 0
    page.wait_for_function('()=>__scroll.state.views[0].overlayKey?.includes(`:${__scroll.state.project.revision}:`)')
    overlay = page.evaluate(read_overlay, 'labels')
    assert overlay['hit'] == [167, 139, 250, 255]
    assert overlay['mirror'][3] == 0
    page.click('[data-workspace=pick]')
    with page.expect_response(lambda r: r.url.endswith('/update') and r.request.method == 'POST'):
        page.mouse.click(point['x'], point['y'])
    wait_saved(page)
    pick = workspace.project(project['id'])['picks'][0]
    np.testing.assert_allclose([pick['x'], pick['y'], pick['z']], [35, 130, 12], atol=.05)
    # Signed Y scale must keep the same voxel under the pointer when zooming.
    page.mouse.move(point['x'], point['y'])
    page.mouse.wheel(0, -120)
    page.wait_for_function('()=>__scroll.state.views[0].zoom>1')
    uv = page.evaluate('''point=>__scroll.state.views[0].uv({clientX:point.x,clientY:point.y})''', point)
    np.testing.assert_allclose(uv, [35, 130], atol=.05)


def test_ram_loaded_result_stays_visible_through_continuous_slider_and_mouse_redraws(scroll_app):
    from playwright.sync_api import expect
    from pickasso.jobs import validate_settings
    page, workspace, project, errors = scroll_app
    identity = uuid.uuid4().hex
    directory = workspace.root / 'jobs' / identity
    directory.mkdir()
    scores = np.full(project['shape'], -1e6, np.float32)
    for z in range(scores.shape[0]):
        scores[z, 50:100, 10 + z * 2:30 + z * 2] = 1
    np.save(directory / 'scores.npy', scores)
    # Register the completed scores with the fixture's server-side Jobs instance.
    record = dict(id=identity, project_id=project['id'], project_name=project['name'],
                  shape=project['shape'], settings=validate_settings({}, scores.shape),
                  status='completed', progress=1, applied=False, message='Completed',
                  created='2026-01-01T12:00:00+00:00')
    jobs = workspace._scroll_test_jobs
    with jobs._condition:
        jobs._records[identity] = record
        jobs._save(record)
    page.click('[data-workspace=segment]')
    page.evaluate('''async id=>{await __scroll.pollJobs();__scroll.resultReview.select(id);}''', identity)
    # Exercise the real RAM action so "In RAM" must include the active result.
    page.evaluate("async()=>{await __scroll.memoryControls.action('load');}")
    expect(page.locator('#memory-load')).to_have_text('In RAM', timeout=20000)
    expect(page.locator('.memory-status')).to_contain_text('preview 24/24')
    result = page.evaluate('''async()=>{
      const {state,resultCache,resultReview}=__scroll,view=state.views[0];
      state.slices.z=2;await __scroll.loadFrames();
      const originalFetch=fetch,requests=[],originalBitmap=resultCache.bitmap.bind(resultCache);
      window.fetch=(url,...args)=>{if(/\\/(preview-frame|preview|frame|image|label-frame|overlay)\\?/.test(String(url)))requests.push(String(url));return originalFetch(url,...args);};
      // Even a non-zero local conversion delay must not remove the last pair
      // during redraws while the next source/result pair is being prepared.
      resultCache.bitmap=async(...args)=>{const image=await originalBitmap(...args);await new Promise(resolve=>setTimeout(resolve,12));return image;};
      const originalDraw=view.draw.bind(view),originalImage=view.ctx.drawImage.bind(view.ctx),paints=[];
      let current=null;
      view.draw=()=>{current={slice:view.loadedSlice,requested:state.slices.z,source:false,result:false};originalDraw();paints.push(current);current=null;};
      view.ctx.drawImage=(image,...args)=>{if(current){if(image===view.img)current.source=true;if(image===view.result)current.result=true;}return originalImage(image,...args);};
      const redraw=setInterval(()=>view.draw(),4),start=performance.now();
      try{
        for(let i=0;i<30;i++){
          const slider=document.querySelector('#slice-slider');slider.value=String(i<15?i+3:32-i);
          slider.dispatchEvent(new Event('input',{bubbles:true}));
          await new Promise(resolve=>setTimeout(resolve,40));
        }
        const during=paints.slice();await __scroll.loadFrames();
        return {during,requests,elapsed:performance.now()-start,loaded:view.loadedSlice,requested:state.slices.z,
          ready:resultCache.status(state.project.id).status};
      }finally{clearInterval(redraw);view.draw=originalDraw;view.ctx.drawImage=originalImage;resultCache.bitmap=originalBitmap;window.fetch=originalFetch;}
    }''')
    assert result['requests'] == []
    assert result['ready'] == 'ready'
    visible = [paint for paint in result['during'] if paint['source']]
    assert visible and all(paint['result'] for paint in visible), result
    assert len({paint['slice'] for paint in visible}) >= 12, result
    assert result['loaded'] == result['requested'] == 3
    assert workspace.project(project['id'])['revision'] == project['revision']
    # Threshold change must never reuse the earlier binary mask or claim that
    # the new threshold is already fully resident.
    page.fill('#result-threshold', '2')
    page.wait_for_function('()=>__scroll.resultCache.status(__scroll.state.project.id)?.status==="ready"')
    result = page.evaluate('''async()=>{
      const {state,resultCache,resultReview}=__scroll;
      const image=await resultCache.bitmap(resultReview.previewURL('z'));
      const canvas=document.createElement('canvas');canvas.width=image.width;canvas.height=image.height;
      const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0);image.close();
      return {threshold:resultCache.active.threshold,foreground:[...ctx.getImageData(0,0,canvas.width,canvas.height).data].filter((v,i)=>i%4===3&&v>0).length};
    }''')
    assert result == {'threshold': 2, 'foreground': 0}
