/**
 * The probe on the drafting plate, drawn as an axonometric view: a bus with its decks, radiators and equipment, a
 * high-gain dish on a gimballed mast, two four-panel solar wings on yokes and an apogee engine, each modelled in its
 * own 3-D space, turned about the long axis (yaw), tilted, then projected orthographically onto the plate
 * (1920 × 1080 user space). Edges on faces turned away from the viewer are drawn as hidden (dashed) lines, as on a
 * real drawing, and the faces away from the light are hatched; as the probe turns, edges pass from seen to hidden.
 * Original geometry, not traced from any image.
 */
type V3 = [number, number, number];
type P2 = [number, number];

const DEG = Math.PI / 180;
const PITCH = 20 * DEG;
const ROLL = 30 * DEG;
/**
 * Where the body's centre lands on the plate, and the drawing's scale. The satellite is the sheet's main figure:
 * it fills the right half and its arrays run off the edge of the sheet.
 */
export const PROBE_AT = { x: 1350, y: 400, s: 2.9 };
/** Resting yaw (the still drawing, and where the turn starts), and the turn rate. */
export const PROBE_YAW0 = -30;
export const PROBE_SPIN = 9;

const cp = Math.cos(PITCH), sp = Math.sin(PITCH);
const cr = Math.cos(ROLL), sr = Math.sin(ROLL);
const r1 = (n: number) => Math.round(n * 10) / 10;
const fmt = ([a, b]: P2) => `${r1(a)} ${r1(b)}`;
const norm = ([x, y, z]: V3): V3 => { const l = Math.hypot(x, y, z); return [x / l, y / l, z / l]; };
/** The light, in view space: from the upper left, a little in front of the sheet. */
const LIGHT = norm([-0.55, 0.62, 0.56]);

function view(yawDeg: number) {
  const cy = Math.cos(yawDeg * DEG), sy = Math.sin(yawDeg * DEG);
  const rot = ([x, y, z]: V3): V3 => {
    const x1 = x * cy + z * sy;
    const z1 = -x * sy + z * cy;
    const y2 = y * cp - z1 * sp;
    const z2 = y * sp + z1 * cp;
    return [x1 * cr - y2 * sr, x1 * sr + y2 * cr, z2];
  };
  const proj = (v: V3): P2 => {
    const [X, Y] = rot(v);
    return [PROBE_AT.x + PROBE_AT.s * X, PROBE_AT.y - PROBE_AT.s * Y];
  };
  const line = (vs: V3[], close = false) => `M${vs.map((v) => fmt(proj(v))).join('L')}${close ? 'Z' : ''}`;
  const facing = (n: V3) => rot(n)[2] > 1e-6;
  const lit = (n: V3) => { const [a, b, c] = rot(n); return a * LIGHT[0] + b * LIGHT[1] + c * LIGHT[2] > 0.12; };
  return { proj, line, facing, lit, rot };
}
type View = ReturnType<typeof view>;
const RING_TRIG = new Map<number, { c: Float64Array; s: Float64Array }>();
function ringTrig(n: number) {
  let entry = RING_TRIG.get(n);
  if (!entry) {
    const c = new Float64Array(n + 1);
    const s = new Float64Array(n + 1);
    for (let i = 0; i <= n; i++) {
      const a = (2 * Math.PI * i) / n;
      c[i] = Math.cos(a);
      s[i] = Math.sin(a);
    }
    entry = { c, s };
    RING_TRIG.set(n, entry);
  }
  return entry;
}

const ring = (f: (t: number) => V3, n = 48, from = 0, to = 360) =>
  Array.from({ length: n + 1 }, (_, i) => f((from + ((to - from) * i) / n) * DEG));

/**
 * A cylinder (or a cone frustum: r0 at a, r1 at b) seen from here: its two end rings and the two lines along its
 * silhouette. Works for any axis; the silhouette angles are solved analytically from the projected ring basis.
 */
function cylinder(v: View, a: V3, b: V3, r0: number, r1 = r0, n = 28) {
  const ax = norm([b[0] - a[0], b[1] - a[1], b[2] - a[2]]);
  const ref: V3 = Math.abs(ax[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0];
  const u = norm([ax[1] * ref[2] - ax[2] * ref[1], ax[2] * ref[0] - ax[0] * ref[2], ax[0] * ref[1] - ax[1] * ref[0]]);
  const w: V3 = [ax[1] * u[2] - ax[2] * u[1], ax[2] * u[0] - ax[0] * u[2], ax[0] * u[1] - ax[1] * u[0]];
  const pa = v.proj(a), pb = v.proj(b);
  let dx = pb[0] - pa[0], dy = pb[1] - pa[1];
  const l = Math.hypot(dx, dy);
  if (l < 1e-3) { dx = 1; dy = 0; } else { dx /= l; dy /= l; }

  const ru = v.rot(u), rw = v.rot(w);
  const A = ru[0] * -dy - ru[1] * dx;
  const B = rw[0] * -dy - rw[1] * dx;
  const tPos = Math.atan2(B, A);
  const cp0 = Math.cos(tPos), sp0 = Math.sin(tPos);

  const ringPath = (c: V3, r: number) => {
    const { c: cs, s: sn } = ringTrig(n);
    let out = '';
    for (let i = 0; i <= n; i++) {
      const ct = cs[i], st = sn[i];
      const p = v.proj([
        c[0] + r * (ct * u[0] + st * w[0]),
        c[1] + r * (ct * u[1] + st * w[1]),
        c[2] + r * (ct * u[2] + st * w[2]),
      ]);
      out += `${i ? 'L' : 'M'}${fmt(p)}`;
    }
    return `${out}Z`;
  };
  const edge = (sgn: number) => {
    const ct = sgn * cp0, st = sgn * sp0;
    const p0 = v.proj([
      a[0] + r0 * (ct * u[0] + st * w[0]),
      a[1] + r0 * (ct * u[1] + st * w[1]),
      a[2] + r0 * (ct * u[2] + st * w[2]),
    ]);
    const p1 = v.proj([
      b[0] + r1 * (ct * u[0] + st * w[0]),
      b[1] + r1 * (ct * u[1] + st * w[1]),
      b[2] + r1 * (ct * u[2] + st * w[2]),
    ]);
    return `M${fmt(p0)}L${fmt(p1)}`;
  };
  return ringPath(a, r0) + ringPath(b, r1) + edge(1) + edge(-1);
}

/* ---- model ---- */
const BW = 36, BH = 50, BD = 36;
/** Deck plates, a little proud of the bus, top and bottom. */
const DECK = 3, LIP = 2.5;
type Edge = { a: V3; b: V3; faces: V3[] };
function boxEdges(hx: number, y0: number, y1: number, hz: number): Edge[] {
  const out: Edge[] = [];
  for (const s1 of [-1, 1]) for (const s2 of [-1, 1]) {
    const y = s1 < 0 ? y0 : y1;
    out.push({ a: [-hx, y, s2 * hz], b: [hx, y, s2 * hz], faces: [[0, s1, 0], [0, 0, s2]] });
    out.push({ a: [s1 * hx, y0, s2 * hz], b: [s1 * hx, y1, s2 * hz], faces: [[s1, 0, 0], [0, 0, s2]] });
    const yz = s2 < 0 ? y0 : y1;
    out.push({ a: [s1 * hx, yz, -hz], b: [s1 * hx, yz, hz], faces: [[s1, 0, 0], [0, s2, 0]] });
  }
  return out;
}
const BUS = boxEdges(BW, -BH, BH, BD);
const DECKS = [...boxEdges(BW + LIP, BH, BH + DECK, BD + LIP), ...boxEdges(BW + LIP, -BH - DECK, -BH, BD + LIP)];

const V0 = BH + DECK + 18;
const DR = 46;
const DEPTH = 20;
const dishAt = (r: number, t: number): V3 => [r * Math.cos(t), V0 + DEPTH * (r / DR) ** 2, r * Math.sin(t)];
const FEED = V0 + DEPTH + 24;
const NZ0 = -BH - DECK, NZ1 = -BH - DECK - 24;
const bell = (k: number) => 7 + 8.6 * k ** 0.72;
const nz = (r: number, y: number) => (t: number): V3 => [r * Math.cos(t), y, r * Math.sin(t)];
const WIN = 60, WOUT = 196, WH = 31, TILT = 30 * DEG;
const PANELS = 4, GAP = 2.4;
const PW = (WOUT - WIN - GAP * (PANELS - 1)) / PANELS;
const wingPt = (x: number, v: number): V3 => [x, v * Math.cos(TILT), v * Math.sin(TILT)];
/** The cells' side of the wings: turned to the viewer at the resting yaw. */
const WING_N: V3 = [0, -Math.sin(TILT), Math.cos(TILT)];

/** Furthest point of a ring across the screen, either side of the probe's axis. */
function silhouette(proj: (v: V3) => P2, f: (t: number) => V3, sign: number) {
  const a = proj([0, 0, 0]);
  const b = proj([0, 10, 0]);
  const dx = b[0] - a[0], dy = b[1] - a[1], l = Math.hypot(dx, dy);
  const n: P2 = [-dy / l, dx / l];
  let best = 0, bv = -Infinity;
  for (let i = 0; i < 360; i += 2) {
    const p = proj(f(i * DEG));
    const v = sign * (p[0] * n[0] + p[1] * n[1]);
    if (v > bv) { bv = v; best = i * DEG; }
  }
  return best;
}

/*
 * Everything that is a solid of revolution about the probe's axis (dish, mast, gimbal, feed, engine) looks the same
 * at any yaw, so it is drawn once. The rest is recomputed for each yaw.
 */
const FIXED = (() => {
  const v = view(0);
  const { proj, line } = v;
  const rim = line(ring((t) => dishAt(DR, t), 72), true) + line(ring((t) => [DR * 1.035 * Math.cos(t), V0 + DEPTH - 1.6, DR * 1.035 * Math.sin(t)], 72), true);
  const rings = [0.3, 0.56, 0.8].map((k) => line(ring((t) => dishAt(DR * k, t), 48), true)).join('');
  const meridian = (t: number) => line(Array.from({ length: 13 }, (_, i) => dishAt((DR * i) / 12, t)));
  const dish = meridian(silhouette(proj, (t) => dishAt(DR, t), 1)) + meridian(silhouette(proj, (t) => dishAt(DR, t), -1));
  const mast = cylinder(v, [0, BH + DECK, 0], [0, V0 - 4, 0], 3.2, 3.2, 20)
    + cylinder(v, [0, V0 - 4, 0], [0, V0 + 1, 0], 7.5, 7.5, 28);
  const feed = cylinder(v, [0, FEED - 6, 0], [0, FEED + 1, 0], 2.2, 4.4, 20)
    + line(ring((t) => [7 * Math.cos(t), FEED + 4, 7 * Math.sin(t)], 28), true);
  const nozzle = [0, 0.4, 0.75].map((k, i, all) => {
    const k1 = all[i + 1] ?? 1;
    return cylinder(v, [0, NZ0 - 24 * k, 0], [0, NZ0 - 24 * k1, 0], bell(k), bell(k1), 32);
  }).join('') + line(ring(nz(bell(1) + 0.9, NZ1), 40), true);
  const axis = line([[0, NZ1 - 30, 0], [0, FEED + 30, 0]]);
  /* a fixed point on the dish's rim (the far side from the body) */
  const rimPts = ring((t) => dishAt(DR, t), 72).map(proj);
  const [hx, hy] = rimPts.reduce((a, b) => (b[1] < a[1] ? b : a));
  return { rim, rings, dish, mast, feed, nozzle, axis, head: { x: r1(hx), y: r1(hy) } };
})();
export const PROBE_FIXED = FIXED;

export type ProbeFrame = Record<'faces' | 'shade' | 'hidden' | 'body' | 'fine' | 'struts' | 'wings' | 'cells' | 'axis', string> & {
  /**
   * The sun catching the cells, once a turn: how strong (0 to 1, easing in and out over a few seconds) and where on
   * the wings, as a line across the span along which a soft band of light slides from one tip to the other.
   */
  glint: number;
  sweep: [number, number, number, number];
};


/* The bus's six faces (outward normal, four corners). */
const FACES: { n: V3; c: V3[] }[] = ([0, 1, 2] as const).flatMap((ax) => [-1, 1].map((s) => {
  const n: V3 = [0, 0, 0];
  n[ax] = s;
  const half: V3 = [BW, BH, BD];
  const [u, w] = [0, 1, 2].filter((k) => k !== ax);
  const corner = (a: number, b: number): V3 => {
    const p: V3 = [0, 0, 0];
    p[ax] = s * half[ax];
    p[u] = a * half[u];
    p[w] = b * half[w];
    return p;
  };
  return { n, c: [corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1)] };
}));

/**
 * The sun the cells catch (not the drafting lamp, which only decides the hatching): it sends the cells' light straight
 * back to the eye when the probe has turned 55° past its resting yaw, a few seconds into the turn. Around that the
 * catch fades in and out (a Gaussian of the turn, σ ≈ 11°, so about two seconds either side), and the bright band
 * slides along the span: the arrays are not quite flat, so the reflection crosses them panel by panel.
 */
const DISH_RIBS: V3[][] = Array.from({ length: 16 }, (_, k) =>
  Array.from({ length: 9 }, (_, i) => dishAt(DR * (0.12 + (0.88 * i) / 8), (k * 22.5 + 11.25) * DEG)),
);
const FEED_LEGS: [V3, V3][] = [45, 135, 225, 315].map((a) => [dishAt(DR * 0.98, a * DEG), [0, FEED - 5, 0]]);
const WHIP_RING: V3[] = ring((t) => [-(BW - 8) + 2.2 * Math.cos(t), -BH - DECK - 30, BD - 8 + 2.2 * Math.sin(t)], 12);
const BUS_SEAMS: [V3, V3, V3][] = ([-30, 4, 34] as const).flatMap((y): [V3, V3, V3][] => [
  [[-BW, y, BD], [BW, y, BD], [0, 0, 1]],
  [[BW, y, BD], [BW, y, -BD], [1, 0, 0]],
  [[BW, y, -BD], [-BW, y, -BD], [0, 0, -1]],
  [[-BW, y, -BD], [-BW, y, BD], [-1, 0, 0]],
]);

const GLINT_YAW = PROBE_YAW0 + 55;
const GLINT_SIGMA = 11;
const GLINT_TRAVEL = 26;

export function probeFrame(yawDeg: number): ProbeFrame {
  const v = view(yawDeg);
  const { line, facing, lit } = v;
  let faces = '';
  let shade = '';
  for (const fc of FACES) {
    if (!facing(fc.n)) continue;
    const d = line(fc.c, true);
    faces += d;
    if (!lit(fc.n)) shade += d;
  }
  let body = '';
  let hidden = '';
  for (const e of BUS) {
    const d = line([e.a, e.b]);
    if (e.faces.some(facing)) body += d; else hidden += d;
  }
  for (const e of DECKS) if (e.faces.some(facing)) body += line([e.a, e.b]);

  let fine = '';
  /* blanket seams round the bus; the hidden half of each is dashed */
  for (const [a, b, n] of BUS_SEAMS) if (facing(n)) fine += line([a, b]);
  for (const s of [-1, 1]) {
    /* broad faces: a radiator, framed, with its louvres */
    if (facing([0, 0, s])) {
      const z = s * BD;
      fine += line([[-24, -24, z], [24, -24, z], [24, 24, z], [-24, 24, z]], true);
      fine += line([[-21, -21, z], [21, -21, z], [21, 21, z], [-21, 21, z]], true);
      for (let y = -17; y <= 17; y += 4.25) fine += line([[-21, y, z], [21, y, z]]);
    }
    /* narrow faces: an equipment panel with its grille and a connector bracket */
    if (facing([s, 0, 0])) {
      const x = s * BW;
      fine += line([[x, -22, -24], [x, -22, 24], [x, 22, 24], [x, 22, -24]], true);
      for (let y = -18; y <= 18; y += 4.5) fine += line([[x, y, -20], [x, y, 20]]);
      fine += line([[x, -40, -12], [x, -40, 12], [x, -30, 12], [x, -30, -12]], true);
    }
  }

  /* on the decks: two star trackers with their baffles (top), thrusters and an omni whip (bottom) */
  let struts = '';
  for (const [x, z] of [[BW - 11, -(BD - 11)], [-(BW - 13), BD - 9]] as const) {
    fine += cylinder(v, [x, BH + DECK, z], [x, BH + DECK + 8, z], 4.6, 4.6, 20);
    fine += cylinder(v, [x, BH + DECK + 8, z], [x, BH + DECK + 13, z], 4.6, 7, 20);
  }
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) {
    const seen = facing([sx, 0, 0]) || facing([0, 0, sz]);
    const d = cylinder(v, [sx * (BW - 5), -BH - DECK, sz * (BD - 5)], [sx * (BW - 3), -BH - DECK - 6, sz * (BD - 3)], 1.4, 2.6, 14);
    if (seen) fine += d; else hidden += d;
  }
  const whip = line([[-(BW - 8), -BH - DECK, BD - 8], [-(BW - 8), -BH - DECK - 30, BD - 8]]);
  if (facing([-1, 0, 0]) || facing([0, 0, 1])) struts += whip; else hidden += whip;
  fine += line(WHIP_RING, true);

  /* the dish: ribs from the hub to the rim, and the four legs of the feed */
  for (const rib of DISH_RIBS) fine += line(rib);
  for (const leg of FEED_LEGS) struts += line(leg);

  /* the wings: drive, yoke, then four panels each, with their cells in front and their bracing behind */
  let wings = '';
  let cells = '';
  const front = facing(WING_N);
  for (const s of [-1, 1]) {
    struts += cylinder(v, [s * BW, 0, 0], [s * (BW + 6), 0, 0], 6.5, 6.5, 24);
    struts += cylinder(v, [s * (BW + 6), 0, 0], [s * (BW + 10), 0, 0], 3.4, 3.4, 16);
    struts += line([wingPt(s * (BW + 10), 0), wingPt(s * WIN, -WH * 0.78)]) + line([wingPt(s * (BW + 10), 0), wingPt(s * WIN, WH * 0.78)]);
    struts += line([wingPt(s * (WIN - 6), -WH * 0.4), wingPt(s * (WIN - 6), WH * 0.4)]);
    for (let p = 0; p < PANELS; p++) {
      const x0 = s * (WIN + p * (PW + GAP)), x1 = s * (WIN + p * (PW + GAP) + PW);
      const rect = line([wingPt(x0, -WH), wingPt(x1, -WH), wingPt(x1, WH), wingPt(x0, WH)], true);
      wings += rect;
      if (!front) shade += rect; else cells += rect;
      const ix0 = x0 + s * 1.6, ix1 = x1 - s * 1.6;
      fine += line([wingPt(ix0, -WH + 1.6), wingPt(ix1, -WH + 1.6), wingPt(ix1, WH - 1.6), wingPt(ix0, WH - 1.6)], true);
      if (front) {
        for (let c = 1; c < 6; c++) {
          const x = ix0 + ((ix1 - ix0) * c) / 6;
          fine += line([wingPt(x, -WH + 1.6), wingPt(x, WH - 1.6)]);
        }
        for (let r = 1; r < 8; r++) {
          const y = -WH + 1.6 + ((2 * WH - 3.2) * r) / 8;
          fine += line([wingPt(ix0, y), wingPt(ix1, y)]);
        }
      } else {
        fine += line([wingPt(ix0, -WH + 1.6), wingPt(ix1, WH - 1.6)]) + line([wingPt(ix0, WH - 1.6), wingPt(ix1, -WH + 1.6)]);
        fine += line([wingPt(ix0, 0), wingPt(ix1, 0)]);
      }
      /* the hinges between panels */
      if (p < PANELS - 1) {
        const xh = x1 + (s * GAP) / 2;
        struts += line([wingPt(xh, -WH * 0.62), wingPt(xh, -WH * 0.42)]) + line([wingPt(xh, WH * 0.42), wingPt(xh, WH * 0.62)]);
      }
    }
  }
  const axis = line([[-WOUT - 30, 0, 0], [WOUT + 30, 0, 0]]);
  const d = ((((yawDeg - GLINT_YAW) % 360) + 540) % 360) - 180;
  const glint = front ? Math.exp(-((d / GLINT_SIGMA) ** 2)) : 0;
  const [a0, a1] = [v.proj(wingPt(-WOUT, 0)), v.proj(wingPt(WOUT, 0))];
  const at = Math.min(1.3, Math.max(-0.3, 0.5 + d / (2 * GLINT_TRAVEL)));
  const [cx, cy] = [a0[0] + (a1[0] - a0[0]) * at, a0[1] + (a1[1] - a0[1]) * at];
  const [hx, hy] = [(a1[0] - a0[0]) * 0.3, (a1[1] - a0[1]) * 0.3];
  const sweep: ProbeFrame['sweep'] = [r1(cx - hx), r1(cy - hy), r1(cx + hx), r1(cy + hy)];
  return { faces, shade, hidden, body, fine, struts, wings, cells, axis, glint: Math.round(glint * 1000) / 1000, sweep };
}
