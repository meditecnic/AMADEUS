/* β's globe: points of light on an even grid, each lit by how much of the act falls on it. Lengths are CSS px on the canvas
 * and parts of the radius on the globe (y down, z towards us); times are seconds. */

import { TAU, depthOf, ease, lot, unit, type Act, type Paint, type Turn } from './actPaint';

const R = 10.8;
/** How many points across. A long think makes them finer. */
type Grid = 9 | 11 | 13;

interface Point {
  /** Its column and row. */
  i: number; j: number;
  x: number; y: number; z: number;
  /** How far from the middle it is seen, how far round to the side it lies, and where round the edge (0 to 1). */
  out: number; side: number; round: number;
}
const pointsOf = (grid: Grid): Point[] => Array.from({ length: grid * grid }, (_, n) => {
  const [i, j] = [n % grid, Math.floor(n / grid)];
  const [x, y] = [((i + 0.5) / grid) * 2 - 1, ((j + 0.5) / grid) * 2 - 1];
  const z = Math.sqrt(Math.max(0, 1 - x * x - y * y));
  return { i, j, x, y, z, out: Math.hypot(x, y), side: Math.atan2(x, Math.max(0.02, z)), round: (Math.atan2(y, x) / TAU + 1) % 1 };
}).filter((p) => p.out < 1.005);
const POINTS: Record<Grid, Point[]> = { 9: pointsOf(9), 11: pointsOf(11), 13: pointsOf(13) };

const gridsOf = ({ act, age }: Turn): [from: Grid, to: Grid, part: number] => {
  if (act !== 'thinking') return [11, 11, 1];
  const [, second, third] = depthOf(age);
  return third > 0 ? [11, 13, third] : [9, 11, second];
};

/** From deep ember to light. */
const EMBER = [[150, 46, 34], [226, 88, 48], [246, 158, 108], [255, 232, 208]];
const heat = (v: number, a: number) => {
  const k = Math.min(2.999, unit(v) * 3);
  const [one, two] = [EMBER[Math.floor(k)], EMBER[Math.floor(k) + 1]];
  return `rgba(${one.map((from, i) => Math.round(from + (two[i] - from) * (k % 1))).join(', ')}, ${unit(a).toFixed(3)})`;
};

const bump = (far: number, wide: number) => Math.exp(-((far / wide) ** 2));

/** The place on it where what is recalled comes together, a little up and to the right. */
const HOME = [0.24, -0.2, Math.sqrt(1 - 0.24 ** 2 - 0.2 ** 2)] as const;
/** The stroke that is written, from its left edge (0) to its right (1). */
const stroke = (u: number) => 0.46 * Math.sin(u * 12.4 - 0.9) * (0.78 + 0.22 * Math.sin(u * 5 + 1));

/** A space comes after every two or three points of a line. */
function inWord(page: number, row: number, i: number) {
  let space = Math.floor(lot(page * 5 + row, 3) * 3);
  for (let n = 0; space < i; n += 1) space += 3 + Math.floor(lot(page * 7 + row * 3, n) * 2);
  return space !== i;
}

const LIGHT: Record<Act, (t: number, age: number, grid: Grid) => (p: Point) => number> = {
  /* A wave goes round it. The longer, the more: a second across it; sparks; then a light that runs round the edge. */
  thinking(t, age, grid) {
    const [d1, d2, d3] = depthOf(age);
    const [turn, cross] = [t * (0.9 + 0.4 * d1), 1.3 - t * 0.7];
    const [cos, sin, cos2, sin2] = [Math.cos(turn), Math.sin(turn), Math.cos(cross), Math.sin(cross)];
    const [beat, part] = [Math.floor(t * 6), (t * 6) % 1];
    const breath = 1 - 0.16 * d3 * (0.5 + 0.5 * Math.sin(t * 2.2));
    return ({ i, j, x, y, z, out, round }) => {
      let v = (0.5 + 0.5 * Math.sin(3.4 * (x * cos + z * sin) + y * 1.5)) ** 3;
      v = Math.max(v, d1 * 0.85 * (0.5 + 0.5 * Math.sin(4.4 * (y * cos2 + z * sin2) - x * 1.2)) ** 3);
      if (lot(beat, i * grid + j) < 0.05 * d2) v = Math.max(v, Math.cos((Math.PI / 2) * part));
      if (lot(beat + 1, i * grid + j) < 0.05 * d2) v = Math.max(v, part * part);
      v *= breath;
      return out > 0.76 ? Math.max(v, d3 * unit(1 - ((t * 0.7 - round + 2) % 1) / 0.45) ** 1.7) : v;
    };
  },

  /* A beam goes over it and back. Some of what it passes stays lit for a while: found. */
  searching(t) {
    const [speed, edge] = [1.9, 1.24];
    const sweep = Math.floor((t * speed) / Math.PI + 0.5);
    const at = t * speed - sweep * Math.PI;
    const passed = (p: Point, n: number, now: number) => {
      const since = (now - Math.asin(Math.max(-1, Math.min(1, ((n % 2 ? -1 : 1) * p.side) / edge)))) / speed;
      if (since < 0) return bump(since, 0.045);
      const found = p.out < 0.74 && lot(n * 3 + 1, p.i * 11 + p.j) < 0.05;
      return Math.max(since < 0.07 ? 1 : 0.92 * Math.exp(-(since - 0.07) * 4.2), found ? unit(1.25 * Math.exp(-since * 0.75)) : 0);
    };
    return (p) => Math.max(passed(p, sweep, at), passed(p, sweep - 1, at + Math.PI));
  },

  /* Every other row is a line of words, taken in one after another. The page that is read goes, and the next is there. */
  reading(t) {
    const [lines, each, rest] = [5, 0.62, 0.7];
    const whole = lines * each + rest;
    const page = Math.floor(t / whole);
    const now = (t % whole) / each;
    const leaving = ease(((t % whole) - lines * each - 0.18) / 0.5);
    return ({ i, j, x, y }) => {
      if (j % 2 === 0) return 0;
      const row = (j - 1) / 2;
      const half = Math.sqrt(1 - y * y);
      const since = now - row - unit((x + half) / (2 * half));
      const gone = unit(leaving * 2.2 - (y + 1) * 0.6);
      const here = inWord(page, row, i) ? (since < 0 ? 0.3 : 0.7 + 0.3 * Math.exp(-since * 6)) : 0;
      return Math.max(here, bump(since + 0.02, 0.09)) * (1 - gone) + (inWord(page + 1, row, i) ? 0.3 * gone : 0);
    };
  },

  /* Rings close over it on one place, which takes them up. */
  recalling(t) {
    const rings = [0, 0.5].map((start) => (t / 2.6 + start) % 1);
    return ({ x, y, z }) => {
      const far = Math.acos(Math.min(1, x * HOME[0] + y * HOME[1] + z * HOME[2]));
      return Math.max(...rings.flatMap((f) => [
        bump(far - 1.95 * (1 - f ** 1.2), 0.17) * (0.6 + 0.4 * f) * unit(f * 7) * unit((1 - f) * 9),
        1.15 * Math.exp(-far * far * (4 + f * 26) - f * 3.64) * unit(f * 30),
        Math.exp(-far * far * 9) * ease((f - 0.86) / 0.14),
      ]));
    };
  },

  /* A stroke is drawn across it in one go, stands, and lets go from where it began. */
  writing(t) {
    const u = (t % 2.9) / 2.9;
    const drawn = unit(u / 0.66);
    const head = 0.35 * ease(drawn) + 0.65 * drawn;
    const gone = unit((u - 0.74) / 0.26);
    return ({ x, y }) => {
      const at = (x + 0.88) / 1.76;
      const steep = (stroke(at + 0.02) - stroke(at - 0.02)) / 0.0704;
      const on = unit((head - at) * 14) * unit((at - gone * 1.25 + 0.08) * 6) * (0.8 + 0.2 * Math.exp((at - head) * 5));
      const nib = gone > 0 ? 0 : bump(Math.hypot(x + 0.88 - 1.76 * head, y - stroke(head)), 0.173);
      return Math.max(nib, on * bump((y - stroke(at)) / Math.hypot(1, steep), 0.135));
    };
  },
};

/** One globe throughout: the light on it passes from one act to the next, and where the grid changes, the new one spreads
 *  from the middle. */
export const paintLight: Paint = (c, now, was, k, dpr) => {
  const on = was ? ease(k) : 1;
  let [from, to, part] = gridsOf(now);
  if (was && on < 1) {
    const before = gridsOf(was);
    [from, to, part] = [before[2] > 0.5 ? before[1] : before[0], part > 0.5 ? to : from, on];
  }
  const front = part * 1.3 - 0.12;
  for (const grid of from === to ? [to] : [from, to]) {
    const light = LIGHT[now.act](now.t, now.age, grid);
    const before = was && on < 1 ? LIGHT[was.act](was.t, was.age, grid) : null;
    // Where the grid all but falls on the screen's own, it is laid on it, so that no point is smeared over two pixels.
    const cell = (2 * R) / grid;
    const whole = Math.round(cell * dpr) / dpr;
    const crisp = Math.abs(whole - cell) < cell * 0.06;
    const place = (n: number, free: number) => (crisp ? (n - (grid - 1) / 2) * whole + (dpr < 1.5 ? 0.5 / dpr : 0) : free * R);
    for (const p of POINTS[grid]) {
      const spread = unit((front - p.out) / 0.12);
      const there = from === to ? 1 : grid === to ? spread : 1 - spread;
      if (there < 0.02) continue;
      const v = unit(before ? light(p) * on + before(p) * (1 - on) : light(p));
      const body = 0.05 + 0.1 * p.z;
      const shade = (body + (1 - body) * v ** 0.85) * (0.8 + 0.2 * Math.max(p.z, v));
      c.fillStyle = heat(shade, 0.42 + 0.58 * shade);
      c.beginPath();
      c.arc(place(p.i, p.x), place(p.j, p.y), cell * (0.15 + 0.06 * p.z + 0.21 * v) * there, 0, TAU);
      c.fill();
    }
  }
};
