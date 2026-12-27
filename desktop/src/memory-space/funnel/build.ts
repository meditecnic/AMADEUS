// The plan as line segments and points: what both painters draw, and what the tests can look at without a context.
import type { Plan, Point } from './layout';
import { clamp, lerp, rad, type ConeFrame, type RGB, type Vec3 } from './frame';
import { rgb, type Theme } from './theme';

export type Seg = {
  a: Vec3;
  b: Vec3;
  /** Width in CSS px. */
  w: number;
  alpha: number;
  /** 0 solid, 1 dashed, 2 centre line, 3 dotted. */
  kind: number;
  dist: number;
  /** When the pen gets to it. */
  r0: number;
  r1: number;
  /** The subject it belongs to; -1 none. */
  g: number;
  shade: boolean;
  hid: boolean;
  col: RGB;
};
type Pen = Partial<Omit<Seg, 'a' | 'b' | 'col'>> & { col: RGB };
export type Layers = { struct: Seg[]; rim: Seg[]; world: Seg[] };

const far = (a: Vec3, b: Vec3) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
const seg = (a: Vec3, b: Vec3, pen: Pen): Seg => ({ a, b, w: 1, alpha: 1, kind: 0, dist: 0, r0: 0, r1: 0, g: -1, shade: false, hid: false, ...pen });

/** One stroke of the pen: its dashes and its reveal run on from segment to segment. */
export function polyline(points: readonly Vec3[], pen: Pen): Seg[] {
  const total = points.reduce((sum, p, i) => (i ? sum + far(points[i - 1], p) : 0), 0);
  const [r0, r1] = [pen.r0 ?? 0, pen.r1 ?? 0];
  let run = 0;
  return points.slice(1).map((p, i) => {
    const len = far(points[i], p);
    const out = seg(points[i], p, { ...pen, dist: run, r0: lerp(r0, r1, total ? run / total : 0), r1: lerp(r0, r1, total ? (run + len) / total : 1) });
    run += len;
    return out;
  });
}

const circle = (radius: number, y: number, steps = 160): Vec3[] => Array.from({ length: steps + 1 }, (_, i) => {
  const a = rad((i / steps) * 360);
  return [Math.sin(a) * radius, y, Math.cos(a) * radius];
});

export function layers(plan: Plan, frame: ConeFrame, theme: Theme): Layers {
  const struct: Seg[] = [];
  const rim: Seg[] = [];
  const world: Seg[] = [];
  const [ink, acc, line] = [rgb(theme.ink), rgb(theme.acc), rgb(theme.struct)];
  const begun = plan.origin !== null;

  if (begun) {
    const spread = Math.min(0.1, 1 / Math.max(1, plan.rings.length));
    const thin = plan.rings.length > 16;
    plan.rings.forEach((ring, i) => {
      struct.push(...polyline(circle(frame.r(ring.theta), frame.y(ring.theta), 128), {
        alpha: (ring.rank === 0 ? 0.42 : thin && ring.rank === 2 ? 0.18 : 0.3) * theme.structA, kind: theme.dots ? 3 : 0, col: line, r0: i * spread, r1: i * spread + 0.35, hid: true,
      }));
    });
    for (let i = 0; i < 48; i += 1) {
      struct.push(...polyline([frame.apex, frame.pos(frame.thToday, i * 7.5)], {
        alpha: (i % 4 === 0 ? 0.26 : 0.13) * theme.structA * (plan.dense ? 0.6 : 1), col: line, shade: true, hid: true, r0: 0.1, r1: 0.55,
      }));
    }
  }
  struct.push(...polyline([frame.apex, [0, 0.16, 0]], { alpha: 0.34, kind: 2, col: ink, r0: 0, r1: 0.4 }));
  // The first day: where the point touches down.
  ([[0.022, 0.8], [0.05, 0.34], [0.088, 0.14]] as const).forEach(([radius, alpha], i) => {
    struct.push(...polyline(circle(radius, -frame.hc - 0.004, 72), { alpha: alpha * (i ? theme.structA : 1), col: i ? line : ink, r0: 0, r1: 0.12 + i * 0.05 }));
  });

  rim.push(...polyline(circle(frame.rToday, 0), { w: 1.5, alpha: begun ? 0.95 : 0.4, col: acc, r1: 1 }));
  rim.push(...polyline(circle(frame.rToday + 0.046, 0), { alpha: 0.2, col: ink, r1: 1 }));
  rim.push(...polyline(circle(frame.rim, 0), { alpha: 0.42, col: ink, r1: 1 }));
  rim.push(...polyline(circle(frame.rim, -0.016), { alpha: 0.16, col: ink, r1: 1 }));
  const tick = 0.55 * clamp(Math.sqrt(120 / Math.max(1, plan.points.length)), 0.2, 1);
  for (const point of plan.points) {
    const a = rad(point.phi);
    const from = frame.rToday + 0.008;
    const to = from + (point.pinned ? 0.04 : point.kind === 'talk' ? 0.015 : 0.026);
    rim.push(seg([Math.sin(a) * from, 0, Math.cos(a) * from], [Math.sin(a) * to, 0, Math.cos(a) * to], { alpha: tick * (point.kind === 'talk' ? 0.6 : 1), col: ink, r0: 0.5, r1: 0.9, g: point.arm }));
  }

  // One line a subject, from the first day it came up to the last, and on up to its name.
  const stagger = Math.min(0.07, 0.33 / Math.max(1, plan.arms.length));
  if (!plan.dense) plan.arms.forEach((arm, g) => {
    const path: Vec3[] = [];
    arm.points.forEach((point, i) => {
      if (!i) { path.push(frame.pos(point.theta, point.phi)); return; }
      const before = arm.points[i - 1];
      const turn = ((point.phi - before.phi + 540) % 360) - 180;
      for (let k = 1; k <= 10; k += 1) path.push(frame.pos(lerp(before.theta, point.theta, k / 10), before.phi + turn * (k / 10)));
    });
    const r0 = 0.05 + g * stagger;
    world.push(...polyline(path, { w: 1.4, alpha: 0.72, col: ink, g, r0, r1: r0 + 0.55, hid: true }));
    const last = arm.points[arm.points.length - 1];
    const turn = ((arm.phi - last.phi + 540) % 360) - 180;
    const tail = Array.from({ length: 9 }, (_, k) => frame.pos(lerp(last.theta, frame.thToday, k / 8), last.phi + turn * (k / 8)));
    world.push(...polyline(tail, { alpha: 0.32, kind: 3, col: ink, g, r0: r0 + 0.5, r1: r0 + 0.62, hid: true }));
  });
  return { struct, rim, world };
}

/** From the day being read up to today's disc. */
export function plumb(point: Point, frame: ConeFrame, theme: Theme): Seg[] {
  const p = frame.pos(point.theta, point.phi);
  const col = rgb(theme.acc);
  return [
    ...polyline([p, [p[0], 0, p[2]]], { alpha: 0.6, kind: 3, col, r1: 0.5 }),
    seg([p[0] - 0.014, 0, p[2]], [p[0] + 0.014, 0, p[2]], { alpha: 0.7, col, r0: 0.5, r1: 0.6 }),
    seg([p[0], 0, p[2] - 0.014], [p[0], 0, p[2] + 0.014], { alpha: 0.7, col, r0: 0.5, r1: 0.6 }),
  ];
}

export function between(way: ReadonlyArray<{ theta: number; phi: number }>, frame: ConeFrame, theme: Theme): Seg[] {
  return polyline(way.map((step) => frame.pos(step.theta, step.phi)), { w: 1.4, alpha: 0.86, col: rgb(theme.pencil), hid: true, r1: 1 });
}

export type Packed = Record<'iA' | 'iB' | 'iP' | 'iR' | 'iG' | 'iC', Float32Array> & { count: number };
export function pack(segs: readonly Seg[]): Packed {
  const n = Math.max(1, segs.length);
  const out = { count: segs.length, iA: new Float32Array(n * 3), iB: new Float32Array(n * 3), iP: new Float32Array(n * 4), iR: new Float32Array(n * 2), iG: new Float32Array(n * 2), iC: new Float32Array(n * 3) };
  segs.forEach((s, i) => {
    out.iA.set(s.a, i * 3); out.iB.set(s.b, i * 3); out.iP.set([s.w, s.alpha, s.kind, s.dist], i * 4);
    out.iR.set([s.r0, s.r1], i * 2); out.iG.set([s.g, (s.shade ? 1 : 0) + (s.hid ? 2 : 0)], i * 2); out.iC.set(s.col, i * 3);
  });
  return out;
}
