import {SharedRequests} from './source-cache.js';

const aborted = () => new DOMException('Aborted', 'AbortError');
const check = signal => { if (signal?.aborted) throw aborted(); };
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const keyFor = (cache, axis, index) => `${cache.project.id}:${cache.version}:${axis}:${index}`;
const shapeFor = (shape, axis) => shape.filter((_, i) => i !== {z: 0, y: 1, x: 2}[axis]);
const roundEven = value => { const lower = Math.floor(value), fraction = value - lower; return lower + (fraction > .5 || (fraction === .5 && lower % 2) ? 1 : 0); };

/** Exact label IDs remain compressed in RAM; palettes are applied locally. */
export class LabelSliceCache {
  constructor(limit = 128 * 1024 ** 2, frameURL = null) {
    this.limit = limit; this.bytes = 0; this.projects = new Map(); this.entries = new Map();
    this.requests = new SharedRequests(); this.listeners = new Set();
    this.prefetchJobs = new Map(); this.prefetchQueue = [];
    this.frameURL = frameURL;
  }
  subscribe(callback) { this.listeners.add(callback); return () => this.listeners.delete(callback); }
  changed(id) { for (const callback of this.listeners) callback(id); }
  configure(project, snapshot = null, settings = {}) {
    if (!project?.id) return;
    const version = settings.version ?? (snapshot ? `saved-${snapshot.id}` : `working-${project.revision}`);
    let cache = this.projects.get(project.id);
    if (!cache || cache.version !== version) {
      const full = cache?.full || false, paused = cache?.paused || false;
      this.clear(project.id);
      cache = {project, snapshot, version, full, paused, status: 'browsing', generation: 0, epoch: 0, frames: 64};
      this.projects.set(project.id, cache);
      if (full && !paused) queueMicrotask(() => { if (this.projects.get(project.id) === cache) this.loadAll(project.id).catch(() => {}); });
    }
    cache.project = project; cache.snapshot = snapshot;
    if (settings.limit_frames !== undefined) cache.frames = Math.max(1, settings.limit_frames);
    if (settings.budget_bytes !== undefined) { this.validateLimit(settings.budget_bytes); this.limit = Math.max(1, settings.budget_bytes); }
    this.trim();
    return cache;
  }
  validateLimit(limit) {
    if (!Number.isFinite(limit) || limit < 1) throw new Error('Enter a positive label cache limit.');
    let retained = 0;
    for (const frame of this.entries.values()) if (frame.axis === 'z' && this.projects.get(frame.id)?.full) retained += frame.buffer.byteLength;
    if (retained > limit) throw new Error('Clear a loaded label cache before reducing its limit below the retained data.');
  }
  parse(url) {
    const parsed = new URL(url, location.href), id = parsed.pathname.split('/')[3], cache = this.projects.get(id);
    if (!cache) throw new Error('The label cache has not been configured for this volume.');
    const snapshot = parsed.searchParams.get('snapshot_id') || null;
    if (snapshot !== (cache.snapshot?.id || null) || (!snapshot && parsed.searchParams.has('revision') && Number(parsed.searchParams.get('revision')) !== cache.project.revision)) throw aborted();
    const axis = parsed.searchParams.get('axis') || 'z', index = Number(parsed.searchParams.get('index') || 0);
    return {parsed, cache, id, axis, index, key: keyFor(cache, axis, index)};
  }
  touch(key, frame) { this.entries.delete(key); this.entries.set(key, frame); return frame; }
  oversized(cache, axis) { return shapeFor(cache.project.shape, axis).reduce((size, n) => size * n, 2) > this.limit; }
  remove(key) { const frame = this.entries.get(key); if (frame) this.bytes -= frame.buffer.byteLength; this.entries.delete(key); }
  protected(frame) { return frame.axis === 'z' && this.projects.get(frame.id)?.full; }
  trim() {
    const counts = new Map();
    for (const frame of this.entries.values()) { const kind = `${frame.id}:${frame.axis}`; counts.set(kind, (counts.get(kind) || 0) + 1); }
    for (const [key, frame] of this.entries) {
      const kind = `${frame.id}:${frame.axis}`, cache = this.projects.get(frame.id);
      if (!this.protected(frame) && counts.get(kind) > (cache?.frames || 64)) { this.remove(key); counts.set(kind, counts.get(kind) - 1); }
    }
    while (this.bytes > this.limit && this.entries.size) {
      const candidate = [...this.entries].find(([, frame]) => !this.protected(frame));
      if (!candidate) break;
      this.remove(candidate[0]);
    }
  }
  store(cache, axis, index, frame) {
    if (this.projects.get(cache.project.id) !== cache) throw aborted();
    Object.assign(frame, {id: cache.project.id, axis, index});
    const key = keyFor(cache, axis, index);
    this.remove(key);
    for (const [old, candidate] of this.entries) {
      if (this.bytes + frame.buffer.byteLength <= this.limit) break;
      if (!this.protected(candidate)) this.remove(old);
    }
    if (this.bytes + frame.buffer.byteLength <= this.limit) {
      this.entries.set(key, frame); this.bytes += frame.buffer.byteLength; this.trim(); this.changed(frame.id);
    }
    return frame;
  }
  unpack(metadata, buffer) {
    const length = metadata.shape?.reduce((a, b) => a * b, 1);
    if (metadata.shape?.length !== 2 || !metadata.shape.every(n => Number.isSafeInteger(n) && n > 0)) throw new Error('The label frame dimensions are invalid.');
    if (metadata.encoding === 'uint16') {
      if (buffer.byteLength !== length * 2) throw new Error('The label frame was incomplete.');
      return {...metadata, buffer, values: new Uint16Array(buffer)};
    }
    const count = metadata.runs;
    if (metadata.encoding !== 'rle16' || !Number.isSafeInteger(count) || count < 1 || buffer.byteLength !== count * 6) throw new Error('The compressed label frame was incomplete.');
    const ends = new Uint32Array(buffer, 0, count), values = new Uint16Array(buffer, count * 4, count);
    let previous = 0;
    for (const end of ends) { if (end <= previous || end > length) throw new Error('The compressed label frame is invalid.'); previous = end; }
    if (previous !== length) throw new Error('The compressed label frame was incomplete.');
    return {...metadata, buffer, ends, values};
  }
  // Extract a contiguous row or strided column without expanding a whole Z plane.
  extract(frame, start, step, count, destination, offset) {
    if (!frame.ends) {
      if (step === 1) destination.set(frame.values.subarray(start, start + count), offset);
      else for (let i = 0; i < count; i++) destination[offset + i] = frame.values[start + i * step];
      return;
    }
    let low = 0, high = frame.ends.length - 1;
    while (low < high) { const middle = (low + high) >>> 1; if (frame.ends[middle] <= start) low = middle + 1; else high = middle; }
    let run = low, i = 0;
    while (i < count) {
      const position = start + i * step;
      while (frame.ends[run] <= position) run++;
      const next = Math.min(count, Math.ceil((frame.ends[run] - start) / step));
      destination.fill(frame.values[run], offset + i, offset + next); i = next;
    }
  }
  async frame(cache, axis, index, signal) {
    check(signal);
    if (this.projects.get(cache.project.id) !== cache) throw aborted();
    if (this.oversized(cache, axis)) throw new Error('Increase the label RAM limit to fit one native label slice, or continue with the bounded overlay preview.');
    const key = keyFor(cache, axis, index), hit = this.entries.get(key);
    if (hit) return this.touch(key, hit);
    if (axis !== 'z' && this.hasAll(cache.project.id)) {
      const shape = shapeFor(cache.project.shape, axis), [, ny, nx] = cache.project.shape;
      const values = new Uint16Array(shape[0] * shape[1]);
      for (let z = 0; z < shape[0]; z++) {
        const source = this.entries.get(keyFor(cache, 'z', z));
        this.extract(source, axis === 'y' ? index * nx : index, axis === 'y' ? 1 : nx, axis === 'y' ? nx : ny, values, z * shape[1]);
      }
      return this.store(cache, axis, index, {buffer: values.buffer, values, shape, encoding: 'uint16'});
    }
    return this.requests.get(key, async requestSignal => {
      const query = new URLSearchParams({axis, index, revision: cache.project.revision});
      if (cache.snapshot) query.set('snapshot_id', cache.snapshot.id);
      const response = await fetch(this.frameURL ? this.frameURL(cache, axis, index) : `/api/projects/${cache.project.id}/label-frame?${query}`, {signal: requestSignal});
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || `Label request failed (${response.status})`); }
      const metadata = JSON.parse(response.headers.get('X-Pickasso-Labels') || '{}');
      const buffer = await response.arrayBuffer(); check(requestSignal);
      if (metadata.axis !== axis || metadata.index !== index || (metadata.snapshot_id || null) !== (cache.snapshot?.id || null) || (!cache.snapshot && metadata.revision !== cache.project.revision)) throw aborted();
      return this.store(cache, axis, index, this.unpack(metadata, buffer));
    }, signal);
  }
  hasAll(id) {
    const cache = this.projects.get(id); if (!cache) return false;
    for (let z = 0; z < cache.project.shape[0]; z++) if (!this.entries.has(keyFor(cache, 'z', z))) return false;
    return true;
  }
  has(url) {
    try { const {cache, key, axis} = this.parse(url); return !this.oversized(cache, axis) && (this.entries.has(key) || (axis !== 'z' && this.hasAll(cache.project.id))); }
    catch { return false; }
  }
  async nearestVoxel(projectId, xyz, labelId, radius, {signal} = {}) {
    const cache = this.projects.get(projectId);
    if (!cache) throw new Error('The label cache has not been configured for this volume.');
    if (!Array.isArray(xyz) || xyz.length !== 3 || !xyz.every(Number.isFinite) || !Number.isSafeInteger(labelId) || labelId < 1 || labelId > 65535 || !Number.isFinite(radius) || radius < 0) throw new Error('A valid label, voxel position, and search radius are required.');
    const epoch = cache.epoch, shape = cache.project.shape.slice().reverse(), spacing = cache.snapshot?.voxel_size || cache.project.voxel_size || [1, 1, 1];
    const valid = () => { check(signal); if (this.projects.get(projectId) !== cache || cache.epoch !== epoch) throw aborted(); };
    valid();
    const center = xyz.map((position, i) => Math.max(0, Math.min(shape[i] - 1, Math.round(position))));
    const firstFrame = await this.frame(cache, 'z', center[2], signal); valid();
    const sample = new Uint16Array(1);
    this.extract(firstFrame, center[1] * shape[0] + center[0], 1, 1, sample, 0);
    if (sample[0] === labelId) return center;
    const distance = Math.ceil(radius), lower = center.map(position => Math.max(0, position - distance));
    const upper = center.map((position, i) => Math.min(shape[i] - 1, position + distance));
    const row = new Uint16Array(upper[0] - lower[0] + 1);
    const slices = Array.from({length: upper[2] - lower[2] + 1}, (_, i) => lower[2] + i).sort((a, b) => Math.abs(a - xyz[2]) - Math.abs(b - xyz[2]));
    let nearest = null, best = Infinity;
    for (const z of slices) {
      const dz2 = ((z - xyz[2]) * spacing[2]) ** 2;
      if (dz2 > best) continue;
      const frame = z === center[2] ? firstFrame : await this.frame(cache, 'z', z, signal); valid();
      for (let y = lower[1]; y <= upper[1]; y++) {
        const yz2 = dz2 + ((y - xyz[1]) * spacing[1]) ** 2;
        if (yz2 > best) continue;
        this.extract(frame, y * shape[0] + lower[0], 1, row.length, row, 0);
        for (let offset = 0; offset < row.length; offset++) {
          if (row[offset] !== labelId) continue;
          const x = lower[0] + offset, squared = yz2 + ((x - xyz[0]) * spacing[0]) ** 2;
          if (squared < best) { nearest = [x, y, z]; best = squared; }
        }
      }
    }
    valid(); return nearest;
  }
  async bitmap(url, signal) {
    const {parsed, cache, axis, index} = this.parse(url);
    const epoch = cache.epoch;
    if (this.oversized(cache, axis)) {
      const response = await fetch(url, {signal});
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || `Overlay request failed (${response.status})`); }
      const bitmap = await createImageBitmap(await response.blob());
      if (signal?.aborted || this.projects.get(cache.project.id) !== cache || cache.epoch !== epoch) { bitmap.close(); throw aborted(); }
      return bitmap;
    }
    const frame = await this.frame(cache, axis, index, signal); check(signal);
    const palette = new Uint32Array(65536);
    for (const label of cache.snapshot?.labels || cache.project.labels) {
      if (!(label.visible2d ?? label.visible ?? true)) continue;
      const color = /^#[\da-f]{6}$/i.test(label.color) ? label.color : '#4b95f5';
      palette[label.id] = (255 << 24) | (parseInt(color.slice(5, 7), 16) << 16) | (parseInt(color.slice(3, 5), 16) << 8) | parseInt(color.slice(1, 3), 16);
    }
    const [height, width] = frame.shape, maxSize = Number(parsed.searchParams.get('max_size') || 1536);
    const stride = Math.max(1, Math.ceil(Math.max(height, width) / maxSize));
    const w = Math.ceil(width / stride), h = Math.ceil(height / stride), image = new ImageData(w, h), rgba = new Uint32Array(image.data.buffer);
    if (stride === 1 && frame.ends) {
      let start = 0;
      for (let run = 0; run < frame.ends.length; run++) { const end = frame.ends[run]; rgba.fill(palette[frame.values[run]], start, end); start = end; }
    } else if (stride === 1) {
      for (let i = 0; i < rgba.length; i++) rgba[i] = palette[frame.values[i]];
    } else {
      const row = new Uint16Array(w);
      for (let y = 0; y < h; y++) { this.extract(frame, y * stride * width, stride, w, row, 0); for (let x = 0; x < w; x++) rgba[y * w + x] = palette[row[x]]; }
    }
    check(signal);
    const factor = Math.min(1, maxSize / Math.max(height, width));
    const targetWidth = Math.max(1, roundEven(width * factor)), targetHeight = Math.max(1, roundEven(height * factor));
    let output = image;
    if (targetWidth !== w || targetHeight !== h) {
      // Browser bitmap scaling has different nearest-neighbour tie rules from
      // Pillow. Map pixel centres explicitly to keep cached and server views equal.
      output = new ImageData(targetWidth, targetHeight);
      const destination = new Uint32Array(output.data.buffer), columns = new Uint32Array(targetWidth);
      const scaleX = w / targetWidth, scaleY = h / targetHeight;
      for (let x = 0, position = scaleX * .5; x < targetWidth; x++, position += scaleX) columns[x] = Math.min(w - 1, Math.floor(position));
      for (let y = 0, position = scaleY * .5; y < targetHeight; y++, position += scaleY) {
        const source = Math.min(h - 1, Math.floor(position)) * w;
        for (let x = 0; x < targetWidth; x++) destination[y * targetWidth + x] = rgba[source + columns[x]];
      }
    }
    const bitmap = await createImageBitmap(output);
    if (signal?.aborted || this.projects.get(cache.project.id) !== cache || cache.epoch !== epoch) { bitmap.close(); throw aborted(); }
    return bitmap;
  }
  prefetch(urls) {
    const wanted = new Map();
    for (const url of urls) { try { const item = this.parse(url); wanted.set(item.key, item); } catch {} }
    for (const [key, controller] of this.prefetchJobs) if (!wanted.has(key)) controller.abort();
    this.prefetchQueue = [...wanted.values()].filter(item => !this.oversized(item.cache, item.axis) && !this.has(item.parsed.href) && !this.prefetchJobs.has(item.key));
    this.pump();
  }
  pump() {
    while (this.prefetchJobs.size < 2 && this.prefetchQueue.length) {
      const item = this.prefetchQueue.shift(), controller = new AbortController();
      this.prefetchJobs.set(item.key, controller);
      this.frame(item.cache, item.axis, item.index, controller.signal).catch(() => {}).finally(() => { this.prefetchJobs.delete(item.key); this.pump(); });
    }
  }
  async loadAll(project) {
    const id = typeof project === 'string' ? project : project.id;
    const cache = this.projects.get(id) || this.configure(project);
    if (!cache) throw new Error('Choose a volume first.');
    if (cache.status === 'loading') return cache.promise;
    if (this.oversized(cache, 'z')) {
      const needed = Math.ceil(shapeFor(cache.project.shape, 'z').reduce((size, n) => size * n, 2) / 1024 ** 2);
      cache.error = `Increase the label RAM limit to at least ${needed} MiB to fit one native slice. Bounded overlay previews remain available.`;
      cache.full = true; cache.paused = true; cache.status = 'paused'; this.changed(id);
      throw new Error(cache.error);
    }
    if (this.hasAll(id)) { cache.full = true; cache.paused = false; cache.status = 'ready'; this.changed(id); return; }
    cache.full = true; cache.paused = false; cache.status = 'loading'; cache.error = null;
    const controller = new AbortController(), generation = ++cache.generation;
    cache.controller = controller; cache.started = performance.now(); cache.initial = this.status(id).frames;
    let next = 0;
    const worker = async () => {
      while (next < cache.project.shape[0] && !controller.signal.aborted) {
        const z = next++, frame = await this.frame(cache, 'z', z, controller.signal);
        if (!this.entries.has(keyFor(cache, 'z', z))) throw new Error(`Increase the label RAM limit to retain the complete segmentation (at least ${Math.ceil((this.bytes + frame.buffer.byteLength) / 1024 ** 2)} MiB).`);
        await tick();
      }
    };
    cache.promise = Promise.all(Array.from({length: Math.min(3, cache.project.shape[0])}, worker)).catch(error => {
      if (error.name !== 'AbortError' && cache.generation === generation) { cache.error = error.message; cache.paused = true; controller.abort(); }
      if (error.name !== 'AbortError') throw error;
    }).finally(() => {
      if (cache.generation === generation && this.projects.get(id) === cache) { cache.status = this.hasAll(id) ? 'ready' : 'paused'; this.changed(id); }
    });
    this.changed(id); return cache.promise;
  }
  pause(id) {
    const cache = this.projects.get(id); if (!cache) return;
    cache.paused = true; cache.controller?.abort(); cache.generation++;
    cache.status = this.hasAll(id) ? 'ready' : 'paused'; this.changed(id);
  }
  clear(id) {
    this.pause(id);
    this.requests.clear(key => key.startsWith(id + ':'));
    for (const [key, frame] of this.entries) if (frame.id === id) this.remove(key);
    this.prefetchQueue = this.prefetchQueue.filter(item => item.id !== id);
    for (const [key, controller] of this.prefetchJobs) if (key.startsWith(id + ':')) controller.abort();
    const cache = this.projects.get(id);
    if (cache) { cache.epoch++; cache.full = false; cache.paused = false; cache.status = 'browsing'; cache.error = null; }
    this.changed(id);
  }
  status(id) {
    const cache = this.projects.get(id); if (!cache) return null;
    let frames = 0, bytes = 0;
    for (const frame of this.entries.values()) if (frame.id === id) { bytes += frame.buffer.byteLength; if (frame.axis === 'z') frames++; }
    const total = cache.project.shape[0], done = frames === total;
    const elapsed = (performance.now() - (cache.started || performance.now())) / 1000;
    return {frames, total_frames: total, bytes, global_bytes: this.bytes, budget_bytes: this.limit,
      progress: frames / total, status: done ? 'ready' : cache.status, full_requested: cache.full,
      eta_seconds: frames > (cache.initial || 0) ? elapsed * (total - frames) / (frames - (cache.initial || 0)) : null,
      message: cache.error || (done ? 'Segmentation slices are ready in this browser.' : cache.status === 'loading' ? 'Loading segmentation slices…' : cache.status === 'paused' ? 'Segmentation loading paused; cached slices are retained.' : 'Nearby segmentation slices are cached while browsing.')};
  }
}
