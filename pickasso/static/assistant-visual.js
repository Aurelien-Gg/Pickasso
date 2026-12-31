// Visual requests use the same paired tab and frame checks as the other tools.
// A display stream stays in the browser. Only a requested still goes in an acknowledgement.
const el = name => document.getElementById('assist-' + name);
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

function snapshot(source, maxSide) {
  const w = source.videoWidth || source.width, h = source.videoHeight || source.height;
  if (!w || !h) throw new Error('No visible frame. Bring the shared view to the front.');
  const ratio = Math.min(1, maxSide / Math.max(w, h));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(w * ratio));
  canvas.height = Math.max(1, Math.round(h * ratio));
  const ctx = canvas.getContext('2d', {alpha:false});
  ctx.fillStyle = '#101821';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas;
}

// Compare tiny local thumbnails. Do not send unchanged screens or cache full images.
function thumbnail(video) {
  const canvas = snapshot(video, 64);
  return canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
}
function changed(a, b) {
  if (!a || a.length !== b.length) return true;
  let count = 0;
  for (let i = 0; i < a.length; i += 4) {
    if (Math.abs(a[i]-b[i]) + Math.abs(a[i+1]-b[i+1]) + Math.abs(a[i+2]-b[i+2]) > 60) count++;
  }
  return count > a.length / 400;
}

export class VisualContext {
  constructor(panel) {
    this.panel = panel;
    this.epoch = 0;
    this.last = {};
    document.addEventListener('pointermove', e => {
      if (!this.active || !el('point').checked || e.pointerType === 'touch') return;
      const view = this.panel.state.views.find(v => v.canvas === e.target && v.axis === 'z');
      this.mouse = view && !e.buttons ? {view,clientX:e.clientX,clientY:e.clientY,at:performance.now()} : null;
      if (!this.mouse) this.clearPointer();
    }, {passive:true});
    window.addEventListener('blur', () => this.clearPointer());
    el('point').onchange = () => this.clearPointer();
    el('follow').onchange = () => {
      this.epoch++;
      this.status(el('follow').checked ? 'Ask Codex to follow while you scroll.' : 'Follow stopped.');
    };
    el('screen').onclick = () => this.share().catch(error => this.status(error.message));
    el('screen').disabled = !navigator.mediaDevices?.getDisplayMedia;
  }
  get active() { return this.panel.connected && !this.panel.paused && !!this.panel.tab; }
  status(message) { el('visual-status').textContent = message; }
  start() {
    clearInterval(this.timer);
    this.timer = setInterval(() => this.locate(), 120);
    this.locate();
  }
  stop() {
    clearInterval(this.timer);
    el('follow').checked = false;
    this.last = {};
    this.clearPointer();
    this.stopShare();
    this.status('');
  }
  clearPointer() {
    this.mouse = null;
    this.setTarget(null);
  }
  setTarget(xyz) {
    const prior = this.point;
    this.point = xyz;
    if (String(prior ?? '') !== String(xyz ?? '')) this.panel.drawAll();
  }
  locate() {
    if (!this.active) return;
    const p = this.panel, s = p.state, m = this.mouse;
    const pinned = p.pin?.[2] === s.slices.z;
    let xyz = null;
    if (el('point').checked && !pinned && !p.mark && !s.snapshot && s.axis === 'z' &&
        m && performance.now() - m.at >= 380 && s.views.includes(m.view) && !p.busy() &&
        m.view.loadedSlice === s.slices.z && document.elementFromPoint(m.clientX,m.clientY) === m.view.canvas) {
      const uv = m.view.uv(m).map(Math.round);
      if (m.view.within(uv)) xyz = [...uv, s.slices.z];
    }
    this.setTarget(xyz);
    const target = pinned ? p.pin : xyz;
    const message = target ? (pinned ? 'Pin' : 'Pointer') + ' · X ' + target[0] + '  Y ' + target[1] + '  · Slice ' + (target[2]+1)
      : el('point').checked ? 'Hold still on an XY feature to point.' : 'Use Pin point to mark a feature.';
    if (el('focus').textContent !== message) {
      el('focus').textContent = message;
      el('focus').dataset.active = String(!!target);
    }
  }
  state() {
    return {follow:el('follow').checked, screen:!!this.video, pointing:el('point').checked};
  }
  stopShare() {
    this.epoch++;
    this.video?.srcObject?.getTracks().forEach(track => track.stop());
    this.video = null;
    delete this.last.screen;
    el('visual').dataset.sharing = 'false';
    el('screen').textContent = 'Share screen…';
    el('source').textContent = 'Slice only';
    this.status('Screen sharing stopped.');
  }
  async share() {
    if (this.video) return this.stopShare();
    if (!this.active) throw new Error('Resume the paired tab first.');
    const epoch = ++this.epoch;
    this.status('Choose what Codex may see. Requested frames go to Codex.');
    const stream = await navigator.mediaDevices.getDisplayMedia({video:{frameRate:{ideal:3,max:5}}, audio:false});
    const video = document.createElement('video');
    video.muted = true;
    video.srcObject = stream;
    const track = stream.getVideoTracks()[0];
    track.onended = () => { if (this.video === video) this.stopShare(); };
    try {
      await video.play();
      if (!this.active || epoch !== this.epoch || track.readyState !== 'live') return;
      this.video = video;
      el('visual').dataset.sharing = 'true';
      el('screen').textContent = 'Stop sharing';
      el('source').textContent = 'Screen available';
      this.status('Codex can request images of the selected screen, window or tab.');
    } finally {
      if (this.video !== video) stream.getTracks().forEach(t => t.stop());
    }
  }
  async observe({source, after, seconds}) {
    const p = this.panel, epoch = this.epoch;
    const screen = source === 'screen';
    if (source !== 'slice' && !screen) throw new Error('Choose slice or screen.');
    if (after && !el('follow').checked) throw new Error('Enable Follow changes during review in Pickasso first.');
    const prior = this.last[source];
    if (after && after !== prior?.cursor) throw new Error('Review changed. Request a fresh image without after.');
    const deadline = performance.now() + (after ? Math.min(20, Math.max(1, seconds)) : 4) * 1000;
    let candidate, since;
    this.status(after ? 'Watching for a change…' : 'Checking the current view…');
    while (true) {
      if (!this.active || epoch !== this.epoch) throw new Error('Review stopped.');
      if (screen && (!this.video || this.video.srcObject.getVideoTracks()[0].readyState !== 'live'))
        throw new Error('Select Share screen in Pickasso first.');
      const s = p.state, view = s.views.find(v => v.axis === s.axis);
      if (!screen && (!view || s.layout === '3d')) throw new Error('Choose a 2D slice for review.');
      const ready = !p.busy() && (screen ? this.video.readyState >= 2 && !this.video.srcObject.getVideoTracks()[0].muted :
        view.img && view.loadedSlice === s.slices[s.axis] && view.canvas.getBoundingClientRect().width > 0);
      if (ready) {
        this.locate();
        const value = screen ? thumbnail(this.video) : p.context().frame;
        const differs = (a,b) => screen ? changed(a,b) : a !== b;
        if (!after || differs(prior.value, value)) {
          if (differs(candidate, value)) { candidate = value; since = performance.now(); }
          if (!after || performance.now() - since >= 410) return {epoch, source, value, frame:p.context().frame};
        } else candidate = null;
      } else candidate = null;
      if (performance.now() >= deadline) {
        if (!after) throw new Error('The view is still busy. Wait for it to load.');
        return {epoch, source, unchanged:true, cursor:after};
      }
      await delay(screen ? 270 : 140);
    }
  }
  capture(request, context) {
    const {source, epoch, value} = request;
    if (!this.active || epoch !== this.epoch) throw new Error('Review stopped.');
    if (request.unchanged) {
      this.status('No change during the wait.');
      return {source, cursor:request.cursor, unchanged:true};
    }
    if (context.frame !== request.frame) throw new Error('View changed. Request the current frame.');
    const view = this.panel.state.views.find(v => v.axis === context.axis);
    const screen = source === 'screen';
    if (screen && (!this.video || this.video.srcObject.getVideoTracks()[0].readyState !== 'live' ||
        this.video.srcObject.getVideoTracks()[0].muted))
      throw new Error('Screen sharing ended.');
    const canvas = snapshot(screen ? this.video : view.canvas, screen ? 1440 : 1024);
    const cursor = crypto.randomUUID().slice(0, 12);
    this.last[source] = {cursor, value:screen ? thumbnail(this.video) : value};
    this.status((screen ? 'Screen' : 'Slice ' + context.slice_number) + ' sent to Codex · ' + new Date().toLocaleTimeString());
    return {source,cursor,size:[canvas.width,canvas.height],jpeg:canvas.toDataURL('image/jpeg',.88).split(',')[1]};
  }
}
