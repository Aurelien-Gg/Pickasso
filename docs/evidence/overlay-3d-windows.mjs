// Native Edge acceptance against the running Windows application. Read-only UI actions.
import {spawn} from 'node:child_process';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createServer} from 'node:net';
const base='http://127.0.0.1:8787';
const reservation=createServer();await new Promise(resolve=>reservation.listen(0,'127.0.0.1',resolve));const port=reservation.address().port;await new Promise(resolve=>reservation.close(resolve));
const profile=await mkdtemp(join(tmpdir(),'pickasso-overlay-edge-'));
const edge=join(process.env['PROGRAMFILES(X86)']||'C:\\Program Files (x86)','Microsoft','Edge','Application','msedge.exe');
const child=spawn(edge,['--headless=new','--no-first-run','--no-default-browser-check',`--remote-debugging-port=${port}`,`--user-data-dir=${profile}`,'--window-size=1440,1000','about:blank'],{stdio:'ignore'});
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let ws,serial=0;const pending=new Map();
function cdp(method,params={}){return new Promise((resolve,reject)=>{const id=++serial;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});}
async function evaluate(expression){const r=await cdp('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.text+': '+JSON.stringify(r.exceptionDetails.exception));return r.result.value;}
try{
 let pages;
 for(let i=0;i<100;i++){try{pages=await(await fetch(`http://127.0.0.1:${port}/json/list`)).json();if(pages.length)break;}catch{}await sleep(100);}
 if(!pages?.length)throw Error('Native Edge debugging target did not start');
 ws=new WebSocket(pages.find(p=>p.type==='page').webSocketDebuggerUrl);
 await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject;});
 ws.onmessage=e=>{const r=JSON.parse(e.data),p=pending.get(r.id);if(p){pending.delete(r.id);r.error?p.reject(Error(JSON.stringify(r.error))):p.resolve(r.result);}
  if(r.method==='Fetch.requestPaused')void(async()=>{
   const request=r.params;
   const reply=await cdp('Fetch.getResponseBody',{requestId:request.requestId});
   const source=(reply.base64Encoded?Buffer.from(reply.body,'base64').toString('utf8'):reply.body)+'\nwindow.__nativeReview={state,sourceCache,labelCache,setLayout,setSlice,loadFrames,load3D};\n';
   await cdp('Fetch.fulfillRequest',{requestId:request.requestId,responseCode:200,responseHeaders:[{name:'Content-Type',value:'text/javascript; charset=utf-8'}],body:Buffer.from(source).toString('base64')});
  })().catch(error=>console.error(error));
 };
 await cdp('Page.enable');await cdp('Runtime.enable');
 await cdp('Fetch.enable',{patterns:[{urlPattern:'*/app.js',requestStage:'Response'}]});
 await cdp('Page.navigate',{url:base});
 let ready;
 for(let i=0;i<600;i++){
  ready=await evaluate(`(()=>({name:document.querySelector('#dataset-name')?.textContent,ram:document.querySelector('.memory-status')?.textContent,load:document.querySelector('#memory-load')?.textContent,slice:document.querySelector('.slice-view')?.dataset.loadedSlice,errors:[...document.querySelectorAll('.toast.error')].map(x=>x.textContent)}))()`);
  if(ready.errors?.length)throw Error(JSON.stringify(ready));
  if(ready.slice!==undefined&&ready.load==='In RAM')break;
  if(i===40)await evaluate(`(()=>{const b=document.querySelector('#memory-load');if(b?.textContent==='Load all'&&!b.disabled)b.click();})()`);
  await sleep(100);
 }
 if(ready?.load!=='In RAM')throw Error('Source not ready: '+JSON.stringify(ready));
 const result=await evaluate(`(async()=>{
  const {state,labelCache,sourceCache}=__nativeReview,view=state.views[0],canvas=view.canvas,paints=[];
  performance.setResourceTimingBufferSize(4096);performance.clearResourceTimings();
  const initial=view.loadedSlice,start=performance.now(),draw=view.ctx.drawImage.bind(view.ctx);let previous=initial;
  view.ctx.drawImage=(image,...args)=>{if(image===view.img&&view.loadedSlice!==previous){previous=view.loadedSlice;paints.push({slice:previous,overlayReady:view.overlayKey===[state.project.id,state.project.revision,'',view.axis,previous].join(':')});}return draw(image,...args);};
  for(let i=0;i<30;i++){canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:i<15?1:-1,shiftKey:true,cancelable:true}));await new Promise(resolve=>setTimeout(resolve,40));}
  const duration=performance.now()-start;await new Promise(resolve=>setTimeout(resolve,250));view.ctx.drawImage=draw;
  return {initial,final:view.loadedSlice,paints:paints.length,missingOverlays:paints.filter(p=>!p.overlayReady).length,duration_ms:duration,
    imageRequests:performance.getEntriesByType('resource').filter(x=>/\\/(frame|image|label-frame|overlay)\\?/.test(x.name)).length,
    source:sourceCache.status(state.project.id),labels:labelCache.status(state.project.id),
    errors:[...document.querySelectorAll('.toast.error')].map(x=>x.textContent)};
 })()`);
 if(result.errors.length||result.paints<20||result.initial!==result.final||result.imageRequests||result.missingOverlays)throw Error(JSON.stringify(result));
 await evaluate(`__nativeReview.setLayout('3d')`);
 let scene;
 for(let i=0;i<600;i++){
  scene=await evaluate(`(()=>{const s=__nativeReview.state;return {key:s.threeKey,preview:s.meshPreview,planes:s.three?Object.values(s.three._planes).map(p=>({index:p.userData.index,axis:p.userData.planeAxis})):[],errors:[...document.querySelectorAll('.toast.error')].map(x=>x.textContent)};})()`);
  if(scene.errors.length)throw Error(JSON.stringify(scene));
  if(scene.key&&scene.planes.length===3&&scene.preview)break;
  await sleep(100);
 }
 if(!scene.key||scene.planes.length!==3)throw Error('3D scene did not load: '+JSON.stringify(scene));
 const slices=await evaluate(`(async()=>{
  const {state,setSlice}=__nativeReview,viewer=state.three,apply=viewer._applyVisibility.bind(viewer),position=viewer._positionPlane.bind(viewer);
  performance.clearResourceTimings();let hidden=0,changes=0,previous=viewer._planes.z.userData.index;
  viewer._applyVisibility=()=>{apply();if(Object.values(viewer._planes).some(p=>!p.visible))hidden++;};
  viewer._positionPlane=axis=>{position(axis);if(axis==='z'&&viewer._planes.z.userData.index!==previous){previous=viewer._planes.z.userData.index;changes++;}};
  const initial=state.slices.z,start=performance.now();
  for(let i=0;i<30;i++){setSlice(state.slices.z+(i<15?1:-1),'z');await new Promise(resolve=>setTimeout(resolve,40));}
  await new Promise(resolve=>setTimeout(resolve,250));
  viewer._applyVisibility=apply;viewer._positionPlane=position;
  return {initial,final:viewer._planes.z.userData.index,changes,hiddenPlanes: hidden,duration_ms:performance.now()-start,
   imageRequests:performance.getEntriesByType('resource').filter(x=>/\\/(frame|image|label-frame|overlay)\\?/.test(x.name)).length,
   preview:state.meshPreview,errors:[...document.querySelectorAll('.toast.error')].map(x=>x.textContent)};
 })()`);
 if(slices.errors.length||slices.changes<20||slices.initial!==slices.final||slices.imageRequests||slices.hiddenPlanes)throw Error(JSON.stringify(slices));
 const screenshot=await cdp('Page.captureScreenshot',{format:'png'});
 await writeFile('docs/screenshots/overlay-3d-windows.png',Buffer.from(screenshot.data,'base64'));
 await writeFile('docs/evidence/overlay-3d-windows.json',JSON.stringify({platform:'Native Windows Edge',ready,slices2d:result,slices3d:slices},null,2));
 console.log(JSON.stringify({platform:'Native Windows Edge',ram:ready.ram,slices2d:{paints:result.paints,missingOverlays:result.missingOverlays,imageRequests:result.imageRequests},slices3d:slices}));

}finally{
 if(ws?.readyState===1){try{await cdp('Browser.close');}catch{}ws.close();}
 child.kill();await sleep(1000);await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:500}).catch(()=>{});
}
