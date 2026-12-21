/**
 * ZERO — Procedural Three.js 3D Mascot Engine
 *
 * Strictly follows the definitive visual specification:
 * - Horizontally elongated, soft ceramic/marshmallow pebble silhouette (custom BufferGeometry)
 * - Slight natural asymmetry, fuller lower-middle, gently flattened rounded bottom
 * - Warm ivory/pearl-white MeshPhysicalMaterial with subtle satin sheen & studio softbox PMREM
 * - Two large glossy deep-black eyes with recessed soft shading & crisp white upper catchlights
 * - Very small understated dark charcoal curved smile (TubeGeometry conformed to front surface)
 * - NO glowing blue core, NO robot parts, NO ears/arms/legs/eyebrows/antennas
 * - Smooth interpolated animation states: idle, listening, thinking, speaking, completed, error, paused
 * - Transparent WebGL canvas, DPI-aware, reduced render rate when paused/hidden
 * - Local WebSocket client (`ws://127.0.0.1:8771/ws/mascot`)
 */

import * as THREE from './vendor/three.module.min.js';

const STATE_NAMES = ['idle', 'listening', 'thinking', 'speaking', 'completed', 'error', 'paused'];

const MASCOT_WS_URL = 'ws://127.0.0.1:8771/ws/mascot';

// Eye socket centers in parametric front-surface direction space.
const EYE_OFFSET_X = 0.43;
const EYE_OFFSET_Y = 0.085;
const EYE_RADIUS = 0.195;

/**
 * Evaluate the organic pebble body position for unit sphere direction (nx, ny, nz).
 * Returns a soft, horizontally elongated marshmallow silhouette with subtle asymmetry
 * and gentle concave shading around the eyes.
 */
function sampleBodyPoint(nx, ny, nz, target) {
  // Base proportions: wider horizontally than tall (1.26 : 0.85 : 0.90)
  let rx = 1.26;
  let ry = 0.85;
  let rz = 0.90;

  // Softly inflated superellipsoid feel so sides are broad and gently rounded
  const sx = Math.sign(nx) * Math.pow(Math.abs(nx), 0.88);
  const sy = Math.sign(ny) * Math.pow(Math.abs(ny), 0.90);
  const sz = Math.sign(nz) * Math.pow(Math.abs(nz), 0.90);

  let x = sx * rx;
  let y = sy * ry;
  let z = sz * rz;

  // Slightly fuller through the lower-middle portion
  const lowerFullness = Math.exp(-Math.pow((ny + 0.24) / 0.56, 2));
  const horizExpand = 1.0 + 0.095 * lowerFullness;
  x *= horizExpand;
  z *= 1.0 + 0.065 * lowerFullness;

  // Gently domed upper surface, subtly tapering width near the very crown
  if (ny > 0) {
    const crown = Math.pow(ny, 1.55);
    x *= 1.0 - 0.055 * crown;
    y += 0.045 * Math.sin(ny * Math.PI * 0.5);
  }

  // Gently flatten the bottom edge while keeping soft rounded corners
  if (y < -0.58) {
    const over = (-0.58 - y);
    y = -0.58 - over * 0.36;
  }

  // Very subtle natural organic asymmetry (~1.2%) so it feels hand-sculpted
  x += 0.014 * Math.sin(ny * 2.3 + 0.7) + 0.008 * Math.cos(nz * 2.8);
  y += 0.011 * Math.sin(nx * 2.1 - 0.4) * (1.0 - ny * ny);
  z += 0.010 * Math.sin(nx * 1.9 + ny * 1.7 + 0.5);

  // Subtle recessed dimpling right around each eye on the front (+Z) face
  if (nz > 0.25) {
    for (const side of [-1, 1]) {
      const dx = x - side * EYE_OFFSET_X;
      const dy = y - EYE_OFFSET_Y;
      const d = Math.hypot(dx, dy);
      if (d < 0.36) {
        const w = Math.cos((d / 0.36) * Math.PI * 0.5);
        z -= 0.026 * w * w;
      }
    }
  }

  target.set(x, y, z);
  return target;
}

/**
 * Find the exact front-surface Z coordinate on the pebble body for a given (tx, ty).
 */
function findFrontSurface(tx, ty) {
  const tmp = new THREE.Vector3();
  let best = new THREE.Vector3(tx, ty, 0.8);
  let bestErr = Infinity;
  // Refine quickly via simple fixed-point projection onto the front hemisphere
  let gx = Math.max(-0.92, Math.min(0.92, tx / 1.32));
  let gy = Math.max(-0.88, Math.min(0.88, ty / 0.88));
  for (let i = 0; i < 10; i++) {
    const gz = Math.sqrt(Math.max(0.05, 1.0 - gx * gx - gy * gy));
    sampleBodyPoint(gx, gy, gz, tmp);
    const ex = tx - tmp.x;
    const ey = ty - tmp.y;
    const err = Math.hypot(ex, ey);
    if (err < bestErr) {
      bestErr = err;
      best.copy(tmp);
    }
    gx = Math.max(-0.95, Math.min(0.95, gx + ex * 0.52));
    gy = Math.max(-0.92, Math.min(0.92, gy + ey * 0.65));
  }
  return best;
}

/**
 * Estimate outward surface normal at (tx, ty) on the front face via central differences.
 */
function findFrontNormal(tx, ty) {
  const e = 0.018;
  const px = findFrontSurface(tx + e, ty);
  const mx = findFrontSurface(tx - e, ty);
  const py = findFrontSurface(tx, ty + e);
  const my = findFrontSurface(tx, ty - e);
  const dx = px.sub(mx);
  const dy = py.sub(my);
  return dx.cross(dy).normalize();
}

/**
 * Build custom high-resolution organic pebble BufferGeometry with smooth normals.
 */
function buildBodyGeometry(segU = 96, segV = 64) {
  const vertCount = (segU + 1) * (segV + 1);
  const positions = new Float32Array(vertCount * 3);
  const uvs = new Float32Array(vertCount * 2);
  const indices = [];
  const tmp = new THREE.Vector3();

  let ptr = 0;
  let uvPtr = 0;
  for (let v = 0; v <= segV; v++) {
    const phi = (v / segV) * Math.PI;
    const sinP = Math.sin(phi);
    const cosP = Math.cos(phi);
    for (let u = 0; u <= segU; u++) {
      const theta = (u / segU) * Math.PI * 2;
      const nx = sinP * Math.sin(theta);
      const ny = cosP;
      const nz = sinP * Math.cos(theta);
      sampleBodyPoint(nx, ny, nz, tmp);
      positions[ptr++] = tmp.x;
      positions[ptr++] = tmp.y;
      positions[ptr++] = tmp.z;
      uvs[uvPtr++] = u / segU;
      uvs[uvPtr++] = 1.0 - v / segV;
    }
  }

  for (let v = 0; v < segV; v++) {
    for (let u = 0; u < segU; u++) {
      const a = v * (segU + 1) + u;
      const b = a + segU + 1;
      const c = b + 1;
      const d = a + 1;
      if (v !== 0) indices.push(a, b, d);
      if (v !== segV - 1) indices.push(b, c, d);
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geo.setAttribute('uv', new THREE.BufferAttribute(uvs, 2));
  geo.setIndex(indices);
  geo.computeVertexNormals();
  return geo;
}

/**
 * Create a soft radial alpha texture (used for eye recessed shading & floating contact shadow).
 */
function createRadialTexture(innerRgba, outerRgba, size = 128) {
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(size / 2, size / 2, size * 0.08, size / 2, size / 2, size * 0.5);
  g.addColorStop(0.0, innerRgba);
  g.addColorStop(0.55, innerRgba.replace(/[\d.]+\)$/, (m) => `${parseFloat(m) * 0.45})`));
  g.addColorStop(1.0, outerRgba);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/**
 * Procedural studio softbox PMREM environment for realistic ceramic satin sheen & glossy eyes.
 * Zero external HDR downloads required.
 */
function createStudioEnvironment(renderer) {
  const pmrem = new THREE.PMREMGenerator(renderer);
  const envScene = new THREE.Scene();
  envScene.background = new THREE.Color('#EAE4DA');

  const panelGeo = new THREE.PlaneGeometry(8, 5);
  const keyPanel = new THREE.Mesh(
    panelGeo,
    new THREE.MeshBasicMaterial({ color: new THREE.Color('#FFFDF8').multiplyScalar(1.9), side: THREE.DoubleSide })
  );
  keyPanel.position.set(-4.5, 4.8, 5.5);
  keyPanel.lookAt(0, 0, 0);
  envScene.add(keyPanel);

  const fillPanel = new THREE.Mesh(
    new THREE.PlaneGeometry(9, 6),
    new THREE.MeshBasicMaterial({ color: new THREE.Color('#F3EFE9').multiplyScalar(1.05), side: THREE.DoubleSide })
  );
  fillPanel.position.set(5.2, 2.0, 4.0);
  fillPanel.lookAt(0, 0, 0);
  envScene.add(fillPanel);

  const rimPanel = new THREE.Mesh(
    new THREE.PlaneGeometry(10, 4),
    new THREE.MeshBasicMaterial({ color: new THREE.Color('#FFFFFF').multiplyScalar(1.5), side: THREE.DoubleSide })
  );
  rimPanel.position.set(0.8, 4.5, -6.0);
  rimPanel.lookAt(0, 0, 0);
  envScene.add(rimPanel);

  const floorBounce = new THREE.Mesh(
    new THREE.PlaneGeometry(14, 14),
    new THREE.MeshBasicMaterial({ color: new THREE.Color('#CFC9BF'), side: THREE.DoubleSide })
  );
  floorBounce.position.set(0, -4.5, 0);
  floorBounce.rotation.x = -Math.PI / 2;
  envScene.add(floorBounce);

  const rt = pmrem.fromScene(envScene, 0.045);
  pmrem.dispose();
  return rt.texture;
}

/**
 * Build delicate charcoal curved smile TubeGeometry conformed to ZERO's front surface.
 */
function buildSmileGeometry(curveDepth = -0.042, width = 0.145, thickness = 0.0145) {
  const pts = [];
  const steps = 16;
  for (let i = 0; i <= steps; i++) {
    const t = (i / steps) * 2 - 1; // -1 .. +1
    const lx = t * width;
    const ly = -0.175 + curveDepth * (1.0 - t * t);
    const surf = findFrontSurface(lx, ly);
    const norm = findFrontNormal(lx, ly);
    pts.push(surf.clone().addScaledVector(norm, 0.011));
  }
  const curve = new THREE.CatmullRomCurve3(pts);
  return new THREE.TubeGeometry(curve, 24, thickness, 12, false);
}

export class ZeroMascot {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.state = 'idle';
    this.micLevel = 0;
    this.speakerLevel = 0;
    this.smoothMic = 0;
    this.smoothSpeaker = 0;
    this.stateTime = 0;
    this.elapsed = 0;
    this._raf = 0;
    this._lastTs = 0;
    this._lastRenderTs = 0;
    this._disposed = false;

    // Blink & gaze state
    this._nextBlink = 2.4 + Math.random() * 2.6;
    this._blinkTimer = -1;
    this._gazeTarget = { x: 0, y: 0 };
    this._gaze = { x: 0, y: 0 };
    this._nextGaze = 1.8 + Math.random() * 2.4;

    // Smoothed animation params
    this._params = {
      floatAmp: 0.055,
      floatSpeed: 1.55,
      liftY: 0,
      tiltX: 0,
      tiltY: 0,
      tiltZ: 0,
      scaleX: 1,
      scaleY: 1,
      scaleZ: 1,
      eyeOpen: 1,
      eyeScale: 1,
      eyeLookX: 0,
      eyeLookY: 0,
      smileCurve: 1, // >0 happy, <0 slightly concerned
      smileWidth: 1,
    };

    this._initScene();
    this.resize();
    if (options.connectWs !== false) {
      this._connectWebSocket(options.wsUrl || MASCOT_WS_URL);
    }

    this._onResize = () => this.resize();
    window.addEventListener('resize', this._onResize);
    this._onVis = () => {
      if (!document.hidden && !this._raf && !this._disposed) {
        this._lastTs = performance.now();
        this._raf = requestAnimationFrame((t) => this._tick(t));
      }
    };
    document.addEventListener('visibilitychange', this._onVis);

    this._lastTs = performance.now();
    this._raf = requestAnimationFrame((t) => this._tick(t));
  }

  _initScene() {
    this.renderer = new THREE.WebGLRenderer({
      canvas: this.canvas,
      alpha: true,
      antialias: true,
      powerPreference: 'low-power',
      premultipliedAlpha: true,
    });
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.04;
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;

    this.scene = new THREE.Scene();
    this.scene.environment = createStudioEnvironment(this.renderer);

    this.camera = new THREE.PerspectiveCamera(28, 1, 0.1, 30);
    this.camera.position.set(0, 0.10, 5.45);
    this.camera.lookAt(0, -0.02, 0);

    // Warm, calm studio lighting (zero neon, zero blue glow)
    const hemi = new THREE.HemisphereLight('#FFFDF9', '#CFC9BF', 0.92);
    this.scene.add(hemi);

    const key = new THREE.DirectionalLight('#FFF7EA', 1.45);
    key.position.set(-2.8, 3.8, 4.4);
    this.scene.add(key);

    const fill = new THREE.DirectionalLight('#F2ECE3', 0.52);
    fill.position.set(3.4, 1.2, 3.5);
    this.scene.add(fill);

    const rim = new THREE.DirectionalLight('#FFFFFF', 0.62);
    rim.position.set(0.5, 2.4, -4.2);
    this.scene.add(rim);

    // Soft floating shadow beneath ZERO
    const shadowTex = createRadialTexture('rgba(38, 35, 32, 0.22)', 'rgba(38, 35, 32, 0.0)', 128);
    this.shadowMesh = new THREE.Mesh(
      new THREE.PlaneGeometry(2.55, 1.15),
      new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false, opacity: 0.72 })
    );
    this.shadowMesh.position.set(0, -0.98, -0.1);
    this.shadowMesh.rotation.x = -Math.PI / 2;
    this.scene.add(this.shadowMesh);

    // Root mascot group
    this.root = new THREE.Group();
    this.scene.add(this.root);

    // Organic warm pearl-white ceramic body
    const bodyGeo = buildBodyGeometry(96, 64);
    this.bodyMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color('#F5F0E8'),
      roughness: 0.30,
      metalness: 0.0,
      sheen: 0.38,
      sheenRoughness: 0.52,
      sheenColor: new THREE.Color('#FFF9EF'),
      clearcoat: 0.16,
      clearcoatRoughness: 0.38,
      emissive: new THREE.Color('#EDE0CE'),
      emissiveIntensity: 0.055,
      envMapIntensity: 0.85,
    });
    this.bodyMesh = new THREE.Mesh(bodyGeo, this.bodyMat);
    this.root.add(this.bodyMesh);

    // Separate glossy eyes + subtle recessed shading halos + crisp white reflections
    const haloTex = createRadialTexture('rgba(28, 25, 24, 0.20)', 'rgba(28, 25, 24, 0.0)', 96);
    const eyeGeo = new THREE.SphereGeometry(EYE_RADIUS, 40, 32);
    const eyeMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color('#070709'),
      roughness: 0.04,
      metalness: 0.05,
      clearcoat: 1.0,
      clearcoatRoughness: 0.02,
      envMapIntensity: 1.35,
    });
    const hlMat = new THREE.MeshBasicMaterial({ color: '#FFFFFF', transparent: true, opacity: 0.96 });
    const hlSubMat = new THREE.MeshBasicMaterial({ color: '#FFFFFF', transparent: true, opacity: 0.55 });

    this.eyes = [];
    for (const side of [-1, 1]) {
      const tx = side * EYE_OFFSET_X;
      const ty = EYE_OFFSET_Y;
      const surf = findFrontSurface(tx, ty);
      const norm = findFrontNormal(tx, ty);

      // Soft recessed halo flush on body surface
      const halo = new THREE.Mesh(
        new THREE.PlaneGeometry(EYE_RADIUS * 2.95, EYE_RADIUS * 2.95),
        new THREE.MeshBasicMaterial({ map: haloTex, transparent: true, depthWrite: false })
      );
      halo.position.copy(surf).addScaledVector(norm, 0.008);
      halo.lookAt(halo.position.clone().add(norm));
      this.root.add(halo);

      // Eye group aligned to local surface normal
      const eyeGroup = new THREE.Group();
      eyeGroup.position.copy(surf).addScaledVector(norm, -0.026);
      eyeGroup.lookAt(eyeGroup.position.clone().add(norm));

      const eyeball = new THREE.Mesh(eyeGeo, eyeMat);
      eyeball.scale.set(1.0, 1.03, 0.58);
      eyeGroup.add(eyeball);

      // Primary upper-left glossy reflection
      const hlMain = new THREE.Mesh(new THREE.SphereGeometry(0.046, 16, 14), hlMat);
      hlMain.scale.set(0.88, 1.08, 0.35);
      hlMain.position.set(-0.058, 0.068, 0.104);
      hlMain.rotation.z = -0.35;
      eyeGroup.add(hlMain);

      // Secondary tiny lower-right pinpoint reflection
      const hlSub = new THREE.Mesh(new THREE.SphereGeometry(0.019, 12, 10), hlSubMat);
      hlSub.scale.set(1, 1, 0.35);
      hlSub.position.set(0.056, -0.062, 0.106);
      eyeGroup.add(hlSub);

      this.root.add(eyeGroup);
      this.eyes.push({ group: eyeGroup, basePos: eyeGroup.position.clone(), normal: norm.clone(), side });
    }

    // Small, delicate dark charcoal smile conformed to body surface
    this.smileMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color('#242227'),
      roughness: 0.42,
      metalness: 0.0,
    });
    this.smileHappyGeo = buildSmileGeometry(-0.044, 0.135, 0.0145);
    this.smileMesh = new THREE.Mesh(this.smileHappyGeo, this.smileMat);
    this.smilePivot = new THREE.Group();
    const smileAnchor = findFrontSurface(0, -0.175);
    this.smilePivot.position.copy(smileAnchor);
    this.smileMesh.position.copy(smileAnchor).negate();
    this.smilePivot.add(this.smileMesh);
    this.root.add(this.smilePivot);
  }

  resize() {
    const w = Math.max(1, this.canvas.clientWidth || window.innerWidth || 240);
    const h = Math.max(1, this.canvas.clientHeight || window.innerHeight || 200);
    const dpr = Math.min(2.0, window.devicePixelRatio || 1);
    this.renderer.setPixelRatio(dpr);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  setState(state, opts = {}) {
    const s = STATE_NAMES.includes(state) ? state : 'idle';
    if (s !== this.state) {
      this.state = s;
      this.stateTime = 0;
    }
    if (typeof opts.level === 'number') {
      this.micLevel = Math.max(0, Math.min(1, opts.level));
    }
    if (typeof opts.speakerLevel === 'number') {
      this.speakerLevel = Math.max(0, Math.min(1, opts.speakerLevel));
    }
  }

  _connectWebSocket(url) {
    let retryMs = 1000;
    const connect = () => {
      if (this._disposed) return;
      try {
        const ws = new WebSocket(url);
        this._ws = ws;
        ws.onopen = () => {
          retryMs = 1000;
        };
        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(ev.data);
            this.setState(msg.state || 'idle', {
              level: Number(msg.level || 0),
              speakerLevel: Number(msg.speaker_level || 0),
            });
          } catch {}
        };
        ws.onclose = () => {
          if (!this._disposed) {
            setTimeout(connect, retryMs);
            retryMs = Math.min(6000, retryMs * 1.5);
          }
        };
        ws.onerror = () => ws.close();
      } catch {
        setTimeout(connect, retryMs);
      }
    };
    connect();
  }

  _targetsForState() {
    const s = this.state;
    const t = this.stateTime;
    const m = this.smoothMic;
    const sp = this.smoothSpeaker;
    const base = {
      floatAmp: 0.052,
      floatSpeed: 1.5,
      liftY: 0,
      tiltX: 0,
      tiltY: 0,
      tiltZ: 0,
      scaleX: 1,
      scaleY: 1,
      scaleZ: 1,
      eyeOpen: 1,
      eyeScale: 1,
      eyeLookX: this._gaze.x,
      eyeLookY: this._gaze.y,
      smileCurve: 1.0,
      smileWidth: 1.0,
    };

    if (s === 'listening') {
      base.floatAmp = 0.04;
      base.liftY = 0.06 + m * 0.045;
      base.tiltX = -0.055;
      base.scaleX = 1.0 + m * 0.03;
      base.scaleY = 1.02 + m * 0.04;
      base.scaleZ = 1.01 + m * 0.03;
      base.eyeOpen = 1.08;
      base.eyeScale = 1.05 + m * 0.04;
      base.eyeLookX = 0;
      base.eyeLookY = 0.015;
      base.smileCurve = 0.9;
      base.smileWidth = 0.92;
    } else if (s === 'thinking') {
      base.floatAmp = 0.028;
      base.floatSpeed = 1.05;
      base.tiltX = -0.085;
      base.tiltY = 0.095 * Math.sin(this.elapsed * 0.85);
      base.tiltZ = 0.035;
      base.scaleX = 1.015;
      base.scaleY = 0.975;
      base.scaleZ = 1.01;
      base.eyeLookX = 0.05 * Math.sin(this.elapsed * 0.9);
      base.eyeLookY = 0.068;
      base.eyeOpen = 0.92;
      base.smileCurve = 0.45;
      base.smileWidth = 0.72;
    } else if (s === 'speaking') {
      const pulse = Math.max(sp, 0.25 * Math.abs(Math.sin(this.elapsed * 6.4)));
      base.floatAmp = 0.048;
      base.liftY = pulse * 0.035;
      base.scaleX = 1.0 + pulse * 0.028;
      base.scaleY = 1.0 - pulse * 0.018;
      base.scaleZ = 1.0 + pulse * 0.02;
      base.eyeOpen = 1.03;
      base.smileCurve = 0.85 + pulse * 0.55;
      base.smileWidth = 0.96 + pulse * 0.16;
    } else if (s === 'completed') {
      const bounce = t < 0.75 ? Math.sin((t / 0.75) * Math.PI) * 0.18 * (1 - t * 0.55) : 0;
      base.liftY = bounce;
      base.scaleY = 1.0 + bounce * 0.26;
      base.scaleX = 1.0 - bounce * 0.12;
      base.eyeOpen = t < 1.1 ? 0.80 : 1.0; // subtle happy squint
      base.smileCurve = 1.45;
      base.smileWidth = 1.18;
    } else if (s === 'error') {
      base.floatAmp = 0.018;
      base.liftY = -0.055;
      base.tiltX = 0.08;
      base.tiltZ = -0.03;
      base.eyeOpen = 0.82;
      base.eyeLookY = -0.042;
      base.smileCurve = -0.55; // understated concerned expression
      base.smileWidth = 0.78;
    } else if (s === 'paused') {
      base.floatAmp = 0.014;
      base.floatSpeed = 0.8;
      base.eyeOpen = 0.42; // relaxed half-lidded eyes
      base.eyeLookY = -0.02;
      base.smileCurve = 0.5;
      base.smileWidth = 0.85;
    }
    return base;
  }

  _tick(ts) {
    if (this._disposed) return;
    this._raf = requestAnimationFrame((t) => this._tick(t));
    if (document.hidden) return;

    // Efficient throttling when paused (~12 fps)
    const minInterval = this.state === 'paused' ? 80 : 15;
    if (ts - this._lastRenderTs < minInterval) return;

    const dt = Math.min(0.06, Math.max(0.004, (ts - this._lastTs) / 1000));
    this._lastTs = ts;
    this._lastRenderTs = ts;
    this.elapsed += dt;
    this.stateTime += dt;

    this.smoothMic += (this.micLevel - this.smoothMic) * Math.min(1, dt * 14);
    this.smoothSpeaker += (this.speakerLevel - this.smoothSpeaker) * Math.min(1, dt * 16);

    // Occasional natural eye gaze saccades in idle
    this._nextGaze -= dt;
    if (this._nextGaze <= 0) {
      if (this.state === 'idle') {
        this._gazeTarget = { x: (Math.random() - 0.5) * 0.07, y: (Math.random() - 0.5) * 0.045 };
      } else {
        this._gazeTarget = { x: 0, y: 0 };
      }
      this._nextGaze = 2.0 + Math.random() * 3.0;
    }
    this._gaze.x += (this._gazeTarget.x - this._gaze.x) * Math.min(1, dt * 4.5);
    this._gaze.y += (this._gazeTarget.y - this._gaze.y) * Math.min(1, dt * 4.5);

    // Natural blinking
    this._nextBlink -= dt;
    if (this._nextBlink <= 0 && this._blinkTimer < 0 && this.state !== 'paused') {
      this._blinkTimer = 0;
      this._nextBlink = 2.6 + Math.random() * 3.6;
    }
    let blinkMult = 1.0;
    if (this._blinkTimer >= 0) {
      this._blinkTimer += dt;
      const dur = 0.17;
      if (this._blinkTimer >= dur) {
        this._blinkTimer = -1;
      } else {
        const p = this._blinkTimer / dur;
        blinkMult = Math.max(0.06, Math.abs(Math.cos(p * Math.PI)));
      }
    }

    // Smoothly interpolate all pose & facial parameters
    const tgt = this._targetsForState();
    const lerpK = Math.min(1, dt * 8.5);
    for (const k of Object.keys(this._params)) {
      this._params[k] += (tgt[k] - this._params[k]) * lerpK;
    }

    const p = this._params;
    const floatY = Math.sin(this.elapsed * p.floatSpeed) * p.floatAmp;
    const breath = 1.0 + Math.sin(this.elapsed * 1.45) * 0.015;

    this.root.position.set(0, floatY + p.liftY, 0);
    this.root.rotation.set(p.tiltX, p.tiltY + Math.sin(this.elapsed * 0.55) * 0.032, p.tiltZ);
    this.root.scale.set(p.scaleX * breath, p.scaleY / Math.sqrt(breath), p.scaleZ * breath);

    // Grounded soft shadow softens gently as ZERO rises
    const liftRatio = Math.max(0.75, Math.min(1.15, 1.0 - (floatY + p.liftY) * 0.85));
    this.shadowMesh.scale.set(liftRatio, liftRatio, 1);
    this.shadowMesh.material.opacity = 0.62 * liftRatio;

    // Independent eye positioning, scale & blink
    const eyeYScale = Math.max(0.06, p.eyeOpen * blinkMult);
    for (const eye of this.eyes) {
      eye.group.position.set(
        eye.basePos.x + p.eyeLookX * 0.85,
        eye.basePos.y + p.eyeLookY * 0.85,
        eye.basePos.z
      );
      eye.group.scale.set(p.eyeScale, p.eyeScale * eyeYScale, 1.0);
    }

    // Delicate smile expression interpolation (flip curvature smoothly for concern)
    const curveVal = p.smileCurve;
    this.smilePivot.scale.set(
      p.smileWidth,
      Math.sign(curveVal || 1) * Math.max(0.28, Math.abs(curveVal)),
      1.0
    );

    this.renderer.render(this.scene, this.camera);
  }

  dispose() {
    this._disposed = true;
    cancelAnimationFrame(this._raf);
    window.removeEventListener('resize', this._onResize);
    document.removeEventListener('visibilitychange', this._onVis);
    if (this._ws) this._ws.close();
    this.renderer.dispose();
  }
}
