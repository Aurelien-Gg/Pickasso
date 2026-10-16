import * as THREE from './vendor/three.module.js';
import { OrbitControls } from './vendor/OrbitControls.js';

const DEFAULT_COLOR = '#61a5fa';
const AXIS_INDEX = {x:0,y:1,z:2};
const AXIS_COLORS = {x:'#f28b98',y:'#76d6b3',z:'#85b8fa'};
const WEBGL_MESSAGE = 'The 3D view needs WebGL 2. Enable hardware acceleration in your browser, then reload Pickasso. You can continue working in the 2D views.';

function triple(value, fallback, positive = false) {
  const result = value == null ? fallback : Array.from(value);
  if (!result || result.length !== 3 || result.some(v => !Number.isFinite(v) || (positive && v <= 0))) {
    throw new Error('The volume has invalid physical dimensions. Check its shape, voxel size, and origin.');
  }
  return result;
}

function color(value, fallback = DEFAULT_COLOR) {
  if (Array.isArray(value) && value.length >= 3) {
    const divisor = value.slice(0, 3).some(v => v > 1) ? 255 : 1;
    return new THREE.Color().setRGB(value[0] / divisor, value[1] / divisor, value[2] / divisor, THREE.SRGBColorSpace);
  }
  return new THREE.Color(value ?? fallback);
}

function disposeTexture(texture) {
  texture.dispose();
  // ImageBitmap memory is not released by Texture.dispose().
  if (typeof texture.image?.close === 'function') texture.image.close();
}

function disposeObject(object) {
  if (!object) return;
  const geometries = new Set();
  const materials = new Set();
  const textures = new Set();
  object.traverse(child => {
    if (child.geometry) geometries.add(child.geometry);
    for (const material of [child.material].flat().filter(Boolean)) {
      materials.add(material);
      for (const value of Object.values(material)) {
        if (value?.isTexture) textures.add(value);
      }
    }
    if (child.isInstancedMesh) child.dispose();
  });
  for (const texture of textures) disposeTexture(texture);
  for (const material of materials) material.dispose();
  for (const geometry of geometries) geometry.dispose();
  object.clear();
}

function formatLength(nanometres) {
  const magnitude = Math.abs(nanometres);
  const unit = magnitude >= 1e6 ? 'mm' : magnitude >= 1000 ? 'µm' : 'nm';
  const value = nanometres / (unit === 'mm' ? 1e6 : unit === 'µm' ? 1000 : 1);
  return `${Number(value.toPrecision(3))} ${unit}`;
}

function axisLabel(text, tint) {
  const canvas = document.createElement('canvas');
  canvas.width = 512;
  canvas.height = 96;
  const context = canvas.getContext('2d');
  if (!context) return null;
  context.font = '500 36px system-ui, sans-serif';
  context.textAlign = 'center';
  context.textBaseline = 'middle';
  context.shadowColor = '#080d18';
  context.shadowBlur = 8;
  context.fillStyle = tint;
  context.fillText(text, canvas.width / 2, canvas.height / 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false, depthTest: false });
  const sprite = new THREE.Sprite(material);
  sprite.scale.set(0.31, 0.058, 1);
  sprite.renderOrder = 10;
  return sprite;
}

async function loadSliceBitmap(url, signal) {
  const response = await fetch(url, { signal, credentials: 'same-origin' });
  if (!response.ok) throw new Error(`Slice image request failed (${response.status}).`);
  const blob = await response.blob();
  let image;
  if (typeof createImageBitmap === 'function') {
    image = await createImageBitmap(blob, { imageOrientation: 'none' });
  } else {
    const objectURL = URL.createObjectURL(blob);
    try {
      image = await new Promise((resolve, reject) => {
        const element = new Image();
        const cleanup = () => {
          element.onload = null;
          element.onerror = null;
          signal.removeEventListener('abort', abort);
        };
        const abort = () => {
          cleanup();
          element.src = '';
          reject(new DOMException('Slice loading was cancelled.', 'AbortError'));
        };
        element.onload = () => { cleanup(); resolve(element); };
        element.onerror = () => { cleanup(); reject(new Error('The slice image could not be decoded.')); };
        signal.addEventListener('abort', abort, { once: true });
        if (signal.aborted) abort();
        else element.src = objectURL;
      });
    } finally {
      URL.revokeObjectURL(objectURL);
    }
  }
  if (signal.aborted) {
    image.close?.();
    throw new DOMException('Slice loading was cancelled.', 'AbortError');
  }
  return image;
}

async function loadSliceTexture(url, signal, loadBitmap) {
  // The loader returns an owned bitmap. The application can share its raw
  // source cache with 2D views without sharing disposable GPU texture images.
  const image = await loadBitmap(url, signal);
  if (signal.aborted) {
    image.close?.();
    throw new DOMException('Slice loading was cancelled.', 'AbortError');
  }
  const texture = new THREE.Texture(image);
  // Image row zero represents world Y=origin.y, at the low-Y edge of the plane.
  // ImageBitmap ignores Texture.flipY; its unflipped decode above matches this.
  texture.flipY = false;
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.minFilter = THREE.LinearFilter;
  texture.magFilter = THREE.LinearFilter;
  texture.generateMipmaps = false;
  texture.needsUpdate = true;
  return texture;
}


const VOLUME_VERTEX = `
precision highp float;
in vec3 position;
uniform mat4 modelMatrix;
uniform mat4 modelViewMatrix;
uniform mat4 projectionMatrix;
out vec3 vWorldPosition;
void main() {
  vWorldPosition = (modelMatrix * vec4(position,1.0)).xyz;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0);
}`;
const VOLUME_FRAGMENT = `
precision highp float;
precision highp sampler3D;
in vec3 vWorldPosition;
out vec4 outputColor;
uniform sampler3D scalarData;
uniform vec3 boxMin;
uniform vec3 boxMax;
uniform vec3 rayOrigin;
uniform vec3 rayDirection;
uniform bool orthographic;
uniform float contrastLow;
uniform float contrastHigh;
uniform float gammaValue;
uniform float density;
uniform bool mip;
uniform int clipAxis;
uniform int clipSide;
uniform float clipPosition;
uniform float clipHalf;
void main() {
  vec3 direction = orthographic ? normalize(rayDirection) : normalize(vWorldPosition-rayOrigin);
  vec3 start = orthographic ? vWorldPosition-direction*8.0 : rayOrigin;
  vec3 safeDirection = mix(vec3(0.000001),direction,greaterThan(abs(direction),vec3(0.000001)));
  vec3 a=(boxMin-start)/safeDirection, b=(boxMax-start)/safeDirection;
  vec3 nearV=min(a,b),farV=max(a,b);
  float nearT=max(max(nearV.x,nearV.y),nearV.z);
  float farT=min(min(farV.x,farV.y),farV.z);
  nearT=max(nearT,0.0);
  if(farT<=nearT) discard;
  float stepLength=(farT-nearT)/256.0;
  vec4 accumulated=vec4(0.0);
  float maximum=0.0;
  for(int i=0;i<256;i++) {
    vec3 point=start+direction*(nearT+(float(i)+0.5)*stepLength);
    if(clipAxis>=0) {
      float coordinate=clipAxis==0?point.x:clipAxis==1?point.y:point.z;
      float d=coordinate-clipPosition;
      if(clipSide==0 ? abs(d)>clipHalf : d*float(clipSide)<0.0) continue;
    }
    float value=texture(scalarData,(point-boxMin)/(boxMax-boxMin)).r;
    float intensity=pow(clamp((value-contrastLow)/max(contrastHigh-contrastLow,0.00001),0.0,1.0),1.0/max(gammaValue,0.01));
    if(mip) maximum=max(maximum,intensity);
    else {
      float alpha=1.0-exp(-intensity*density*stepLength*180.0);
      accumulated.rgb+=(1.0-accumulated.a)*alpha*vec3(intensity);
      accumulated.a+=(1.0-accumulated.a)*alpha;
      if(accumulated.a>0.985) break;
    }
  }
  if(mip) outputColor=vec4(vec3(maximum),maximum>0.0?1.0:0.0);
  else outputColor=vec4(accumulated.rgb/max(accumulated.a,0.00001),accumulated.a);
  if(outputColor.a<0.002) discard;
}`;

/** A local, physically scaled mesh preview. Public coordinates remain in nm. */
export class Volume3D {
  constructor(container, options = {}) {
    if (!container?.appendChild) throw new Error('A container is required for the 3D view.');
    this._loadSliceBitmap = options.loadSliceBitmap ?? loadSliceBitmap;
    if (typeof this._loadSliceBitmap !== 'function') throw new Error('A slice bitmap loader must be a function.');
    this.container = container;
    this._disposed = false;
    this._contextLost = false;
    this._frameId = null;
    this._loadVersion = 0;
    this._loadController = null;
    this._opacity = 0.88;
    this._wireframe = false;
    this._surfaces = [];
    this._content = null;
    this._volume = null;
    this._message = null;
    this._hasVisibleSize = false;
    this._planes = {};
    this._sliceRequests = {};
    this._planeOptions = {x:{visible:true,opacity:.55},y:{visible:true,opacity:.55},z:{visible:true,opacity:.55}};
    this._slices = {x:0,y:0,z:0};
    this._visibility = {source:true,picks:true,labels:true};
    this._decorations = {orientation:true,bounds:true,grid:true};
    this._clipping = {enabled:false,axis:'z',side:'positive',thickness:10};
    this._labelStyles = new Map();
    this._renderMode = 'surfaces';
    this._volumeOptions = {opacity:.35,gamma:1};
    this._scalarMesh = null;
    this._geometryKey = null;
    this._orthoHeight = 2;


    try {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    } catch (cause) {
      this._showMessage(WEBGL_MESSAGE);
      throw new Error(WEBGL_MESSAGE, { cause });
    }
    this.renderer.setClearColor(0x111415, 0);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.18;
    this.renderer.localClippingEnabled = true;
    const canvas = this.renderer.domElement;
    canvas.className = 'volume-3d-canvas';
    canvas.style.cssText = 'display:block;width:100%;height:100%;outline:none;background:transparent;';
    canvas.tabIndex = 0;
    canvas.setAttribute('aria-label', '3D volume: drag to pan, Shift-drag to rotate, and scroll to zoom.');
    container.appendChild(canvas);
    this._triad = document.createElement('canvas');
    this._triad.width = 144; this._triad.height = 144;
    this._triad.setAttribute('aria-hidden', 'true');
    this._triad.style.cssText = 'position:absolute;left:8px;bottom:8px;width:72px;height:72px;pointer-events:none;';
    container.appendChild(this._triad);
    this._onPointerDown = e => { this._pointerStart = {x:e.clientX,y:e.clientY,button:e.button}; };
    this._onPointerUp = e => {
      const start = this._pointerStart; this._pointerStart = null;
      if (!start || start.button !== 0 || e.shiftKey || Math.hypot(e.clientX-start.x,e.clientY-start.y)>4) return;
      this._selectSurface(e);
    };
    canvas.addEventListener('pointerdown', this._onPointerDown);
    canvas.addEventListener('pointerup', this._onPointerUp);


    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(38, 1, 0.001, 100);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(1.5, -2, 1.5);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.085;
    this.controls.rotateSpeed = 0.75;
    this.controls.zoomSpeed = 0.85;
    this.controls.screenSpacePanning = true;
    this.controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.ROTATE, RIGHT: THREE.MOUSE.PAN };
    this.controls.zoomToCursor = true;

    const ambient = new THREE.HemisphereLight(0xe2eeed, 0x28302f, 2.0);
    ambient.position.set(0, 0, 1);
    const key = new THREE.DirectionalLight(0xf0f4f4, 3.0);
    key.position.set(-2, -3, 4);
    const fill = new THREE.DirectionalLight(0xb7cdcb, 1.6);
    fill.position.set(3, 1, 1);
    const rim = new THREE.DirectionalLight(0xc7dedb, 1.3);
    rim.position.set(0, 3, 2);
    this.scene.add(ambient, key, fill, rim);

    this._onChange = () => this._requestRender();
    this._onResize = () => this.resize();
    this._onContextLost = event => {
      event.preventDefault();
      this._contextLost = true;
      this._showMessage('The 3D graphics context was interrupted. Waiting for the browser to restore it.');
    };
    this._onContextRestored = () => {
      if (this._disposed) return;
      this._contextLost = false;
      this._clearMessage();
      this._requestRender();
    };
    this.controls.addEventListener('change', this._onChange);
    canvas.addEventListener('webglcontextlost', this._onContextLost);
    canvas.addEventListener('webglcontextrestored', this._onContextRestored);
    window.addEventListener('resize', this._onResize);
    if (typeof ResizeObserver !== 'undefined') {
      this._resizeObserver = new ResizeObserver(this._onResize);
      this._resizeObserver.observe(container);
    }
    this.resize();
    this._requestRender();
  }

  async load(project, meshData, sliceURL = null) {
    if (this._disposed) throw new Error('This 3D view has been disposed.');
    const version = ++this._loadVersion;
    this._loadController?.abort();
    this._loadController = null;
    const shape = triple(project?.shape, null, true);
    const voxelSize = triple(project?.voxel_size, [1, 1, 1], true);
    const origin = triple(meshData?.origin ?? project?.origin, [0, 0, 0]);
    const bounds = triple(meshData?.bounds, [shape[2] * voxelSize[0], shape[1] * voxelSize[1], shape[0] * voxelSize[2]], true);
    const scale = 1 / Math.max(...bounds);
    const volume = {
      shape, voxelSize, origin, bounds, scale,
      center: bounds.map((size, axis) => origin[axis] + size / 2),
      size: bounds.map(size => size * scale),
    };
    const geometryKey = JSON.stringify([project.id,shape,voxelSize,origin,bounds]);
    const preserveCamera = this._geometryKey === geometryKey;
    if (!preserveCamera) { this._clearScalar(); this._labelStyles.clear(); }
    this._geometryKey = geometryKey;
    this._project = project;
    for (const controller of Object.values(this._sliceRequests)) controller.abort();
    this._sliceRequests = {};
    this._planes = {};
    for (const axis of ['x','y','z']) this._slices[axis] = Math.max(0,Math.min(shape[2-AXIS_INDEX[axis]]-1,
      Math.round(project.slices?.[axis] ?? (axis==='z' ? (typeof project.slice==='number'?project.slice:project.slice?.index) : undefined) ?? shape[2-AXIS_INDEX[axis]]/2)));
    const content = new THREE.Group();
    content.name = 'volume';
    const surfaces = [];
    try {
      const labels = new Map((project.labels ?? []).map(label => [String(label.id), label]));
      for (const source of meshData?.meshes ?? []) {
        const label = labels.get(String(source.label_id));
        if ((label?.visible3d ?? label?.visible) === false || !source.vertices?.length || !source.faces?.length) continue;
        if (source.vertices.length % 3 || source.faces.length % 3) throw new Error('A surface contains incomplete vertices or triangles.');
        const positions = new Float32Array(source.vertices.length);
        for (let index = 0; index < positions.length; index++) {
          const value = source.vertices[index];
          if (!Number.isFinite(value)) throw new Error('A surface contains a non-finite coordinate.');
          // Subtract the physical origin before Float32 conversion, preserving precision.
          positions[index] = (value - volume.center[index % 3]) * scale;
        }
        const vertexCount = positions.length / 3;
        const indices = new Uint32Array(source.faces.length);
        for (let index = 0; index < indices.length; index++) {
          const value = source.faces[index];
          if (!Number.isInteger(value) || value < 0 || value >= vertexCount) throw new Error('A surface contains an invalid triangle index.');
          indices[index] = value;
        }
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
        geometry.setIndex(new THREE.BufferAttribute(indices, 1));
        geometry.computeVertexNormals();
        geometry.computeBoundingSphere();
        const opacity = this._opacity * (label?.opacity3d ?? 1);
        const material = new THREE.MeshStandardMaterial({
          color: color(label?.color ?? source.color),
          metalness: 0.08, roughness: 0.49,
          opacity, transparent: opacity < 1,
          depthWrite: opacity >= 0.98,
          side: THREE.DoubleSide, wireframe: this._wireframe,
        });
        const surface = new THREE.Mesh(geometry, material);
        surface.name = label?.name ?? `Label ${source.label_id}`;
        surface.userData.labelId = source.label_id;
        surface.userData.opacity = label?.opacity3d;
        surface.renderOrder = 2;
        surfaces.push(surface);
        content.add(surface);
      }
      this._addBounds(content, volume);
      const pickLabels = new Map((project.pickLabels ?? project.labels ?? []).map(label => [String(label.id), label]));
      this._addPicks(content, project.picks ?? [], pickLabels, volume);
    } catch (error) {
      disposeObject(content);
      throw error;
    }

    this.scene.remove(this._content);
    disposeObject(this._content);
    this._content = content;
    this._surfaces = surfaces;
    this._volume = volume;
    this.scene.add(content);
    this.renderer.renderLists.dispose();
    this.resize();
    if (!preserveCamera) this.reset();
    this._applyClipping();
    this._applyVisibility();
    if (sliceURL) await this.updateSlices(this._slices, typeof sliceURL === 'string' ? {z:sliceURL} : sliceURL);
    return this;
  }

  _addBounds(content, volume) {
    const [x, y, z] = volume.size;
    const min = new THREE.Vector3(-x / 2, -y / 2, -z / 2);
    const max = new THREE.Vector3(x / 2, y / 2, z / 2);
    const box = new THREE.Box3Helper(new THREE.Box3(min, max), 0x4d5f83);
    box.material.transparent = true;
    box.material.opacity = 0.55;
    box.material.depthWrite = false;
    box.name = 'volume-bounds';
    content.add(box);

    const grid = [];
    const floor = min.z - 0.018;
    const gridX = Math.max(x, 0.18) * 0.65;
    const gridY = Math.max(y, 0.18) * 0.65;
    for (let index = 0; index <= 10; index++) {
      const gx = -gridX + 2 * gridX * index / 10;
      const gy = -gridY + 2 * gridY * index / 10;
      grid.push(gx, -gridY, floor, gx, gridY, floor, -gridX, gy, floor, gridX, gy, floor);
    }
    const gridGeometry = new THREE.BufferGeometry();
    gridGeometry.setAttribute('position', new THREE.Float32BufferAttribute(grid, 3));
    const gridObject = new THREE.LineSegments(gridGeometry, new THREE.LineBasicMaterial({ color: 0x465573, transparent: true, opacity: 0.28, depthWrite: false }));
    gridObject.name = 'volume-grid'; content.add(gridObject);

    const axisColors = ['#f28b98', '#76d6b3', '#85b8fa'];
    const axisNames = ['X', 'Y', 'Z'];
    volume.size.forEach((length, index) => {
      const end = min.clone();
      end.setComponent(index, end.getComponent(index) + length);
      const geometry = new THREE.BufferGeometry().setFromPoints([min, end]);
      const axisLine = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: axisColors[index], transparent: true, opacity: 0.95 }));
      axisLine.name = 'volume-axis'; content.add(axisLine);
      const label = axisLabel(`${axisNames[index]} · ${formatLength(volume.bounds[index])}`, axisColors[index]);
      if (label) {
        label.name = 'volume-axis';
        label.position.copy(end);
        if (index === 2) label.position.x -= 0.085;
        else label.position.z -= 0.035;
        label.position.setComponent(index, label.position.getComponent(index) + 0.065);
        content.add(label);
      }
    });
  }

  _addPicks(content, picks, labels, volume) {
    const groups = new Map();
    for (const pick of picks) {
      const label = labels.get(String(pick.class_id));
      if ((label?.visible3d ?? label?.visible) === false || [pick.x, pick.y, pick.z].some(value => !Number.isFinite(value))) continue;
      const key = String(pick.class_id);
      if (!groups.has(key)) groups.set(key, { label, picks: [] });
      groups.get(key).picks.push(pick);
    }
    if (!groups.size) return;
    const radius = Math.max(0.0045, Math.min(0.013, Math.min(...volume.voxelSize) * 1.5 * volume.scale));
    const geometry = new THREE.SphereGeometry(radius, 12, 8);
    const matrix = new THREE.Matrix4();
    for (const [classId, group] of groups) {
      const tint = color(group.label?.color, '#f1be69');
      const material = new THREE.MeshStandardMaterial({ color: tint, emissive: tint, emissiveIntensity: 0.25, roughness: 0.35, metalness: 0.08 });
      const markers = new THREE.InstancedMesh(geometry, material, group.picks.length);
      markers.name = `Picks: ${group.label?.name ?? classId}`;
      markers.userData.classId = classId;
      markers.userData.pickIds = group.picks.map(pick => pick.id);
      group.picks.forEach((pick, index) => {
        const position = [pick.x, pick.y, pick.z].map((coordinate, axis) => (
          volume.origin[axis] + coordinate * volume.voxelSize[axis] - volume.center[axis]
        ) * volume.scale);
        matrix.makeTranslation(...position);
        markers.setMatrixAt(index, matrix);
      });
      markers.instanceMatrix.needsUpdate = true;
      markers.computeBoundingSphere();
      markers.renderOrder = 3;
      content.add(markers);
    }
  }

  setOpacity(value) {
    const opacity = Number(value);
    if (!Number.isFinite(opacity)) return;
    this._opacity = Math.max(0, Math.min(1, opacity));
    this._applyVisibility();
  }

  setVisibility(options = {}) {
    Object.assign(this._visibility, options);
    this._applyVisibility();
  }

  _applyVisibility() {
    const v = this._visibility;
    for (const surface of this._surfaces) {
      const style = this._labelStyles.get(String(surface.userData.labelId)) || {};
      const opacity = this._opacity * (style.opacity ?? surface.userData.opacity ?? 1);
      surface.material.opacity = opacity;
      surface.material.transparent = opacity < 1;
      surface.material.depthWrite = opacity >= .98;
      surface.material.needsUpdate = true;
      surface.visible = v.labels && this._renderMode === 'surfaces' && style.visible !== false && opacity > 0;
    }
    this._content?.traverse(object => {
      if (object.isInstancedMesh) object.visible = v.picks && this._labelStyles.get(String(object.userData.classId))?.visible !== false;
      if (object.name === 'volume-bounds' || object.name === 'volume-axis') object.visible = this._decorations.bounds;
      if (object.name === 'volume-grid') object.visible = this._decorations.grid;
    });
    for (const [axis, plane] of Object.entries(this._planes)) {
      plane.visible = v.source && this._planeOptions[axis].visible;
      plane.material.opacity = this._planeOptions[axis].opacity;
    }
    if (this._scalarMesh) this._scalarMesh.visible = v.source && ['volume','mip'].includes(this._renderMode);
    this._triad.style.display = this._decorations.orientation ? '' : 'none';
    this._requestRender();
  }

  setLabelStyle(id, style = {}) {
    const next = {...this._labelStyles.get(String(id)),...style};
    if (next.opacity != null) next.opacity = THREE.MathUtils.clamp(Number(next.opacity)||0,0,1);
    this._labelStyles.set(String(id),next);
    this._applyVisibility();
  }

  setPlaneOptions(options = {}) {
    for (const axis of ['x','y','z']) if (options[axis]) {
      Object.assign(this._planeOptions[axis],options[axis]);
      this._planeOptions[axis].opacity = THREE.MathUtils.clamp(Number(this._planeOptions[axis].opacity)||0,0,1);
    }
    this._applyVisibility();
  }

  async updateSlice(index, url) { return this.updateSlices({z:index},{z:url}); }

  async updateSlices(slices = {}, urls = {}) {
    if (this._disposed || !this._volume) return;
    const volume = this._volume;
    for (const axis of ['x','y','z']) {
      const a = AXIS_INDEX[axis];
      if (Number.isFinite(slices[axis])) this._slices[axis] = THREE.MathUtils.clamp(Math.round(slices[axis]),0,volume.shape[2-a]-1);
      // A displayed plane remains at the index belonging to its texture until
      // the replacement is ready. Hiding it here caused black scroll flashes;
      // moving it here would show old pixels at the wrong physical position.
    }
    this._applyClipping();
    this._applyVisibility();
    const requestedSlices={...this._slices};
    const generation = this._loadVersion;
    await Promise.all(Object.entries(urls).filter(([axis,url])=>axis in AXIS_INDEX && url).map(async ([axis,url]) => {
      const normalized=new URL(url,location.href);normalized.searchParams.delete('revision');const key=normalized.pathname+normalized.search;
      const pending=this._sliceRequests[axis];
      if(pending?.sourceKey===key && pending.sliceIndex===requestedSlices[axis])return;
      pending?.abort();
      if(this._sliceRequests[axis]===pending)delete this._sliceRequests[axis];
      // Returning to the current texture still supersedes a pending request for
      // another contrast setting on this same slice.
      if(this._planes[axis]?.userData.sourceKey===key && this._planes[axis].userData.index===requestedSlices[axis])return;
      const controller = new AbortController();controller.sourceKey=key;controller.sliceIndex=requestedSlices[axis]; this._sliceRequests[axis] = controller;
      try {
        const texture = await loadSliceTexture(url,controller.signal,this._loadSliceBitmap);
        if (this._disposed || controller.signal.aborted || this._sliceRequests[axis]!==controller || generation !== this._loadVersion || volume !== this._volume || requestedSlices[axis]!==this._slices[axis]) { disposeTexture(texture); return; }
        let plane = this._planes[axis];
        if (!plane) {
          const a = AXIS_INDEX[axis], axes = [0,1,2].filter(i=>i!==a);
          const geometry = new THREE.PlaneGeometry(volume.size[axes[0]],volume.size[axes[1]]);
          const positions = geometry.getAttribute('position');
          for (let i=0;i<positions.count;i++) {
            const point=[0,0,0]; point[axes[0]]=positions.getX(i); point[axes[1]]=positions.getY(i);
            positions.setXYZ(i,...point);
          }
          geometry.computeVertexNormals();
          plane = new THREE.Mesh(geometry,new THREE.MeshBasicMaterial({map:texture,side:THREE.DoubleSide,transparent:true,opacity:this._planeOptions[axis].opacity,depthWrite:false,toneMapped:false}));
          plane.name = `${axis.toUpperCase()} slice`; plane.userData.planeAxis=axis; plane.renderOrder=1;
          const border = new THREE.LineSegments(new THREE.EdgesGeometry(geometry),new THREE.LineBasicMaterial({color:AXIS_COLORS[axis],transparent:true,opacity:.95,depthTest:false}));
          border.renderOrder=5; plane.add(border);
          this._planes[axis]=plane; this._content.add(plane);
        } else { disposeTexture(plane.material.map); plane.material.map=texture; plane.material.needsUpdate=true; }
        plane.userData.index=requestedSlices[axis];plane.userData.sourceKey=key;
        this._positionPlane(axis); this._applyVisibility();
      } catch (error) {
        if (error.name !== 'AbortError' && !controller.signal.aborted && this._sliceRequests[axis]===controller && generation===this._loadVersion) this.container.dispatchEvent(new CustomEvent('viewer3dwarning',{bubbles:true,detail:{message:`${axis.toUpperCase()} slice could not be loaded: ${error.message}`}}));
      } finally { if (this._sliceRequests[axis]===controller) delete this._sliceRequests[axis]; }
    }));
  }

  _positionPlane(axis) {
    const plane=this._planes[axis], v=this._volume;
    if (!plane || !v) return;
    const a=AXIS_INDEX[axis];
    plane.position.set(...v.voxelSize.map(s=>-s*v.scale/2));
    plane.position.setComponent(a,(v.origin[a]+plane.userData.index*v.voxelSize[a]-v.center[a])*v.scale);
    this._requestRender();
  }

  setDecorations(options = {}) { Object.assign(this._decorations,options); this._applyVisibility(); }

  setClipping(options = {}) {
    Object.assign(this._clipping,options);
    if (!(this._clipping.axis in AXIS_INDEX)) this._clipping.axis='z';
    if (!['positive','negative','slab'].includes(this._clipping.side)) this._clipping.side='positive';
    this._applyClipping();
  }

  _applyClipping() {
    if (!this._volume) return;
    const c=this._clipping, v=this._volume,a=AXIS_INDEX[c.axis];
    const position=(v.origin[a]+this._slices[c.axis]*v.voxelSize[a]-v.center[a])*v.scale;
    const half=Math.max(Number.EPSILON,Number(c.thickness)||v.voxelSize[a])*v.scale/2;
    const normal=new THREE.Vector3().setComponent(a,1);
    const planes=!c.enabled?[]:c.side==='slab'?[new THREE.Plane(normal.clone(),-(position-half)),new THREE.Plane(normal.clone().negate(),position+half)]:[new THREE.Plane(normal.multiplyScalar(c.side==='negative'?-1:1),position*(c.side==='negative'?1:-1))];
    this._clipPlanes=planes;
    this._content?.traverse(object=>{if(object.userData.labelId!=null || object.isInstancedMesh){object.material.clippingPlanes=planes; object.material.needsUpdate=true;}});
    if (this._scalarMesh) {
      const u=this._scalarMesh.material.uniforms;
      u.clipAxis.value=c.enabled?a:-1; u.clipPosition.value=position;
      u.clipSide.value=c.side==='slab'?0:c.side==='negative'?-1:1; u.clipHalf.value=half;
    }
    this._requestRender();
  }

  _selectSurface(event) {
    if (!this._volume || !this._content) return;
    const r=this.renderer.domElement.getBoundingClientRect();
    const ray=new THREE.Raycaster(); ray.setFromCamera(new THREE.Vector2((event.clientX-r.left)/r.width*2-1,-(event.clientY-r.top)/r.height*2+1),this.camera);
    const hit=ray.intersectObjects(this._surfaces.filter(s=>s.visible),false).find(hit=>!this._clipPlanes?.some(p=>p.distanceToPoint(hit.point)<0));
    if (!hit) return;
    const v=this._volume, worldXYZnm=hit.point.toArray().map((n,i)=>n/v.scale+v.center[i]);
    const voxelXYZ=worldXYZnm.map((n,i)=>(n-v.origin[i])/v.voxelSize[i]);
    this.container.dispatchEvent(new CustomEvent('viewer3dselect',{bubbles:true,detail:{label_id:hit.object.userData.labelId,worldXYZnm,voxelXYZ}}));
  }

  setCameraMode(mode) {
    if (!['perspective','orthographic'].includes(mode) || (this.camera.isOrthographicCamera ? 'orthographic':'perspective') === mode) return;
    const old=this.camera,aspect=old.aspect || this._aspect || 1;
    const distance=old.position.distanceTo(this.controls.target);
    if (mode==='orthographic') {
      this._orthoHeight=2*distance*Math.tan(THREE.MathUtils.degToRad(old.fov)/2);
      this.camera=new THREE.OrthographicCamera(-this._orthoHeight*aspect/2,this._orthoHeight*aspect/2,this._orthoHeight/2,-this._orthoHeight/2,old.near,old.far);
    } else {
      this.camera=new THREE.PerspectiveCamera(38,aspect,old.near,old.far);
      const targetDistance=this._orthoHeight/old.zoom/2/Math.tan(THREE.MathUtils.degToRad(38)/2);
      old.position.copy(this.controls.target).add(old.getWorldDirection(new THREE.Vector3()).multiplyScalar(-targetDistance));
    }
    this.camera.position.copy(old.position);this.camera.quaternion.copy(old.quaternion);this.camera.up.copy(old.up);
    this.controls.object=this.camera;this.controls.update();this.resize();this._requestRender();
  }

  setView(name='iso') {
    if (!this._volume) return;
    const direction={iso:[1.5,-2,1.35],xy:[0,0,1],xz:[0,-1,0],yz:[1,0,0]}[name];
    if (!direction) return;
    this.camera.up.set(...(name==='xy'?[0,1,0]:[0,0,1]));
    // OrbitControls captures the up-axis on construction. Rebuild it when a
    // standard view changes that axis, preserving interaction configuration.
    this.controls.removeEventListener('change',this._onChange);
    this.controls.dispose();
    this.controls=new OrbitControls(this.camera,this.renderer.domElement);
    Object.assign(this.controls,{enableDamping:true,dampingFactor:.085,rotateSpeed:.75,zoomSpeed:.85,screenSpacePanning:true,zoomToCursor:true});
    this.controls.mouseButtons={LEFT:THREE.MOUSE.PAN,MIDDLE:THREE.MOUSE.ROTATE,RIGHT:THREE.MOUSE.PAN};
    this.controls.addEventListener('change',this._onChange);
    this._viewDirection=new THREE.Vector3(...direction).normalize();this.reset();
  }

  setWireframe(value) {
    this._wireframe = Boolean(value);
    for (const surface of this._surfaces) surface.material.wireframe = this._wireframe;
    this._requestRender();
  }

  reset() {
    if (this._disposed || !this._volume) return;
    const radius = Math.hypot(...this._volume.size) / 2;
    const verticalFov = THREE.MathUtils.degToRad(this.camera.fov || 38);
    const horizontalFov = 2 * Math.atan(Math.tan(verticalFov / 2) * (this._aspect || this.camera.aspect || 1));
    const distance = radius / Math.sin(Math.min(verticalFov, horizontalFov) / 2) * 1.3;
    const damping = this.controls.enableDamping;
    this.controls.enableDamping = false;
    this.controls.update();
    this.controls.target.set(0, 0, 0);
    this.camera.position.copy(this._viewDirection || new THREE.Vector3(1.5,-2,1.35).normalize()).multiplyScalar(distance);
    if(this.camera.isOrthographicCamera){this._orthoHeight=radius*2.5/Math.min(1,this._aspect||1);this.camera.zoom=1;this._updateProjection();}
    this.camera.near = Math.max(radius / 500, 0.00001);
    this.camera.far = Math.max(distance * 20, radius * 100);
    this.camera.updateProjectionMatrix();
    this.controls.minDistance = radius * 0.08;
    this.controls.maxDistance = Math.max(radius * 40, distance * 3);
    this.controls.update();
    this.controls.enableDamping = damping;
    this.controls.saveState();
    this._requestRender();
  }

  resize() {
    if (this._disposed) return;
    const bounds = this.container.getBoundingClientRect();
    const visible = bounds.width > 0 && bounds.height > 0;
    const width = Math.max(1, Math.floor(bounds.width));
    const height = Math.max(1, Math.floor(bounds.height));
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(width, height, false);
    this._aspect=width/height;
    this._updateProjection();
    this._hasVisibleSize = visible;
    this._requestRender();
  }

  _updateProjection() {
    const aspect=this._aspect||1;
    if(this.camera.isOrthographicCamera){
      this.camera.left=-this._orthoHeight*aspect/2; this.camera.right=this._orthoHeight*aspect/2;
      this.camera.top=this._orthoHeight/2;this.camera.bottom=-this._orthoHeight/2;
    }else this.camera.aspect=aspect;
    this.camera.updateProjectionMatrix();
  }

  _render() {
    if(this._scalarMesh) {
      const u=this._scalarMesh.material.uniforms;
      u.rayOrigin.value.copy(this.camera.position);
      this.camera.getWorldDirection(u.rayDirection.value);
      u.orthographic.value=Boolean(this.camera.isOrthographicCamera);
    }
    this.renderer.render(this.scene,this.camera);
    this._drawOrientation();
  }

  _drawOrientation() {
    if(!this._decorations.orientation)return;
    const ctx=this._triad.getContext('2d'); if(!ctx)return;
    ctx.clearRect(0,0,144,144);
    const inverse=this.camera.quaternion.clone().invert();
    const axes=['x','y','z'].map((axis,index)=>({axis,v:new THREE.Vector3().setComponent(index,1).applyQuaternion(inverse)})).sort((a,b)=>a.v.z-b.v.z);
    ctx.font='bold 20px system-ui';ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineWidth=3;
    for(const {axis,v} of axes){
      ctx.strokeStyle=AXIS_COLORS[axis];ctx.fillStyle=AXIS_COLORS[axis];
      ctx.globalAlpha=v.z<0?.6:1;
      ctx.beginPath();ctx.moveTo(72,76);ctx.lineTo(72+v.x*42,76-v.y*42);ctx.stroke();
      ctx.fillText(axis.toUpperCase(),72+v.x*56,76-v.y*56);
    }
    ctx.globalAlpha=1;
  }

  setRenderMode(mode) {
    if(!['surfaces','volume','mip','slices'].includes(mode))throw new Error('Unknown 3D render mode.');
    this._renderMode=mode;
    if(this._scalarMesh)this._scalarMesh.material.uniforms.mip.value=mode==='mip';
    this._applyVisibility();
  }

  setVolume(payload) {
    if(this._disposed)return;
    if(!this._volume)throw new Error('Load the project geometry before its scalar preview.');
    const shape=triple(payload.shapeZYX,null,true),spacing=triple(payload.spacingXYZ,null,true),origin=triple(payload.origin,[0,0,0]);
    if(shape.some(n=>!Number.isInteger(n)||n>192))throw new Error('Scalar preview dimensions exceed the 192-voxel limit.');
    if(payload.dtype && payload.dtype!=='uint8')throw new Error('The scalar preview must contain uint8 voxels.');
    const binary=atob(payload.data),expected=shape.reduce((a,b)=>a*b,1);
    if(binary.length!==expected)throw new Error('The scalar preview byte count does not match its dimensions.');
    const data=Uint8Array.from(binary,c=>c.charCodeAt(0));
    const texture=new THREE.Data3DTexture(data,shape[2],shape[1],shape[0]);
    texture.format=THREE.RedFormat;texture.type=THREE.UnsignedByteType;
    texture.minFilter=THREE.LinearFilter;texture.magFilter=THREE.LinearFilter;
    texture.unpackAlignment=1;texture.generateMipmaps=false;texture.needsUpdate=true;
    const v=this._volume;
    const min=origin.map((o,i)=>(o-spacing[i]/2-v.center[i])*v.scale);
    const size=spacing.map((s,i)=>s*shape[2-i]*v.scale);
    const max=min.map((n,i)=>n+size[i]);
    const material=new THREE.RawShaderMaterial({glslVersion:THREE.GLSL3,vertexShader:VOLUME_VERTEX,fragmentShader:VOLUME_FRAGMENT,
      side:THREE.BackSide,transparent:true,depthWrite:false,depthTest:true,toneMapped:false,
      uniforms:{scalarData:{value:texture},boxMin:{value:new THREE.Vector3(...min)},boxMax:{value:new THREE.Vector3(...max)},
        rayOrigin:{value:new THREE.Vector3()},rayDirection:{value:new THREE.Vector3()},orthographic:{value:false},
        contrastLow:{value:0},contrastHigh:{value:1},gammaValue:{value:1},density:{value:.35},mip:{value:this._renderMode==='mip'},
        clipAxis:{value:-1},clipPosition:{value:0},clipSide:{value:1},clipHalf:{value:0}}});
    const object=new THREE.Mesh(new THREE.BoxGeometry(...size),material);
    object.position.set(...min.map((n,i)=>n+size[i]/2));object.renderOrder=0;object.name='scalar-volume';
    this._clearScalar();this._scalarMesh=object;this._scalarPayload=payload;this.scene.add(object);
    this.setVolumeOptions(this._volumeOptions);this._applyClipping();this._applyVisibility();
  }

  setVolumeOptions(options={}) {
    Object.assign(this._volumeOptions,options);
    if(!this._scalarMesh)return;
    const p=this._scalarPayload,u=this._scalarMesh.material.uniforms,o=this._volumeOptions;
    const range=p.range||[p.min,p.max],lo=Number(range[0]),hi=Number(range[1]);
    const magnitude=Math.max(1,Math.abs(lo),Math.abs(hi));
    const scaledSpan=hi/magnitude-lo/magnitude;
    const normalized=value=>scaledSpan>0?(Number(value)/magnitude-lo/magnitude)/scaledSpan:(Number(value)<=lo?0:1);
    u.contrastLow.value=Number.isFinite(o.low)?normalized(o.low):0;
    u.contrastHigh.value=Number.isFinite(o.high)?normalized(o.high):1;
    if(u.contrastHigh.value<=u.contrastLow.value)u.contrastHigh.value=u.contrastLow.value+.00001;
    u.gammaValue.value=Math.max(.01,Number(o.gamma)||1);
    u.density.value=THREE.MathUtils.clamp(Number(o.opacity) || 0,0,1);
    this._requestRender();
  }

  _clearScalar() {
    if(!this._scalarMesh)return;
    this.scene.remove(this._scalarMesh);
    // Shader uniforms are not material properties visited by disposeObject.
    this._scalarMesh.material.uniforms.scalarData.value.dispose();
    this._scalarMesh.geometry.dispose();this._scalarMesh.material.dispose();
    this._scalarMesh=null;this._scalarPayload=null;
  }

  screenshot() {
    if (this._disposed) throw new Error('This 3D view has been disposed.');
    if (this._contextLost) throw new Error('The browser is restoring the 3D view. Try the screenshot again in a moment.');
    this.controls.update();
    this._render();
    if (!this._decorations.orientation) return this.renderer.domElement.toDataURL('image/png');
    const source=this.renderer.domElement, output=document.createElement('canvas');
    output.width=source.width;output.height=source.height;
    const ctx=output.getContext('2d'),ratio=this.renderer.getPixelRatio();
    ctx.drawImage(source,0,0);
    ctx.drawImage(this._triad,8*ratio,output.height-80*ratio,72*ratio,72*ratio);
    return output.toDataURL('image/png');
  }

  _requestRender() {
    if (this._disposed || this._contextLost || this._frameId !== null) return;
    this._frameId = requestAnimationFrame(() => {
      this._frameId = null;
      if (this._disposed || this._contextLost) return;
      // OrbitControls emits change while damping is active; idle views use no RAF loop.
      this.controls.update();
      this._render();
    });
  }

  _showMessage(message) {
    this._clearMessage();
    const element = document.createElement('div');
    element.className = 'volume-3d-message';
    element.setAttribute('role', 'status');
    element.style.cssText = 'position:absolute;inset:0;display:grid;place-content:center;padding:32px;text-align:center;color:#bdc7df;background:rgba(10,15,27,.92);font:14px/1.6 system-ui,sans-serif;z-index:5;';
    element.textContent = message;
    this.container.appendChild(element);
    this._message = element;
  }

  _clearMessage() {
    this._message?.remove();
    this._message = null;
  }

  dispose() {
    if (this._disposed) return;
    this._disposed = true;
    ++this._loadVersion;
    this._loadController?.abort();
    this._loadController = null;
    if (this._frameId !== null) cancelAnimationFrame(this._frameId);
    this._frameId = null;
    this._resizeObserver?.disconnect();
    window.removeEventListener('resize', this._onResize);
    this.controls.removeEventListener('change', this._onChange);
    this.controls.dispose();
    const canvas = this.renderer.domElement;
    canvas.removeEventListener('pointerdown',this._onPointerDown);
    canvas.removeEventListener('pointerup',this._onPointerUp);
    this._triad.remove();
    this._clearScalar();
    for(const controller of Object.values(this._sliceRequests)) controller.abort();
    this._sliceRequests={};
    canvas.removeEventListener('webglcontextlost', this._onContextLost);
    canvas.removeEventListener('webglcontextrestored', this._onContextRestored);
    disposeObject(this._content);
    this._content = null;
    this._surfaces = [];
    this._volume = null;
    this._planes = {};
    this._project = null;
    this._labelStyles.clear();
    this.scene.clear();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    canvas.remove();
    this._clearMessage();
  }
}
