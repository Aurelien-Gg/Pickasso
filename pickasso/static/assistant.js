// The browser owns the live view. A command only completes after the visible frame is current.
import {VisualContext} from './assistant-visual.js';

const el = id => document.getElementById('assist-' + id);
const toggle = document.getElementById('assistant-toggle');
const panel = document.getElementById('assistant-panel');
const require = (ok, text) => { if (!ok) throw new Error(text); };
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

export class AssistantPanel {
  constructor(bindings) {
    Object.assign(this, bindings);
    this.generation = 0;
    this.sessionKey = '';
    this.layers = new WeakMap();
    this.visual = new VisualContext(this);
    toggle.onclick = () => {
      const opening = panel.classList.toggle('hidden') === false;
      toggle.setAttribute('aria-expanded', String(opening));
      if (opening) {
        document.body.classList.remove('focus-view');
        if (innerWidth <= 790) document.body.classList.add('show-sidebar');
        panel.parentElement.scrollTop = 0;
      }
    };
    const bind = (id, action) => el(id).onclick = () => Promise.resolve().then(action).catch(e => this.note(e.message));
    bind('practice', async () => {
      await this.openProject(await this.api('/assistant/practice', {}));
      this.navigatePoint([53,61,7]);
      this.note('Synthetic volume · Ask for the left ring on slice 8.');
    });
    bind('connect', () => this.tab ? this.disconnect() : this.connect());
    bind('accept', async () => {
      await this.post('accept', {code:this.code});
      this.connected = true;
      this.update();
      this.visual.start();
      this.note('Paired. Press F8 in the Codex terminal and ask about this slice.');
    });
    bind('pause', () => this.mode(!this.paused));
    el('edits').onchange = () => this.mode(this.paused).catch(() => this.disconnect());
    bind('pin', () => this.markMode('pin'));
    bind('unpin', () => { this.pin = null; this.drawAll(); });
    bind('outline', () => {
      this.outline = !this.outline;
      el('outline').classList.toggle('active', this.outline);
      this.loadFrames();
    });
    bind('diff', async () => {
      await this.local('refine_mask', {operation:'compare', proposal:this.preview.id, other:this.preview.parent});
    });
    panel.querySelectorAll('[data-refine]').forEach(b => b.onclick = () => {
      const op = b.dataset.refine;
      if (['include','exclude'].includes(op)) this.markMode(op);
      else this.local('refine_mask', {operation:op,proposal:this.preview.id}).catch(e => this.note(e.message));
    });
    addEventListener('pagehide', () => this.disconnect());
  }

  note(message) { el('note').textContent = message; }
  post(action, data={}) {
    return this.api('/assistant/' + action, {tab:this.tab, ...data}, action==='close'?{keepalive:true}:{});
  }
  update() {
    el('connect').textContent = this.tab ? 'Disconnect' : 'Connect';
    el('practice').hidden = !!this.tab;
    el('accept').hidden = !this.code || !!this.connected;
    el('accept').textContent = 'Accept ' + this.code;
    el('controls').hidden = !this.connected;
    el('pause').hidden = !this.connected;
    el('pause').textContent = this.paused ? 'Resume' : 'Pause';
    el('state').textContent = this.paused ? 'Paused' : this.connected ? 'Sharing on request' : this.tab ? 'Waiting' : 'Offline';
    toggle.dataset.live = String(!!this.connected && !this.paused);
    toggle.textContent = this.connected ? (this.paused?'Codex · Paused':'Codex · Live') : 'Codex';
  }
  async connect() {
    const s = this.state;
    require(s.project, 'Open a volume or choose Practice volume.');
    const project = s.project.id;
    this.original = this.settings();
    this.tab = (await this.post('open',{project})).tab;
    if (s.project?.id !== project) return this.disconnect();
    this.sessionKey=crypto.randomUUID().slice(0,8);
    this.note('Run Talk to Pickasso.cmd or ask your local Codex task to call get_context. Match the code before accepting.');
    this.update();
    this.listen(this.tab);
  }
  async mode(paused) {
    this.paused = paused;
    if (paused) this.visual.stop();
    this.generation++;
    this.markMode(null);
    this.update();
    await this.post('mode',{paused,editable:el('edits').checked});
    if(!paused) { this.visual.start(); await this.loadFrames(); if(this.has3D())this.load3D(); }
  }
  disconnect() {
    if (!this.tab) return;
    this.post('close').catch(()=>{});
    Object.assign(this,{tab:null,code:null,connected:false,paused:false,preview:null,pin:null,stroke:null,review:null});
    this.visual.stop();
    this.markMode(null);
    this.generation++;
    this.layers = new WeakMap();
    el('edits').checked = false;
    el('versions').replaceChildren(); el('warnings').replaceChildren();
    for (const id of ['draft','summary','job']) el(id).textContent = '';
    this.note('Disconnected. No more images or commands will be exchanged.');
    this.update();
    this.drawAll();
    if (this.has3D() && this.state.project) this.load3D();
  }
  async listen(tab) {
    try {
      while (this.tab === tab) {
        const msg = await this.post('poll');
        if (this.tab !== tab) break;
        this.code = msg.pending;
        this.update();
        if (!msg.call) {
          if (msg.pending) await wait(650);
          continue;
        }
        const {uid,tool,args} = msg.call;
        const beat = setInterval(() => this.post('heartbeat').catch(()=>{}), 9000);
        try {
          let ack;
          try {
            const observation = tool === 'get_context' && args.observe
              ? await this.visual.observe(args.observe) : null;
            await this.execute(tool,args,uid);
            const view = this.context();
            if (observation) view.observation = this.visual.capture(observation, view);
            ack = {uid,view};
          } catch (e) {
            if (args.observe) this.visual.status(e.message);
            this.note(e.message);
            ack = {uid,error:e.message};
          }
          if (tab===this.tab && !this.paused) await this.post('ack',ack).catch(e=>this.note(e.message));
        } finally { clearInterval(beat); }
      }
    } catch (e) {
      if (this.tab===tab) { this.disconnect(); this.note(e.message); }
    }
  }
  settings() {
    const s=this.state;
    return {axis:s.axis,xyz:['x','y','z'].map(a=>s.slices[a]),layout:s.layout,overlay:s.overlay,
      zoom:s.views.find(v=>v.axis===s.axis)?.zoom||1,opacity:s.opacity,average:s.average,
      contrast:s.contrast==='auto'?[]:[s.low,s.high]};
  }
  context() {
    const s=this.state;
    const data = {...this.settings(),project:s.project.id,revision:s.project.revision,
      selection:s.selection?.revision||0,snapshot:s.snapshot?.id||null,slice_number:s.slices[s.axis]+1,
      material:s.label,pin:this.pin||null,proposal:this.preview?.id||null,
      pointer:this.visual.point?.[2]===s.slices.z && s.axis==='z' && !s.snapshot ? this.visual.point : null,
      pan:s.views.find(v=>v.axis===s.axis)?.pan,outline:!!this.outline};
    const signature = JSON.stringify(data);
    if (this.signature!==signature) { this.signature=signature; this.generation++; }
    return {...data,visual:this.visual.state(),displayed_review:this.review||null,frame:this.sessionKey+'-'+this.generation,mesh:this.has3D()?(this.meshReady()?'ready':'pending'):'hidden'};
  }
  busy() {
    const s=this.state;
    return this.stroke || s.busy || s.play || this.hasEdits() || document.getElementById('modal').open ||
      s.views.some(v=>v.drag || v.points.length || v.measure.length);
  }
  local(tool,args) { return this.execute(tool,{...args,frame:this.context().frame}); }
  async execute(tool,args,uid=null) {
    require(!this.paused && !this.busy() && !this.executing, 'Finish the current interaction, then try again.');
    this.executing = true;
    try {
      const before = this.context(), tab=this.tab;
      const result = await this.post(uid?'execute':'local',{uid,tool,args,view:before});
      require(this.tab===tab && !this.paused && !this.busy() && this.context().frame===before.frame,
        'Interaction superseded. Refresh state and check receipts before retrying.');
      if (tool==='set_view') this.move(args.restore ? this.original : args);
      if (result.receipt && ['apply_reviewed','undo_application'].includes(tool)) {
        this.preview=null; this.review=null;
        await this.refreshCurrent();
        el('draft').textContent='';
        el('versions').replaceChildren(); el('warnings').replaceChildren();
        el('actions').hidden=true;
        el('summary').textContent=result.receipt.action+' · revision '+result.receipt.revision;
      }
      if (result.proposal) {
        this.preview=result.proposal; this.review=null;
        this.beforePreview();
        this.state.overlay=true;
        if (!this.state.opacity) this.state.opacity=.35;
        document.getElementById('toggle-overlay').classList.add('active');
        const p=this.preview;
        el('draft').textContent=p.target+' · '+p.id.slice(0,6)+'\n'+(p.job?'Volume · Z '+p.interval.join('–'):'Slice '+p.slice_number+' · '+p.pixels+' px');
        el('actions').hidden=false;
        el('versions').replaceChildren(); el('warnings').replaceChildren();
        for(const item of result.alternatives||[]){
          const button=document.createElement('button');
          button.textContent=item.id.slice(0,6)+' · '+item.pixels+' px';
          button.title='Switch to this version';
          button.onclick=()=>this.local('refine_mask',{proposal:p.id,operation:'select',other:item.id}).catch(e=>this.note(e.message));
          el('versions').append(button);
        }
        if(result.warnings?.length) {
          const label=document.createElement('small');
          label.textContent='Check transitions';
          el('warnings').append(label);
          for (const [i,issue] of result.warnings.slice(0,5).entries()){
            const button=document.createElement('button');
            button.textContent='Z '+issue.slice_number;
            button.title=issue.reasons.join(', ');
            button.onclick=()=>this.local('review_result',{job:p.job,warning:i+1}).catch(e=>this.note(e.message));
            el('warnings').append(button);
          }
        }
        el('actions').querySelector('[data-refine=correct]').hidden=!p.job;
        el('actions').querySelector('[data-refine=back]').disabled=!p.parent;
        el('diff').disabled=!p.parent;
        el('summary').textContent='';
        if (result.goto) this.move({axis:'z',slice_number:result.goto,layout:this.state.layout==='3d'?'quad':this.state.layout});
        if (this.has3D()) this.load3D();
      }
      if (result.summary) {
        const m=result.summary;
        el('summary').textContent='Add to '+m.name+' · Z '+m.interval.join('–')+'\n'+m.added+' new · '+m.collisions+' conflicts · '+m.locked+' locked'+(result.blocked?'\n'+result.blocked:'');
        el('summary').textContent+=m.verified_anchors?'\nAnchors verified · '+m.verified_anchors.join(', '):'';
      }
      if (result.job) el('job').textContent=result.status+' · '+result.job.slice(0,8)+' · '+Math.round(result.progress*100)+'%';
      const frame=this.context().frame;
      if (tool==='set_view'||result.proposal||tool==='get_context'||tool==='inspect_region') {
        await this.loadFrames();
        require(this.state.views.every(v=>v.img && v.loadedSlice===this.state.slices[v.axis]), 'The requested source frame is not ready.');
        if (this.preview && this.state.overlay && !this.state.snapshot)
          require(this.state.views.every(v=>this.layers.get(v)?.img && this.layers.get(v)?.key===this.key(v)),
            'The matching overlay is not ready. Refresh the preview.');
      }
      require(tab===this.tab && !this.paused && frame===this.context().frame && !this.busy(), 'View changed during rendering. Request fresh context.');
      if(result.review)this.review=result.review;
      this.note(tool==='inspect_region' ? 'Sent requested image tiles to Codex.' :
        this.preview ? 'Teal preview · Added in lime, removed in pink.' : 'Connected to this tab.');
    } finally { this.executing=false; }
  }

  move(a) {
    const s=this.state, axis=a.axis??s.axis, axes=['x','y','z'], at=axes.indexOf(axis);
    const xyz=a.xyz || axes.map(k=>s.slices[k]);
    require(at>=0 && [a.xyz,a.delta,a.slice_number].filter(v=>v!=null).length<=1,'Choose a valid axis and one position.');
    if (a.delta!=null) xyz[at]+=a.delta;
    if (a.slice_number!=null) xyz[at]=a.slice_number-1;
    require(xyz.length===3 && xyz.every((n,i)=>Number.isInteger(n)&&n>=0&&n<s.project.shape[2-i]), 'Slice or position outside the volume.');
    require(!a.layout||['single','quad','3d'].includes(a.layout),'Unsupported layout');
    require(a.zoom==null||a.zoom>=.1&&a.zoom<=64,'Zoom must be between 0.1 and 64');
    require(a.average==null||Number.isInteger(a.average)&&a.average>0&&a.average<=s.project.shape[2-at],'Invalid averaging count');
    require(a.opacity==null||a.opacity>=0&&a.opacity<=1,'Invalid opacity');
    require(!a.contrast?.length||a.contrast.length===2&&a.contrast[0]<a.contrast[1],'Invalid contrast range');
    if (a.layout && a.layout!==s.layout) this.setLayout(a.layout);
    if (axis!==s.axis) this.setAxis(axis);
    this.navigatePoint(xyz);
    for (const key of ['opacity','overlay','average']) if (a[key]!=null) s[key]=a[key];
    if (a.contrast) {
      s.contrast=a.contrast.length?'manual':'auto';
      if (a.contrast.length) [s.low,s.high]=a.contrast;
    }
    const view=s.views.find(v=>v.axis===axis);
    if (view && a.zoom!=null) { view.zoom=a.zoom; view.pan=[0,0]; }
    document.getElementById('toggle-overlay').classList.toggle('active',s.overlay);
    this.renderInspector();
    this.drawAll();
    if (this.has3D()) this.load3D();
  }

  markMode(mode) {
    this.mark = mode && mode!==this.mark ? mode : null;
    el('pin').classList.toggle('active',this.mark==='pin');
    panel.querySelectorAll('[data-refine]').forEach(b=>b.classList.toggle('active',b.dataset.refine===this.mark));
  }
  pointer(view,e) {
    if (!this.mark || this.paused || !this.connected || e.button!==0) return false;
    if (view.axis!=='z' || view.loadedSlice!==this.state.slices.z || this.state.snapshot) {
      this.note('Choose a loaded XY slice with working labels.'); return true;
    }
    const point=event=>view.uv(event).map(Math.round);
    if (!view.within(point(e))) return true;
    if(this.state.axis!=='z') this.setAxis('z');
    if (this.mark==='pin') {
      this.pin=[...point(e),view.loadedSlice]; this.markMode(null); this.navigatePoint(this.pin);
      this.note('Pinned at XYZ '+this.pin.join(', ')); return true;
    }
    const operation=this.mark, points=this.stroke=[point(e)], canvas=view.canvas;
    const frame=this.context().frame;
    canvas.setPointerCapture(e.pointerId);
    const move=event=>{
      const p=point(event);
      if(view.within(p)&&points.length<4096)points.push(p);
      view.draw();
    };
    const finish=event=>{
      canvas.removeEventListener('pointermove',move);
      for(const name of ['pointerup','pointercancel'])canvas.removeEventListener(name,finish);
      this.markMode(null); this.stroke=null;
      if(event.type==='pointerup' && this.tab && this.context().frame===frame) {
        this.local('refine_mask',{proposal:this.preview.id,operation,points,radius:this.state.brush}).catch(e=>this.note(e.message));
      }
      view.draw();
    };
    canvas.addEventListener('pointermove',move);
    for(const name of ['pointerup','pointercancel'])canvas.addEventListener(name,finish);
    return true;
  }
  key(v) {
    return [this.preview?.id,this.preview?.compare,v.axis,this.state.slices[v.axis],this.outline].join(':');
  }
  async layer(v) {
    if (!this.preview || this.paused || this.state.snapshot || !this.state.overlay) return;
    const key=this.key(v);
    if (this.layers.get(v)?.key===key) return this.layers.get(v).promise;
    const entry={key};
    this.layers.set(v,entry);
    entry.promise=this.post('overlay',{axis:v.axis,index:this.state.slices[v.axis],proposal:this.preview.id,outline:this.outline})
      .then(async data=>{
        const img=new Image();
        img.src='data:image/png;base64,'+data.image;
        await img.decode();
        if (!v.disposed && this.key(v)===key) { entry.img=img; v.draw(); }
      }).catch(e=>{if(this.layers.get(v)===entry){this.layers.delete(v);this.note(e.message);}});
    return entry.promise;
  }
  meshKey() { return this.preview?.job && !this.state.snapshot ? this.preview.id : ''; }
  mesh() { return this.post('mesh',{proposal:this.preview.id}); }
  draw(v,t) {
    if (!this.tab || this.state.snapshot) return;
    const entry=this.layers.get(v), ctx=v.ctx;
    ctx.save();
    if(entry?.img && this.state.overlay && entry.key===this.key(v)) {
      ctx.globalAlpha=Math.min(1,this.state.opacity*2);
      v.drawImage(entry.img,t);
      ctx.globalAlpha=1;
    }
    if (v.axis==='z') {
      const dot=([u,w],r)=>{ctx.beginPath();ctx.arc(t.x+(u+.5)*t.sx,t.y+(w+.5)*t.sy,r,0,2*Math.PI);};
      if (this.pin?.[2]===v.loadedSlice) { dot(this.pin,7);ctx.strokeStyle='#ffdc65';ctx.lineWidth=2;ctx.stroke(); }
      else if (this.visual.point?.[2]===v.loadedSlice) {
        dot(this.visual.point,11);ctx.strokeStyle='#102737';ctx.lineWidth=4;ctx.stroke();
        ctx.strokeStyle='#8be7ff';ctx.lineWidth=2;ctx.stroke();
      }
      if (this.stroke) {
        ctx.fillStyle=this.mark==='include'?'#59ebcc88':'#fe759788';
        for(const p of this.stroke){dot(p,Math.max(2,this.state.brush*t.sx));ctx.fill();}
      }
    }
    ctx.restore();
  }
}
