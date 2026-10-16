const fallbackEscape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fallbackNumber = (value, digits=2) => Number(value).toLocaleString(undefined,{maximumFractionDigits:digits});

/** Complete pick browsing and bounded component pages, scoped to one project. */
export class ObjectsTable {
  constructor({state,api,escape=fallbackEscape,toast,selectPoint,onSelectComponent,onSelectPick,formatNumber=fallbackNumber}) {
    Object.assign(this,{state,api,escape,toast,selectPoint,onSelectComponent,onSelectPick,formatNumber});
    this.generation=0;this.pageSize=25;this.projectId=null;
    this.filters={components:{query:'',label:'',connectivity:6,min_size:1,offset:0},picks:{query:'',label:'',offset:0}};
  }

  render(element,mode='components') {
    if(!element)return;
    clearTimeout(this.timer);this.generation++;
    this.element=element;this.mode=mode==='picks'?'picks':'components';
    const project=this.state.project;
    const snapshot=this.mode==='components'?this.state.snapshot:null;
    if(this.mode==='components'&&this.snapshotId!==(snapshot?.id||null)){this.filters.components.offset=0;this.selectedComponent=null;}
    this.snapshotId=snapshot?.id||null;
    if(this.projectId!==project?.id){
      this.projectId=project?.id;this.selectedComponent=null;
      for(const value of Object.values(this.filters)){value.query='';value.label='';value.offset=0;}
    }
    if(this.revision!==project?.revision)this.selectedComponent=null;
    this.revision=project?.revision;
    if(!project){element.innerHTML='<p class="muted small">Open a volume to list objects.</p>';return;}
    const f=this.filters[this.mode],escape=this.escape,definitions=snapshot?.labels||project.labels;
    if(f.label&&!definitions.some(label=>String(label.id)===f.label))f.label='';
    element.classList.add('objects-panel');
    element.innerHTML=`<div class="objects-controls"><label class="control"><span class="control-label">Find ${this.mode==='picks'?'picks':'components'}</span><input data-object-query type="search" value="${escape(f.query)}" placeholder="${this.mode==='picks'?'ID, class, or coordinates':'Class or component ID'}" aria-label="Search ${this.mode}"></label><div class="objects-filters"><label class="control"><span class="control-label">Class</span><select data-object-label aria-label="Filter by class"><option value="">All classes</option>${definitions.map(label=>`<option value="${label.id}" ${String(label.id)===f.label?'selected':''}>${escape(label.name)}</option>`).join('')}</select></label>${this.mode==='components'?`<label class="control"><span class="control-label">Connectivity</span><select data-object-connectivity aria-label="Voxel connectivity">${[6,18,26].map(n=>`<option value="${n}" ${f.connectivity===n?'selected':''}>${n} neighbors</option>`).join('')}</select></label><label class="control"><span class="control-label">Minimum voxels</span><input data-object-minimum type="number" min="1" step="1" value="${f.min_size}" aria-label="Minimum component voxel count"></label>`:''}</div></div><div class="objects-table-wrap"><table class="objects-table"><thead><tr><th>${this.mode==='picks'?'Pick':'Component'}</th><th>${this.mode==='picks'?'Class':'Size'}</th><th title="Zero-based voxel coordinates, X Y Z">XYZ</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody></tbody></table></div><div class="objects-pagination"><button class="button subtle" data-object-prev>Previous</button><span class="objects-status" aria-live="polite"></span><button class="button subtle" data-object-next>Next</button></div><p class="control-hint">Zero-based voxel XYZ.${this.mode==='components'?' Locate uses an occupied voxel; XYZ shows the centroid.':''}</p>`;
    const find=selector=>element.querySelector(selector);
    find('[data-object-query]').oninput=event=>{
      f.query=event.target.value;f.offset=0;this.generation++;
      clearTimeout(this.timer);this.timer=setTimeout(()=>this.refresh(),250);
    };
    find('[data-object-label]').onchange=event=>{f.label=event.target.value;f.offset=0;this.refresh();};
    const connectivity=find('[data-object-connectivity]');
    if(connectivity)connectivity.onchange=event=>{f.connectivity=Number(event.target.value);f.offset=0;this.refresh();};
    const minimum=find('[data-object-minimum]');
    if(minimum)minimum.onchange=()=>{
      const value=Number(minimum.value);
      if(!Number.isSafeInteger(value)||value<1){minimum.setCustomValidity('Enter a positive whole number.');minimum.reportValidity();return;}
      minimum.setCustomValidity('');f.min_size=value;f.offset=0;this.refresh();
    };
    find('[data-object-prev]').onclick=()=>{f.offset=Math.max(0,f.offset-this.pageSize);this.refresh();};
    find('[data-object-next]').onclick=()=>{f.offset+=this.pageSize;this.refresh();};
    return this.refresh();
  }

  async refresh() {
    clearTimeout(this.timer);
    const element=this.element,mode=this.mode,project=this.state.project;
    if(!element||!project||this.projectId!==project.id)return;
    const generation=++this.generation,projectId=project.id,revision=project.revision;
    const snapshot=mode==='components'?this.state.snapshot:null,snapshotId=snapshot?.id||null;
    const f={...this.filters[mode]},labels=new Map((snapshot?.labels||project.labels).map(label=>[String(label.id),label]));
    const status=element.querySelector('.objects-status'),body=element.querySelector('tbody');
    const prev=element.querySelector('[data-object-prev]'),next=element.querySelector('[data-object-next]');
    if(!body)return;
    body.innerHTML=`<tr><td colspan="4" class="muted">${mode==='components'?'Computing components…':'Loading picks…'}</td></tr>`;
    status.textContent='Loading…';prev.disabled=true;next.disabled=true;element.setAttribute('aria-busy','true');
    const current=()=>generation===this.generation&&this.element===element&&this.mode===mode&&this.state.project?.id===projectId&&(mode==='picks'||(this.state.snapshot?.id||null)===snapshotId);
    try {
      let rows,total;
      if(mode==='picks') {
        const query=f.query.trim().toLocaleLowerCase();
        const all=(project.picks||[]).filter(pick=>{
          if(f.label&&String(pick.class_id)!==f.label)return false;
          if(!query)return true;
          const label=labels.get(String(pick.class_id));
          return [pick.id,label?.name,pick.x,pick.y,pick.z,pick.note,pick.status].join(' ').toLocaleLowerCase().includes(query);
        });
        total=all.length;rows=all.slice(f.offset,f.offset+this.pageSize);
      }else {
        const params=new URLSearchParams({query:f.query,connectivity:f.connectivity,min_size:f.min_size,offset:f.offset,limit:this.pageSize});
        if(f.label)params.set('label_id',f.label);
        if(snapshotId)params.set('snapshot_id',snapshotId);
        const result=await this.api(`/projects/${encodeURIComponent(projectId)}/components?${params}`);
        if(!current())return;
        if(this.state.project.revision!==revision)return this.refresh();
        rows=result.components;total=result.total;
      }
      if(!current())return;
      if(f.offset>=total&&f.offset>0){this.filters[mode].offset=Math.max(0,Math.floor((total-1)/this.pageSize)*this.pageSize);return this.refresh();}
      this.rows=rows;
      const escape=this.escape,fmt=this.formatNumber;
      body.innerHTML=rows.length?rows.map((row,i)=>{
        const isPick=mode==='picks',coordinates=isPick?[row.x,row.y,row.z]:row.centroidXYZ;
        const label=isPick?labels.get(String(row.class_id)):labels.get(String(row.label_id));
        const selected=isPick?String(row.id)===String(this.state.selectedPick):row.id===this.selectedComponent;
        const identity=isPick?String(row.id).slice(0,8):row.id;
        const name=isPick?escape(identity):`${escape(row.label_name)}<small>${escape(identity)}</small>`;
        const size=isPick?escape(label?.name||'Unassigned'):`${escape(fmt(row.count,0))}<small>${escape(fmt(row.physical_volume_nm3,2))} nm³</small>`;
        return `<tr class="${selected?'selected':''}" data-object-row="${i}"><td title="${escape(row.id)}">${name}</td><td>${size}</td><td class="object-coordinates" title="${escape(coordinates.join(', '))}">${coordinates.map(value=>escape(fmt(value,2))).join(' · ')}</td><td class="object-actions"><button class="button subtle" data-object-locate="${i}" title="Center views on this ${isPick?'pick':'component'}">Locate</button><button class="button subtle" data-object-select="${i}" ${!isPick&&snapshotId?'disabled':''} title="${!isPick&&snapshotId?'Choose Working labels to select voxels.':isPick?'Select this pick':'Select this connected component'}">Select</button></td></tr>`;
      }).join(''):`<tr><td colspan="4" class="muted">${f.query||f.label?'No matching objects.':mode==='picks'?'No picks.':'No connected components.'}</td></tr>`;
      status.textContent=total?`${fmt(f.offset+1,0)}–${fmt(f.offset+rows.length,0)} of ${fmt(total,0)}`:'0 objects';
      prev.disabled=f.offset===0;next.disabled=f.offset+rows.length>=total;
      for(const button of body.querySelectorAll('[data-object-locate]'))button.onclick=()=>{
        if(!current())return;
        const row=rows[Number(button.dataset.objectLocate)];
        const point=mode==='picks'?[row.x,row.y,row.z]:row.positionXYZ;
        this.runAction(button,()=>this.selectPoint?.(point,row));
      };
      for(const button of body.querySelectorAll('[data-object-select]'))button.onclick=()=>{
        if(!current())return;
        const row=rows[Number(button.dataset.objectSelect)];
        this.runAction(button,async()=>{
          if(mode==='picks')await this.onSelectPick?.(row);
          else{this.selectedComponent=row.id;await this.onSelectComponent?.({...row,connectivity:f.connectivity});}
          if(current())for(const tr of body.querySelectorAll('[data-object-row]'))tr.classList.toggle('selected',rows[Number(tr.dataset.objectRow)].id===row.id);
        });
      };
    }catch(error){
      if(!current())return;
      body.innerHTML=`<tr><td colspan="4" class="muted">${this.escape(error.message)}</td></tr>`;
      status.textContent='Unavailable';this.toast?.(error.message,true);
    }finally{if(current())element.removeAttribute('aria-busy');}
  }

  async runAction(button,action) {
    button.disabled=true;
    try{await action();}catch(error){this.toast?.(error.message,true);}finally{if(button.isConnected)button.disabled=false;}
  }

  dispose() {
    this.generation++;clearTimeout(this.timer);this.element=null;this.rows=[];
  }
}
