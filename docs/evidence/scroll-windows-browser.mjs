// Native Edge acceptance against the running Windows application. Read-only UI actions.
import {spawn} from 'node:child_process';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createServer} from 'node:net';
const base='http://127.0.0.1:8787';
const reservation=createServer();await new Promise(resolve=>reservation.listen(0,'127.0.0.1',resolve));const port=reservation.address().port;await new Promise(resolve=>reservation.close(resolve));
const profile=await mkdtemp(join(tmpdir(),'pickasso-scroll-edge-'));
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
 ws.onmessage=e=>{const r=JSON.parse(e.data),p=pending.get(r.id);if(p){pending.delete(r.id);r.error?p.reject(Error(JSON.stringify(r.error))):p.resolve(r.result);}};
 await cdp('Page.enable');await cdp('Runtime.enable');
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
  const view=document.querySelector('.slice-view'),canvas=view.querySelector('canvas'),paints=[];
  performance.setResourceTimingBufferSize(4096);performance.clearResourceTimings();
  const requests=performance.getEntriesByType('resource').filter(x=>x.name.includes('/frame?')).length;
  const initial=Number(view.dataset.loadedSlice),start=performance.now();
  const observer=new MutationObserver(()=>paints.push({slice:Number(view.dataset.loadedSlice),time:performance.now()-start}));
  observer.observe(view,{attributes:true,attributeFilter:['data-loaded-slice']});
  for(let i=0;i<30;i++){canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:i<15?1:-1,shiftKey:true,cancelable:true}));await new Promise(resolve=>setTimeout(resolve,40));}
  const duration=performance.now()-start;await new Promise(resolve=>setTimeout(resolve,250));observer.disconnect();
  return {initial,final:Number(view.dataset.loadedSlice),paints:paints.length,paintsDuringInput:paints.filter(p=>p.time<=duration).length,duration_ms:duration,
    rawRequestsWhileScrolling:performance.getEntriesByType('resource').filter(x=>x.name.includes('/frame?')).length-requests,
    errors:[...document.querySelectorAll('.toast.error')].map(x=>x.textContent)};
 })()`);
 if(result.errors.length||result.paintsDuringInput<20||result.initial!==result.final||result.rawRequestsWhileScrolling)throw Error(JSON.stringify(result));
 const screenshot=await cdp('Page.captureScreenshot',{format:'png'});
 await writeFile('docs/screenshots/scroll-windows.png',Buffer.from(screenshot.data,'base64'));
 await writeFile('docs/evidence/scroll-windows-browser.json',JSON.stringify({platform:'Native Windows Edge',ready,result},null,2));
 console.log(JSON.stringify({platform:'Native Windows Edge',ram:ready.ram,...result}));
}finally{
 if(ws?.readyState===1){try{await cdp('Browser.close');}catch{}ws.close();}
 child.kill();await sleep(1000);await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:500}).catch(()=>{});
}
