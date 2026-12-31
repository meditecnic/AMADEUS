/** Strokes of a broad-tipped pen: the shape each leaves, worked out from the hand and the nib. */

import { f1 } from './drafting';

export type PenStroke = {
  /** The inked shape, closed. */
  shape: string;
  /** The way the pen went, for drawing the shape in along it. */
  spine: string;
};

const RAD = Math.PI / 180;
/** The angle the nib is held at: broad where the pen crosses it, thin where it runs along it. */
const NIB = 28 * RAD;

/** Repeatable numbers in -0.5…0.5 for a seed, so each mark keeps its own stroke. */
function wander(seed: string) {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) h = Math.imul(h ^ seed.charCodeAt(i), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    h ^= h >>> 16;
    return (h >>> 0) / 4294967296 - 0.5;
  };
}

function ease(from: number, to: number, x: number) {
  const t = Math.min(1, Math.max(0, (x - from) / (to - from)));
  return t * t * (3 - 2 * t);
}

/** A line through the points, bending between them. */
function through(pts: [number, number][]) {
  let d = '';
  for (let i = 1; i < pts.length - 1; i++) {
    const [x, y] = pts[i];
    const [nx, ny] = pts[i + 1];
    d += `Q${f1(x)} ${f1(y)} ${f1((x + nx) / 2)} ${f1((y + ny) / 2)}`;
  }
  const [ex, ey] = pts[pts.length - 1];
  return `${d}L${f1(ex)} ${f1(ey)}`;
}

/** The two edges a pen leaves along a line: broad across the nib, thin along it, `half` wide where it is pressed. */
function edges(spine: [number, number][], thin: number, half: (u: number) => number) {
  const n = spine.length - 1;
  const left: [number, number][] = [];
  const right: [number, number][] = [];
  for (let i = 0; i <= n; i++) {
    const [ax, ay] = spine[Math.max(0, i - 1)];
    const [bx, by] = spine[Math.min(n, i + 1)];
    const dir = Math.atan2(by - ay, bx - ax);
    const w = half(i / n) * (thin + (1 - thin) * Math.abs(Math.sin(dir - NIB)) ** 1.3);
    const nx = -Math.sin(dir) * w;
    const ny = Math.cos(dir) * w;
    left.push([spine[i][0] + nx, spine[i][1] + ny]);
    right.push([spine[i][0] - nx, spine[i][1] - ny]);
  }
  return { left, right };
}

/**
 * Once round an `rx` by `ry` ellipse, clockwise: set down inside at the lower right, under and up the left, over the top,
 * and off down the right outside where it began, the two ends side by side. Both ends are cut by the nib, not drawn out
 * to a point. Centred on 0, y down.
 */
export function penRing(seed: string, rx: number, ry: number, width: number): PenStroke {
  const rnd = wander(seed);
  const flat = Math.min(1, ry / rx);
  // a round ring leans; one round a long word has no room to
  const lean = (-26 + rnd() * 6) * RAD * flat * (0.35 + 0.65 * flat);
  const from = (48 + rnd() * 10) * RAD;
  const sweep = 372 * RAD;
  const offX = rnd() * 0.05;
  const offY = rnd() * 0.05;
  const wobble = rnd() * 5;
  const n = 50;
  const spine: [number, number][] = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n;
    const t = from + sweep * u;
    // begun inside (less so under a long word, which it would touch), and let out again as it leaves
    const k = 0.9 + 0.1 * ease(0, 0.3, u) + 0.13 * ease(0.78, 1, u) + 0.075 * (1 - flat) * (1 - ease(0, 0.35, u))
      + 0.022 * Math.cos(2 * t + wobble) + 0.012 * Math.cos(3 * t + wobble * 1.8);
    const x = rx * (k * Math.cos(t) + offX);
    const y = ry * (k * Math.sin(t) + offY);
    spine.push([x * Math.cos(lean) - y * Math.sin(lean), x * Math.sin(lean) + y * Math.cos(lean)]);
  }
  const { left, right } = edges(spine, 0.36, (u) => (
    (width / 2) * (0.74 + 0.26 * ease(0, 0.05, u)) * (1 - 0.42 * ease(0.8, 1, u)) * (1 + 0.06 * rnd())
  ));
  // the pen lifts from the inside edge first
  const [ex, ey] = right[n];
  right[n] = [ex + (spine[n - 1][0] - ex) * 0.35, ey + (spine[n - 1][1] - ey) * 0.35];
  right.reverse();
  return {
    shape: `M${f1(left[0][0])} ${f1(left[0][1])}${through(left)}L${f1(right[0][0])} ${f1(right[0][1])}${through(right)}Z`,
    spine: `M${f1(spine[0][0])} ${f1(spine[0][1])}${through(spine)}`,
  };
}

/**
 * From the rim of a `reach` wide round, clockwise and in: set down fine at `from` degrees, broad as it goes over, and
 * lifted short of the middle, both ends round. Centred on 0, y down.
 */
export function penCurl(from: number, reach: number, width: number): PenStroke {
  const n = 40;
  const spine: [number, number][] = [];
  for (let i = 0; i <= n; i++) {
    const turned = (285 * i) / n;
    const r = reach * (1 - 0.585 * ease(40, 300, turned));
    const t = (from + turned) * RAD;
    spine.push([r * Math.cos(t), r * Math.sin(t)]);
  }
  const { left, right } = edges(spine, 0.5, (u) => (width / 2) * (0.5 + 0.5 * ease(0, 0.3, u)) * (1 - 0.35 * ease(0.7, 1, u)));
  right.reverse();
  const cap = ([x, y]: [number, number], [tx, ty]: [number, number]) => `A${f1(Math.hypot(tx - x, ty - y) / 2)} ${f1(Math.hypot(tx - x, ty - y) / 2)} 0 0 0 ${f1(tx)} ${f1(ty)}`;
  return {
    shape: `M${f1(left[0][0])} ${f1(left[0][1])}${through(left)}${cap(left[n], right[0])}${through(right)}${cap(right[n], left[0])}Z`,
    spine: `M${f1(spine[0][0])} ${f1(spine[0][1])}${through(spine)}`,
  };
}
