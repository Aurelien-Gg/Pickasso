const aborted = () => new DOMException('Aborted', 'AbortError');
const check = signal => { if (signal?.aborted) throw aborted(); };
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

/** One fetch per resource; a cancelled view cannot cancel another reader. */
export class SharedRequests {
  constructor() { this.pending = new Map(); }
  get(key, loader, signal) {
    if (signal?.aborted) return Promise.reject(aborted());
    let request = this.pending.get(key);
    if (!request || request.controller.signal.aborted) {
      request = {controller: new AbortController(), readers: new Set()};
      this.pending.set(key, request);
      Promise.resolve().then(() => loader(request.controller.signal)).then(
        value => this.finish(key, request, null, value),
        error => this.finish(key, request, error));
    }
    return new Promise((resolve, reject) => {
      const reader = {resolve, reject, signal};
      reader.cancel = () => {
        request.readers.delete(reader);
        signal?.removeEventListener('abort', reader.cancel);
        reject(aborted());
        if (!request.readers.size) {
          request.controller.abort();
          if (this.pending.get(key) === request) this.pending.delete(key);
        }
      };
      request.readers.add(reader);
      signal?.addEventListener('abort', reader.cancel, {once: true});
    });
  }
  finish(key, request, error, value) {
    if (this.pending.get(key) === request) this.pending.delete(key);
    for (const reader of request.readers) {
      reader.signal?.removeEventListener('abort', reader.cancel);
      error ? reader.reject(error) : reader.resolve(value);
    }
    request.readers.clear();
  }
  clear(matches = () => true) {
    for (const [key, request] of this.pending) if (matches(key)) {
      request.controller.abort();
      this.finish(key, request, aborted());
    }
  }
}

const typedArrays = {
  '|u1': Uint8Array, '|i1': Int8Array, '|b1': Uint8Array,
  '<u2': Uint16Array, '<i2': Int16Array, '<u4': Uint32Array, '<i4': Int32Array,
  '<f4': Float32Array, '<f8': Float64Array, '<u8': BigUint64Array, '<i8': BigInt64Array,
};
function float16(buffer) {
  const words = new Uint16Array(buffer), values = new Float32Array(words.length);
  for (let i = 0; i < words.length; i++) {
    const word = words[i], sign = word & 0x8000 ? -1 : 1, exponent = word >>> 10 & 31, fraction = word & 1023;
    values[i] = sign * (exponent === 0 ? fraction * 2 ** -24 : exponent === 31 ? (fraction ? NaN : Infinity) : (1 + fraction / 1024) * 2 ** (exponent - 15));
  }
  return values;
}
const planeShape = (shape, axis) => shape.filter((_, i) => i !== {z: 0, y: 1, x: 2}[axis]);
const sliceCount = (project, axis) => project.shape[{z: 0, y: 1, x: 2}[axis]];
function nativeBytes(dtype) {
  if (/^[<>=|][biuf][1248]$/.test(dtype)) return dtype.endsWith('f2') ? 4 : Number(dtype.at(-1));
  if (dtype === 'float16') return 4;
  return /64/.test(dtype) ? 8 : /32/.test(dtype) ? 4 : /16/.test(dtype) ? 2 : 1;
}
function exactRollingRange(frame) {
  if (frame.range) return frame.range;
  if (frame.pixels instanceof Float64Array || frame.pixels instanceof BigInt64Array || frame.pixels instanceof BigUint64Array) return {safe: false};
  let min = Infinity, max = 0;
  for (const raw of frame.pixels) { const value = Math.abs(raw); if (value && Number.isFinite(value)) { min = Math.min(min, value); max = Math.max(max, value); } }
  return frame.range = {min, max, safe: true};
}
const frameKey = (id, axis, index) => `${id}:${axis}:${index}`;

// In-place selection avoids sorting a million pixels for every cached slice.
function select(values, rank) {
  let left = 0, right = values.length - 1;
  while (left < right) {
    const pivot = values[(left + right) >>> 1];
    let i = left, j = right;
    while (i <= j) {
      while (values[i] < pivot) i++;
      while (values[j] > pivot) j--;
      if (i <= j) { const old = values[i]; values[i++] = values[j]; values[j--] = old; }
    }
    if (rank <= j) right = j;
    else if (rank >= i) left = i;
    else return values[rank];
  }
  return values[rank];
}
function percentiles(frame, low, high, stride = 1) {
  if (stride === 1 && low === 2 && high === 98 && Number.isFinite(frame.p2) && Number.isFinite(frame.p98)) return [frame.p2, frame.p98];
  const key = `${low}:${high}:${stride}`;
  if (frame.limits?.has(key)) return frame.limits.get(key);
  const [height, width] = frame.shape;
  const values = new Float64Array(Math.ceil(height / stride) * Math.ceil(width / stride));
  let count = 0;
  for (let y = 0; y < height; y += stride) for (let x = 0; x < width; x += stride) {
    const value = Number(frame.pixels[y * width + x]);
    if (Number.isFinite(value)) values[count++] = value;
  }
  const finite = values.subarray(0, count);
  const percentile = q => {
    if (!count) return q === low ? 0 : 1;
    const position = (count - 1) * q / 100, lower = Math.floor(position), upper = Math.ceil(position);
    const a = select(finite, lower), b = lower === upper ? a : select(finite, upper);
    return a + (b - a) * (position - lower);
  };
  const result = [percentile(low), percentile(high)];
  (frame.limits ||= new Map()).set(key, result);
  // Percentile controls should not accumulate unbounded metadata while dragged.
  if (frame.limits.size > 16) frame.limits.delete(frame.limits.keys().next().value);
  return result;
}

/** Native source planes live in the browser, as in the original prototype. */
export class RawSliceCache {
  constructor() {
    this.projects = new Map(); this.entries = new Map(); this.requests = new SharedRequests();
    this.bytes = 0; this.limit = 1024 ** 3; this.prefetchJobs = new Map(); this.prefetchQueue = [];
    this.listeners = new Set(); this.averages = new Map();
  }
  subscribe(callback) { this.listeners.add(callback); return () => this.listeners.delete(callback); }
  changed(id) { for (const callback of this.listeners) callback(id); }
  validateLimit(limit) {
    let reserved = 0;
    for (const [id, cache] of this.projects) if (cache.full) reserved += this.status(id).total_bytes;
    if (reserved > limit) throw new Error('Clear a loaded tomogram before lowering the source RAM limit below its retained browser data.');
  }
  configure(project, settings = {}) {
    if (!project?.id) return;
    let cache = this.projects.get(project.id);
    if (!cache) {
      cache = {project, frames: 64, full: false, paused: false, status: 'browsing', generation: 0, epoch: 0};
      this.projects.set(project.id, cache);
    }
    cache.project = project;
    if (settings.limit_frames !== undefined) cache.frames = Math.max(1, settings.limit_frames);
    if (settings.budget_bytes !== undefined && settings.budget_bytes !== this.limit) {
      const nextLimit = Math.max(1, settings.budget_bytes);
      this.validateLimit(nextLimit); this.limit = nextLimit;
    }
    if (cache.full && this.status(project.id).total_bytes > this.limit) { this.pause(project.id); cache.full = false; }
    this.trim();
    // Restoring an already loaded server cache also prepares the browser views.
    if (settings.full_requested && ['ready', 'loading'].includes(settings.status) && !cache.full && !cache.paused && this.status(project.id).can_load) {
      this.loadAll(project.id).catch(() => {});
    }
    return cache;
  }
  parse(url) {
    const parsed = new URL(url, location.href), id = parsed.pathname.split('/')[3];
    const axis = parsed.searchParams.get('axis') || 'z', index = Number(parsed.searchParams.get('index') || 0);
    return {parsed, id, axis, index, key: frameKey(id, axis, index)};
  }
  oversized(id, axis) {
    const project = this.projects.get(id)?.project;
    return project && planeShape(project.shape, axis).reduce((a, b) => a * b, nativeBytes(String(project.dtype))) > this.limit;
  }
  touch(key, frame) { this.entries.delete(key); this.entries.set(key, frame); return frame; }
  trim() {
    const counts = new Map();
    for (const frame of this.entries.values()) {
      const kind = `${frame.id}:${frame.axis}`;
      counts.set(kind, (counts.get(kind) || 0) + 1);
    }
    for (const [key, frame] of this.entries) {
      const cache = this.projects.get(frame.id), kind = `${frame.id}:${frame.axis}`;
      const allowed = cache?.full && frame.axis === 'z' ? cache.project.shape[0] : cache?.frames || 64;
      if (counts.get(kind) > allowed) { this.remove(key); counts.set(kind, counts.get(kind) - 1); }
    }
    while (this.bytes > this.limit && this.entries.size) {
      // Keep explicitly loaded volumes intact while browsing another project.
      const candidate = [...this.entries].find(([, f]) => !this.projects.get(f.id)?.full || f.axis !== 'z');
      this.remove(candidate?.[0] || this.entries.keys().next().value);
    }
  }
  remove(key) { const frame = this.entries.get(key); if (frame) this.bytes -= frame.pixels.byteLength; this.entries.delete(key); }
  store(key, frame) {
    this.remove(key); this.entries.set(key, frame); this.bytes += frame.pixels.byteLength; this.trim(); this.changed(frame.id);
    return frame;
  }
  async frame(id, axis, index, signal) {
    check(signal);
    const key = frameKey(id, axis, index), found = this.entries.get(key);
    if (found) return this.touch(key, found);
    const cache = this.projects.get(id);
    // Once Z is loaded, orthogonal browsing does not need another HTTP request.
    if (axis !== 'z' && cache && this.hasAll(id)) {
      const shape = planeShape(cache.project.shape, axis), sample = this.entries.get(frameKey(id, 'z', 0));
      const pixels = new sample.pixels.constructor(shape[0] * shape[1]);
      const [, ny, nx] = cache.project.shape;
      for (let z = 0; z < shape[0]; z++) {
        const source = this.entries.get(frameKey(id, 'z', z)).pixels;
        if (axis === 'y') pixels.set(source.subarray(index * nx, (index + 1) * nx), z * nx);
        else for (let y = 0; y < ny; y++) pixels[z * ny + y] = source[y * nx + index];
      }
      return this.store(key, {id, axis, index, shape, pixels});
    }
    return this.requests.get(key, async requestSignal => {
      const response = await fetch(`/api/projects/${id}/frame?axis=${axis}&index=${index}`, {signal: requestSignal});
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || `Source request failed (${response.status})`); }
      const metadata = JSON.parse(response.headers.get('X-Pickasso-Frame') || '{}');
      const Type = typedArrays[metadata.dtype];
      if ((!Type && metadata.dtype !== '<f2') || metadata.shape?.length !== 2) throw new Error('The source frame format is not supported.');
      const buffer = await response.arrayBuffer(); check(requestSignal);
      if (buffer.byteLength !== metadata.shape[0] * metadata.shape[1] * (Type?.BYTES_PER_ELEMENT || 2)) throw new Error('The source frame was incomplete.');
      const frame = {...metadata, id, axis, index, pixels: Type ? new Type(buffer) : float16(buffer)};
      return this.store(key, frame);
    }, signal);
  }
  hasAll(id) {
    const cache = this.projects.get(id); if (!cache) return false;
    for (let z = 0; z < cache.project.shape[0]; z++) if (!this.entries.has(frameKey(id, 'z', z))) return false;
    return true;
  }
  async averaged(id, axis, index, count, signal) {
    const epoch = this.projects.get(id)?.epoch;
    const valid = () => { check(signal); if (this.projects.get(id)?.epoch !== epoch) throw aborted(); };
    const center = await this.frame(id, axis, index, signal); valid();
    if (count === 1) return center;
    const project = this.projects.get(id)?.project;
    if (!project) throw new Error('The source dimensions are not available.');
    const first = Math.max(0, index - Math.floor((count - 1) / 2));
    const last = Math.min(sliceCount(project, axis) - 1, index + Math.floor(count / 2));
    const key = `${id}:${axis}`, previous = this.averages.get(key);
    if (previous?.first === first && previous.last === last) return previous.frame;
    let changes = [];
    if (previous) {
      for (let k = previous.first; k <= previous.last; k++) if (k < first || k > last) changes.push([k, -1]);
      for (let k = first; k <= last; k++) if (k < previous.first || k > previous.last) changes.push([k, 1]);
    }
    const nextFrames = changes.map(([k]) => this.entries.get(frameKey(id, axis, k)));
    const ranges = [previous?.range, ...nextFrames.map(frame => frame ? exactRollingRange(frame) : {safe: false})];
    const range = {safe: ranges.every(r => r?.safe), min: Math.min(...ranges.map(r => r?.min ?? Infinity)), max: Math.max(...ranges.map(r => r?.max || 0))};
    // Float32 additions/subtractions are exact in Float64 within this mantissa
    // bound. Wider or extreme-range sources recompute in source order, avoiding
    // cancellation drift when a large value leaves the averaging window.
    const rolling = previous && changes.length < last - first + 1 && range.safe &&
      (!range.max || range.max / range.min * (last - first + 1) < 2 ** 27);
    const sum = rolling ? previous.sum.slice() : new Float64Array(center.pixels.length);
    const counts = rolling ? previous.counts.slice() : new Uint32Array(center.pixels.length);
    if (!rolling) changes = Array.from({length: last - first + 1}, (_, i) => [first + i, 1]);
    changes.sort((a, b) => a[1] - b[1]);
    let yielded = performance.now();
    const windowRange = rolling ? range : {safe: true, min: Infinity, max: 0};
    for (const [k, sign] of changes) {
      const frame = await this.frame(id, axis, k, signal); valid();
      const currentRange = exactRollingRange(frame);
      windowRange.safe &&= currentRange.safe; windowRange.min = Math.min(windowRange.min, currentRange.min ?? Infinity); windowRange.max = Math.max(windowRange.max, currentRange.max || 0);
      for (let i = 0; i < sum.length; i++) { const value = Number(frame.pixels[i]); if (Number.isFinite(value)) { sum[i] += sign * value; counts[i] += sign; } }
      if (performance.now() - yielded > 8) { await tick(); valid(); yielded = performance.now(); }
    }
    const pixels = new Float64Array(sum.length);
    for (let i = 0; i < pixels.length; i++) pixels[i] = counts[i] ? sum[i] / counts[i] : NaN;
    const frame = {id, axis, index, shape: center.shape, pixels}; valid();
    this.averages.set(key, {first, last, sum, counts, frame, range: windowRange});
    // At most one rolling window per axis of the current project.
    for (const old of this.averages.keys()) if (!old.startsWith(id + ':')) this.averages.delete(old);
    return frame;
  }
  async bitmap(url, signal) {
    const {parsed, id, axis, index} = this.parse(url), q = parsed.searchParams;
    if (this.oversized(id, axis)) {
      const response = await fetch(url, {signal});
      if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.error || `Image request failed (${response.status})`); }
      const result = await createImageBitmap(await response.blob());
      if (signal?.aborted) { result.close(); throw aborted(); }
      return result;
    }
    const count = Math.max(1, Number(q.get('average') || 1));
    const frame = await this.averaged(id, axis, index, count, signal); check(signal);
    const maxSize = Number(q.get('max_size') || 1536), [height, width] = frame.shape;
    const stride = Math.max(1, Math.ceil(Math.max(height, width) / maxSize));
    let low, high;
    if (q.has('low') && q.has('high')) { low = Number(q.get('low')); high = Number(q.get('high')); }
    else [low, high] = percentiles(frame, Number(q.get('p_low') || 2), Number(q.get('p_high') || 98), stride);
    const gamma = Number(q.get('gamma') || 1), invert = ['true', '1', 'yes', 'on'].includes(q.get('invert'));
    const w = Math.ceil(width / stride), h = Math.ceil(height / stride), image = new ImageData(w, h);
    const span = Math.max(high - low, Number.EPSILON), power = 1 / gamma;
    for (let y = 0, offset = 0; y < height; y += stride) for (let x = 0; x < width; x += stride, offset += 4) {
      const raw = Number(frame.pixels[y * width + x]);
      let value = Math.min(1, Math.max(0, (raw - low) / span));
      if (gamma !== 1) value **= power;
      if (invert) value = 1 - value;
      // Uint8ClampedArray rounds nearest-even, matching numpy.rint.
      image.data[offset] = image.data[offset + 1] = image.data[offset + 2] = Number.isFinite(raw) ? value * 255 : 0;
      image.data[offset + 3] = 255;
    }
    check(signal);
    const factor = Math.min(1, maxSize / Math.max(height, width));
    const result = await createImageBitmap(image, {resizeWidth: Math.max(1, Math.round(width * factor)), resizeHeight: Math.max(1, Math.round(height * factor)), resizeQuality: 'low'});
    if (signal?.aborted) { result.close(); throw aborted(); }
    return result;
  }
  prefetch(urls) {
    const wanted = new Map(urls.map(url => { const item = this.parse(url); return [item.key, item]; }));
    for (const [key, controller] of this.prefetchJobs) if (!wanted.has(key)) controller.abort();
    this.prefetchQueue = [...wanted.values()].filter(item => !this.entries.has(item.key) && !this.prefetchJobs.has(item.key) && !this.oversized(item.id, item.axis));
    this.pump();
  }
  pump() {
    while (this.prefetchJobs.size < 2 && this.prefetchQueue.length) {
      const item = this.prefetchQueue.shift(), controller = new AbortController();
      this.prefetchJobs.set(item.key, controller);
      this.frame(item.id, item.axis, item.index, controller.signal).catch(() => {}).finally(() => { this.prefetchJobs.delete(item.key); this.pump(); });
    }
  }
  async loadAll(project) {
    const id = typeof project === 'string' ? project : project.id;
    const cache = this.projects.get(id) || this.configure(project);
    if (!cache) throw new Error('Choose a source volume first.');
    if (cache.status === 'loading') return cache.promise;
    let required = this.status(id).total_bytes;
    for (const [otherId, other] of this.projects) if (otherId !== id && other.full) required += this.status(otherId).total_bytes;
    if (required > this.limit) {
      cache.error = 'Increase the source RAM limit or clear another loaded tomogram to fit this volume.';
      cache.paused = true; this.changed(id); throw new Error(cache.error);
    }
    cache.full = true; cache.paused = false; cache.status = 'loading'; cache.error = null;
    cache.started = performance.now(); cache.initial = this.status(id).frames;
    const controller = new AbortController(), generation = ++cache.generation;
    cache.controller = controller;
    const total = cache.project.shape[0]; let next = 0;
    const worker = async () => {
      while (next < total && !controller.signal.aborted) {
        const z = next++;
        if (!this.entries.has(frameKey(id, 'z', z))) await this.frame(id, 'z', z, controller.signal);
        await tick();
      }
    };
    cache.promise = Promise.all(Array.from({length: Math.min(4, total)}, worker)).catch(error => {
      if (error.name !== 'AbortError' && cache.generation === generation) { cache.error = error.message; cache.paused = true; controller.abort(); }
      if (error.name !== 'AbortError') throw error;
    }).finally(() => {
      if (cache.generation === generation) { cache.status = this.hasAll(id) ? 'ready' : 'paused'; this.changed(id); }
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
    const current = this.projects.get(id); if (current) current.epoch++;
    this.requests.clear(key => key.startsWith(id + ':'));
    for (const [key, frame] of this.entries) if (frame.id === id) this.remove(key);
    for (const key of this.averages.keys()) if (key.startsWith(id + ':')) this.averages.delete(key);
    this.prefetchQueue = this.prefetchQueue.filter(item => item.id !== id);
    for (const [key, controller] of this.prefetchJobs) if (key.startsWith(id + ':')) controller.abort();
    const cache = this.projects.get(id);
    if (cache) { cache.full = false; cache.paused = false; cache.status = 'browsing'; cache.error = null; }
    this.changed(id);
  }
  status(id) {
    const cache = this.projects.get(id); if (!cache) return null;
    let frames = 0, bytes = 0;
    for (const frame of this.entries.values()) if (frame.id === id) { bytes += frame.pixels.byteLength; if (frame.axis === 'z') frames++; }
    const total = cache.project.shape[0], dtype = String(cache.project.dtype || 'float32');
    const elementBytes = nativeBytes(dtype);
    const totalBytes = cache.project.shape.reduce((a, b) => a * b, elementBytes);
    let otherReserved = 0;
    for (const [otherId, other] of this.projects) if (otherId !== id && other.full) {
      otherReserved += other.project.shape.reduce((a, b) => a * b, nativeBytes(String(other.project.dtype || 'float32')));
    }
    const done = frames === total, elapsed = (performance.now() - (cache.started || performance.now())) / 1000;
    const eta = frames > (cache.initial || 0) ? elapsed * (total - frames) / (frames - (cache.initial || 0)) : null;
    return {frames, total_frames: total, bytes, total_bytes: totalBytes, global_bytes: this.bytes, budget_bytes: this.limit,
      progress: frames / total, status: done ? 'ready' : cache.status, full_requested: cache.full,
      eta_seconds: eta, can_load: totalBytes + otherReserved <= this.limit, limit_frames: cache.frames,
      message: cache.error || (done ? 'Source slices are ready in this browser.' : cache.status === 'loading' ? 'Loading source slices into this browser…' : cache.status === 'paused' ? 'Loading paused; cached slices are retained.' : 'Nearby source slices are cached while browsing.')};
  }
}
