// 3D assembly scene for the guide page (Three.js, loaded from a CDN via the
// import map in assembly_guide.html).
//
// Every part is modelled procedurally (no downloaded models) and laid out in
// centimetres. Printed details such as PCB traces, silkscreen and labels are
// drawn into canvas textures. Each guide step has an animation
// `apply(t, phase)`: t runs 0 → 1 while the step is active, and steps before /
// after the current one are drawn at t = 0 / t = 1, so the build visibly
// comes together as the user moves through the guide.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const data = JSON.parse(document.getElementById('guide-data').textContent);
const build = data.build;
const steps = data.steps;
const stage = document.querySelector('.guide-stage');
const canvas = document.getElementById('scene');
const labelEl = document.getElementById('scene-label');
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const ANIM_SECONDS = 3.6;
const HOLD_SECONDS = 1.4;

// ---------------------------------------------------------------- helpers

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const ease = (v) => (v < 0.5 ? 4 * v * v * v : 1 - Math.pow(-2 * v + 2, 3) / 2);
const seg = (t, a, b) => ease(clamp01((t - a) / (b - a)));
const lerp = (a, b, p) => a + (b - a) * p;

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

const SOCKET_LABEL = { am5: 'AM5', am4: 'AM4', lga1700: 'LGA 1700', lga1851: 'LGA 1851' }[build.socket] || 'CPU';
const BOARD_LABEL = { atx: 'ATX', matx: 'MICRO-ATX', itx: 'MINI-ITX' }[build.board] || 'ATX';
const MEM_TYPE = build.socket === 'am4' ? 'DDR4' : 'DDR5';
const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

const mat = (color, opts = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.7, metalness: 0.1, ...opts });

// Deterministic pseudo-random numbers, so procedural textures look the same on every load.
function rng(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function canvasTexture(w, h, draw, repeat) {
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  draw(c.getContext('2d'), w, h);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  if (repeat) {
    tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
    tex.repeat.set(...repeat);
  }
  return tex;
}

// Draw text, shrinking the font until it fits `maxW`.
function fitText(ctx, text, x, y, maxW, size, weight = 600) {
  let s = size;
  do {
    ctx.font = `${weight} ${s}px ${FONT}`;
    s -= 1;
  } while (ctx.measureText(text).width > maxW && s > 6);
  ctx.fillText(text, x, y);
}

// ---------------------------------------------------------------- materials

// Woven sleeve texture for cables and AIO tubes (u runs along the cable).
const braidTex = canvasTexture(64, 64, (ctx, w, h) => {
  ctx.fillStyle = '#1c1d20';
  ctx.fillRect(0, 0, w, h);
  ctx.lineWidth = 5;
  for (let i = -w; i < w * 2; i += 10) {
    ctx.strokeStyle = 'rgba(255,255,255,0.10)';
    ctx.beginPath(); ctx.moveTo(i, 0); ctx.lineTo(i + h, h); ctx.stroke();
    ctx.strokeStyle = 'rgba(0,0,0,0.35)';
    ctx.beginPath(); ctx.moveTo(i + h, 0); ctx.lineTo(i, h); ctx.stroke();
  }
}, [60, 2]);

const brushedTex = canvasTexture(256, 256, (ctx, w, h) => {
  ctx.fillStyle = '#c9ccd1';
  ctx.fillRect(0, 0, w, h);
  const r = rng(3);
  for (let i = 0; i < 400; i++) {
    ctx.strokeStyle = `rgba(${r() > 0.5 ? '255,255,255' : '90,95,100'},${0.05 + r() * 0.08})`;
    ctx.beginPath();
    const y = r() * h;
    ctx.moveTo(0, y);
    ctx.lineTo(w, y + (r() - 0.5) * 2);
    ctx.stroke();
  }
});

const M = {
  pcb: mat(0x1b2320, { roughness: 0.75 }),
  pcbGreen: mat(0x1f4a33, { roughness: 0.6 }),
  dark: mat(0x1d1e22, { roughness: 0.55 }),
  plastic: mat(0x2a2c31, { roughness: 0.5 }),
  slot: mat(0x3a3c42, { roughness: 0.45 }),
  slotAlt: mat(0x8b9097, { roughness: 0.45 }),
  choke: mat(0x55585e, { roughness: 0.5, metalness: 0.4 }),
  metal: mat(0xc4c8ce, { roughness: 0.28, metalness: 0.9 }),
  brushed: mat(0xffffff, { map: brushedTex, roughness: 0.32, metalness: 0.85 }),
  aluminium: mat(0xa9aeb5, { roughness: 0.35, metalness: 0.85 }),
  heatsink: mat(0x50555d, { roughness: 0.38, metalness: 0.8 }),
  gunmetal: mat(0x2d3036, { roughness: 0.35, metalness: 0.75 }),
  nickel: mat(0xd8dadc, { roughness: 0.18, metalness: 1 }),
  gold: mat(0xd4af37, { roughness: 0.28, metalness: 1 }),
  copper: mat(0xc27b47, { roughness: 0.3, metalness: 1 }),
  brass: mat(0xc9a55c, { roughness: 0.35, metalness: 0.9 }),
  socketAm4: mat(0xe3dfd3, { roughness: 0.7 }),
  paste: mat(0xb8bcc2, { roughness: 0.35, metalness: 0.3 }),
  caseMetal: mat(0x3a3d43, { roughness: 0.45, metalness: 0.6 }),
  tray: mat(0x34373c, { roughness: 0.55, metalness: 0.5 }),
  rubber: mat(0x121315, { roughness: 0.95 }),
  box: mat(0x26272b, { roughness: 0.85 }),
  fan: mat(0x17181b, { roughness: 0.55 }),
  blade: mat(0x2b2d32, { roughness: 0.4, side: THREE.DoubleSide }),
  cable: mat(0xffffff, { map: braidTex, roughness: 0.75 }),
  glass: new THREE.MeshPhysicalMaterial({ color: 0x9fb0b8, transparent: true, opacity: 0.16, roughness: 0.02, metalness: 0, depthWrite: false }),
  accent: mat(0x4fae7f, { roughness: 0.35, emissive: 0x000000 }),
  led: mat(0x4fae7f, { emissive: 0x000000, roughness: 0.3 }),
};
const outlineMat = new THREE.LineBasicMaterial({ color: 0x4fae7f, transparent: true, opacity: 0.9, depthTest: true });

// ---------------------------------------------------------------- geometry helpers

function shade(mesh) {
  mesh.castShadow = mesh.receiveShadow = !mesh.material.transparent;
  return mesh;
}

function box(w, h, d, material, x = 0, y = 0, z = 0, parent) {
  const mesh = shade(new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material));
  mesh.position.set(x, y, z);
  if (parent) parent.add(mesh);
  return mesh;
}

// Box with rounded edges. Its outline uses the plain box so it stays crisp.
function rbox(w, h, d, material, radius, x = 0, y = 0, z = 0, parent) {
  const r = Math.max(0.001, Math.min(radius, w / 2 - 0.001, h / 2 - 0.001, d / 2 - 0.001));
  const mesh = shade(new THREE.Mesh(new RoundedBoxGeometry(w, h, d, 3, r), material));
  mesh.position.set(x, y, z);
  mesh.userData.outlineGeo = new THREE.BoxGeometry(w, h, d);
  if (parent) parent.add(mesh);
  return mesh;
}

// Cylinder whose axis runs along 'x', 'y' or 'z'.
function cyl(r, len, material, axis = 'z', parent, segments = 28) {
  const mesh = shade(new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, segments), material));
  if (axis === 'z') mesh.rotation.x = Math.PI / 2;
  if (axis === 'x') mesh.rotation.z = Math.PI / 2;
  if (parent) parent.add(mesh);
  return mesh;
}

function group(parent, x = 0, y = 0, z = 0) {
  const g = new THREE.Group();
  g.position.set(x, y, z);
  if (parent) parent.add(g);
  return g;
}

function roundedRectShape(w, h, r, cx = 0, cy = 0) {
  const s = new THREE.Shape();
  const x = cx - w / 2;
  const y = cy - h / 2;
  s.moveTo(x + r, y);
  s.lineTo(x + w - r, y);
  s.quadraticCurveTo(x + w, y, x + w, y + r);
  s.lineTo(x + w, y + h - r);
  s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  s.lineTo(x + r, y + h);
  s.quadraticCurveTo(x, y + h, x, y + h - r);
  s.lineTo(x, y + r);
  s.quadraticCurveTo(x, y, x + r, y);
  return s;
}

// A flat printed surface (label, silkscreen, mesh grille). The plane faces
// `normal`, with the texture's x axis along `right`.
function decal(w, h, map, parent, { normal = [0, 0, 1], right = [1, 0, 0], at = [0, 0, 0], transparent = true, roughness = 0.6, metalness = 0 } = {}) {
  const material = new THREE.MeshStandardMaterial({
    map, transparent, roughness, metalness,
    polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
  });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), material);
  const n = new THREE.Vector3(...normal);
  const r = new THREE.Vector3(...right);
  mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(r, new THREE.Vector3().crossVectors(n, r), n));
  mesh.position.set(...at);
  mesh.receiveShadow = true;
  mesh.userData.noOutline = true;
  if (parent) parent.add(mesh);
  return mesh;
}

// A label texture: dark (or light) card with a title and optional subtitle.
function labelTexture(w, h, title, subtitle, { bg = '#202227', fg = '#e9ebee', sub = '#9aa1aa', stripe = true } = {}) {
  return canvasTexture(w, h, (ctx) => {
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);
    if (stripe) {
      ctx.fillStyle = cssVar('--accent', '#4fae7f');
      ctx.globalAlpha = 0.85;
      ctx.beginPath();
      ctx.moveTo(w * 0.78, 0); ctx.lineTo(w * 0.84, 0); ctx.lineTo(w * 0.74, h); ctx.lineTo(w * 0.68, h);
      ctx.fill();
      ctx.globalAlpha = 1;
    }
    ctx.fillStyle = fg;
    ctx.textBaseline = 'middle';
    fitText(ctx, title.toUpperCase(), h * 0.18, subtitle ? h * 0.4 : h * 0.5, w * 0.6, Math.round(h * 0.34), 700);
    if (subtitle) {
      ctx.fillStyle = sub;
      fitText(ctx, subtitle.toUpperCase(), h * 0.18, h * 0.72, w * 0.6, Math.round(h * 0.18), 600);
    }
  });
}

const meshGrilleTex = (repeatX, repeatY) => canvasTexture(32, 28, (ctx, w, h) => {
  ctx.fillStyle = '#2c2f34';
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = '#0c0d0f';
  for (const [x, y] of [[8, 7], [24, 7], [0, 21], [16, 21], [32, 21]]) {
    ctx.beginPath(); ctx.arc(x, y, 5.2, 0, Math.PI * 2); ctx.fill();
  }
}, [repeatX, repeatY]);

// Phillips screw: local z is the screw axis, head on top.
const screwHeadMat = M.nickel;
function screw(parent, r = 0.28) {
  const g = group(parent);
  cyl(r, 0.14, screwHeadMat, 'z', g, 20).position.z = 0.07;
  cyl(r * 0.45, 0.4, screwHeadMat, 'z', g, 10).position.z = -0.2;
  box(r * 1.3, r * 0.25, 0.04, M.dark, 0, 0, 0.13, g).userData.noOutline = true;
  box(r * 0.25, r * 1.3, 0.04, M.dark, 0, 0, 0.13, g).userData.noOutline = true;
  return g;
}

// ---------------------------------------------------------------- fans

const rotors = [];
const bladeGeoCache = new Map();
function bladeGeometry(size, thickness) {
  const key = `${size}/${thickness}`;
  if (bladeGeoCache.has(key)) return bladeGeoCache.get(key);
  const r0 = size * 0.14;
  const r1 = size * 0.45;
  const w = Math.min(size * 0.13, thickness * 1.4);
  const s = new THREE.Shape();
  s.moveTo(r0, -w * 0.35);
  s.quadraticCurveTo((r0 + r1) / 2, -w * 0.8, r1, -w * 0.25);
  s.quadraticCurveTo(r1 + w * 0.15, w * 0.45, r1 - w * 0.25, w * 0.9);
  s.quadraticCurveTo((r0 + r1) / 2, w * 0.65, r0, w * 0.45);
  s.closePath();
  const depth = Math.max(0.03, size * 0.006);
  const geo = new THREE.ExtrudeGeometry(s, { depth, bevelEnabled: false, curveSegments: 10 });
  geo.translate(0, 0, -depth / 2);
  bladeGeoCache.set(key, geo);
  return geo;
}

// A fan: square frame (optional), hub with an accent ring and nine pitched
// blades on a rotor that spins at power-on. `axis` is the airflow axis.
function fan(size, thickness, axis, parent, { frame = true } = {}) {
  const g = group(parent);
  const inner = group(g);
  if (axis === 'x') inner.rotation.y = Math.PI / 2;
  if (axis === 'y') inner.rotation.x = Math.PI / 2;
  if (frame) {
    const shape = roundedRectShape(size, size, size * 0.08);
    const hole = new THREE.Path();
    hole.absarc(0, 0, size * 0.47, 0, Math.PI * 2, true);
    shape.holes.push(hole);
    const geo = new THREE.ExtrudeGeometry(shape, { depth: thickness, bevelEnabled: false, curveSegments: 28 });
    geo.translate(0, 0, -thickness / 2);
    const frameMesh = shade(new THREE.Mesh(geo, M.fan));
    inner.add(frameMesh);
    g.userData.frame = frameMesh;
    // Motor struts across the back.
    for (let k = 0; k < 3; k++) {
      const strut = group(inner, 0, 0, -thickness * 0.42);
      strut.rotation.z = (k / 3) * Math.PI * 2 + 0.3;
      box(size * 0.34, size * 0.025, thickness * 0.12, M.fan, size * 0.3, 0, 0, strut);
    }
  }
  const rotor = group(inner);
  cyl(size * 0.15, thickness * 0.8, M.plastic, 'z', rotor, 32);
  const ring = new THREE.Mesh(new THREE.RingGeometry(size * 0.085, size * 0.12, 40), M.accent);
  ring.position.z = thickness * 0.4 + 0.01;
  ring.userData.noOutline = true;
  rotor.add(ring);
  const geo = bladeGeometry(size, thickness);
  for (let i = 0; i < 9; i++) {
    const pivot = group(rotor);
    pivot.rotation.z = (i / 9) * Math.PI * 2;
    const blade = shade(new THREE.Mesh(geo, M.blade));
    blade.rotation.x = 0.55;
    pivot.add(blade);
  }
  rotors.push(rotor);
  return g;
}

function addOutline(object) {
  const lines = [];
  object.traverse((child) => {
    if (!child.isMesh || child.material.transparent || child.userData.noOutline) return;
    const geo = child.userData.outlineGeo || child.geometry;
    const line = new THREE.LineSegments(new THREE.EdgesGeometry(geo, 35), outlineMat);
    line.visible = false;
    line.raycast = () => {};
    child.add(line);
    lines.push(line);
  });
  return lines;
}

// ---------------------------------------------------------------- renderer

let renderer;
try {
  renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
} catch (error) {
  document.getElementById('scene-fallback').hidden = false;
  throw error;
}
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;

const scene = new THREE.Scene();
// A soft studio environment gives metals and glass something to reflect.
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(renderer), 0.04).texture;
pmrem.dispose();

const camera = new THREE.PerspectiveCamera(38, 1, 0.5, 1200);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.minDistance = 10;
controls.maxDistance = 180;
controls.maxPolarAngle = Math.PI * 0.49;

scene.add(new THREE.HemisphereLight(0xf4f1ea, 0x4a4a46, 0.55));
const sun = new THREE.DirectionalLight(0xffffff, 2.1);
sun.position.set(40, 90, 60);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { left: -70, right: 70, top: 70, bottom: -70, near: 10, far: 250 });
sun.shadow.bias = -0.0004;
sun.shadow.normalBias = 0.02;
scene.add(sun);
const fill = new THREE.DirectionalLight(0xdfe8ff, 0.45);
fill.position.set(-50, 30, -20);
scene.add(fill);
const rim = new THREE.DirectionalLight(0xffffff, 0.6);
rim.position.set(-20, 40, -80);
scene.add(rim);

const floor = new THREE.Mesh(new THREE.PlaneGeometry(400, 400), new THREE.ShadowMaterial({ opacity: 0.2 }));
floor.rotation.x = -Math.PI / 2;
floor.receiveShadow = true;
scene.add(floor);
const grid = new THREE.GridHelper(240, 48, 0x888888, 0x888888);
grid.material.transparent = true;
grid.material.opacity = 0.18;
grid.position.y = 0.01;
scene.add(grid);

function applyTheme() {
  const accent = new THREE.Color(cssVar('--accent', '#4fae7f'));
  M.accent.color.copy(accent);
  M.led.color.copy(accent);
  outlineMat.color.copy(accent);
  grid.material.color.set(cssVar('--line-strong', '#c6c1b4'));
}
applyTheme();
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme);

// ---------------------------------------------------------------- motherboard

const BOARD_DIMS = { atx: [24.4, 30.5], matx: [24.4, 24.4], itx: [17, 17] };
const [BW, BH] = BOARD_DIMS[build.board];
const itx = build.board === 'itx';
const am4 = build.socket === 'am4';
const SURFACE = 0.16;
// Board-local point from "cm from the top-left corner" (rear I/O is on the left).
const P = (x, y, z = SURFACE) => new THREE.Vector3(x - BW / 2, BH / 2 - y, z);

const L = {
  socket: itx ? { x: 7.4, y: 6.6 } : { x: 9.8, y: 8 },
  ramX0: itx ? 12 : 15.4,
  slots: itx ? 2 : 4,
  m2: itx ? { x: 2.4, y: 12.4 } : { x: 4.5, y: build.board === 'atx' ? 14.6 : 13.9 },
  pcieY: itx ? 15.2 : build.board === 'atx' ? 17.8 : 17.2,
  atx24: { x: BW - 0.9, y: itx ? 10.5 : 13 },
  eps: { x: 5.6, y: 1.1 },
  fpanel: { x: BW - 3, y: BH - 0.8 },
  sataPort: { x: BW - 0.8, y: BH - (itx ? 3 : 6) },
};
const holes = itx
  ? [[0.6, 0.6], [BW - 0.6, 0.6], [0.6, BH - 0.6], [BW - 0.6, BH - 0.6]]
  : [0.8, BW * 0.55, BW - 0.8].flatMap((x) => [0.8, BH * 0.55, BH - 0.8].map((y) => [x, y]))
    .filter(([x, y]) => !(build.board === 'matx' && x === BW * 0.55 && y === BH - 0.8));
const slotNames = L.slots === 2 ? ['A1', 'B1'] : ['A1', 'A2', 'B1', 'B2'];
const extraSlots = build.board === 'atx' ? 2 : build.board === 'matx' ? 1 : 0;

// The board's printed face: solder mask, traces, vias, small parts and silkscreen.
const PX = 40; // texture pixels per cm
const pcbTex = canvasTexture(Math.round(BW * PX), Math.round(BH * PX), (ctx, w, h) => {
  const r = rng(11);
  ctx.fillStyle = '#1a221f';
  ctx.fillRect(0, 0, w, h);
  // Copper traces under the mask: short runs with 45° bends.
  ctx.lineWidth = 2;
  ctx.lineCap = 'round';
  for (let i = 0; i < 220; i++) {
    let x = r() * w;
    let y = r() * h;
    ctx.strokeStyle = `rgba(96,128,108,${0.06 + r() * 0.1})`;
    ctx.beginPath();
    ctx.moveTo(x, y);
    let dir = Math.floor(r() * 4) * 2;
    for (let k = 0; k < 4; k++) {
      const len = 30 + r() * 140;
      dir = (dir + (r() > 0.5 ? 1 : 7)) % 8;
      x += Math.cos((dir * Math.PI) / 4) * len;
      y += Math.sin((dir * Math.PI) / 4) * len;
      ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
  // Vias.
  for (let i = 0; i < 500; i++) {
    ctx.fillStyle = 'rgba(150,160,150,0.18)';
    ctx.beginPath();
    ctx.arc(r() * w, r() * h, 2.2, 0, Math.PI * 2);
    ctx.fill();
  }
  // Tiny surface-mount parts.
  for (let i = 0; i < 260; i++) {
    const x = r() * w;
    const y = r() * h;
    const horizontal = r() > 0.5;
    const [pw, ph] = horizontal ? [10, 5] : [5, 10];
    ctx.fillStyle = r() > 0.6 ? '#3b3326' : '#151617';
    ctx.fillRect(x, y, pw, ph);
    ctx.fillStyle = '#b9bcc0';
    if (horizontal) { ctx.fillRect(x, y, 2, ph); ctx.fillRect(x + pw - 2, y, 2, ph); }
    else { ctx.fillRect(x, y, pw, 2); ctx.fillRect(x, y + ph - 2, pw, 2); }
  }
  // Silkscreen.
  const silk = 'rgba(226,229,222,0.82)';
  ctx.fillStyle = silk;
  ctx.strokeStyle = silk;
  ctx.lineWidth = 3;
  ctx.textBaseline = 'middle';
  const c = (v) => v * PX;
  const label = (text, x, y, size = 0.38, align = 'left', angle = 0) => {
    ctx.save();
    ctx.translate(c(x), c(y));
    ctx.rotate(angle);
    ctx.textAlign = align;
    ctx.font = `700 ${Math.round(c(size))}px ${FONT}`;
    ctx.fillText(text, 0, 0);
    ctx.restore();
  };
  // Socket corner brackets.
  const s = L.socket;
  for (const [sx, sy] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
    const x = c(s.x + sx * 3.2);
    const y = c(s.y + sy * 3.2);
    ctx.beginPath();
    ctx.moveTo(x - sx * c(0.8), y);
    ctx.lineTo(x, y);
    ctx.lineTo(x, y - sy * c(0.8));
    ctx.stroke();
  }
  label(`CPU1 · ${SOCKET_LABEL}`, s.x - 3.2, s.y + 3.65);
  label('CPU_PWR', L.eps.x + 1.3, L.eps.y);
  label('ATX_24P', L.atx24.x - 1.4, L.atx24.y, 0.38, 'center', -Math.PI / 2);
  slotNames.forEach((name, i) => label(name, L.ramX0 + i * 0.95, 15.4, 0.3, 'center'));
  label(`${MEM_TYPE} DIMM`, L.ramX0 + L.slots * 0.95 + 0.4, 6, 0.34, 'center', -Math.PI / 2);
  // M.2 footprint, so the empty slot reads as "a drive goes here".
  ctx.setLineDash([c(0.3), c(0.2)]);
  ctx.strokeRect(c(L.m2.x), c(L.m2.y - 1.1), c(8), c(2.2));
  ctx.setLineDash([]);
  label('M2_1', L.m2.x, L.m2.y - 1.55, 0.34);
  label('PCIEX16_1', 3.5, L.pcieY - 0.75, 0.34);
  label('F_PANEL', L.fpanel.x, L.fpanel.y - 0.75, 0.3, 'center');
  label('SATA6G', L.sataPort.x - 1, L.sataPort.y - 1.2, 0.3, 'right');
  // Board name, sized to fit the free space above the bottom edge.
  const [nx, ny, ns, nw] = itx ? [3.5, 14.1, 0.4, 8.5] : [14, BH - 2.2, 0.55, BW - 15];
  ctx.globalAlpha = 0.9;
  ctx.textAlign = 'left';
  fitText(ctx, (build.board_name || `BUILDBENCH ${BOARD_LABEL}`).toUpperCase(), c(nx), c(ny), c(nw), Math.round(c(ns)), 700);
  ctx.globalAlpha = 1;
});

const boardGroup = group(scene);
const pcbMesh = box(BW, BH, SURFACE, M.pcb, 0, 0, SURFACE / 2, boardGroup);
decal(BW, BH, pcbTex, boardGroup, { at: [0, 0, SURFACE + 0.002], transparent: false, roughness: 0.62 });
for (const [x, y] of holes) {
  const ring = cyl(0.36, 0.03, M.gold, 'z', boardGroup, 20);
  ring.position.copy(P(x, y, SURFACE + 0.015));
  ring.userData.noOutline = true;
}

// Finned heatsink: a base with fins running along its long side.
function finnedHeatsink(w, h, d, x, y, parent) {
  const g = group(parent, ...P(x, y, SURFACE).toArray());
  box(w, h, d * 0.35, M.gunmetal, 0, 0, d * 0.175, g);
  const alongY = h >= w;
  const count = Math.round((alongY ? w : h) / 0.32);
  for (let i = 0; i < count; i++) {
    const o = -((alongY ? w : h) / 2) + 0.16 + i * 0.32;
    const fin = alongY ? box(0.18, h, d * 0.65, M.gunmetal, o, 0, d * 0.675, g) : box(w, 0.18, d * 0.65, M.gunmetal, 0, o, d * 0.675, g);
    fin.castShadow = false;
  }
  box(alongY ? 0.3 : w * 0.8, alongY ? h * 0.8 : 0.3, 0.04, M.accent, 0, 0, d + 0.02, g).userData.noOutline = true;
  return g;
}

// Rear I/O shroud with an accent light bar.
const ioH = itx ? 12.5 : 15;
const shroud = rbox(2.6, ioH, 3.6, M.plastic, 0.35, ...P(1.3, 0.8 + ioH / 2, SURFACE + 1.8).toArray(), boardGroup);
box(0.25, ioH - 2, 0.04, M.accent, ...P(2.1, 0.8 + ioH / 2, SURFACE + 3.62).toArray(), boardGroup).userData.noOutline = true;
// Rear ports poking out past the board edge.
const portKinds = ['usb', 'usb', 'eth', 'usb', 'usb', 'audio'];
const portColors = { usb: 0x2f6fd8, eth: 0xc9c9c4, audio: 0xe8e8e8 };
let portY = 1.6;
for (const kind of portKinds) {
  const size = kind === 'audio' ? 2.6 : kind === 'eth' ? 1.7 : 1.5;
  if (portY + size > 0.8 + ioH) break;
  const centre = P(-0.2, portY + size / 2, SURFACE + 1.1);
  box(0.7, size - 0.15, 1.7, M.metal, centre.x, centre.y, centre.z, boardGroup);
  box(0.05, size - 0.6, 0.35, mat(portColors[kind], { roughness: 0.5 }), centre.x - 0.36, centre.y, centre.z, boardGroup);
  portY += size + 0.2;
}

// VRM: chokes and solid capacitors around the socket, under finned heatsinks.
if (itx) {
  finnedHeatsink(1.4, 8, 2, 3.8, 6.8, boardGroup);
  for (let i = 0; i < 5; i++) cyl(0.22, 0.7, M.aluminium, 'z', boardGroup, 16).position.copy(P(5.2 + i * 1, 3.35, SURFACE + 0.35));
} else {
  for (let i = 0; i < 6; i++) box(0.8, 0.8, 0.6, M.choke, ...P(6.1, 4.4 + i * 1.05, SURFACE + 0.3).toArray(), boardGroup);
  for (let i = 0; i < 6; i++) box(0.8, 0.8, 0.6, M.choke, ...P(6.9 + i * 1.05, 3.85, SURFACE + 0.3).toArray(), boardGroup);
  if (!am4) for (let i = 0; i < 5; i++) cyl(0.22, 0.7, M.aluminium, 'z', boardGroup, 16).position.copy(P(7.6 + i * 1.05, 4.7, SURFACE + 0.35));
  for (let i = 0; i < 4; i++) cyl(0.22, 0.7, M.aluminium, 'z', boardGroup, 16).position.copy(P(6.85, 6.2 + i * 1.2, SURFACE + 0.35));
  finnedHeatsink(2, 9, 2, 4.4, 7.5, boardGroup);
  finnedHeatsink(7.5, 1.6, 2, 9.2, 2.5, boardGroup);
  // Chipset heatsink with a brushed cap.
  const chip = rbox(4.6, 4.6, 1, M.gunmetal, 0.25, ...P(BW - 6.2, BH - 6.5, SURFACE + 0.5).toArray(), boardGroup);
  decal(4, 4, brushedTex, chip, { at: [0, 0, 0.51], transparent: false, roughness: 0.3, metalness: 0.85 });
  // CMOS battery between the PCIe slots.
  cyl(1, 0.3, M.metal, 'z', boardGroup, 32).position.copy(P(BW - 7, L.pcieY + 2.03, SURFACE + 0.15));
}

// Connectors and headers.
const header = (w, h, x, y, height = 0.6, material = M.plastic) => box(w, h, height, material, ...P(x, y, SURFACE + height / 2).toArray(), boardGroup);
header(1.6, 5.4, L.atx24.x, L.atx24.y, 1.4, M.dark);
header(1.9, 0.9, L.eps.x, L.eps.y, 1.2, M.dark);
header(2, 0.5, L.fpanel.x, L.fpanel.y);
header(1, 0.35, L.socket.x + 3.6, 1.2); // CPU fan header
header(2, 0.5, BW - 9, BH - 0.8); // USB header
header(1.6, 0.5, 2.2, BH - 0.8); // audio header
for (let i = 0; i < 2; i++) box(0.9, 1.2, 0.8, M.dark, ...P(L.sataPort.x, L.sataPort.y + i * 1.5, SURFACE + 0.4).toArray(), boardGroup);

// PCIe slots: the top x16 is metal-reinforced; larger boards get more slots.
box(8.9, 0.75, 1.1, M.metal, ...P(3.5 + 4.45, L.pcieY, SURFACE + 0.55).toArray(), boardGroup);
box(8.6, 0.22, 0.03, M.dark, ...P(3.5 + 4.45, L.pcieY, SURFACE + 1.11).toArray(), boardGroup).userData.noOutline = true;
for (let i = 1; i <= extraSlots; i++) {
  box(i === 1 ? 3 : 8.9, 0.75, 1.1, M.slot, ...P(3.5 + (i === 1 ? 1.5 : 4.45), L.pcieY + i * 4.06, SURFACE + 0.55).toArray(), boardGroup);
}
const pcieLatch = box(0.6, 1, 1.1, M.slot, ...P(12.7, L.pcieY, SURFACE + 0.55).toArray(), boardGroup);

// Socket, lever and (except AM4) load plate.
//
// The pin field follows the real part: Intel LGA 1700/1851 sockets are
// rectangular, AM5 is a square LGA, and AM4 is PGA (pins on the CPU, holes in
// the socket). The grid is trimmed to the socket's real pin count, with a gap
// in the middle and the corner under the gold triangle left out as the key.
const intel = build.socket.startsWith('lga');
const [CW, CH] = intel ? [3.75, 4.5] : [4, 4]; // CPU substrate
const [IW, IH] = intel ? [3.25, 3.9] : [3.6, 3.6]; // heat spreader
const [SW, SH] = intel ? [5.2, 5.9] : am4 ? [4.8, 4.8] : [5.2, 5.2]; // socket body
const FIELD = intel ? [3.4, 4.15] : [3.7, 3.7];
const PIN_COUNT = { am5: 1718, am4: 1331, lga1700: 1700, lga1851: 1851 }[build.socket] || 1700;
const NOTCH_Y = CH * 0.22; // LGA CPUs have a notch on each side at this height

function pinGrid() {
  const [fw, fh] = FIELD;
  for (let pitch = 0.2; pitch > 0.04; pitch -= 0.0005) {
    const cols = Math.floor(fw / pitch);
    const rows = Math.floor(fh / pitch);
    const pts = [];
    for (let i = 0; i < cols; i++) {
      for (let j = 0; j < rows; j++) {
        const x = (i - (cols - 1) / 2) * pitch;
        const y = (j - (rows - 1) / 2) * pitch;
        if (Math.abs(x) < fw * 0.16 && Math.abs(y) < fh * 0.16) continue; // centre gap
        if (x + fw / 2 + y + fh / 2 < 0.4) continue; // keyed corner
        pts.push([x, y]);
      }
    }
    if (pts.length >= PIN_COUNT) {
      // Trim the surplus from the ring around the centre gap, so the count is exact.
      const ring = ([x, y]) => Math.max(Math.abs(x) / fw, Math.abs(y) / fh);
      pts.sort((a, b) => ring(a) - ring(b));
      return { pitch, pts: pts.slice(pts.length - PIN_COUNT) };
    }
  }
  return { pitch: 0.1, pts: [] };
}
const pinField = pinGrid();

const sock = P(L.socket.x, L.socket.y);
const socketTop = SURFACE + (am4 ? 0.6 : 0.45);
// Field texture: gold lands (LGA) or holes (AM4), one per pin.
const fieldTex = canvasTexture(512, Math.round((512 * FIELD[1]) / FIELD[0]), (ctx, w, h) => {
  ctx.fillStyle = am4 ? '#e6e1d4' : '#1d1a14';
  ctx.fillRect(0, 0, w, h);
  const sx = w / FIELD[0];
  ctx.fillStyle = am4 ? '#4f4b44' : '#a8873a';
  for (const [x, y] of pinField.pts) {
    ctx.beginPath();
    ctx.arc((x + FIELD[0] / 2) * sx, (FIELD[1] / 2 - y) * sx, pinField.pitch * sx * 0.3, 0, Math.PI * 2);
    ctx.fill();
  }
});
const goldTriangle = (size) => new THREE.ShapeGeometry(new THREE.Shape([new THREE.Vector2(0, 0), new THREE.Vector2(size, 0), new THREE.Vector2(0, size)]));
if (am4) {
  box(SW, SH, 0.6, M.socketAm4, sock.x, sock.y, SURFACE + 0.3, boardGroup);
  decal(FIELD[0], FIELD[1], fieldTex, boardGroup, { at: [sock.x, sock.y, socketTop + 0.002], transparent: false });
  // Orientation triangle moulded into the socket corner.
  const mark = new THREE.Mesh(goldTriangle(0.45), M.gold);
  mark.position.set(sock.x - SW / 2 + 0.08, sock.y - SH / 2 + 0.08, socketTop + 0.003);
  boardGroup.add(mark);
  // Cooler retention brackets above and below the socket.
  for (const dy of [3.3, -3.3]) rbox(5.6, 0.6, 1, M.plastic, 0.2, sock.x, sock.y + dy, SURFACE + 0.5, boardGroup);
} else {
  box(SW, SH, 0.45, M.dark, sock.x, sock.y, SURFACE + 0.225, boardGroup);
  decal(FIELD[0], FIELD[1], fieldTex, boardGroup, { at: [sock.x, sock.y, socketTop + 0.002], transparent: false, roughness: 0.4, metalness: 0.5 });
  // Spring contacts: one tilted gold leaf per land, drawn as a single instanced mesh.
  const contacts = new THREE.InstancedMesh(new THREE.BoxGeometry(pinField.pitch * 0.26, pinField.pitch * 0.62, 0.025), M.gold, pinField.pts.length);
  const tilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(0.65, 0, 0));
  const one = new THREE.Vector3(1, 1, 1);
  const m4 = new THREE.Matrix4();
  pinField.pts.forEach(([x, y], k) => contacts.setMatrixAt(k, m4.compose(new THREE.Vector3(sock.x + x, sock.y + y, socketTop + 0.035), tilt, one)));
  contacts.userData.noOutline = true;
  boardGroup.add(contacts);
  // Keys that sit in the CPU's side notches.
  for (const side of [1, -1]) box(0.16, 0.22, 0.12, M.plastic, sock.x + side * (CW / 2 - 0.05), sock.y + NOTCH_Y, socketTop + 0.06, boardGroup);
}
const leverPivot = group(boardGroup, sock.x + SW / 2 + 0.3, sock.y - SH / 2, socketTop);
cyl(0.09, SH, M.metal, 'y', leverPivot, 12).position.y = SH / 2;
cyl(0.16, 0.9, M.plastic, 'x', leverPivot, 12).position.set(0.35, SH, 0);
let plate = null;
let pnpCover = null;
if (!am4) {
  plate = group(boardGroup, sock.x, sock.y + SH / 2, socketTop + 0.1);
  const shape = roundedRectShape(SW, SH, 0.3, 0, -SH / 2);
  shape.holes.push(roundedRectShape(IW + 0.25, IH + 0.25, 0.2, 0, -SH / 2));
  const geo = new THREE.ExtrudeGeometry(shape, { depth: 0.08, bevelEnabled: false, curveSegments: 4 });
  geo.translate(0, 0, -0.04);
  plate.add(shade(new THREE.Mesh(geo, M.metal)));
  box(1, 0.5, 0.08, M.metal, 0, -SH - 0.15, 0.05, plate);
  // Black plastic pick-and-place cover: rides on the load plate, pops off when the lever closes.
  pnpCover = group(plate, 0, -SH / 2, 0);
  const capMat = mat(0x111214, { roughness: 0.3 });
  rbox(SW - 0.5, SH - 0.5, 0.12, capMat, 0.1, 0, 0, 0.62, pnpCover);
  for (const [w, h, x, y] of [[SW - 0.5, 0.12, 0, (SH - 0.62) / 2], [SW - 0.5, 0.12, 0, -(SH - 0.62) / 2], [0.12, SH - 0.5, (SW - 0.62) / 2, 0], [0.12, SH - 0.5, -(SW - 0.62) / 2, 0]]) {
    box(w, h, 0.55, capMat, x, y, 0.33, pnpCover);
  }
  box(1.4, 0.8, 0.1, capMat, 0, -(SH - 0.5) / 2 - 0.3, 0.62, pnpCover); // finger tab
}

// RAM slots (two-tone, so A2/B2 stand out) and their clips.
const slotPositions = [];
const clips = [];
for (let i = 0; i < L.slots; i++) {
  const x = L.ramX0 + i * 0.95;
  const centre = P(x, 1.6 + 6.65);
  slotPositions.push(centre);
  const slotMat = L.slots === 4 && i % 2 === 0 ? M.slotAlt : M.slot;
  box(0.55, 13.3, 0.7, slotMat, centre.x, centre.y, SURFACE + 0.35, boardGroup);
  box(0.16, 12.6, 0.03, M.dark, centre.x, centre.y, SURFACE + 0.71, boardGroup).userData.noOutline = true;
  for (const end of [1, -1]) {
    const pivot = group(boardGroup, centre.x, centre.y + end * 6.65, SURFACE);
    box(0.55, 0.5, 1, slotMat, 0, end * 0.25, 0.5, pivot);
    clips.push({ pivot, end, slot: i });
  }
}

// M.2 connector and standoff.
const m2Pos = P(L.m2.x, L.m2.y, SURFACE + 0.35);
box(0.6, 2.4, 0.55, M.dark, m2Pos.x - 0.3, m2Pos.y, SURFACE + 0.27, boardGroup);
cyl(0.25, 0.4, M.brass, 'z', boardGroup, 12).position.set(m2Pos.x + 8, m2Pos.y, SURFACE + 0.2);

// ---------------------------------------------------------------- parts on the board

// CPU: substrate (notched on LGA parts), bevelled heat spreader with etched
// markings, gold corner triangle, and the underside: pins on AM4, gold lands on LGA.
const cpu = group(boardGroup, sock.x, sock.y, socketTop);
if (am4) {
  box(CW, CH, 0.12, M.pcbGreen, 0, 0, 0.06, cpu);
} else {
  const r = 0.13;
  const s = new THREE.Shape();
  s.moveTo(-CW / 2, -CH / 2);
  s.lineTo(CW / 2, -CH / 2);
  s.lineTo(CW / 2, NOTCH_Y - r);
  s.absarc(CW / 2, NOTCH_Y, r, -Math.PI / 2, Math.PI / 2, true);
  s.lineTo(CW / 2, CH / 2);
  s.lineTo(-CW / 2, CH / 2);
  s.lineTo(-CW / 2, NOTCH_Y + r);
  s.absarc(-CW / 2, NOTCH_Y, r, Math.PI / 2, -Math.PI / 2, true);
  s.lineTo(-CW / 2, -CH / 2);
  cpu.add(shade(new THREE.Mesh(new THREE.ExtrudeGeometry(s, { depth: 0.12, bevelEnabled: false, curveSegments: 12 }), M.pcbGreen)));
}
rbox(IW, IH, 0.25, M.metal, 0.08, 0, 0, 0.245, cpu);
const ihsTex = canvasTexture(256, Math.round((256 * IH) / IW), (ctx, w, h) => {
  ctx.drawImage(brushedTex.image, 0, 0, w, h);
  ctx.fillStyle = 'rgba(55,58,62,0.78)';
  ctx.textBaseline = 'middle';
  const name = (build.cpu_name || `${SOCKET_LABEL} processor`).toUpperCase();
  const words = name.split(/\s+/);
  const lines = words.length > 2 ? [words.slice(0, Math.ceil(words.length / 2)).join(' '), words.slice(Math.ceil(words.length / 2)).join(' ')] : [name];
  lines.forEach((line, i) => fitText(ctx, line, 24, h * 0.38 + i * 34, 208, 26, 700));
  ctx.font = `500 15px ${FONT}`;
  ctx.fillText(`${SOCKET_LABEL} · ${PIN_COUNT} ${am4 ? 'PINS' : 'LANDS'}`, 24, h * 0.7);
  // A small 2D code.
  const rnd = rng(5);
  for (let i = 0; i < 8; i++) for (let j = 0; j < 8; j++) if (rnd() > 0.5) ctx.fillRect(w - 66 + i * 5, h - 66 + j * 5, 5, 5);
});
decal(IW - 0.2, IH - 0.2, ihsTex, cpu, { at: [0, 0, 0.372], transparent: false, roughness: 0.3, metalness: 0.85 });
const tri = new THREE.Mesh(goldTriangle(0.6), M.gold);
tri.position.set(-CW / 2 + 0.05, -CH / 2 + 0.05, 0.125);
cpu.add(tri);
if (am4) {
  // 1,331 gold pins on the underside, matching the holes in the socket.
  const pins = new THREE.InstancedMesh(new THREE.CylinderGeometry(pinField.pitch * 0.13, pinField.pitch * 0.13, 0.15, 6), M.gold, pinField.pts.length);
  const upright = new THREE.Quaternion().setFromEuler(new THREE.Euler(Math.PI / 2, 0, 0));
  const one = new THREE.Vector3(1, 1, 1);
  const m4 = new THREE.Matrix4();
  pinField.pts.forEach(([x, y], k) => pins.setMatrixAt(k, m4.compose(new THREE.Vector3(x, y, -0.075), upright, one)));
  pins.userData.noOutline = true;
  cpu.add(pins);
} else {
  // Gold lands on the underside, mirrored to meet the socket's contacts.
  const landTex = canvasTexture(512, Math.round((512 * FIELD[1]) / FIELD[0]), (ctx, w, h) => {
    ctx.fillStyle = '#1f4a33';
    ctx.fillRect(0, 0, w, h);
    const sx = w / FIELD[0];
    ctx.fillStyle = '#d4af37';
    const d = pinField.pitch * sx * 0.62;
    for (const [x, y] of pinField.pts) ctx.fillRect((x + FIELD[0] / 2) * sx - d / 2, (y + FIELD[1] / 2) * sx - d / 2, d, d);
  });
  decal(FIELD[0], FIELD[1], landTex, cpu, { normal: [0, 0, -1], at: [0, 0, -0.002], transparent: false, roughness: 0.3, metalness: 0.8 });
}
const CPU_TOP = socketTop + 0.37;

// RAM sticks in the recommended slots: PCB, heat spreader with a label, light bar.
const ramLabelTex = labelTexture(512, 112, build.ram_name || `${MEM_TYPE} memory`, `${MEM_TYPE} · ${data.ram_sticks} × DIMM`);
const used = L.slots === 2
  ? (data.ram_sticks === 1 ? [0] : [0, 1])
  : data.ram_sticks === 1 ? [1] : data.ram_sticks === 2 ? [1, 3] : [0, 1, 2, 3];
const sticks = used.map((slot) => {
  const g = group(boardGroup, slotPositions[slot].x, slotPositions[slot].y, SURFACE + 2.05);
  box(0.12, 13.3, 3.1, M.pcbGreen, 0, 0, -0.1, g);
  box(0.13, 12.4, 0.35, M.gold, 0, 0, -1.48, g).userData.noOutline = true;
  rbox(0.7, 13.1, 2.7, M.gunmetal, 0.12, 0, 0, 0.05, g);
  for (const side of [1, -1]) {
    decal(11.6, 2.2, ramLabelTex, g, { normal: [side, 0, 0], right: [0, side, 0], at: [side * 0.355, 0, 0.05], transparent: false, roughness: 0.4, metalness: 0.5 });
  }
  rbox(0.5, 12.9, 0.4, M.accent, 0.12, 0, 0, 1.55, g);
  return g;
});

// M.2 drive (pivots at the connector end): gold fingers, chips and a label sticker.
const m2 = group(boardGroup, m2Pos.x, m2Pos.y, m2Pos.z);
box(8, 2.2, 0.1, M.pcbGreen, 4, 0, 0, m2);
box(0.5, 1.9, 0.11, M.gold, 0.3, 0, 0, m2).userData.noOutline = true;
box(1.8, 1.6, 0.16, M.dark, 2.2, 0, 0.11, m2);
box(2.4, 1.6, 0.16, M.dark, 5.2, 0, 0.11, m2);
const m2Label = labelTexture(384, 108, build.storage_name || 'NVMe SSD', 'M.2 2280 · PCIe', { bg: '#e8e8e3', fg: '#1d1f22', sub: '#555a60' });
decal(6.2, 1.75, m2Label, m2, { at: [3.9, 0, 0.195], transparent: false, roughness: 0.55 });
const m2Screw = screw(boardGroup);

// Thermal paste.
const paste = new THREE.Mesh(new THREE.SphereGeometry(0.55, 24, 14), M.paste);
paste.position.set(sock.x, sock.y, CPU_TOP);
paste.scale.set(1, 1, 0.4);
boardGroup.add(paste);

// Cooler: air tower, stock cooler or AIO pump.
const cooler = group(boardGroup, sock.x, sock.y, CPU_TOP);
if (build.cooler === 'air') {
  box(4, 4, 0.25, M.nickel, 0, 0, 0.125, cooler);
  rbox(4.4, 4.4, 0.9, M.aluminium, 0.15, 0, 0, 0.7, cooler);
  // Four U-shaped nickel heatpipes rising through the fin stack.
  for (let i = 0; i < 4; i++) {
    const x = -0.9 + i * 0.6;
    const yOff = 1.6 + i * 1.2;
    const curve = new THREE.CatmullRomCurve3([
      new THREE.Vector3(x, -yOff, 15.4),
      new THREE.Vector3(x, -yOff, 3.2),
      new THREE.Vector3(x, -yOff * 0.55, 1.2),
      new THREE.Vector3(x, 0, 0.75),
      new THREE.Vector3(x, yOff * 0.55, 1.2),
      new THREE.Vector3(x, yOff, 3.2),
      new THREE.Vector3(x, yOff, 15.4),
    ]);
    cooler.add(shade(new THREE.Mesh(new THREE.TubeGeometry(curve, 64, 0.3, 12, false), M.nickel)));
  }
  for (let i = 0; i < 28; i++) {
    const fin = box(5, 12.4, 0.1, M.aluminium, 0, 0, 2.6 + i * 0.47, cooler);
    fin.castShadow = i % 3 === 0;
  }
  const top = rbox(5.2, 12.6, 0.5, M.gunmetal, 0.15, 0, 0, 15.9, cooler);
  decal(4.4, 11, labelTexture(440, 1100, '', '', { bg: '#2d3036', stripe: false }), top, { at: [0, 0, 0.26], transparent: false, roughness: 0.35, metalness: 0.7 });
  box(0.6, 10, 0.04, M.accent, 0, 0, 16.17, cooler).userData.noOutline = true;
  for (const [x, y] of [[-0.9, -1.6], [-0.3, -2.8], [0.3, -4], [0.9, -5.2], [-0.9, 1.6], [-0.3, 2.8], [0.3, 4], [0.9, 5.2]]) {
    cyl(0.3, 0.12, M.nickel, 'z', cooler, 16).position.set(x, y, 16.2);
  }
  const f = fan(12, 2.5, 'x', cooler);
  f.position.set(3.8, 0, 9);
} else if (build.cooler === 'stock') {
  // Radial aluminium fins around a copper core, fan in a round shroud on top.
  cyl(1.4, 3.2, M.copper, 'z', cooler, 32).position.z = 1.6;
  for (let i = 0; i < 36; i++) {
    const pivot = group(cooler, 0, 0, 1.7);
    pivot.rotation.z = (i / 36) * Math.PI * 2;
    const fin = box(3.1, 0.12, 3.2, M.aluminium, 2.9, 0, 0, pivot);
    fin.rotation.z = 0.35;
    fin.castShadow = i % 3 === 0;
  }
  const ringShape = new THREE.Shape();
  ringShape.absarc(0, 0, 4.7, 0, Math.PI * 2, false);
  const ringHole = new THREE.Path();
  ringHole.absarc(0, 0, 4.2, 0, Math.PI * 2, true);
  ringShape.holes.push(ringHole);
  const ringGeo = new THREE.ExtrudeGeometry(ringShape, { depth: 1.3, bevelEnabled: false, curveSegments: 40 });
  const shroudRing = shade(new THREE.Mesh(ringGeo, M.plastic));
  shroudRing.position.z = 3.4;
  cooler.add(shroudRing);
  const f = fan(8.4, 1.1, 'z', cooler, { frame: false });
  f.position.z = 4.05;
}
const pump = group(boardGroup, sock.x, sock.y, CPU_TOP);
if (build.cooler === 'aio') {
  cyl(2.9, 3.0, M.plastic, 'z', pump, 48).position.z = 1.5;
  cyl(2.95, 0.3, M.accent, 'z', pump, 48).position.z = 3.1;
  const cap = cyl(2.6, 0.2, M.gunmetal, 'z', pump, 48);
  cap.position.z = 3.35;
  const capTex = canvasTexture(256, 256, (ctx, w, h) => {
    ctx.fillStyle = '#25282d';
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = 'rgba(255,255,255,0.18)';
    ctx.lineWidth = 3;
    for (const rr of [100, 80]) { ctx.beginPath(); ctx.arc(w / 2, h / 2, rr, 0, Math.PI * 2); ctx.stroke(); }
    ctx.fillStyle = '#e7e9ec';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    fitText(ctx, (build.cooler_name || 'Liquid cooler').toUpperCase(), w / 2, h / 2, 150, 24, 700);
  });
  const capDecal = new THREE.Mesh(new THREE.CircleGeometry(2.5, 48), new THREE.MeshStandardMaterial({ map: capTex, roughness: 0.35, metalness: 0.4, polygonOffset: true, polygonOffsetFactor: -2 }));
  capDecal.position.z = 3.46;
  capDecal.userData.noOutline = true;
  pump.add(capDecal);
  for (const dy of [0.9, -0.9]) {
    cyl(0.62, 1.4, M.gunmetal, 'x', pump, 16).position.set(3, dy, 2);
    cyl(0.68, 0.3, M.nickel, 'x', pump, 16).position.set(3.7, dy, 2);
  }
}

// Graphics card in the top PCIe slot: PCB, backplate, gold fingers, shroud,
// two fans with bezels, a named top edge and an I/O bracket.
const gpu = group(boardGroup, -BW / 2, BH / 2 - L.pcieY, SURFACE);
const GPU = { len: 28, height: 11.6 };
const gx = -1.1 + GPU.len / 2;
box(GPU.len - 1, 0.16, GPU.height - 0.6, M.pcb, gx, -0.1, 0.6 + (GPU.height - 0.6) / 2, gpu);
rbox(GPU.len - 1, 0.12, GPU.height - 0.8, M.gunmetal, 0.05, gx, 0.08, 0.7 + (GPU.height - 0.8) / 2, gpu);
box(8.3, 0.17, 0.7, M.gold, 7.95, -0.1, 0.35, gpu).userData.noOutline = true;
rbox(GPU.len, 3.7, GPU.height, M.plastic, 0.4, gx, -2.1, 0.8 + GPU.height / 2, gpu);
box(GPU.len - 2, 0.3, 0.4, M.accent, gx, -1.1, 0.8 + GPU.height + 0.05, gpu);
const gpuLabel = labelTexture(1024, 120, build.gpu_name || 'Graphics card', 'PCIe x16 · 2 slot', { bg: '#2a2c31' });
decal(20, 1.8, gpuLabel, gpu, { at: [gx - 2, -2.6, 0.8 + GPU.height + 0.012], transparent: false, roughness: 0.45 });
box(0.1, 4.6, 12.4, M.metal, -1.15, -2, 6.6, gpu);
box(0.6, 4.6, 0.1, M.metal, -1.45, -2, 12.8, gpu);
for (const [z, h] of [[3, 1.1], [5, 1.1], [7.2, 1.4], [9.6, 1.4]]) box(0.05, 1.1, h, M.dark, -1.21, -2.4, z, gpu).userData.noOutline = true;
for (const fx of [7, 19]) {
  const f = fan(9, 0.8, 'y', gpu, { frame: false });
  f.position.set(-1.1 + fx, -4.05, 0.8 + GPU.height / 2);
  const bezel = new THREE.Mesh(new THREE.RingGeometry(4.55, 4.85, 56), M.metal);
  bezel.rotation.x = Math.PI / 2;
  bezel.position.set(-1.1 + fx, -3.96, 0.8 + GPU.height / 2);
  bezel.userData.noOutline = true;
  gpu.add(bezel);
}
const gpuPower = new THREE.Vector3(-1.1 + GPU.len / 2 + 7, -1.5, 0.8 + GPU.height + 0.4);
box(2.4, 1, 0.8, M.slot, gpuPower.x, gpuPower.y, gpuPower.z, gpu);
// Bracket screws (board-local, so they can be driven in after the card is seated).
const gpuScrewPos = [-1, -3].map((dy) => new THREE.Vector3(-BW / 2 - 1.45, BH / 2 - L.pcieY + dy, SURFACE + 12.86));
const gpuScrews = gpuScrewPos.map((p) => {
  const s = screw(boardGroup, 0.3);
  s.position.copy(p);
  return s;
});

// ---------------------------------------------------------------- case

const CASE = { L: 44, H: 46, D: 22 };
const caseGroup = group(scene, 0, CASE.H / 2 + 1, -11);
const casePanels = [
  box(CASE.L, CASE.H, 0.3, M.tray, 0, 0, -0.15, caseGroup),
  box(CASE.L, 0.3, CASE.D, M.caseMetal, 0, CASE.H / 2, CASE.D / 2, caseGroup),
  box(CASE.L, 0.3, CASE.D, M.caseMetal, 0, -CASE.H / 2, CASE.D / 2, caseGroup),
  box(0.3, CASE.H, CASE.D, M.caseMetal, CASE.L / 2, 0, CASE.D / 2, caseGroup),
  box(0.3, CASE.H, CASE.D, M.caseMetal, -CASE.L / 2, 0, CASE.D / 2, caseGroup),
];
const caseEdges = new THREE.LineBasicMaterial({ color: 0x888888, transparent: true, opacity: 0.45 });
for (const panel of casePanels) {
  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(panel.geometry), caseEdges);
  panel.add(edges);
}
// Mesh top and front, so the airflow path reads.
decal(CASE.L - 6, CASE.D - 4, meshGrilleTex(30, 14), caseGroup, { normal: [0, 1, 0], at: [0, CASE.H / 2 + 0.16, CASE.D / 2], transparent: false, roughness: 0.6 });
decal(CASE.D - 4, CASE.H - 6, meshGrilleTex(14, 30), caseGroup, { normal: [1, 0, 0], right: [0, 0, -1], at: [CASE.L / 2 + 0.16, 0, CASE.D / 2], transparent: false, roughness: 0.6 });
// Fans: two front intakes and a rear exhaust.
for (const y of [7, -6]) fan(12, 2.5, 'x', caseGroup).position.set(CASE.L / 2 - 1.6, y, 11);
const boardTopY = CASE.H / 2 - 2.6;
fan(12, 2.5, 'x', caseGroup).position.set(-CASE.L / 2 + 1.6, boardTopY - 7.5, 11);
// Cable-routing grommets beside the board.
const boardRightX = -CASE.L / 2 + 1.6 + BW;
for (const y of [10, 0, -10]) rbox(1.6, 5, 0.12, M.rubber, 0.2, boardRightX + 2.2, y, 0.06, caseGroup);
// Rubber feet, power button and LED.
for (const [x, z] of [[-18, 3], [18, 3], [-18, 19], [18, 19]]) rbox(3, 1, 2, M.rubber, 0.3, x, -CASE.H / 2 - 0.5, z, caseGroup);
const powerLed = new THREE.Mesh(new THREE.SphereGeometry(0.35, 16, 10), M.led);
powerLed.position.set(CASE.L / 2 + 0.2, CASE.H / 2 - 3, CASE.D - 3);
caseGroup.add(powerLed);
cyl(0.7, 0.3, M.metal, 'x', caseGroup, 32).position.set(CASE.L / 2 + 0.2, CASE.H / 2 - 5, CASE.D - 3);

// Tempered-glass side panel with a dark printed border.
const sideGlass = box(CASE.L - 0.4, CASE.H - 0.4, 0.3, M.glass, 0, 0, CASE.D + 0.15, caseGroup);
sideGlass.userData.noOutline = true;
const borderTex = canvasTexture(440, 460, (ctx, w, h) => {
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = 'rgba(12,13,15,0.92)';
  const b = 12;
  ctx.fillRect(0, 0, w, b); ctx.fillRect(0, h - b, w, b); ctx.fillRect(0, 0, b, h); ctx.fillRect(w - b, 0, b, h);
});
const glassBorder = decal(CASE.L - 0.4, CASE.H - 0.4, borderTex, sideGlass, { at: [0, 0, 0.16] });
glassBorder.material.depthWrite = false;

// Where the board sits in the case (case-local), and helpers to map board points.
const boardInCase = new THREE.Vector3(-CASE.L / 2 + 1.6 + BW / 2, CASE.H / 2 - 2.6 - BH / 2, 0.9);
const boardToCase = (v) => v.clone().add(boardInCase);

// Rear slot covers, aligned with the board's PCIe slots.
const slotCovers = [];
const coverCount = itx ? 2 : build.board === 'matx' ? 4 : 7;
for (let i = 0; i < coverCount; i++) {
  const y = boardInCase.y + BH / 2 - L.pcieY - 2 - i * 2.03;
  slotCovers.push(box(0.15, 1.7, 11, M.metal, -CASE.L / 2 + 0.25, y, 7.5, caseGroup));
}

// Standoffs (hex brass) and I/O shield.
const standoffs = holes.map(([x, y]) => {
  const s = cyl(0.3, 0.9, M.brass, 'z', caseGroup, 6);
  const p = boardToCase(P(x, y, 0));
  s.position.set(p.x, p.y, 0.45);
  return s;
});
const ioShieldPos = new THREE.Vector3(-CASE.L / 2 + 0.25, boardInCase.y + BH / 2 - 0.8 - ioH / 2, boardInCase.z + SURFACE + 1.8);
const ioShield = box(0.12, ioH + 0.6, 4.4, M.metal, ioShieldPos.x, ioShieldPos.y, ioShieldPos.z, caseGroup);

// Power supply (bottom rear, fan down): rounded shell, side label, grille, modular sockets.
const psuPos = new THREE.Vector3(-CASE.L / 2 + 0.5 + 7, -CASE.H / 2 + 0.3 + 4.3, 11);
const psu = group(caseGroup, psuPos.x, psuPos.y, psuPos.z);
rbox(14, 8.6, 15, M.gunmetal, 0.35, 0, 0, 0, psu);
const psuLabel = labelTexture(512, 316, build.psu_name || 'Power supply', build.psu === 'modular' ? 'Fully modular' : 'Fixed cables');
decal(12, 7.4, psuLabel, psu, { at: [0, 0, 7.51], transparent: false, roughness: 0.4, metalness: 0.4 });
decal(12.4, 12.4, meshGrilleTex(12, 12), psu, { normal: [0, -1, 0], at: [0, -4.31, 0], transparent: false });
decal(13, 7.6, meshGrilleTex(12, 7), psu, { normal: [-1, 0, 0], right: [0, 0, 1], at: [-7.01, 0, 0], transparent: false });
box(0.2, 1.4, 2.4, M.slot, -7.1, 2.5, -4, psu);
if (build.psu === 'modular') {
  for (let i = 0; i < 4; i++) box(0.3, 1.2, 2.4, M.dark, 7.1, 2.5 - (i % 2) * 2, -4 + Math.floor(i / 2) * 5, psu);
}
const psuFront = psuPos.x + 7.2;

// AIO radiator at the top (finned core between end tanks), plus braided tubes.
const radiator = group(caseGroup, -4, CASE.H / 2 - 0.3 - 1.35, 13);
let tubes = [];
if (build.cooler === 'aio') {
  const finTex = (rx) => canvasTexture(16, 8, (ctx, w, h) => {
    ctx.fillStyle = '#3d4249';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#14161a';
    ctx.fillRect(0, 0, 6, h);
  }, [rx, 1]);
  box(25, 2.7, 12, M.gunmetal, 0, 0, 0, radiator);
  decal(24.8, 2.5, finTex(100), radiator, { at: [0, 0, 6.01], transparent: false, metalness: 0.6, roughness: 0.4 });
  decal(24.8, 11.8, finTex(100), radiator, { normal: [0, 1, 0], at: [0, 1.36, 0], transparent: false, metalness: 0.6, roughness: 0.4 });
  for (const ex of [-13.1, 13.1]) rbox(1.3, 3.1, 12.4, M.plastic, 0.25, ex, 0, 0, radiator);
  for (const fx of [-6.5, 6.5]) {
    const f = fan(12, 2.5, 'y', radiator);
    f.position.set(fx, -2.7, 0);
  }
  const pumpCase = boardToCase(new THREE.Vector3(sock.x + 3.4, sock.y, CPU_TOP + 2));
  tubes = [0.9, -0.9].map((dy) => {
    const start = new THREE.Vector3(pumpCase.x + 0.6, pumpCase.y + dy, pumpCase.z);
    const end = new THREE.Vector3(radiator.position.x + 13, radiator.position.y - 1, radiator.position.z + dy * 2);
    const curve = new THREE.CatmullRomCurve3([
      start,
      start.clone().add(new THREE.Vector3(4, 0, 2)),
      new THREE.Vector3(end.x + 2, end.y - 6, end.z - 1),
      end,
    ]);
    const tube = shade(new THREE.Mesh(new THREE.TubeGeometry(curve, 48, 0.55, 12, false), M.cable));
    tube.userData.segments = 48;
    tube.userData.indexPerSegment = 12 * 6;
    caseGroup.add(tube);
    return tube;
  });
}

// 2.5" SATA SSD on the case floor near the front.
const sataPos = new THREE.Vector3(CASE.L / 2 - 8, -CASE.H / 2 + 0.5, 8);
const sata = group(caseGroup, sataPos.x, sataPos.y, sataPos.z);
rbox(10, 0.7, 7, M.gunmetal, 0.15, 0, 0, 0, sata);
decal(8.4, 5.4, labelTexture(420, 270, build.storage_name || 'SATA SSD', '2.5" · SATA III'), sata, { normal: [0, 1, 0], at: [0, 0.36, 0], transparent: false, roughness: 0.45 });

// Motherboard box (the "bench") with a printed front.
const BENCH = new THREE.Vector3(52, 0, 16);
const moboBox = rbox(30, 6, 36, M.box, 0.3, BENCH.x, 3, BENCH.z, scene);
decal(28, 4.6, labelTexture(900, 148, build.board_name || `${BOARD_LABEL} motherboard`, `${SOCKET_LABEL} · ${MEM_TYPE}`, { bg: '#26272b' }), moboBox, { at: [0, -0.2, 18.01], transparent: false, roughness: 0.7 });
const moboStripe = box(30.1, 0.4, 36.1, M.accent, BENCH.x, 4.6, BENCH.z, scene);

// A screwdriver that appears when a screw is being driven (tip at the origin, shaft up +y).
const screwdriver = group(scene);
cyl(0.12, 5, M.nickel, 'y', screwdriver, 12).position.y = 2.7;
const tip = shade(new THREE.Mesh(new THREE.ConeGeometry(0.13, 0.35, 4), M.nickel));
tip.rotation.x = Math.PI;
tip.position.y = 0.17;
screwdriver.add(tip);
cyl(0.62, 4.4, M.plastic, 'y', screwdriver, 24).position.y = 7.4;
cyl(0.64, 0.7, M.accent, 'y', screwdriver, 24).position.y = 5.6;
for (let i = 0; i < 8; i++) {
  const rib = box(0.18, 3.4, 0.18, M.rubber, 0, 7.6, 0, screwdriver);
  rib.position.x = Math.cos((i / 8) * Math.PI * 2) * 0.62;
  rib.position.z = Math.sin((i / 8) * Math.PI * 2) * 0.62;
}
screwdriver.visible = false;
const _up = new THREE.Vector3(0, 1, 0);
const _zAxis = new THREE.Vector3(0, 0, 1);
// Put the screwdriver tip on `target`'s head, along the target's local z axis.
function driveScrew(target, spin) {
  target.updateWorldMatrix(true, false);
  const pos = new THREE.Vector3().setFromMatrixPosition(target.matrixWorld);
  const axis = _zAxis.clone().transformDirection(target.matrixWorld);
  screwdriver.position.copy(pos).addScaledVector(axis, 0.15);
  screwdriver.quaternion.setFromUnitVectors(_up, axis);
  screwdriver.rotateY(spin);
  screwdriver.visible = true;
}

// ---------------------------------------------------------------- cables

function cable(points, radius, parent = caseGroup) {
  const curve = new THREE.CatmullRomCurve3(points, false, 'catmullrom', 0.2);
  const tubular = 80;
  const radial = 12;
  const material = M.cable.clone();
  material.map = braidTex.clone();
  material.map.needsUpdate = true;
  material.map.repeat.set(Math.max(8, curve.getLength() * 2), 2);
  const mesh = shade(new THREE.Mesh(new THREE.TubeGeometry(curve, tubular, radius, radial, false), material));
  mesh.userData.indexPerSegment = radial * 6;
  mesh.userData.segments = tubular;
  const plug = rbox(radius * 3.2, radius * 3.2, radius * 3.2, M.dark, radius * 0.4, 0, 0, 0, parent);
  plug.position.copy(points[points.length - 1]);
  mesh.userData.plug = plug;
  parent.add(mesh);
  return mesh;
}
function growCable(mesh, p) {
  const n = Math.floor(mesh.userData.segments * p) * mesh.userData.indexPerSegment;
  mesh.geometry.setDrawRange(0, n);
  mesh.userData.plug.visible = p >= 1;
}

const hasGpu = build.gpu === 'dedicated';
const hasSata = build.storage !== 'm2';
const caseP = (x, y, z) => boardToCase(P(x, y, z));
const psuTop = psuPos.y + 4.3;
const a24 = caseP(L.atx24.x + 0.9, L.atx24.y, SURFACE + 0.7);
const eps = caseP(L.eps.x, L.eps.y - 0.6, SURFACE + 0.6);
const cables = [
  cable([
    new THREE.Vector3(psuFront + 0.2, psuPos.y + 2.5, 7),
    new THREE.Vector3(psuFront + 4, psuTop + 1, 6),
    new THREE.Vector3(a24.x + 4, a24.y - 6, 4),
    new THREE.Vector3(a24.x + 3, a24.y, 2),
    a24,
  ], 0.65),
  cable([
    new THREE.Vector3(psuFront - 3, psuTop, 4),
    new THREE.Vector3(psuFront - 4, psuTop + 1, -1.6),
    new THREE.Vector3(eps.x, boardTopY - 4, -1.6),
    new THREE.Vector3(eps.x, boardTopY + 1.4, -1.2),
    new THREE.Vector3(eps.x, boardTopY + 1.2, 1.6),
    eps,
  ], 0.35),
];
if (hasGpu) {
  const gp = boardToCase(gpu.position.clone().add(gpuPower));
  cables.push(cable([
    new THREE.Vector3(psuFront + 0.2, psuPos.y + 0.5, 12),
    new THREE.Vector3(psuFront + 6, psuTop + 2, 15),
    new THREE.Vector3(gp.x + 2, gp.y - 2, gp.z + 3),
    new THREE.Vector3(gp.x, gp.y, gp.z + 1.5),
    new THREE.Vector3(gp.x, gp.y, gp.z + 0.4),
  ], 0.45));
}
const fp = caseP(L.fpanel.x, L.fpanel.y + 0.3, SURFACE + 0.6);
cables.push(cable([
  new THREE.Vector3(CASE.L / 2 - 0.5, CASE.H / 2 - 6, 3),
  new THREE.Vector3(CASE.L / 2 - 3, boardInCase.y - BH / 2 - 2, 2.5),
  new THREE.Vector3(fp.x + 1, fp.y - 1.2, 1.5),
  fp,
], 0.15));
if (hasSata) {
  const port = caseP(L.sataPort.x + 0.6, L.sataPort.y, SURFACE + 0.4);
  cables.push(cable([
    new THREE.Vector3(sataPos.x - 5.2, sataPos.y + 0.2, sataPos.z + 2),
    new THREE.Vector3(sataPos.x - 7, sataPos.y + 4, sataPos.z),
    new THREE.Vector3(port.x + 3, port.y - 2, 2),
    port,
  ], 0.18));
  cables.push(cable([
    new THREE.Vector3(psuFront + 0.2, psuPos.y + 1, 15),
    new THREE.Vector3(sataPos.x - 8, sataPos.y + 1.5, sataPos.z - 1),
    new THREE.Vector3(sataPos.x - 5.3, sataPos.y + 0.2, sataPos.z - 2),
  ], 0.22));
}

// ---------------------------------------------------------------- poses

const benchPos = new THREE.Vector3(BENCH.x, 6.1, BENCH.z);
const benchQuat = new THREE.Quaternion().setFromEuler(new THREE.Euler(-Math.PI / 2, 0, 0));
const caseWorldPos = boardInCase.clone().add(caseGroup.position);
const caseQuat = new THREE.Quaternion();
const benchMatrix = new THREE.Matrix4().compose(benchPos, benchQuat, new THREE.Vector3(1, 1, 1));
const caseMatrix = new THREE.Matrix4().compose(caseWorldPos, caseQuat, new THREE.Vector3(1, 1, 1));
const caseLocalToWorld = (v) => v.clone().add(caseGroup.position);

function setBoardPose(pos, quat) {
  boardGroup.position.copy(pos);
  boardGroup.quaternion.copy(quat);
}

// ---------------------------------------------------------------- step animations

const stepIndex = Object.fromEntries(steps.map((s, i) => [s.anim, i]));
const after = (anim, current) => stepIndex[anim] !== undefined && stepIndex[anim] <= current;

const ANIMS = {
  prep: {
    objects: [],
    apply(t) {
      const p = seg(t, 0, 0.6);
      setBoardPose(benchPos.clone().add(new THREE.Vector3(0, (1 - p) * 10, 0)), benchQuat);
      moboStripe.visible = moboBox.visible;
    },
    focus: () => ({ target: benchPos.clone(), offset: [0, 44, 34] }),
  },
  cpu: {
    objects: [cpu],
    apply(t, phase) {
      const lift = seg(t, 0, 0.15) - seg(t, 0.85, 1);
      leverPivot.rotation.x = lift * (Math.PI / 2);
      if (plate) plate.rotation.x = -(seg(t, 0.12, 0.27) - seg(t, 0.68, 0.82)) * (Math.PI * 0.62);
      // The CPU arrives tilted so its pins / lands are visible, levels out, then drops straight in.
      const drop = seg(t, 0.3, 0.66);
      cpu.position.z = socketTop + (1 - drop) * 4.5;
      cpu.rotation.set(-(1 - seg(t, 0.28, 0.52)) * 1.9, 0, (1 - drop) * 0.4);
      if (pnpCover) {
        const pop = seg(t, 0.86, 0.98);
        pnpCover.position.set(pop * 3, -SH / 2, pop * 2.5);
        pnpCover.rotation.y = pop * 0.5;
        pnpCover.visible = phase === 'before' || (phase === 'active' && t < 0.98);
      }
    },
    focus: () => ({ target: sock.clone().add(new THREE.Vector3(0, 0, 1.5)).applyMatrix4(benchMatrix), offset: [6, 17, 17] }),
  },
  m2: {
    objects: [m2, m2Screw],
    apply(t, phase) {
      const slide = seg(t, 0, 0.42);
      const press = seg(t, 0.45, 0.62);
      const screw = seg(t, 0.66, 0.95);
      m2.position.x = m2Pos.x + (1 - slide) * 3;
      m2.position.z = m2Pos.z + (1 - slide) * 1.4;
      m2.rotation.y = -0.52 * (1 - press);
      m2Screw.position.set(m2Pos.x + 8, m2Pos.y, SURFACE + 0.4 + (1 - screw) * 3);
      m2Screw.rotation.z = screw * Math.PI * 6;
      if (phase === 'active' && t > 0.6 && t < 0.98) driveScrew(m2Screw, screw * Math.PI * 6);
    },
    focus: () => ({ target: m2Pos.clone().add(new THREE.Vector3(4, 0, 0)).applyMatrix4(benchMatrix), offset: [6, 24, 20] }),
  },
  ram: {
    objects: sticks,
    apply(t, phase) {
      const open = seg(t, 0, 0.18) - seg(t, 0.78, 0.92);
      for (const clip of clips) {
        if (!used.includes(clip.slot)) continue;
        clip.pivot.rotation.x = clip.end * -open * 0.7;
      }
      sticks.forEach((stick, i) => {
        const drop = seg(t, 0.22 + i * 0.07, 0.62 + i * 0.05);
        stick.position.z = SURFACE + 2.05 + (1 - drop) * 9;
      });
    },
    focus: () => ({ target: slotPositions[Math.min(1, slotPositions.length - 1)].clone().applyMatrix4(benchMatrix), offset: [12, 28, 24] }),
  },
  cooler: {
    objects: [cooler, paste],
    apply(t) {
      const dot = seg(t, 0, 0.22);
      paste.scale.set(dot, dot, dot * 0.4);
      const drop = seg(t, 0.28, 0.82);
      cooler.position.z = CPU_TOP + (1 - drop) * 16 + (1 - seg(t, 0.82, 1)) * 0.25 * drop;
    },
    focus: () => ({
      target: sock.clone().add(new THREE.Vector3(0, 0, 5)).applyMatrix4(after('board', current) ? caseMatrix : benchMatrix),
      offset: after('board', current) ? [14, 8, 38] : [18, 24, 30],
    }),
  },
  standoffs: {
    objects: [...standoffs, ioShield],
    apply(t) {
      standoffs.forEach((s, i) => {
        const p = seg(t, i * 0.05, 0.3 + i * 0.05);
        s.position.z = 0.45 + (1 - p) * 4;
        s.rotation.y = p * Math.PI * 4;
      });
      const io = seg(t, 0.62, 0.95);
      ioShield.position.x = ioShieldPos.x - (1 - io) * 8;
    },
    focus: () => ({ target: caseLocalToWorld(boardInCase), offset: [16, 6, 54] }),
  },
  psu: {
    objects: [psu],
    apply(t) {
      const inSide = seg(t, 0, 0.5);
      const back = seg(t, 0.5, 0.85);
      psu.position.set(psuPos.x + (1 - back) * 6, psuPos.y, psuPos.z + (1 - inSide) * 14);
    },
    focus: () => ({ target: caseLocalToWorld(psuPos), offset: [18, 10, 42] }),
  },
  radiator: {
    objects: [radiator],
    apply(t) {
      radiator.position.y = CASE.H / 2 - 1.65 + (1 - seg(t, 0, 0.75)) * 14;
    },
    focus: () => ({ target: caseLocalToWorld(radiator.position.clone().setY(CASE.H / 2 - 4)), offset: [16, 16, 44] }),
  },
  board: {
    objects: [],
    outlineTargets: [pcbMesh],
    apply(t, phase) {
      moboBox.visible = phase !== 'after' && t < 0.3;
      moboStripe.visible = moboBox.visible;
      if (phase === 'before') return;
      const lift = seg(t, 0, 0.22);
      const swing = seg(t, 0.22, 0.66);
      const push = seg(t, 0.68, 0.86);
      const seat = seg(t, 0.86, 1);
      const raised = benchPos.clone().add(new THREE.Vector3(0, 16 * lift, 0));
      const front = caseWorldPos.clone().add(new THREE.Vector3(1.6, 0, 16));
      const pos = raised.clone().lerp(front, swing);
      pos.z = lerp(pos.z, caseWorldPos.z, push);
      pos.x = lerp(pos.x, caseWorldPos.x, seat);
      if (t >= 1) pos.copy(caseWorldPos);
      setBoardPose(pos, benchQuat.clone().slerp(caseQuat, swing));
    },
    focus: () => ({ target: caseWorldPos.clone().lerp(benchPos, 0.5), offset: [0, 34, 92] }),
  },
  pump: {
    objects: [pump, paste, ...tubes],
    apply(t) {
      const dot = seg(t, 0, 0.22);
      paste.scale.set(dot, dot, dot * 0.4);
      pump.position.z = CPU_TOP + (1 - seg(t, 0.28, 0.75)) * 12;
      const grow = seg(t, 0.75, 1);
      for (const tube of tubes) {
        tube.visible = grow > 0;
        tube.geometry.setDrawRange(0, Math.floor(grow * tube.userData.segments) * tube.userData.indexPerSegment);
      }
    },
    focus: () => ({ target: sock.clone().add(new THREE.Vector3(3, 0, 3)).applyMatrix4(caseMatrix), offset: [12, -2, 34] }),
  },
  sata: {
    objects: [sata],
    apply(t) {
      sata.position.z = sataPos.z + (1 - seg(t, 0, 0.7)) * 16;
    },
    focus: () => ({ target: caseLocalToWorld(sataPos), offset: [14, 12, 36] }),
  },
  gpu: {
    objects: [gpu, ...gpuScrews],
    apply(t, phase) {
      for (const cover of slotCovers.slice(0, 2)) {
        const p = seg(t, 0, 0.22);
        cover.position.z = 7.5 + p * 12;
        cover.visible = p < 1;
      }
      const drop = seg(t, 0.25, 0.6);
      const click = Math.sin(seg(t, 0.6, 0.7) * Math.PI) * 0.25;
      gpu.position.z = SURFACE + (1 - drop) * 18 + click;
      pcieLatch.rotation.y = click * 1.4;
      // Bracket screws go in one after the other.
      gpuScrews.forEach((s, i) => {
        const a = 0.72 + i * 0.13;
        const p = seg(t, a, a + 0.12);
        s.position.z = gpuScrewPos[i].z + (1 - p) * 2.5;
        s.rotation.z = p * Math.PI * 5;
        s.visible = phase !== 'before' && t >= a - 0.02;
        if (phase === 'active' && t >= a - 0.02 && t < a + 0.13) driveScrew(s, p * Math.PI * 5);
      });
    },
    focus: () => ({ target: P(12, L.pcieY, 5).applyMatrix4(caseMatrix), offset: [18, 6, 46] }),
  },
  cables: {
    objects: cables,
    apply(t, phase) {
      cables.forEach((c, i) => {
        growCable(c, seg(t, i * 0.1, 0.55 + i * 0.08));
        c.material.emissive.copy(M.accent.color).multiplyScalar(phase === 'active' ? 0.45 : 0);
      });
    },
    focus: () => ({ target: caseLocalToWorld(new THREE.Vector3(0, -2, 4)), offset: [24, 8, 62] }),
  },
  boot: {
    objects: [sideGlass],
    apply(t) {
      const slide = seg(t, 0, 0.45);
      sideGlass.position.z = CASE.D + 0.15 + (1 - slide) * 20;
      sideGlass.material.opacity = 0.16 * slide;
      const glow = seg(t, 0.5, 0.65);
      M.led.emissive.copy(M.accent.color).multiplyScalar(glow * 1.4);
      M.accent.emissive.copy(M.accent.color).multiplyScalar(glow * 0.6);
    },
    focus: () => ({ target: caseLocalToWorld(new THREE.Vector3(0, 0, 8)), offset: [36, 14, 74] }),
  },
};

// Cables start hidden; the side glass is only on in the last step.
for (const c of cables) growCable(c, 0);

const outlines = steps.map((step) => {
  const anim = ANIMS[step.anim];
  if (!anim || step.anim === 'cables' || step.anim === 'boot' || step.anim === 'prep') return [];
  return (anim.outlineTargets || anim.objects).flatMap(addOutline);
});

// Hide parts this build doesn't have (e.g. no graphics card, no AIO).
for (const [name, anim] of Object.entries(ANIMS)) {
  if (stepIndex[name] === undefined) for (const obj of anim.objects) obj.visible = false;
}
const pasteStep = stepIndex.cooler ?? stepIndex.pump;

// ---------------------------------------------------------------- camera

let current = (window.buildbenchGuide && window.buildbenchGuide.index) || 0;
let elapsed = 0;
let playing = !reducedMotion;
let cameraTween = null;

function focusFor(index) {
  const anim = ANIMS[steps[index].anim];
  const f = anim.focus();
  const aspect = canvas.clientWidth / Math.max(1, canvas.clientHeight);
  const scale = aspect < 1 ? 1.25 / Math.max(aspect, 0.55) : aspect < 1.3 ? 1.15 : 1;
  const offset = new THREE.Vector3(...f.offset).multiplyScalar(scale);
  return { target: f.target, position: f.target.clone().add(offset) };
}

function flyTo(index, instant = false) {
  const { target, position } = focusFor(index);
  if (instant || reducedMotion) {
    controls.target.copy(target);
    camera.position.copy(position);
    cameraTween = null;
    return;
  }
  cameraTween = {
    fromTarget: controls.target.clone(),
    fromPos: camera.position.clone(),
    target,
    position,
    t: 0,
  };
}

// ---------------------------------------------------------------- labels

const LABELS = {
  board: build.board_name || 'Motherboard',
  cpu: build.cpu_name || 'CPU',
  m2: build.storage_name || 'M.2 SSD',
  ram: build.ram_name || 'Memory',
  cooler: build.cooler_name || 'CPU cooler',
  pump: build.cooler_name || 'AIO pump block',
  radiator: build.cooler_name || 'AIO radiator',
  case: build.case_name || 'Case',
  psu: build.psu_name || 'Power supply',
  sata: build.storage_name || 'SATA SSD',
  gpu: build.gpu_name || 'Graphics card',
  cables: 'Power & front-panel cables',
};

function updateLabel() {
  const step = steps[current];
  const anchor = focusFor(current).target.clone().add(new THREE.Vector3(0, 3, 0)).project(camera);
  const inView = anchor.z < 1 && Math.abs(anchor.x) < 0.95 && Math.abs(anchor.y) < 0.95;
  labelEl.hidden = !inView;
  if (!inView) return;
  labelEl.textContent = LABELS[step.part] || step.title;
  labelEl.style.transform = `translate(${(anchor.x * 0.5 + 0.5) * canvas.clientWidth}px, ${(-anchor.y * 0.5 + 0.5) * canvas.clientHeight}px) translate(-50%, -140%)`;
}

// ---------------------------------------------------------------- frame loop

function applyStep(index, t) {
  screwdriver.visible = false;
  caseGroup.visible = after('standoffs', index);
  steps.forEach((step, i) => {
    const anim = ANIMS[step.anim];
    if (!anim) return;
    const phase = i < index ? 'after' : i === index ? 'active' : 'before';
    const value = phase === 'after' ? 1 : phase === 'active' ? t : 0;
    for (const obj of anim.objects) obj.visible = phase !== 'before';
    anim.apply(value, phase);
    for (const line of outlines[i]) line.visible = phase === 'active';
  });
  // Paste is shared by the cooler and pump steps; once the cooler is on it is covered.
  if (index > pasteStep) paste.visible = false;
}

function resize() {
  const { clientWidth: w, clientHeight: h } = canvas;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
new ResizeObserver(() => { resize(); }).observe(stage);

const clock = new THREE.Clock();
function frame() {
  const dt = Math.min(clock.getDelta(), 0.1);
  if (playing) {
    elapsed += dt;
    // With reduced motion, "Replay" plays once and stops on the final frame.
    if (reducedMotion && elapsed > ANIM_SECONDS) setPlaying(false);
    else if (elapsed > ANIM_SECONDS + HOLD_SECONDS) elapsed = 0;
  }
  const t = reducedMotion && !playing ? 1 : clamp01(elapsed / ANIM_SECONDS);
  applyStep(current, t);

  const spinning = steps[current].anim === 'boot' && t > 0.6;
  if (spinning) for (const rotor of rotors) rotor.rotateZ(dt * 9);
  outlineMat.opacity = 0.55 + 0.4 * Math.sin(performance.now() / 260);

  if (cameraTween) {
    cameraTween.t = Math.min(1, cameraTween.t + dt / 1.1);
    const p = ease(cameraTween.t);
    controls.target.lerpVectors(cameraTween.fromTarget, cameraTween.target, p);
    camera.position.lerpVectors(cameraTween.fromPos, cameraTween.position, p);
    if (cameraTween.t >= 1) cameraTween = null;
  }
  controls.update();
  renderer.render(scene, camera);
  updateLabel();
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------- controls

const playBtn = document.getElementById('play');
function setPlaying(value) {
  playing = value;
  playBtn.classList.toggle('is-paused', !playing);
  playBtn.setAttribute('aria-label', playing ? 'Pause animation' : 'Play animation');
}
playBtn.addEventListener('click', () => setPlaying(!playing));
document.getElementById('replay').addEventListener('click', () => {
  elapsed = 0;
  setPlaying(true);
});
document.getElementById('reset-view').addEventListener('click', () => flyTo(current));
controls.addEventListener('start', () => { cameraTween = null; });

document.addEventListener('guide:step', (event) => {
  current = event.detail.index;
  elapsed = 0;
  if (!reducedMotion) setPlaying(true);
  flyTo(current);
});

resize();
setPlaying(playing);
flyTo(current, true);
stage.dataset.ready = '1';
frame();
