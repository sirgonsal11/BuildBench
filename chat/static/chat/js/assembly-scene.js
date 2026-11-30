// 3D assembly scene for the guide page (Three.js, loaded from a CDN via the
// import map in assembly_guide.html).
//
// Every part is built from simple shapes and laid out in centimetres. Each
// guide step has an animation `apply(t, phase)`: t runs 0 → 1 while the step is
// active, and steps before / after the current one are drawn at t = 0 / t = 1,
// so the build visibly comes together as the user moves through the guide.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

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

const mat = (color, opts = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.7, metalness: 0.1, ...opts });
const M = {
  pcb: mat(0x1d3a2c, { roughness: 0.85 }),
  pcbDrive: mat(0x14251c, { roughness: 0.8 }),
  dark: mat(0x232428, { roughness: 0.6 }),
  slot: mat(0x34363b, { roughness: 0.55 }),
  metal: mat(0xb9bdc3, { roughness: 0.35, metalness: 0.65 }),
  heatsink: mat(0x6c7178, { roughness: 0.45, metalness: 0.55 }),
  gold: mat(0xc9a227, { roughness: 0.35, metalness: 0.8 }),
  copper: mat(0xb87333, { roughness: 0.35, metalness: 0.75 }),
  brass: mat(0xb39058, { roughness: 0.4, metalness: 0.7 }),
  socketAm4: mat(0xd9d5ca, { roughness: 0.7 }),
  paste: mat(0xcfd2d6, { roughness: 0.3, metalness: 0.2 }),
  caseMetal: mat(0x4a4d53, { roughness: 0.6, metalness: 0.3 }),
  tray: mat(0x3d4046, { roughness: 0.7, metalness: 0.2 }),
  box: mat(0x2f3034, { roughness: 0.9 }),
  fan: mat(0x1b1c1f, { roughness: 0.5 }),
  cable: mat(0x18191b, { roughness: 0.8 }),
  glass: new THREE.MeshPhysicalMaterial({ color: 0xa7b6bd, transparent: true, opacity: 0.16, roughness: 0.05, metalness: 0, depthWrite: false }),
  accent: mat(0x4fae7f, { roughness: 0.4, emissive: 0x000000 }),
  led: mat(0x4fae7f, { emissive: 0x000000, roughness: 0.3 }),
};
const outlineMat = new THREE.LineBasicMaterial({ color: 0x4fae7f, transparent: true, opacity: 0.9, depthTest: true });

function box(w, h, d, material, x = 0, y = 0, z = 0, parent) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
  mesh.position.set(x, y, z);
  mesh.castShadow = mesh.receiveShadow = !material.transparent;
  if (parent) parent.add(mesh);
  return mesh;
}

// Cylinder whose axis runs along 'x', 'y' or 'z'.
function cyl(r, len, material, axis = 'z', parent, segments = 28) {
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(r, r, len, segments), material);
  if (axis === 'z') mesh.rotation.x = Math.PI / 2;
  if (axis === 'x') mesh.rotation.z = Math.PI / 2;
  mesh.castShadow = mesh.receiveShadow = true;
  if (parent) parent.add(mesh);
  return mesh;
}

function group(parent, x = 0, y = 0, z = 0) {
  const g = new THREE.Group();
  g.position.set(x, y, z);
  if (parent) parent.add(g);
  return g;
}

const rotors = [];
// A fan: frame plus a spinning rotor. `axis` is the airflow axis.
function fan(size, thickness, axis, parent) {
  const g = group(parent);
  const frameDims = axis === 'x' ? [thickness, size, size] : axis === 'y' ? [size, thickness, size] : [size, size, thickness];
  const frameMat = new THREE.MeshStandardMaterial({ color: 0x1b1c1f, roughness: 0.5, transparent: true, opacity: 0.55 });
  box(...frameDims, frameMat, 0, 0, 0, g);
  const rotor = group(g);
  const hub = cyl(size * 0.14, thickness * 1.02, M.dark, 'z', rotor);
  hub.castShadow = false;
  for (let i = 0; i < 7; i++) {
    const blade = group(rotor);
    const bladeMesh = box(size * 0.07, size * 0.36, thickness * 0.5, M.slot, 0, size * 0.25, 0, blade);
    bladeMesh.rotation.y = 0.5;
    blade.rotation.z = (i / 7) * Math.PI * 2;
  }
  // Blades are built facing z; turn the rotor to face the airflow axis.
  if (axis === 'x') rotor.rotation.y = Math.PI / 2;
  if (axis === 'y') rotor.rotation.x = Math.PI / 2;
  rotor.userData.spinAxis = 'z';
  rotors.push(rotor);
  // Slightly lift blades off the frame face so they read as a rotor.
  const faceOffset = thickness * 0.02;
  if (axis === 'x') rotor.position.x = faceOffset; else if (axis === 'y') rotor.position.y = -faceOffset; else rotor.position.z = faceOffset;
  return g;
}

function addOutline(object) {
  const lines = [];
  object.traverse((child) => {
    if (!child.isMesh || child.material.transparent || child.userData.noOutline) return;
    const line = new THREE.LineSegments(new THREE.EdgesGeometry(child.geometry, 35), outlineMat);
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

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(38, 1, 0.5, 1200);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.minDistance = 10;
controls.maxDistance = 180;
controls.maxPolarAngle = Math.PI * 0.49;

scene.add(new THREE.HemisphereLight(0xf4f1ea, 0x4a4a46, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(40, 90, 60);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { left: -70, right: 70, top: 70, bottom: -70, near: 10, far: 250 });
sun.shadow.bias = -0.0005;
scene.add(sun);
const fill = new THREE.DirectionalLight(0xdfe8ff, 0.5);
fill.position.set(-50, 30, -20);
scene.add(fill);

const floor = new THREE.Mesh(new THREE.PlaneGeometry(400, 400), new THREE.ShadowMaterial({ opacity: 0.18 }));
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

const boardGroup = group(scene);
const pcbMesh = box(BW, BH, SURFACE, M.pcb, 0, 0, SURFACE / 2, boardGroup);
for (const [x, y] of holes) {
  const ring = cyl(0.36, 0.03, M.metal, 'z', boardGroup, 16);
  ring.position.copy(P(x, y, SURFACE + 0.015));
}
// Rear I/O shroud, VRM heatsinks, chipset, headers.
const ioH = itx ? 12.5 : 15;
box(2.6, ioH, 3.6, M.dark, ...P(1.3, 0.8 + ioH / 2, SURFACE + 1.8).toArray(), boardGroup);
if (itx) {
  box(1.4, 8, 2, M.heatsink, ...P(3.8, 6.8, SURFACE + 1).toArray(), boardGroup);
} else {
  box(2, 9, 2, M.heatsink, ...P(4.4, 7.5, SURFACE + 1).toArray(), boardGroup);
  box(7.5, 1.6, 2, M.heatsink, ...P(9.2, 2.5, SURFACE + 1).toArray(), boardGroup);
  box(4.6, 4.6, 1, M.heatsink, ...P(BW - 6.2, BH - 6.5, SURFACE + 0.5).toArray(), boardGroup);
}
box(1.6, 5.4, 1.4, M.dark, ...P(L.atx24.x, L.atx24.y, SURFACE + 0.7).toArray(), boardGroup);
box(1.9, 0.9, 1.2, M.dark, ...P(L.eps.x, L.eps.y, SURFACE + 0.6).toArray(), boardGroup);
box(2, 0.5, 0.6, M.dark, ...P(L.fpanel.x, L.fpanel.y, SURFACE + 0.3).toArray(), boardGroup);
box(0.9, 1.2, 0.8, M.dark, ...P(L.sataPort.x, L.sataPort.y, SURFACE + 0.4).toArray(), boardGroup);

// PCIe slots (x16 first, then shorter ones on larger boards).
const pcieSlot = box(8.9, 0.75, 1.1, M.slot, ...P(3.5 + 4.45, L.pcieY, SURFACE + 0.55).toArray(), boardGroup);
const extraSlots = build.board === 'atx' ? 2 : build.board === 'matx' ? 1 : 0;
for (let i = 1; i <= extraSlots; i++) {
  box(i === 1 ? 3 : 8.9, 0.75, 1.1, M.slot, ...P(3.5 + (i === 1 ? 1.5 : 4.45), L.pcieY + i * 4.06, SURFACE + 0.55).toArray(), boardGroup);
}
const pcieLatch = box(0.6, 1, 1.1, M.slot, ...P(12.7, L.pcieY, SURFACE + 0.55).toArray(), boardGroup);

// Socket, lever and (except AM4) load plate.
const am4 = build.socket === 'am4';
const sock = P(L.socket.x, L.socket.y);
const socketTop = SURFACE + (am4 ? 0.6 : 0.45);
if (am4) {
  box(4.8, 4.8, 0.6, M.socketAm4, sock.x, sock.y, SURFACE + 0.3, boardGroup);
} else {
  box(5.2, 5.2, 0.45, M.dark, sock.x, sock.y, SURFACE + 0.225, boardGroup);
  box(4, 4, 0.06, M.gold, sock.x, sock.y, socketTop, boardGroup);
}
const leverPivot = group(boardGroup, sock.x + 2.9, sock.y - 2.6, socketTop);
cyl(0.09, 5.2, M.metal, 'y', leverPivot).position.y = 2.6;
let plate = null;
if (!am4) {
  plate = group(boardGroup, sock.x, sock.y + 2.6, socketTop + 0.1);
  for (const [w, h, x, y] of [[5.2, 0.4, 0, -0.2], [5.2, 0.4, 0, -5], [0.4, 5.2, -2.4, -2.6], [0.4, 5.2, 2.4, -2.6]]) {
    box(w, h, 0.1, M.metal, x, y, 0, plate);
  }
}

// RAM slots and clips.
const slotPositions = [];
const clips = [];
for (let i = 0; i < L.slots; i++) {
  const x = L.ramX0 + i * 0.95;
  const centre = P(x, 1.6 + 6.65);
  slotPositions.push(centre);
  box(0.55, 13.3, 0.7, M.slot, centre.x, centre.y, SURFACE + 0.35, boardGroup);
  for (const end of [1, -1]) {
    const pivot = group(boardGroup, centre.x, centre.y + end * 6.65, SURFACE);
    box(0.55, 0.5, 1, M.slot, 0, end * 0.25, 0.5, pivot);
    clips.push({ pivot, end, slot: i });
  }
}

// M.2 connector.
const m2Pos = P(L.m2.x, L.m2.y, SURFACE + 0.35);
box(0.6, 2.4, 0.55, M.dark, m2Pos.x - 0.3, m2Pos.y, SURFACE + 0.27, boardGroup);
cyl(0.25, 0.4, M.brass, 'z', boardGroup, 12).position.set(m2Pos.x + 8, m2Pos.y, SURFACE + 0.2);

// ---------------------------------------------------------------- parts on the board

// CPU
const cpu = group(boardGroup, sock.x, sock.y, socketTop);
box(4, 4, 0.12, M.pcbDrive, 0, 0, 0.06, cpu);
box(3.6, 3.6, 0.25, M.metal, 0, 0, 0.245, cpu);
const tri = new THREE.Mesh(new THREE.ShapeGeometry(new THREE.Shape([new THREE.Vector2(0, 0), new THREE.Vector2(0.6, 0), new THREE.Vector2(0, 0.6)])), M.gold);
tri.position.set(-1.95, -1.95, 0.125);
cpu.add(tri);
const CPU_TOP = socketTop + 0.37;

// RAM sticks in the recommended slots.
const used = L.slots === 2
  ? (data.ram_sticks === 1 ? [0] : [0, 1])
  : data.ram_sticks === 1 ? [1] : data.ram_sticks === 2 ? [1, 3] : [0, 1, 2, 3];
const sticks = used.map((slot) => {
  const g = group(boardGroup, slotPositions[slot].x, slotPositions[slot].y, SURFACE + 2.05);
  box(0.12, 13.3, 3.1, M.pcbDrive, 0, 0, -0.1, g);
  box(0.7, 13.1, 2.9, M.dark, 0, 0, 0.1, g);
  box(0.72, 13.1, 0.35, M.accent, 0, 0, 1.55, g);
  return g;
});

// M.2 drive (pivots at the connector end).
const m2 = group(boardGroup, m2Pos.x, m2Pos.y, m2Pos.z);
box(8, 2.2, 0.1, M.pcbDrive, 4, 0, 0, m2);
box(1.8, 1.6, 0.18, M.dark, 2.2, 0, 0.12, m2);
box(2.4, 1.6, 0.18, M.dark, 5.2, 0, 0.12, m2);
box(1.2, 1.2, 0.05, M.accent, 7, 0, 0.08, m2);
const m2Screw = cyl(0.28, 0.3, M.metal, 'z', boardGroup, 12);

// Cooler (air tower, stock, or AIO pump) with thermal paste.
const paste = new THREE.Mesh(new THREE.SphereGeometry(0.55, 20, 12), M.paste);
paste.position.set(sock.x, sock.y, CPU_TOP);
paste.scale.set(1, 1, 0.4);
boardGroup.add(paste);

const cooler = group(boardGroup, sock.x, sock.y, CPU_TOP);
if (build.cooler === 'air') {
  box(4.2, 4.2, 0.8, M.copper, 0, 0, 0.4, cooler);
  for (let i = 0; i < 4; i++) cyl(0.3, 13, M.copper, 'z', cooler, 12).position.set(-0.9 + i * 0.6, 0, 7.2);
  for (let i = 0; i < 28; i++) box(5, 12.4, 0.12, M.heatsink, 0, 0, 2.6 + i * 0.47, cooler);
  box(5.1, 12.5, 0.6, M.metal, 0, 0, 15.9, cooler);
  const f = fan(12, 2.5, 'x', cooler);
  f.position.set(3.8, 0, 9);
} else if (build.cooler === 'stock') {
  const body = cyl(4.6, 3.4, M.heatsink, 'z', cooler, 40);
  body.position.z = 1.9;
  const f = fan(8.4, 1.2, 'z', cooler);
  f.position.z = 4.2;
  f.children[0].visible = false;
}
const pump = group(boardGroup, sock.x, sock.y, CPU_TOP);
if (build.cooler === 'aio') {
  cyl(2.9, 3.2, M.dark, 'z', pump, 40).position.z = 1.6;
  cyl(2.95, 0.3, M.accent, 'z', pump, 40).position.z = 3.1;
  cyl(0.6, 1.4, M.dark, 'x', pump, 12).position.set(3, 0.9, 2);
  cyl(0.6, 1.4, M.dark, 'x', pump, 12).position.set(3, -0.9, 2);
}

// Graphics card in the top PCIe slot.
const gpu = group(boardGroup, -BW / 2, BH / 2 - L.pcieY, SURFACE);
const GPU = { len: 28, height: 11.6 };
box(GPU.len - 1, 0.16, GPU.height - 0.6, M.pcbDrive, -1.1 + GPU.len / 2, -0.1, 0.6 + (GPU.height - 0.6) / 2, gpu);
box(GPU.len, 3.7, GPU.height, M.dark, -1.1 + GPU.len / 2, -2.1, 0.8 + GPU.height / 2, gpu);
box(GPU.len - 2, 0.3, 0.4, M.accent, -1.1 + GPU.len / 2, -1.1, 0.8 + GPU.height + 0.05, gpu);
box(0.1, 4.6, 12.4, M.metal, -1.15, -2, 6.6, gpu);
for (const fx of [7, 19]) {
  const f = fan(9, 0.8, 'y', gpu);
  f.position.set(-1.1 + fx, -4.05, 0.8 + GPU.height / 2);
}
const gpuPower = new THREE.Vector3(-1.1 + GPU.len / 2 + 7, -1.5, 0.8 + GPU.height + 0.4);
box(2.4, 1, 0.8, M.slot, gpuPower.x, gpuPower.y, gpuPower.z, gpu);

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
const caseEdges = new THREE.LineBasicMaterial({ color: 0x888888, transparent: true, opacity: 0.5 });
for (const panel of casePanels) {
  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(panel.geometry), caseEdges);
  panel.add(edges);
}
for (const [x, z] of [[-18, 3], [18, 3], [-18, 19], [18, 19]]) {
  box(3, 1, 2, M.dark, x, -CASE.H / 2 - 0.5, z, caseGroup);
}
const powerLed = new THREE.Mesh(new THREE.SphereGeometry(0.35, 12, 8), M.led);
powerLed.position.set(CASE.L / 2 + 0.2, CASE.H / 2 - 3, CASE.D - 3);
caseGroup.add(powerLed);
box(0.3, 1.4, 1.4, M.dark, CASE.L / 2 + 0.2, CASE.H / 2 - 5, CASE.D - 3, caseGroup);

const sideGlass = box(CASE.L - 0.4, CASE.H - 0.4, 0.3, M.glass, 0, 0, CASE.D + 0.15, caseGroup);
sideGlass.userData.noOutline = true;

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

// Standoffs and I/O shield.
const standoffs = holes.map(([x, y]) => {
  const s = cyl(0.3, 0.9, M.brass, 'z', caseGroup, 6);
  const p = boardToCase(P(x, y, 0));
  s.position.set(p.x, p.y, 0.45);
  return s;
});
const ioShieldPos = new THREE.Vector3(-CASE.L / 2 + 0.25, boardInCase.y + BH / 2 - 0.8 - ioH / 2, boardInCase.z + SURFACE + 1.8);
const ioShield = box(0.12, ioH + 0.6, 4.4, M.metal, ioShieldPos.x, ioShieldPos.y, ioShieldPos.z, caseGroup);

// Power supply (bottom rear, fan down).
const psuPos = new THREE.Vector3(-CASE.L / 2 + 0.5 + 7, -CASE.H / 2 + 0.3 + 4.3, 11);
const psu = group(caseGroup, psuPos.x, psuPos.y, psuPos.z);
box(14, 8.6, 15, M.dark, 0, 0, 0, psu);
const psuFan = fan(12, 0.3, 'y', psu);
psuFan.position.y = -4.4;
box(0.2, 1.4, 2.4, M.slot, -7.1, 2.5, -4, psu);
if (build.psu === 'modular') {
  for (let i = 0; i < 4; i++) box(0.3, 1.2, 2.4, M.slot, 7.1, 2.5 - (i % 2) * 2, -4 + Math.floor(i / 2) * 5, psu);
}
const psuFront = psuPos.x + 7.2;

// AIO radiator at the top, plus tubes.
const radiator = group(caseGroup, -4, CASE.H / 2 - 0.3 - 1.35, 13);
let tubes = [];
if (build.cooler === 'aio') {
  box(27.5, 2.7, 12, M.dark, 0, 0, 0, radiator);
  for (const fx of [-6.5, 6.5]) {
    const f = fan(12, 2.5, 'y', radiator);
    f.position.set(fx, -2.7, 0);
  }
  const pumpCase = boardToCase(new THREE.Vector3(sock.x + 3.4, sock.y, CPU_TOP + 2));
  tubes = [0.9, -0.9].map((dy) => {
    const start = new THREE.Vector3(pumpCase.x, pumpCase.y + dy, pumpCase.z);
    const end = new THREE.Vector3(radiator.position.x + 13, radiator.position.y - 1, radiator.position.z + dy * 2);
    const curve = new THREE.CatmullRomCurve3([
      start,
      start.clone().add(new THREE.Vector3(4, 0, 2)),
      new THREE.Vector3(end.x + 2, end.y - 6, end.z - 1),
      end,
    ]);
    const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, 48, 0.55, 10, false), M.cable);
    tube.castShadow = true;
    caseGroup.add(tube);
    return tube;
  });
}

// 2.5" SATA SSD on the case floor near the front.
const sataPos = new THREE.Vector3(CASE.L / 2 - 8, -CASE.H / 2 + 0.5, 8);
const sata = group(caseGroup, sataPos.x, sataPos.y, sataPos.z);
box(10, 0.7, 7, M.dark, 0, 0, 0, sata);
box(5, 0.05, 3.5, M.accent, 0, 0.36, 0, sata);

// Motherboard box (the "bench").
const BENCH = new THREE.Vector3(52, 0, 16);
const moboBox = box(30, 6, 36, M.box, BENCH.x, 3, BENCH.z, scene);
const moboStripe = box(30.1, 0.4, 36.1, M.accent, BENCH.x, 4.6, BENCH.z, scene);

// ---------------------------------------------------------------- cables

function cable(points, radius, parent = caseGroup) {
  const curve = new THREE.CatmullRomCurve3(points, false, 'catmullrom', 0.2);
  const tubular = 80;
  const radial = 8;
  const mesh = new THREE.Mesh(new THREE.TubeGeometry(curve, tubular, radius, radial, false), M.cable.clone());
  mesh.castShadow = true;
  mesh.userData.indexPerSegment = radial * 6;
  mesh.userData.segments = tubular;
  const plug = box(radius * 3.2, radius * 3.2, radius * 3.2, M.slot, 0, 0, 0, parent);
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
const boardTopY = boardInCase.y + BH / 2;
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
    apply(t) {
      const lift = seg(t, 0, 0.15) - seg(t, 0.85, 1);
      leverPivot.rotation.x = lift * (Math.PI / 2);
      if (plate) plate.rotation.x = -(seg(t, 0.12, 0.27) - seg(t, 0.68, 0.82)) * (Math.PI * 0.62);
      const drop = seg(t, 0.3, 0.66);
      cpu.position.z = socketTop + (1 - drop) * 7;
      cpu.rotation.z = (1 - drop) * 0.4;
    },
    focus: () => ({ target: sock.clone().applyMatrix4(benchMatrix), offset: [8, 26, 22] }),
  },
  m2: {
    objects: [m2, m2Screw],
    apply(t) {
      const slide = seg(t, 0, 0.42);
      const press = seg(t, 0.45, 0.62);
      const screw = seg(t, 0.66, 0.95);
      m2.position.x = m2Pos.x + (1 - slide) * 3;
      m2.position.z = m2Pos.z + (1 - slide) * 1.4;
      m2.rotation.y = -0.52 * (1 - press);
      m2Screw.position.set(m2Pos.x + 8, m2Pos.y, SURFACE + 0.6 + (1 - screw) * 3);
      m2Screw.rotation.y = screw * Math.PI * 6;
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
        tube.geometry.setDrawRange(0, Math.floor(grow * 48) * 60);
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
    objects: [gpu],
    apply(t) {
      for (const cover of slotCovers.slice(0, 2)) {
        const p = seg(t, 0, 0.28);
        cover.position.z = 7.5 + p * 12;
        cover.visible = p < 1;
      }
      const drop = seg(t, 0.32, 0.8);
      const click = Math.sin(seg(t, 0.8, 1) * Math.PI) * 0.25;
      gpu.position.z = SURFACE + (1 - drop) * 18 + click;
      pcieLatch.rotation.y = click * 1.4;
    },
    focus: () => ({ target: P(12, L.pcieY, 5).applyMatrix4(caseMatrix), offset: [18, 6, 46] }),
  },
  cables: {
    objects: cables,
    apply(t, phase) {
      cables.forEach((c, i) => {
        growCable(c, seg(t, i * 0.1, 0.55 + i * 0.08));
        c.material.color.copy(phase === 'active' ? M.accent.color : M.cable.color);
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
