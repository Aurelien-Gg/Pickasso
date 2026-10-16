import {SharedRequests} from './source-cache.js';

const size = bytes => bytes >= 1024 ** 3
  ? `${Number((bytes / 1024 ** 3).toFixed(2))} GiB`
  : `${Number((bytes / 1024 ** 2).toFixed(1))} MiB`;
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

/** Source caches belong to projects, independently of the selected editing panel. */
export class MemoryControls {
  constructor({element, getProject, getSnapshot = () => null, getResultPreview = () => null, api, modal, toast, onClear, sourceCache, labelCache, resultCache}) {
    Object.assign(this, {element, getProject, getSnapshot, getResultPreview, api, modal, toast, onClear, sourceCache, labelCache, resultCache});
    element.innerHTML = '<button id="memory-settings" class="button subtle" title="RAM cache settings">RAM <span class="memory-status"></span></button><progress max="1" value="0" class="hidden" aria-label="RAM loading progress"></progress><button id="memory-load" class="button subtle" title="Load source and segmentation slices into RAM">Load all</button>';
    element.querySelector('#memory-settings').onclick = () => this.open();
    element.querySelector('#memory-load').onclick = () => this.toggle();
    const cacheChanged = id => {
      if (id !== this.getProject()?.id || this.cacheRender) return;
      this.cacheRender = setTimeout(() => {
        this.cacheRender = null;
        if (this.projectId === this.getProject()?.id && this.serverStatus) {
          this.combineStatus();
          this.render();
        }
      }, 100);
    };
    sourceCache?.subscribe(cacheChanged);
    labelCache?.subscribe(cacheChanged);
    resultCache?.subscribe(cacheChanged);
    this.timer = setInterval(() => this.refresh(), 1000);
    this.refresh();
  }

  async refresh() {
    const id = this.getProject()?.id;
    this.element.classList.toggle('hidden', !id);
    if (this.projectId !== id) {
      this.status = null;
      this.element.querySelector('.memory-status').textContent = '';
      this.element.querySelector('#memory-load').textContent = 'Load all';
      this.element.querySelector('#memory-load').disabled = true;
    }
    if (!id || this.pending) return;
    this.pending = true;
    try {
      const status = await this.api(`/projects/${id}/cache`);
      if (this.getProject()?.id !== id) return;
      this.serverStatus = status;
      this.sourceCache?.configure(this.getProject(), status);
      this.projectId = id;
      this.configureLabels(this.getProject());
      this.combineStatus();
      this.render();
    } catch (error) {
      this.element.querySelector('.memory-status').textContent = 'unavailable';
      this.element.title = error.message;
    } finally { this.pending = false; }
  }

  configureLabels(project) {
    this.labelCache?.configure(project, this.getSnapshot(), {limit_frames: this.sourceCache?.status(project.id)?.limit_frames || 64});
    const source = this.sourceCache?.status(project.id), labels = this.labelCache?.status(project.id);
    // Reloaded pages and revisions inherit the existing full-volume cache intent.
    if (source?.full_requested && labels && !labels.full_requested && source.status !== 'paused') this.labelCache.loadAll(project.id).catch(error => this.toast(error.message, true));
    this.resultCache?.configure(this.getResultPreview());
    const preview = this.resultCache?.status(project.id);
    if (source?.full_requested && preview && !preview.full_requested && source.status !== 'paused') this.resultCache.loadAll(project.id).catch(error => this.toast(error.message, true));
  }

  combineStatus() {
    const s = {...this.serverStatus, ...this.sourceCache?.status(this.projectId)}, labels = this.labelCache?.status(this.projectId);
    s.can_load &&= this.serverStatus?.can_load;
    s.source_status = s.status; s.source_progress = s.progress; s.labels = labels;
    if (labels) {
      s.status = s.status === 'loading' || labels.status === 'loading' ? 'loading' : s.status === 'ready' && labels.status === 'ready' ? 'ready' : s.full_requested || labels.full_requested ? 'paused' : 'browsing';
      s.progress = (s.source_progress + labels.progress) / 2;
      s.full_requested ||= labels.full_requested;
    }
    s.result = this.resultCache?.status(this.projectId);
    if (s.result) {
      s.progress = (s.source_progress + (labels?.progress || 0) + s.result.progress) / (labels ? 3 : 2);
      s.status = s.status === 'loading' || s.result.status === 'loading' ? 'loading' : s.status === 'ready' && s.result.status === 'ready' ? 'ready' : s.full_requested || s.result.full_requested ? 'paused' : 'browsing';
      s.full_requested ||= s.result.full_requested;
    }
    this.status = s;
  }

  render() {
    const s = this.status;
    if (!s) return;
    this.element.querySelector('.memory-status').textContent = `${s.frames}/${s.total_frames}${s.result ? ` · preview ${s.result.frames}/${s.result.total_frames}` : s.labels ? ` · labels ${s.labels.frames}/${s.labels.total_frames}` : ` · ${size(s.bytes)}`}`;
    this.element.querySelector('#memory-settings').title = `${s.frames} of ${s.total_frames} source slices cached (${size(s.bytes)}) in this browser. Browser source budget: ${size(s.budget_bytes)}.${s.labels ? ` Segmentation: ${s.labels.frames}/${s.labels.total_frames} slices, ${size(s.labels.bytes)} of ${size(s.labels.budget_bytes)}.` : ''}`;
    if (s.result) this.element.querySelector('#memory-settings').title += ` Result preview: ${s.result.frames}/${s.result.total_frames} slices, ${size(s.result.bytes)} of ${size(s.result.budget_bytes)}.`;
    const progress = this.element.querySelector('progress');
    progress.value = s.progress;
    progress.classList.toggle('hidden', s.status !== 'loading');
    const button = this.element.querySelector('#memory-load');
    button.textContent = s.status === 'loading' ? 'Pause' : s.status === 'ready' ? 'In RAM' : s.full_requested ? 'Resume' : 'Load all';
    button.disabled = s.status === 'ready' || this.acting;
    button.title = s.status === 'loading' ? 'Pause loading and keep cached slices' : 'Load source and segmentation slices into RAM';
    const details = document.querySelector('#memory-details');
    if (details?.dataset.project === this.projectId) {
      const eta = Number.isFinite(s.eta_seconds) && s.status === 'loading' ? ` · about ${Math.max(1, Math.round(s.eta_seconds))} s remaining` : '';
      details.innerHTML = `<span>Browser source slices</span><strong>${s.frames} / ${s.total_frames}</strong><span>This volume</span><strong>${size(s.bytes)} / ${size(s.total_bytes)}</strong><span>All browser source caches</span><strong>${size(s.global_bytes ?? s.bytes)} / ${size(s.budget_bytes)}</strong><span>Server source caches</span><strong>${size(this.serverStatus?.global_bytes || 0)} / ${size(s.budget_bytes)}</strong>${s.labels ? `<span>Segmentation slices</span><strong>${s.labels.frames} / ${s.labels.total_frames}</strong><span>All browser label caches</span><strong>${size(s.labels.global_bytes)} / ${size(s.labels.budget_bytes)}</strong>` : ''}${s.result ? `<span>Result preview slices</span><strong>${s.result.frames} / ${s.result.total_frames}</strong><span>Result preview RAM</span><strong>${size(s.result.bytes)} / ${size(s.result.budget_bytes)}</strong>` : ''}<progress max="1" value="${s.progress}"></progress><span style="grid-column:1 / 3">${escape(s.message || s.status)}${eta}${s.labels ? `<br>${escape(s.labels.message)}` : ''}${s.result ? `<br>${escape(s.result.message)}` : ''}</span>`;
      const toggle = document.querySelector('#memory-dialog-load');
      if (toggle) {
        toggle.textContent = s.status === 'loading' ? 'Pause loading' : s.status === 'ready' ? 'In RAM' : s.full_requested ? 'Resume loading' : 'Load entire tomogram';
        toggle.disabled = s.status === 'ready' || this.acting;
      }
    }
  }

  async action(action, fields = {}) {
    if (this.acting) return;
    const id = this.getProject()?.id;
    if (!id) return;
    this.acting = true;
    if (action === 'pause') { this.sourceCache?.pause(id); this.labelCache?.pause(id); this.resultCache?.pause(id); }
    this.render();
    try {
      if (action === 'configure' && fields.budget_mib !== undefined) this.sourceCache?.validateLimit(fields.budget_mib * 1024 ** 2);
      if (fields.label_budget_mib !== undefined) this.labelCache?.validateLimit(fields.label_budget_mib * 1024 ** 2);
      if (fields.label_budget_mib !== undefined) this.resultCache?.validateLimit(fields.label_budget_mib * 1024 ** 2);
      const {label_budget_mib, ...serverFields} = fields;
      const status = await this.api(`/projects/${id}/cache`, {action, ...serverFields});
      if (action === 'clear') { this.sourceCache?.clear(id); this.labelCache?.clear(id); this.resultCache?.clear(id); this.onClear?.(id); }
      const project = this.getProject();
      if (project?.id === id) {
        this.serverStatus = status;
        this.sourceCache?.configure(project, status);
        this.labelCache?.configure(project, this.getSnapshot(), {...(label_budget_mib !== undefined ? {budget_bytes: label_budget_mib * 1024 ** 2} : {}), limit_frames: status.limit_frames});
        this.resultCache?.configure(this.getResultPreview(), {...(label_budget_mib !== undefined ? {budget_bytes: label_budget_mib * 1024 ** 2} : {}), limit_frames:status.limit_frames});
        if (action === 'load') {
          this.sourceCache?.loadAll(id).catch(error => this.toast(error.message, true));
          this.labelCache?.loadAll(id).catch(error => this.toast(error.message, true));
          this.resultCache?.loadAll(id).catch(error => this.toast(error.message, true));
        }
        this.projectId = id;
        this.combineStatus();
      }
      return status;
    } catch (error) {
      const message = document.querySelector('#memory-error');
      if (message) message.textContent = error.message;
      else this.toast(error.message, true);
    } finally { this.acting = false; this.render(); }
  }

  async toggle() {
    if (this.projectId !== this.getProject()?.id) await this.refresh();
    if (!this.status || this.projectId !== this.getProject()?.id) return;
    if (this.status.status === 'loading') return this.action('pause');
    if (!this.status.can_load) return this.open();
    return this.action('load');
  }

  async open() {
    await this.refresh();
    const p = this.getProject(), s = this.status;
    if (!p || this.projectId !== p.id || !s) return;
    this.modal('RAM cache', escape(p.name), `<div id="memory-details" class="memory-details" data-project="${p.id}"></div><div class="row"><div><label for="memory-frames">Browsing cache · slices</label><input id="memory-frames" type="number" min="1" max="${s.total_frames}" step="1" value="${Math.min(s.limit_frames, s.total_frames)}"></div><div><label for="memory-budget">Source cache limit · GiB per process</label><input id="memory-budget" type="number" min="0.001" step="any" value="${Number((s.budget_bytes / 1024 ** 3).toFixed(3))}"></div></div>${s.labels ? `<label for="memory-label-budget">Label / result cache limit · MiB each</label><input id="memory-label-budget" type="number" min="1" step="1" value="${Math.round(s.labels.budget_bytes / 1024 ** 2)}">` : ''}<p class="control-hint">Load entire tomogram keeps source values and exact segmentation labels in this browser for local scrolling and contrast adjustment. Labels are compressed without losing detail. Pause retains loaded slices. The slice limit applies during normal browsing.</p><p class="control-hint">Source and label caches have separate limits. The active result threshold has its own compressed cache with the same limit as labels. Changing the threshold reloads its slices. Temporary selections use an additional display cache of up to 128 MiB.</p><p class="control-hint">The browser copy needs ${size(s.total_bytes)}. The server also maintains a source cache for processing. Each process has the limit above, shared across datasets; loading both copies can use twice the source size. Job memory is separate.</p><div id="memory-error" class="modal-error" role="status"></div>`, '<button class="button subtle left" id="memory-clear">Clear cache</button><button class="button subtle" id="memory-apply">Apply limits</button><button class="button primary" id="memory-dialog-load">Load entire tomogram</button>');
    const initialBudget = document.querySelector('#memory-budget').value;
    const fields = () => ({...(s.labels ? {label_budget_mib: Number(document.querySelector('#memory-label-budget').value)} : {}), frames: Number(document.querySelector('#memory-frames').value), budget_mib: document.querySelector('#memory-budget').value === initialBudget ? s.budget_bytes / 1024 ** 2 : Math.round(Number(document.querySelector('#memory-budget').value) * 1024)});
    document.querySelector('#memory-clear').onclick = () => this.action('clear');
    document.querySelector('#memory-apply').onclick = () => this.action('configure', fields());
    document.querySelector('#memory-dialog-load').onclick = async () => {
      if (this.status.status === 'loading') return this.action('pause');
      if (await this.action('configure', fields())) await this.action('load');
    };
    this.render();
  }
}

/** Bounded compressed and decoded layers; each caller owns its bitmap clone. */
export class DisplayCache {
  constructor(limit = 128 * 1024 ** 2, frames = 64) {
    this.limit = limit; this.frames = frames; this.entries = new Map(); this.bytes = 0;
    this.decoded = new Map(); this.decodedBytes = 0; this.requests = new SharedRequests();
    this.prefetchJobs = new Map(); this.prefetchQueue = [];
  }
  key(url) {
    const parsed = new URL(url, location.href);
    if (parsed.pathname.endsWith('/image') || parsed.pathname.endsWith('/histogram')) parsed.searchParams.delete('revision');
    if (parsed.pathname.endsWith('/overlay')) {
      for (const name of [...parsed.searchParams.keys()]) if (!['axis','index','revision','max_size','snapshot_id'].includes(name)) parsed.searchParams.delete(name);
    }
    return parsed.pathname + parsed.search;
  }
  async acquire(url, signal) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    const key = this.key(url), hit = this.decoded.get(key);
    if (hit) { this.decoded.delete(key); this.decoded.set(key, hit); hit.references++; return hit; }
    const frame = await this.requests.get(key, async requestSignal => {
      let blob = this.entries.get(key);
      if (blob) { this.entries.delete(key); this.entries.set(key, blob); }
      else {
        const response = await fetch(url, {signal: requestSignal});
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.error || `Image request failed (${response.status})`);
        }
        blob = await response.blob();
      }
      if (requestSignal.aborted) throw new DOMException('Aborted', 'AbortError');
      const bitmap = await createImageBitmap(blob);
      if (requestSignal.aborted) { bitmap.close(); throw new DOMException('Aborted', 'AbortError'); }
      const frame = {bitmap, size: bitmap.width * bitmap.height * 4, references: 1, cached: true};
      // A transient owner protects the decoded image until all promise readers
      // have acquired it, even when this frame is larger than the cache budget.
      setTimeout(() => this.release(frame), 0);
      this.evictDecoded(key);
      this.decoded.set(key, frame); this.decodedBytes += frame.size;
      if (blob.size <= this.limit) {
        this.delete(key); this.entries.set(key, blob); this.bytes += blob.size;
      }
      const path = new URL(url, location.href).pathname;
      for (const cache of [this.entries, this.decoded]) {
        const kind = [...cache.keys()].filter(item => item.split('?')[0] === path);
        while (kind.length > this.frames) { const old = kind.shift(); cache === this.entries ? this.delete(old) : this.evictDecoded(old); }
      }
      while (this.decodedBytes > this.limit * .75 && this.decoded.size) this.evictDecoded(this.decoded.keys().next().value);
      while (this.bytes + this.decodedBytes > this.limit && this.entries.size) this.delete(this.entries.keys().next().value);
      return frame;
    }, signal);
    frame.references++; return frame;
  }
  release(frame) {
    frame.references--;
    if (!frame.cached && !frame.references) frame.bitmap.close();
  }
  async bitmap(url, signal) {
    const frame = await this.acquire(url, signal);
    try {
      if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
      const result = await createImageBitmap(frame.bitmap);
      if (signal?.aborted) { result.close(); throw new DOMException('Aborted', 'AbortError'); }
      return result;
    } finally { this.release(frame); }
  }
  evictDecoded(key) {
    const frame = this.decoded.get(key); if (!frame) return;
    this.decoded.delete(key); this.decodedBytes -= frame.size; frame.cached = false;
    if (!frame.references) frame.bitmap.close();
  }
  delete(key) { this.bytes -= this.entries.get(key)?.size || 0; this.entries.delete(key); }
  prefetch(urls) {
    const wanted = new Map(urls.map(url => [this.key(url), url]));
    for (const [key, controller] of this.prefetchJobs) if (!wanted.has(key)) controller.abort();
    this.prefetchQueue = [...wanted].filter(([key]) => !this.decoded.has(key) && !this.prefetchJobs.has(key));
    this.pump();
  }
  pump() {
    while (this.prefetchJobs.size < 2 && this.prefetchQueue.length) {
      const [key, url] = this.prefetchQueue.shift(), controller = new AbortController();
      this.prefetchJobs.set(key, controller);
      this.acquire(url, controller.signal).then(frame => this.release(frame)).catch(() => {}).finally(() => { this.prefetchJobs.delete(key); this.pump(); });
    }
  }
  clear(projectId) {
    const matches = key => key.startsWith(`/api/projects/${projectId}/`);
    this.requests.clear(matches);
    for (const key of this.entries.keys()) if (matches(key)) this.delete(key);
    for (const key of this.decoded.keys()) if (matches(key)) this.evictDecoded(key);
    this.prefetchQueue = this.prefetchQueue.filter(([key]) => !matches(key));
    for (const [key, controller] of this.prefetchJobs) if (matches(key)) controller.abort();
  }
}
