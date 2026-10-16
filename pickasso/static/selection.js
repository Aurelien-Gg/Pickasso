/** Independent selection → refinement → explicit material assignment. */
export class SelectionController {
  constructor(hooks) {
    Object.assign(this, hooks);
    this.escape ||= value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    this.formatDuration ||= milliseconds => `${Math.floor(milliseconds / 1000)}s`;
    this.readNumberField ||= input => input?.value === '' ? NaN : Number(input?.value);
    this.projectId = null;
    this.directProject = null;
    this.tasks = new Map();
    this.seen = new Set();
    this.refreshSerial = 0;
    this.polling = false;
    this.timer = null;
    this.state.selectionScope ||= 'slice';
    this.state.selectionCombine ||= 'replace';
    this.state.selectionRanges ||= {};
    this.state.selectionRefinement ||= 'fill';
    this.state.selectionIterations ||= 1;
    this.state.selectionMinSize ||= 32;
    this.state.selectionKeepCount ||= 1;
  }

  get element() { return document.querySelector('#selection-controls'); }
  get busy() {
    const id = this.state.project?.id;
    return !!id && (this.directProject === id || [...this.tasks.values()].some(task => task.project_id === id && ['queued','running'].includes(task.status)));
  }

  _sync() {
    const id = this.state.project?.id ?? null;
    if (id !== this.projectId) {
      this.projectId = id;
      this.state.selection = null;
      this.state.selectionRanges = {};
      this.refreshSerial++;
    }
    this.state.selectionTask = [...this.tasks.values()].find(task => task.project_id === id && ['queued','running'].includes(task.status)) || null;
    this.state.selectionBusy = this.busy;
  }

  _depth(axis = this.state.axis) { return this.state.project?.shape[{z:0,y:1,x:2}[axis]] || 1; }
  _range(axis = this.state.axis) {
    const depth = this._depth(axis);
    const range = this.state.selectionRanges[axis] || [0, depth - 1];
    return [Math.max(0, Math.min(depth - 1, range[0])), Math.max(0, Math.min(depth - 1, range[1]))];
  }
  _connectivity(scope = this.state.selectionScope) {
    const previous = this.state.selectionConnectivity;
    return scope === 'volume' ? ([6,18,26].includes(previous) ? previous : previous === 8 ? 26 : 6)
      : ([4,8].includes(previous) ? previous : previous > 6 ? 8 : 4);
  }
  _data(data = {}) {
    const axis = data.axis || this.state.axis;
    const [first,last] = this._range(axis);
    return {axis, index:this.state.slices[axis], scope:this.state.selectionScope,
      first, last, combine:this.state.selectionCombine, connectivity:this._connectivity(data.scope || this.state.selectionScope),
      label_id:this.state.label, ...data};
  }
  _scopeText() {
    const scope = this.state.selectionScope, axis = this.state.axis.toUpperCase();
    const [first,last] = this._range();
    return scope === 'slice' ? `${axis} slice ${this.state.slices[this.state.axis] + 1}`
      : `${axis} slices ${first + 1}–${last + 1}${scope === 'volume' ? ' in 3D' : ' independently'}`;
  }
  _button(id, text, disabled = false, title = '') {
    return `<button type="button" id="${id}" class="button secondary" ${disabled ? 'disabled' : ''} ${title ? `title="${this.escape(title)}"` : ''}>${text}</button>`;
  }

  render() {
    this._sync();
    const element = this.element, project = this.state.project;
    if (!element) return;
    element.classList.toggle('hidden', !project || this.state.workspace !== 'segment' || !!this.state.snapshot);
    if (!project) { element.innerHTML = ''; return; }
    const selection = this.state.selection, busy = this.busy || this.state.busy;
    const label = project.labels.find(item => item.id === this.state.label);
    const count = selection?.count || 0;
    const scope = this.state.selectionScope, [first,last] = this._range(), depth = this._depth();
    const operation = this.state.selectionRefinement;
    const options = (values, active) => values.map(([value,text]) => `<option value="${value}" ${value === active ? 'selected' : ''}>${text}</option>`).join('');
    const smallButton = (id,text,disabled = busy,title = '') => this._button(id,text,disabled,title);
    const bounds = selection?.bounds ? selection.bounds.map(point => point.join(', ')).join(' → ') : 'Empty';
    element.innerHTML = `<section class="inspector-section selection-panel" style="padding:12px">
      <div class="section-title" style="margin-bottom:8px"><span>Selection</span><span class="badge" style="color:#ffcf40">PREVIEW</span></div>
      <div class="control-hint" id="selection-summary" role="status" style="margin:0 0 10px;color:var(--muted)" title="XYZ bounds: ${this.escape(bounds)}">${selection ? `${count.toLocaleString()} voxels · ${selection.in_plane_count.toLocaleString()} on this slice` : 'Loading selection…'}</div>
      <div class="selection-assignment" style="margin-bottom:12px;padding:9px;border:1px solid var(--line);border-radius:5px"><div class="control-label" style="margin-bottom:6px">Assign to ${this.escape(label?.name || 'material')}${label?.locked ? ' · locked' : ''}</div>
      <div class="tool-grid" style="grid-template-columns:repeat(3,minmax(0,1fr));gap:4px">${smallButton('selection-assign-add','Add',busy || !count || !label || label.locked,'Assign selected voxels to this material; locked materials are preserved')}${smallButton('selection-assign-subtract','Subtract',busy || !count || !label || label.locked,'Remove selected voxels only from this material')}${smallButton('selection-assign-replace','Replace',busy || !selection || !label || label.locked,'Replace this material within the explicit operation scope')}</div>
      <p class="control-hint" style="margin-top:5px">${this.escape(this._scopeText())}. Replace clears this material outside the selection in that scope. Assignments have label undo.</p></div>
      <div class="control-row" style="align-items:flex-start"><div class="control" style="margin-bottom:10px"><label class="control-label" for="selection-combine">Combine</label><select id="selection-combine" title="How the tool combines with your existing selection" ${busy ? 'disabled' : ''}>${options([['replace','Replace'],['add','Add'],['subtract','Subtract'],['intersect','Intersect']],this.state.selectionCombine)}</select></div>
      <div class="control" style="margin-bottom:10px"><label class="control-label" for="selection-scope">Scope</label><select id="selection-scope" title="Current slice, independent 2D slices, or connected 3D range" ${busy ? 'disabled' : ''}>${options([['slice','Slice · 2D'],['slices','Range · 2D'],['volume','Range · 3D']],scope)}</select></div></div>
      ${scope !== 'slice' ? `<div class="control-row"><div class="control"><label class="control-label" for="selection-first">First slice</label><input id="selection-first" type="number" min="1" max="${depth}" step="1" value="${first + 1}" ${busy ? 'disabled' : ''}></div><div class="control"><label class="control-label" for="selection-last">Last slice</label><input id="selection-last" type="number" min="1" max="${depth}" step="1" value="${last + 1}" ${busy ? 'disabled' : ''}></div></div>` : ''}
      <div class="tool-grid">${smallButton('selection-label','Select material',busy || !label,`Select ${label?.name || 'active material'} in ${this._scopeText()}`)}${smallButton('selection-clear','Clear',busy || !count,'Clear selection in the chosen scope')}</div>
      <p class="control-hint">Yellow = selection preview. Assign to change materials.</p>
      <details id="selection-refine-details" ${this.state.selectionRefineOpen ? 'open' : ''} style="margin-top:14px"><summary>Refine selection</summary>
        <div class="control"><label class="control-label" for="selection-refine-kind">Operation</label><select id="selection-refine-kind" ${busy ? 'disabled' : ''}>${options([['fill','Fill enclosed holes'],['close','Close gaps'],['remove_small','Remove small islands'],['keep_largest','Keep largest components'],['smooth','Smooth boundary'],['open','Open / remove thin connections'],['dilate','Grow boundary'],['erode','Shrink boundary'],['interpolate','Interpolate between endpoints']],operation)}</select></div>
        ${['close','open','dilate','erode','smooth'].includes(operation) ? `<div class="control"><label class="control-label" for="selection-iterations">${operation === 'smooth' ? 'Smoothing passes' : 'Radius / iterations'} · voxels</label><input id="selection-iterations" type="number" min="1" max="64" step="1" value="${this.state.selectionIterations}" ${busy ? 'disabled' : ''}></div>` : ''}
        ${operation === 'remove_small' ? `<div class="control"><label class="control-label" for="selection-min-size">Minimum component · voxels</label><input id="selection-min-size" type="number" min="1" step="1" value="${this.state.selectionMinSize}" ${busy ? 'disabled' : ''}></div>` : ''}
        ${operation === 'keep_largest' ? `<div class="control"><label class="control-label" for="selection-keep-count">Components to keep</label><input id="selection-keep-count" type="number" min="1" step="1" value="${this.state.selectionKeepCount}" ${busy ? 'disabled' : ''}></div>` : ''}
        <p class="control-hint">${operation === 'fill' ? 'Fills enclosed cavities. Use Close gaps for narrow breaks.' : operation === 'interpolate' ? 'Select shapes on both endpoint slices. Choose a slice range above; only slices between its endpoints change.' : operation === 'remove_small' ? 'Components below this voxel count are removed within the chosen scope.' : 'Refines the yellow preview within the chosen scope. Locked material voxels remain protected.'}</p>
        ${smallButton('selection-refine','Refine preview',busy || !count || (operation === 'interpolate' && scope === 'slice'))}

      </details>
      <details id="selection-options-details" ${this.state.selectionOptionsOpen ? 'open' : ''} style="margin-top:12px"><summary>Selection options & history</summary>
        <div class="control"><label class="control-label" for="selection-connectivity">Connectivity</label><select id="selection-connectivity" ${busy ? 'disabled' : ''}>${options((scope === 'volume' ? [[6,'6 · faces'],[18,'18 · faces and edges'],[26,'26 · faces, edges, corners']] : [[4,'4 · edges'],[8,'8 · edges and corners']]),this._connectivity())}</select></div>
        <div class="tool-grid">${smallButton('selection-all','Select all')}${smallButton('selection-invert','Invert')}${smallButton('selection-undo','Undo selection',busy || !selection?.can_undo)}${smallButton('selection-redo','Redo selection',busy || !selection?.can_redo)}</div>
        <div class="tool-grid" style="margin-top:8px">${smallButton('selection-copy-prev','Copy previous',busy || this.state.slices[this.state.axis] === 0,'Copy neighboring selection into the current slice')}${smallButton('selection-copy-next','Copy next',busy || this.state.slices[this.state.axis] === depth - 1,'Copy neighboring selection into the current slice')}</div>
      </details>
      <div id="selection-task" style="margin-top:10px" aria-live="polite"></div>
    </section>`;
    this.prepareNumberFields?.(element);
    const on = (id,event,callback) => element.querySelector('#' + id)?.addEventListener(event,callback);
    on('selection-combine','change',event => { this.state.selectionCombine = event.target.value; });
    on('selection-scope','change',event => { this.state.selectionScope = event.target.value; this.state.selectionConnectivity = this._connectivity(); this.render(); this.renderInspector?.(); });
    on('selection-connectivity','change',event => { this.state.selectionConnectivity = Number(event.target.value); });
    for (const field of ['first','last']) on('selection-' + field,'change',() => { if (this._readRange()) this.render(); });
    on('selection-refine-details','toggle',event => { this.state.selectionRefineOpen = event.target.open; });
    on('selection-options-details','toggle',event => { this.state.selectionOptionsOpen = event.target.open; });
    on('selection-refine-kind','change',event => { this.state.selectionRefinement = event.target.value; this.render(); });
    for (const [id,key] of [['selection-iterations','selectionIterations'],['selection-min-size','selectionMinSize'],['selection-keep-count','selectionKeepCount']]) {
      on(id,'change',event => { const number = this._readInteger(event.target); if (number !== null) this.state[key] = number; });
    }
    for (const kind of ['all','clear','invert','undo','redo']) on('selection-' + kind,'click',() => this.edit({kind}));
    on('selection-label','click',() => this.edit({kind:'label',label_ids:[this.state.label]}));
    on('selection-copy-prev','click',() => this.edit({kind:'copy-neighbor',scope:'slice',offset:-1}));
    on('selection-copy-next','click',() => this.edit({kind:'copy-neighbor',scope:'slice',offset:1}));
    on('selection-refine','click',() => this.refine({operation:this.state.selectionRefinement,iterations:this.state.selectionIterations,min_size:this.state.selectionMinSize,count:this.state.selectionKeepCount}));
    for (const mode of ['add','subtract','replace']) on('selection-assign-' + mode,'click',() => this.apply(mode));
    this._renderTask();
  }

  _readInteger(input) {
    const value = this.readNumberField(input), minimum = Number(input.min || 1), maximum = input.max ? Number(input.max) : Number.MAX_SAFE_INTEGER;
    const valid = Number.isSafeInteger(value) && value >= minimum && value <= maximum;
    input.setCustomValidity(valid ? '' : `Enter a whole number from ${minimum} to ${maximum}.`);
    if (!valid) { input.reportValidity(); return null; }
    return value;
  }
  _readRange() {
    if (this.state.selectionScope === 'slice') return true;
    const firstInput = this.element?.querySelector('#selection-first'), lastInput = this.element?.querySelector('#selection-last');
    if (!firstInput || !lastInput) return true;
    const first = this._readInteger(firstInput), last = this._readInteger(lastInput);
    if (first === null || last === null) return false;
    lastInput.setCustomValidity(last < first ? 'Last slice must be at or after the first slice.' : '');
    if (last < first) { lastInput.reportValidity(); return false; }
    this.state.selectionRanges[this.state.axis] = [first - 1,last - 1];
    return true;
  }
  _validateFields(action, data) {
    if (['undo','redo'].includes(data?.kind)) return true;
    if (!this._readRange()) return false;
    if (action !== 'refine') return true;
    for (const input of this.element?.querySelectorAll('input[type=number]') || []) {
      if (this._readInteger(input) === null) return false;
    }
    return true;
  }

  async refresh() {
    this._sync();
    const project = this.state.project;
    if (!project) { this.render(); return null; }
    const serial = ++this.refreshSerial;
    const axis = this.state.axis, index = this.state.slices[axis];
    const params = new URLSearchParams({axis:this.state.axis,index:this.state.slices[this.state.axis]});
    try {
      const result = await this.api(`/projects/${project.id}/selection?${params}`);
      if (serial !== this.refreshSerial || this.state.project?.id !== project.id || this.state.axis !== axis || this.state.slices[axis] !== index || result.revision < (this.state.selection?.revision ?? 0)) return null;
      this.state.selection = result;
      this.render();
      return result;
    } catch (error) {
      if (serial === this.refreshSerial && this.state.project?.id === project.id) this.toast(error.message,true);
      return null;
    }
  }

  overlayURL(axis = this.state.axis) {
    this._sync();
    if (!this.state.project || this.state.snapshot) return null;
    return `/api/projects/${this.state.project.id}/selection-overlay?${new URLSearchParams({axis,index:this.state.slices[axis],revision:this.state.selection?.revision ?? 0})}`;
  }

  async edit(data) { return this._run('edit', data); }
  async refine(data = {}) { return this._run('refine', data); }
  async apply(mode = 'add') {
    if (!this.state.selection) await this.refresh();
    if (!this.state.selection) return null;
    return this._run('apply', {mode,expected_revision:this.state.project.revision,selection_revision:this.state.selection.revision});
  }

  async _run(action, supplied) {
    this._sync();
    if (!this.state.project) return null;
    if (this.state.snapshot) { this.toast('Choose Working labels before editing the selection.',true); return null; }
    if (this.busy || this.state.busy) { this.toast('Wait for the current edit or cancel its calculation.',true); return null; }
    if (!this._validateFields(action, supplied)) return null;
    const data = this._data(supplied), projectId = this.state.project.id;
    this.refreshSerial++;
    const background = !['undo','redo'].includes(data.kind) && (data.scope !== 'slice' || action === 'refine' && data.operation === 'interpolate');
    this.directProject = projectId;
    this.render();
    try {
      if (background) {
        const record = await this.api(`/projects/${projectId}/selection/tasks`, {action,data});
        this.tasks.set(record.id,record);
        this._schedulePoll();
        return record;
      }
      const suffix = action === 'edit' ? '' : '/' + action;
      const result = await this.api(`/projects/${projectId}/selection${suffix}`,data);
      if (this.state.project?.id === projectId) {
        this.refreshSerial++;
        if (action === 'apply') {
          await this.refreshCurrent();
          await this.refresh();
          this.toast('Selection assigned to material. Label undo is available.');
        } else {
          this.state.selection = result;
          await this.loadFrames?.();
          this.renderInspector?.();
        }
      }
      return result;
    } catch (error) {
      this.toast(error.message,true);
      return null;
    } finally {
      if (this.directProject === projectId) this.directProject = null;
      this.render();
    }
  }

  _schedulePoll() {
    if (this.timer) return;
    this.timer = setTimeout(() => { this.timer = null; this.poll(); },650);
  }

  _renderTask() {
    const target = this.element?.querySelector('#selection-task');
    if (!target) return;
    const task = this.state.selectionTask;
    if (!task) {
      target.innerHTML = this.directProject === this.state.project?.id ? '<span class="control-hint">Updating selection…</span>' : '';
      return;
    }
    const elapsed = task.started ? Date.now() - Date.parse(task.started) : 0;
    target.innerHTML = `<div class="control-hint" style="color:var(--text);margin:0">${this.escape(task.message || task.kind)} · ${this.escape(this.formatDuration(elapsed))}</div><progress max="1" ${Number.isFinite(task.progress) ? `value="${task.progress}"` : ''} style="width:100%;height:5px;accent-color:#ffcf40" aria-label="Selection calculation progress"></progress><p class="control-hint">You can keep browsing. Changes appear when the operation finishes.</p>${this._button('selection-cancel',task.cancel_requested ? 'Cancelling…' : 'Cancel calculation',task.cancel_requested)}`;
    target.querySelector('#selection-cancel')?.addEventListener('click',async () => {
      try {
        const record = await this.api(`/tasks/${task.id}/cancel`,{});
        this.tasks.set(record.id,record); this._sync(); this._renderTask(); this._schedulePoll();
      } catch (error) { this.toast(error.message,true); }
    });
  }

  async poll() {
    if (this.polling) return;
    this.polling = true;
    try {
      const records = await this.api('/tasks');
      const wasBusy = this.busy;
      const previous = this.tasks;
      this.tasks = new Map(records.map(record => [record.id,record]));
      const completed = records.filter(record => !['queued','running'].includes(record.status) && !this.seen.has(record.id) && previous.has(record.id) && ['queued','running'].includes(previous.get(record.id).status));
      for (const record of records) if (!['queued','running'].includes(record.status)) this.seen.add(record.id);
      this._sync();
      if (wasBusy !== this.busy) this.render(); else this._renderTask();
      for (const record of completed) {
        if (record.status === 'completed') {
          if (this.state.project?.id === record.project_id) {
            await this.refreshCurrent();
            await this.refresh();
            await this.loadFrames?.();
          }
          this.toast(`${record.kind} completed · ${this.formatDuration(record.elapsed_seconds * 1000)}`);
        } else if (record.status === 'cancelled') this.toast('Selection calculation cancelled.');
        else this.toast(record.error || record.message || 'Selection calculation interrupted.',true);
      }
    } catch (error) {
      // Transient polling errors recover on the next poll. Explicit actions
      // surface errors immediately, without repeating background toasts.
    } finally {
      this.polling = false;
      if ([...this.tasks.values()].some(task => ['queued','running'].includes(task.status))) this._schedulePoll();
    }
  }
}
