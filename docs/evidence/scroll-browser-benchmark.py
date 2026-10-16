"""Isolated 1024² slice-navigation benchmark; no existing projects are opened.

Run from the repository root with the Playwright browser dependencies available.
Use --app-source / --memory-source to compare archived frontend implementations.
The optional screenshot uses a deliberate black/white source to check the cursor.
"""
import argparse,json,os,sys,tempfile,threading,time
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
import numpy as np
from http.server import ThreadingHTTPServer
from playwright.sync_api import sync_playwright
from pickasso.workspace import Workspace
from pickasso.server import make_handler
from pickasso.jobs import Jobs
parser=argparse.ArgumentParser();parser.add_argument('--app-source');parser.add_argument('--memory-source');parser.add_argument('--output',required=True);parser.add_argument('--screenshot');args=parser.parse_args()
with tempfile.TemporaryDirectory(prefix='pickasso-scroll-benchmark-') as temp:
 root=Path(temp);ws=Workspace(root/'workspace');jobs=Jobs(ws)
 rng=np.random.default_rng(81);volume=rng.normal(size=(24,1024,1024)).astype(np.float32)
 path=root/'1024 scroll phantom.npy';np.save(path,volume);del volume
 project=ws.import_volume(path);identity=project['id'];ws.cache_control(identity,{'action':'load'})
 while ws.cache_status(identity)['status']=='loading':time.sleep(.02)
 assert ws.cache_status(identity)['status']=='ready'
 server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(ws,jobs,token='browser-token'));thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch(headless=True,args=['--no-sandbox','--enable-unsafe-swiftshader']);page=browser.new_page(viewport={'width':1440,'height':1000});errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
   source=(Path(args.app_source) if args.app_source else Path('pickasso/static/app.js')).read_text();source+='\nwindow.__scroll={state,displayCache,bitmap,imageURL,selection,loadFrames,setSlice,setTool,rawCache:typeof sourceCache==="undefined"?null:sourceCache};\n'
   page.route('**/app.js',lambda route:route.fulfill(content_type='text/javascript',body=source))
   if args.memory_source:
    old_memory=Path(args.memory_source).read_text();page.route('**/memory.js',lambda route:route.fulfill(content_type='text/javascript',body=old_memory))
   page.goto(f'http://127.0.0.1:{server.server_port}')
   page.wait_for_function('()=>window.__scroll?.state.views[0]?.img!=null')
   page.evaluate('''async()=>{
    const {state,bitmap,imageURL,selection}=__scroll;
    for(let i=0;i<24;i++){state.slices.z=i;for(const url of [imageURL('z'),imageURL('z',true),selection.overlayURL('z')]){const image=await bitmap(url);image.close();}}
    state.slices.z=0;await __scroll.loadFrames();
   }''')
   requests=[];page.on('request',lambda request:requests.append(request.url))
   result=page.evaluate('''async()=>{
    const view=__scroll.state.views[0], original=view.ctx.drawImage.bind(view.ctx),paints=[];
    let last=view.loadedSlice;
    view.ctx.drawImage=(image,...rest)=>{if(image===view.img&&view.loadedSlice!==last){last=view.loadedSlice;paints.push({slice:last,ms:performance.now()-start});}return original(image,...rest);};
    const requests=[],start=performance.now();
    for(let i=0;i<30;i++){
      requests.push({ms:performance.now()-start,index:i});
      view.canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:i<20?1:-1,shiftKey:true,cancelable:true}));
      await new Promise(resolve=>setTimeout(resolve,40));
    }
    const scrollEnd=performance.now()-start;
    await new Promise(resolve=>setTimeout(resolve,250));
    view.ctx.drawImage=original;
    const during=paints.filter(p=>p.ms<=scrollEnd),gaps=during.slice(1).map((paint,i)=>paint.ms-during[i].ms).sort((a,b)=>a-b);
    return {requests,paints,scroll_ms:scrollEnd,paint_count:during.length,paint_fps:during.length/(scrollEnd/1000),median_paint_gap_ms:gaps[Math.floor(gaps.length/2)],max_paint_gap_ms:Math.max(...gaps),final_requested:__scroll.state.slices.z,final_displayed:view.loadedSlice};
   }''')
   result['error_notifications']=page.locator('#toasts .error').all_text_contents()
   result['source_requests_during_scroll']=sum('/frame?' in url or '/image?' in url for url in requests)
   result['browser_source_cache']=page.evaluate('()=>__scroll.rawCache?.status(__scroll.state.project.id)||null')
   result.update({'mode':'archived' if args.app_source else 'current','source_shape_zyx':project['shape'],'source_cache':ws.cache_status(identity),'errors':errors})
   if args.screenshot:
    page.evaluate('''async()=>{
     const {state}=__scroll,view=state.views[0];state.brush=35;__scroll.setTool('brush');
     state.overlay=false;state.showPicks=false;view.selectionImage=null;
     const image=document.createElement('canvas');image.width=1024;image.height=1024;
     const c=image.getContext('2d');c.fillStyle='#000';c.fillRect(0,0,512,1024);c.fillStyle='#fff';c.fillRect(512,0,512,1024);
     view.img=await createImageBitmap(image);view.cursor=[511.5,511.5];view.draw();
    }''')
    page.screenshot(path=args.screenshot)
   Path(args.output).write_text(json.dumps(result,indent=2));print(json.dumps({k:v for k,v in result.items() if k not in ('requests','paints','source_cache')},indent=2));browser.close()
 finally:
  jobs.close();ws.tasks.close();server.shutdown();server.server_close();ws.close();thread.join()
