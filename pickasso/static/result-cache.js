import {LabelSliceCache} from './label-cache.js';

/** One exact threshold mask, compressed in RAM; colors remain independent. */
export class ResultSliceCache {
  constructor() {
    this.active = null;
    this.cache = new LabelSliceCache(undefined, (cache, axis, index) =>
      `/api/jobs/${cache.project.id}/preview-frame?${new URLSearchParams({axis,index,threshold:cache.project.scoreThreshold})}`);
  }
  subscribe(callback) { return this.cache.subscribe(job => { if (job === this.active?.job.id) callback(this.active.project.id); }); }
  configure(context, settings = {}) {
    if (settings.budget_bytes !== undefined) {
      this.cache.validateLimit(settings.budget_bytes);
      this.cache.limit = settings.budget_bytes;
      this.cache.trim();
    }
    const previous = this.active;
    this.active = context;
    if (!context) { if (previous) this.cache.pause(previous.job.id); return; }
    const {project,job,threshold,label} = context;
    const old = this.cache.projects.get(job.id);
    if (this.cachedJobId && this.cachedJobId !== job.id) { this.cache.clear(this.cachedJobId); this.cache.projects.delete(this.cachedJobId); }
    this.cachedJobId = job.id;
    this.cachedProjectId = project.id;
    // Cancel old preloads immediately. New threshold loading starts from the
    // RAM controls after a short input pause, never for every slider event.
    if (old && old.project.scoreThreshold !== threshold) this.cache.clear(job.id);
    this.cache.configure({...project,id:job.id,revision:0,scoreThreshold:threshold,
      labels:[{id:1,color:label?.color || '#4b95f5',visible:true,visible2d:true}]}, null,
      {...settings,version:`scores-${threshold}`});
  }
  url(url) {
    const parsed = new URL(url, location.href), active = this.active;
    if (!active || parsed.pathname.split('/')[3] !== active.job.id || Number(parsed.searchParams.get('threshold')) !== active.threshold)
      throw new DOMException('Obsolete result preview', 'AbortError');
    parsed.pathname = `/api/projects/${active.job.id}/overlay`;
    parsed.searchParams.set('revision', '0');
    return parsed.href;
  }
  has(url) { try { return this.cache.has(this.url(url)); } catch { return false; } }
  async bitmap(url, signal) {
    const translated = this.url(url), cache = this.cache.projects.get(this.active.job.id);
    // The PNG endpoint remains a bounded fallback when a native plane cannot
    // fit. It must use the real job URL, not the synthetic palette identity.
    if (this.cache.oversized(cache, new URL(url, location.href).searchParams.get('axis') || 'z'))
      return this.fallback(url, signal);
    return this.cache.bitmap(translated, signal);
  }
  async fallback(url, signal) {
    const response = await fetch(url, {signal});
    if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || `Preview request failed (${response.status})`); }
    const image = await createImageBitmap(await response.blob());
    if (signal?.aborted) { image.close(); throw new DOMException('Aborted', 'AbortError'); }
    return image;
  }
  prefetch(urls) { if (this.active) this.cache.prefetch(urls.map(url => this.url(url))); }
  status(id) {
    if (this.active?.project.id !== id) return null;
    const status = this.cache.status(this.active.job.id);
    return status && {...status,message:status.message.replaceAll('Segmentation','Result preview').replaceAll('segmentation','result preview')};
  }
  loadAll(id) { return this.active?.project.id === id ? this.cache.loadAll(this.active.job.id) : Promise.resolve(); }
  pause(id) { if (this.cachedProjectId === id) this.cache.pause(this.cachedJobId); }
  clear(id) { if (this.cachedProjectId === id) this.cache.clear(this.cachedJobId); }
  validateLimit(limit) { this.cache.validateLimit(limit); }
}
