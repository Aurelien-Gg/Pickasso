const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const number = value => String(Number(Number(value).toPrecision(6)));

export class ResultReview {
  constructor({getState, refreshFrames, modal, modalAction, onApply}) {
    Object.assign(this, {getState, refreshFrames, modal, modalAction, onApply});
    this.thresholds = new Map();
    this.enabled = false;
    this.jobId = null;
    this.requests = new Map();
  }

  jobs() {
    const s = this.getState();
    return s.jobs.filter(job => job.project_id === s.project?.id && job.scores_available);
  }

  job() { return this.jobs().find(job => job.id === this.jobId); }

  threshold(job = this.job()) {
    return this.thresholds.get(job?.id) ?? job?.applied_threshold ?? job?.settings.threshold ?? 0;
  }

  cacheContext() {
    const state = this.getState(), job = this.job();
    return this.enabled && job && state.project && !state.snapshot ? {
      project:state.project,job,threshold:this.threshold(job),label:state.project.labels.find(label => label.id === state.label)
    } : null;
  }

  previewURL(axis, index = this.getState().slices[axis]) {
    const state = this.getState(), job = this.job();
    if (!this.enabled || !job || !state.project || state.snapshot) return null;
    return `/api/jobs/${job.id}/preview?${new URLSearchParams({axis, index, threshold:this.threshold(job), label_id:state.label, revision:state.project.revision})}`;
  }

  meshURL() {
    const state = this.getState(), job = this.job();
    if (!this.enabled || !job || !state.project || state.snapshot) return null;
    return `/api/jobs/${job.id}/preview-mesh?${new URLSearchParams({threshold:this.threshold(job), label_id:state.label, revision:state.project.revision, max_size:state.scene?.surfaceSize || 256})}`;
  }

  started(url) {
    if (!url) return;
    this.requests.set(url, {pending:true, started:performance.now()});
    // Retain a bounded status history; the image cache owns the actual pixels.
    const state = this.getState(), current = new Set([this.meshURL(), ...state.views.map(view => this.previewURL(view.axis))]);
    for (const key of this.requests.keys()) {
      if (this.requests.size <= 32) break;
      if (!current.has(key)) this.requests.delete(key);
    }
    this.updateStatus();
  }

  finished(url, error = null) {
    if (!url) return;
    this.requests.set(url, {pending:false, error});
    this.updateStatus();
  }

  retry() {
    // Successful slice layers may be reused without a new request on retry.
    for (const [url, record] of this.requests) if (record.error) this.requests.delete(url);
    this.refreshFrames();
    this.updateStatus();
  }

  updateStatus() {
    const state = this.getState(), active = !!this.meshURL();
    const urls = active ? [...(state.layout === '3d' ? [] : state.views.map(view => this.previewURL(view.axis))),
      ...(['quad','3d'].includes(state.layout) ? [this.meshURL()] : [])] : [];
    const records = urls.map(url => this.requests.get(url));
    const failed = records.find(record => record?.error);
    const pending = active && records.some(record => !record || record.pending);
    const status = !active ? 'off' : failed ? 'error' : pending ? 'calculating' : 'ready';
    const started = Math.min(...records.filter(record => record?.pending).map(record => record.started));
    const elapsed = Number.isFinite(started) ? ` · ${Math.floor((performance.now() - started) / 1000)}s` : '';
    const message = failed ? `Preview unavailable: ${failed.error}` : pending ? `Calculating preview…${elapsed}`
      : !state.overlay ? 'Preview hidden · enable label overlays'
      : ['quad','3d'].includes(state.layout) && state.renderMode !== 'surfaces' ? '3D preview hidden · choose Label surfaces'
      : `Preview · threshold ${number(this.threshold())} · labels unchanged`;
    for (const element of [document.querySelector('#result-preview-status'), document.querySelector('#result-preview-indicator')]) {
      if (!element) continue;
      element.classList.toggle('hidden', !active);
      element.dataset.status = status;
      element.setAttribute('aria-busy', String(pending));
      const text = element.querySelector('[data-preview-message]');
      if (text) text.textContent = message;
      const retry = element.querySelector('[data-preview-retry]');
      if (retry) { retry.hidden = !failed; retry.onclick = () => this.retry(); }
    }
    if (pending && !this.statusTimer) this.statusTimer = setInterval(() => this.updateStatus(), 500);
    if (!pending && this.statusTimer) { clearInterval(this.statusTimer); this.statusTimer = null; }
  }

  select(identity) {
    this.jobId = identity;
    this.enabled = true;
    this.render();
    this.refreshFrames();
    document.querySelector('#result-review')?.scrollIntoView({block:'nearest'});
  }

  render() {
    document.querySelector('#result-review')?.remove();
    this.updateStatus();
    const s = this.getState(), jobs = this.jobs();
    if (s.workspace !== 'segment' || !jobs.length || s.snapshot) return;
    if (!jobs.some(job => job.id === this.jobId)) { this.jobId = jobs[0].id; this.enabled = false; }
    const job = this.job(), threshold = this.threshold(job);
    const section = document.createElement('section');
    section.id = 'result-review';
    section.className = 'inspector-section';
    section.innerHTML = `<div class="section-title">Result threshold</div><label class="control-label" for="result-job">Completed job</label><select id="result-job" class="full">${jobs.map((item, index) => `<option value="${item.id}" ${item.id === job.id ? 'selected' : ''}>${new Date(item.started || item.created).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'})} · Z ${item.settings.first + 1}–${item.settings.last + 1} · ${item.id.slice(0, 6)}</option>`).join('')}</select><div class="control" style="margin-top:12px"><label class="control-label" for="result-threshold">Score threshold</label><div class="intensity-row"><input id="result-threshold-slider" type="range" min="${Math.min(-15, threshold)}" max="${Math.max(5, threshold)}" step="0.05" value="${threshold}" aria-label="Result score threshold"><input id="result-threshold" type="number" step="any" value="${number(threshold)}" aria-label="Result score threshold value"></div></div><label class="switch-row">Preview result<input id="result-preview" type="checkbox" ${this.enabled ? 'checked' : ''}></label><p class="control-hint">Lower values include more voxels; higher values include fewer. Uses saved scores. Label opacity controls this preview.</p><button class="button secondary full" id="result-apply">${job.applied ? 'Replace label…' : 'Apply result…'}</button>`;
    section.insertAdjacentHTML('beforeend', `<p class="control-hint">Preview updates slices and 3D label surfaces. Surfaces use reduced blocks; apply to save full-resolution labels.</p><div id="result-preview-status" class="result-preview-status" role="status" aria-live="polite"><span class="spinner"></span><span data-preview-message></span><button class="text-button" data-preview-retry hidden>Retry</button></div>`);
    const first = document.querySelector('#inspector .inspector-section');
    if (first) first.after(section); else document.querySelector('#inspector').append(section);
    section.querySelector('#result-job').onchange = event => this.select(event.target.value);
    section.querySelector('#result-preview').onchange = event => { this.enabled = event.target.checked; this.refreshFrames(); };
    const slider = section.querySelector('#result-threshold-slider'), input = section.querySelector('#result-threshold');
    const set = (value, source) => {
      if (!Number.isFinite(value)) return;
      this.thresholds.set(job.id, value);
      this.enabled = true;
      section.querySelector('#result-preview').checked = true;
      if (source !== input) input.value = number(value);
      slider.min = Math.min(-15, value); slider.max = Math.max(5, value); slider.value = value;
      this.refreshFrames();
    };
    slider.oninput = () => set(Number(slider.value), slider);
    input.oninput = () => { if (input.value !== '') set(Number(input.value), input); };
    section.querySelector('#result-apply').onclick = () => this.applyDialog();
    this.updateStatus();
  }

  applyDialog() {
    const state = this.getState(), job = this.job();
    if (!job) return;
    const threshold = this.threshold(job), replace = !!job.applied;
    this.modal(replace ? 'Replace label from result' : 'Apply segmentation result', `Score threshold: ${number(threshold)}`, `<label for="result-target">Target class</label><select id="result-target">${state.project.labels.map(label => `<option value="${label.id}" ${label.id === state.label ? 'selected' : ''} ${label.locked ? 'disabled' : ''}>${escape(label.name)}${label.locked ? ' · locked' : ''}</option>`).join('')}</select><div class="modal-notice">${replace ? 'Replaces all voxels of the selected class with this thresholded result, including any manual edits in that class.' : 'Adds the thresholded result to the selected class. Existing target voxels remain.'} Predicted voxels replace other unlocked classes. Locked classes are preserved. Undo restores the previous labels.</div>`, `<button class="button subtle" id="result-cancel">Cancel</button><button class="button primary" id="result-confirm">${replace ? 'Replace label' : 'Apply result'}</button>`);
    document.querySelector('#result-cancel').onclick = () => document.querySelector('#modal').close();
    document.querySelector('#result-confirm').onclick = event => this.modalAction(event.currentTarget, async () => {
      await this.onApply(job.id, {label_id:Number(document.querySelector('#result-target').value), threshold, replace});
      this.enabled = false;
      document.querySelector('#modal').close();
      this.refreshFrames();
      this.render();
    });
  }
}
