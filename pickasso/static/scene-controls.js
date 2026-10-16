const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const fallbackEscape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

/** Contextual controls for the real 3D renderer; settings survive pane rebuilds. */
export class SceneControls {
  constructor({state, api, toast, escape=fallbackEscape, prepareNumberFields, readNumberField, load3D, scheduleFrames}) {
    Object.assign(this,{state,api,toast,escape,prepareNumberFields,readNumberField,load3D,scheduleFrames});
  }

  settings() {
    const s=this.state;
    s.scene ||= {};
    const c=s.scene;
    c.camera ||= 'orthographic'; c.view ||= 'iso';
    c.renderMode=s.renderMode || c.renderMode || 'surfaces';s.renderMode=c.renderMode;
    c.planes ||= {};
    for(const axis of ['x','y','z']) c.planes[axis]={visible:true,opacity:.55,...c.planes[axis]};
    c.clipping={enabled:false,axis:'z',side:'positive',thickness:10,...c.clipping};
    c.decorations={orientation:true,bounds:true,grid:true,...c.decorations};
    c.volumeOpacity ??= .35;
    c.wireframe ??= false;
    c.surfaceSize ??= 256;
    return c;
  }

  needsVolume() { return ['volume','mip'].includes(this.settings().renderMode); }

  apply() {
    const c=this.settings(),v=this.state.three;
    if(!v)return;
    v.setCameraMode(c.camera);
    if(this.appliedViewer!==v){v.setView(c.view);this.appliedViewer=v;}
    v.setRenderMode(c.renderMode);
    v.setWireframe?.(c.wireframe);
    v.setPlaneOptions(c.planes);
    v.setClipping(c.clipping);
    v.setDecorations(c.decorations);
    v.setVolumeOptions({low:this.state.low,high:this.state.high,gamma:this.state.gamma,opacity:c.volumeOpacity});
  }

  updateSampling() {
    const target=this.element?.querySelector('#scene-surface-sampling'),preview=this.state.meshPreview;
    if(target)target.textContent=!preview?'':preview.step>1?`Surface preview uses ${preview.step}-voxel blocks. Thin labels can appear thicker; smaller gaps may not resolve.`:'Surface preview follows the label grid.';
  }

  render(element) {
    if(!element)return;
    this.element=element;
    const c=this.settings(),escape=this.escape;
    const option=(value,label,current)=>`<option value="${value}" ${current===value?'selected':''}>${label}</option>`;
    const checked=value=>value?'checked':'';
    const opacity=(key,value,label)=>`<div class="intensity-row scene-opacity"><input data-scene-range="${key}" type="range" min="0" max="100" step="1" value="${Math.round(value*100)}" aria-label="${label}"><input data-scene-number="${key}" type="number" min="0" max="100" step="1" value="${Math.round(value*100)}" aria-label="${label} percent"></div>`;
    element.classList.add('scene-controls');
    element.innerHTML=`
      <div class="control"><label class="control-label" for="scene-render-mode">Rendering</label><select id="scene-render-mode" class="full">${[['surfaces','Label surfaces'],['volume','Volume rendering'],['mip','Maximum intensity (MIP)'],['slices','Slice planes']].map(([v,l])=>option(v,l,c.renderMode)).join('')}</select></div>
      ${c.renderMode==='surfaces'?`<div class="control"><label class="control-label" for="scene-surface-detail">Surface detail</label><select id="scene-surface-detail">${option(128,'Standard',c.surfaceSize)}${option(256,'High',c.surfaceSize)}</select></div><p id="scene-surface-sampling" class="control-hint"></p><label class="switch-row">Wireframe<input id="scene-wireframe" type="checkbox" ${checked(c.wireframe)}></label>`:''}
      ${this.needsVolume()?`<p class="control-hint">Sampled 8-bit source preview. Display black, white, and gamma set its intensity window.</p>${c.renderMode==='volume'?`<div class="control"><label class="control-label">Volume opacity</label>${opacity('volume',c.volumeOpacity,'Volume opacity')}</div>`:''}`:''}
      <div class="control"><label class="control-label" for="scene-camera">Projection</label><select id="scene-camera" class="full">${option('orthographic','Orthographic',c.camera)}${option('perspective','Perspective',c.camera)}</select></div>
      <div class="scene-presets tool-group" role="group" aria-label="Standard views">${[['iso','Isometric'],['xy','XY'],['xz','XZ'],['yz','YZ']].map(([v,l])=>`<button class="button subtle" data-scene-view="${v}" title="View ${l}">${l}</button>`).join('')}</div>
      <details class="scene-group" open><summary>Slice planes</summary>${[['z','XY'],['y','XZ'],['x','YZ']].map(([axis,label])=>`<div class="scene-plane-row" data-plane="${axis}"><label class="switch-row"><span class="axis-badge ${axis}">${label}</span><input type="checkbox" data-scene-plane="${axis}" aria-label="Show ${label} plane" ${checked(c.planes[axis].visible)}></label>${opacity(axis,c.planes[axis].opacity,label+' plane opacity')}</div>`).join('')}</details>
      <details class="scene-group" open><summary>Clipping</summary><label class="switch-row">Clip rendering<input id="scene-clip-enabled" type="checkbox" ${checked(c.clipping.enabled)}></label><div class="scene-clip-options"><div class="row"><label class="control">Axis<select id="scene-clip-axis">${['x','y','z'].map(a=>option(a,a.toUpperCase(),c.clipping.axis)).join('')}</select></label><label class="control">Keep<select id="scene-clip-side">${option('positive','Positive side',c.clipping.side)}${option('negative','Negative side',c.clipping.side)}${option('slab','Slab',c.clipping.side)}</select></label></div><label class="control ${c.clipping.side==='slab'?'':'hidden'}" id="scene-slab-control">Thickness · nm<input id="scene-clip-thickness" type="number" min="0.000001" step="any" value="${escape(c.clipping.thickness)}"></label><p class="control-hint">Clipping follows the shared slice position.</p></div></details>
      <details class="scene-group"><summary>View aids</summary>${[['orientation','Orientation axes'],['bounds','Volume bounds'],['grid','Reference grid']].map(([key,label])=>`<label class="switch-row">${label}<input data-scene-decoration="${key}" type="checkbox" ${checked(c.decorations[key])}></label>`).join('')}</details>`;
    this.prepareNumberFields?.(element);
    const find=selector=>element.querySelector(selector);
    find('#scene-render-mode').onchange=async event=>{
      this.state.renderMode=c.renderMode=event.target.value;
      this.apply();this.render(element);this.scheduleFrames?.();
      if(this.needsVolume() || !this.state.three) {
        try { await this.load3D?.(); } catch(error) { this.toast?.(error.message,true); }
      }
    };
    if(find('#scene-surface-detail'))find('#scene-surface-detail').onchange=async event=>{c.surfaceSize=Number(event.target.value);await this.load3D?.();};
    this.updateSampling();
    find('#scene-camera').onchange=event=>{c.camera=event.target.value;this.apply();};
    if(find('#scene-wireframe'))find('#scene-wireframe').onchange=event=>{c.wireframe=event.target.checked;this.apply();};
    element.querySelectorAll('[data-scene-view]').forEach(button=>button.onclick=()=>{c.view=button.dataset.sceneView;this.state.three?.setView(c.view);});
    element.querySelectorAll('[data-scene-plane]').forEach(input=>input.onchange=()=>{c.planes[input.dataset.scenePlane].visible=input.checked;this.apply();});
    element.querySelectorAll('[data-scene-decoration]').forEach(input=>input.onchange=()=>{c.decorations[input.dataset.sceneDecoration]=input.checked;this.apply();});
    for(const slider of element.querySelectorAll('[data-scene-range]')) {
      const key=slider.dataset.sceneRange,input=find(`[data-scene-number="${key}"]`);
      const set=(value,source)=>{
        if(!Number.isFinite(value)||value<0||value>100){input.setCustomValidity('Enter a percentage from 0 to 100.');input.reportValidity();return;}
        input.setCustomValidity('');const next=clamp(value/100,0,1);
        if(key==='volume')c.volumeOpacity=next;else c.planes[key].opacity=next;
        slider.value=value;
        if(source!==input){input.value=value;input.dataset.numericEdited='true';}
        this.apply();
      };
      slider.oninput=()=>set(Number(slider.value),slider);
      input.onchange=()=>set(this.readNumberField?this.readNumberField(input):Number(input.value),input);
    }
    const clippingEnabled=()=>{
      element.querySelectorAll('.scene-clip-options select,.scene-clip-options input').forEach(input=>input.disabled=!c.clipping.enabled);
    };
    find('#scene-clip-enabled').onchange=event=>{c.clipping.enabled=event.target.checked;clippingEnabled();this.apply();};
    find('#scene-clip-axis').onchange=event=>{c.clipping.axis=event.target.value;this.apply();};
    find('#scene-clip-side').onchange=event=>{c.clipping.side=event.target.value;find('#scene-slab-control').classList.toggle('hidden',c.clipping.side!=='slab');this.apply();};
    find('#scene-clip-thickness').onchange=event=>{
      const input=event.target,value=this.readNumberField?this.readNumberField(input):Number(input.value);
      if(!Number.isFinite(value)||value<=0){input.setCustomValidity('Enter a positive thickness in nanometres.');input.reportValidity();return;}
      input.setCustomValidity('');c.clipping.thickness=value;this.apply();
    };
    clippingEnabled();
  }
}
