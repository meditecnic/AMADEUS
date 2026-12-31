/* SG's globe: chalk on slate, seen a little from above. Lengths are CSS px, angles radians, times seconds. */

import { TAU, between, depthOf, ease, lot, unit, type Act, type Paint } from './actPaint';

const R = 10;
const TILT = 0.38;
const [COS, SIN] = [Math.cos(TILT), Math.sin(TILT)];

type Spot = readonly [x: number, y: number];
/** With how far it stands towards us; below 0 it is on the far side. */
type Place = readonly [x: number, y: number, z: number];
type Draw = (c: CanvasRenderingContext2D, t: number, age: number, on: number) => void;

const chalk = (a: number) => `rgba(236, 235, 231, ${unit(a).toFixed(3)})`;
const bright = (a: number) => `rgba(246, 250, 251, ${unit(a).toFixed(3)})`;

const onGlobe = (lat: number, lon: number): Place => {
  const [x, y, z] = [Math.cos(lat) * Math.sin(lon), Math.sin(lat), Math.cos(lat) * Math.cos(lon)];
  return [x * R, -(y * COS - z * SIN) * R, y * SIN + z * COS];
};

const line = (c: CanvasRenderingContext2D, ink: string, width: number, ...spots: (Spot | Place)[]) => {
  c.strokeStyle = ink;
  c.lineWidth = width;
  c.beginPath();
  spots.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
  c.stroke();
};
const circle = (c: CanvasRenderingContext2D, x: number, y: number, r: number) => { c.beginPath(); c.arc(x, y, r, 0, TAU); };
const dot = (c: CanvasRenderingContext2D, x: number, y: number, r: number, a: number) => { c.fillStyle = bright(a); circle(c, x, y, r); c.fill(); };

/** A closed line on the globe: its far side first, then its near side over it. */
function ring(c: CanvasRenderingContext2D, at: (u: number) => Place, near: number, far: number, width: number) {
  for (const front of [false, true]) {
    c.strokeStyle = chalk(front ? near : far);
    c.lineWidth = width;
    c.beginPath();
    let down = false;
    for (let i = 0; i <= 44; i += 1) {
      const [x, y, z] = at((i / 44) * TAU);
      if (z >= -0.02 !== front) { down = false; continue; }
      if (down) c.lineTo(x, y); else c.moveTo(x, y);
      down = true;
    }
    c.stroke();
  }
}

const PARALLELS = [-0.62, 0, 0.62];
function globe(c: CanvasRenderingContext2D, turn: number, near: number, far: number, { meridians = 4, more = 0, width = 0.75 } = {}) {
  for (let k = 0; k < meridians; k += 1) {
    const lon = turn + (k / meridians) * Math.PI;
    ring(c, (u) => onGlobe(u, lon), near, far, width);
    if (more > 0) ring(c, (u) => onGlobe(u, lon + Math.PI / meridians / 2), near * 0.6 * more, far * more, width);
  }
  PARALLELS.forEach((lat) => ring(c, (u) => onGlobe(lat, u), near * (lat ? 0.8 : 1.05), far, width));
}

/** The satellites: how fast each goes and which way, how its orbit leans, where it starts. The first two are always on
 *  opposite sides of the globe. */
const ORBITS = [[2.1, 0.32, 0], [-2.1, 1.22, 0], [1.45, -0.95, 4.1]] as const;
const onOrbit = (lean: number, turn: number): Place => {
  const [x, y] = [Math.cos(turn) * R, Math.sin(turn) * 0.34 * R];
  return [x * Math.cos(lean) - y * Math.sin(lean), x * Math.sin(lean) + y * Math.cos(lean), Math.sin(turn)];
};
const TAIL = 1.36;

/** Where the lens is held, one after another. */
const HOLDS: Spot[] = [[-3.4, -2.6], [3.6, -3.6], [2.2, 3], [-4, 2.6], [0.6, -0.8]];
const LENS = 4.5;

/** The parallels that are lines of words, and how far round they go either way. */
const LINES = [0.98, 0.58, 0.2, -0.18, -0.6];
const WIDE = 1.12;

/** How tall each loop of the handwriting is. */
const LOOPS = [3.4, 6.8, 3.1, 3.5, 7];
const hand = (u: number): Spot => {
  const k = Math.min(LOOPS.length - 1e-6, u * LOOPS.length);
  const tall = LOOPS[Math.floor(k)];
  const turn = (k % 1) * TAU;
  const up = (1 - Math.cos(turn)) / 2;
  return [-7.2 + 12.4 * u + (0.75 + tall * 0.12) * Math.sin(turn) + up * tall * 0.32, 3.5 - tall * up];
};

const DRAW: Record<Act, Draw> = {
  /* It turns, and a satellite goes round it. The longer, the more: a second one; lines between them, and a closer grid;
     then a third, and the ways they have gone close into whole orbits while the globe steps back. */
  thinking(c, t, age, on) {
    const [d1, d2, d3] = depthOf(age);
    globe(c, t * (0.42 + 0.22 * d1), (0.5 - 0.24 * d3) * on, (0.13 - 0.05 * d3) * on, { more: d2 });
    const here = [on, d1 * on, d3 * on];
    const long = TAIL + (TAU - TAIL) * d3;
    const pieces = Math.ceil(long / 0.1);
    const at = ORBITS.map(([speed, lean, start], n) => {
      const turn = t * speed + start;
      const back = -Math.sign(speed) * (long / pieces);
      for (let i = 0; i < pieces && here[n] > 0; i += 1) {
        const tail = unit(1 - (i * long) / pieces / TAIL) ** 1.6;
        const [from, to] = [onOrbit(lean, turn + i * back), onOrbit(lean, turn + (i + 1.05) * back)];
        line(c, bright(Math.max(tail, 0.72 * d3) * (from[2] > 0 ? 0.9 : 0.3) * here[n]), 0.6 + 0.12 * d3 + 0.6 * tail, from, to);
      }
      return onOrbit(lean, turn);
    });
    for (const [i, j] of [[0, 1], [0, 2], [1, 2]]) {
      const strong = d2 * Math.min(here[i], here[j]) * (at[i][2] > 0 && at[j][2] > 0 ? 0.7 : 0.22);
      if (strong > 0) line(c, bright(strong), 0.65, at[i], at[j]);
    }
    at.forEach(([x, y, z], n) => { if (here[n] > 0) dot(c, x, y, z > 0 ? 1.55 : 1, here[n] * (z > 0 ? 1 : 0.5)); });
    const beat = Math.floor(t * 3);
    if (d3 > 0 && lot(beat, 3) < 0.7) {
      const [x, y] = onGlobe(PARALLELS[Math.floor(lot(beat, 7) * 3)], (lot(beat, 11) - 0.5) * 1.8);
      dot(c, x, y, 1.05, on * d3 * Math.sin(Math.PI * ((t * 3) % 1)));
    }
  },

  /* A lens is held over it here and there. What is under it is larger. */
  searching(c, t, _age, on) {
    const each = 0.95;
    const k = Math.floor(t / each);
    const u = ease((t % each) / each / 0.52);
    const [from, to] = [HOLDS[k % HOLDS.length], HOLDS[(k + 1) % HOLDS.length]];
    const x = from[0] + (to[0] - from[0]) * u;
    const y = from[1] + (to[1] - from[1]) * u - 1.1 * Math.sin(Math.PI * u);
    const turn = 0.35 + t * 0.12;
    globe(c, turn, 0.36 * on, 0.08 * on);
    c.save();
    circle(c, x, y, LENS);
    c.clip();
    c.globalCompositeOperation = 'destination-out';
    c.fillStyle = `rgba(0, 0, 0, ${on})`;
    c.fillRect(x - LENS, y - LENS, LENS * 2, LENS * 2);
    c.globalCompositeOperation = 'source-over';
    c.translate(x, y);
    c.scale(1.75, 1.75);
    c.translate(-x, -y);
    globe(c, turn, 0.92 * on, 0, { width: 0.62 });
    c.strokeStyle = chalk(0.9 * on);
    c.lineWidth = 0.6;
    circle(c, 0, 0, R);
    c.stroke();
    c.restore();
    c.strokeStyle = bright(on);
    c.lineWidth = 1.15;
    circle(c, x, y, LENS);
    c.stroke();
    c.lineCap = 'round';
    const grip = (r: number): Spot => [x + r * Math.SQRT1_2, y + r * Math.SQRT1_2];
    line(c, bright(on), 1.7, grip(LENS + 0.9), grip(LENS + 4));
    c.lineCap = 'butt';
  },

  /* Its parallels are lines of words, read off one by one; then it turns to the next page. */
  reading(c, t, _age, on) {
    const [each, rest] = [0.62, 0.75];
    const whole = LINES.length * each + rest;
    const page = Math.floor(t / whole);
    const k = (t % whole) / each;
    const turned = ease(((t % whole) - LINES.length * each - 0.12) / 0.62);
    const piece = (lat: number, from: number, to: number, strong: number, width: number) => {
      const face = Math.cos((from + to) / 2);
      if (to - from < 0.01 || face < 0.05) return;
      line(c, chalk(strong * on * unit(face * 3)), width, ...Array.from({ length: 7 }, (_, i) => onGlobe(lat, from + ((to - from) * i) / 6)));
    };
    for (const next of turned > 0 ? [0, 1] : [0]) {
      const aside = next ? (1 - turned) * 2.5 : -turned * 2.5;
      LINES.forEach((lat, row) => {
        for (let from = -WIDE, word = 1; from < WIDE - 0.05; word += 1) {
          const to = Math.min(WIDE, from + 0.2 + 0.42 * lot((page + next) * 9 + row * 5, word));
          const read = next ? 0 : unit(((k - row) * 2 * WIDE - from - WIDE) / (to - from));
          const upTo = from + (to - from) * read;
          piece(lat, from + aside, upTo + aside, 0.9, 1.05);
          piece(lat, upTo + aside, to + aside, 0.3, 0.8);
          from = to + 0.13;
        }
      });
    }
    const row = Math.floor(k);
    if (row < LINES.length) {
      const [x, y] = onGlobe(LINES[row], -WIDE + 2 * WIDE * (k - row));
      dot(c, x, y, 1.15, on * Math.min(1, (k - row) * 10, (1 - k + row) * 10 + 0.2));
    }
  },

  /* It turns back, and broken rings wind in to the middle, which lights up as each comes home. */
  recalling(c, t, _age, on) {
    globe(c, -t * 0.6, 0.24 * on, 0.05 * on);
    c.lineCap = 'round';
    for (let n = 0; n < 3; n += 1) {
      const f = (t / 3 + n / 3) % 1;
      const r = R * 0.96 * Math.sin(Math.min(1, 1.02 * (1 - f ** 1.1)) * (Math.PI / 2));
      if (r < 0.5) continue;
      c.strokeStyle = bright(on * unit(f * 4) * unit((1 - f) * 8) * (0.4 + 0.6 * f));
      c.lineWidth = 0.8 + 0.35 * f;
      for (let part = 0; part < 3; part += 1) {
        const start = -t * 0.5 - f * 2.4 + n * 0.9 + (part * TAU) / 3;
        c.beginPath();
        c.arc(0, 0, r, start, start + 1.2);
        c.stroke();
      }
    }
    c.lineCap = 'butt';
    const home = Math.exp(-(t % 1) * 3);
    dot(c, 0, 0, 0.7 + home, on * (0.25 + 0.75 * home));
  },

  /* A pencil writes across it, goes back, and what it wrote is rubbed out behind it. */
  writing(c, t, _age, on) {
    globe(c, 0.35, 0.13 * on, 0.03 * on, { meridians: 3 });
    const u = (t % 3.2) / 3.2;
    const head = unit(u / 0.7);
    const gone = ease((u - 0.8) / 0.2);
    line(c, chalk(0.34 * on), 0.7, [-8.4, 4.6], [8.4, 4.6]);
    c.lineCap = c.lineJoin = 'round';
    if (head > gone) line(c, bright(0.92 * on), 0.95, ...Array.from({ length: 151 }, (_, i) => hand(gone + (head - gone) * (i / 150))));
    const lift = between(0.7, 0.8, u) * (1 - between(0.95, 1, u));
    const back = between(0.76, 0.96, u);
    const [from, to] = [hand(head), hand(0)];
    const [x, y] = [from[0] + (to[0] - from[0]) * back, from[1] + (to[1] - from[1]) * back - 2.4 * lift];
    const along = (far: number, side = 0): Spot => [x + 0.6 * far + 0.8 * side, y - 0.8 * far + 0.6 * side];
    const outline = () => { c.beginPath(); [along(0), along(2.3, 1.05), along(8, 1.05), along(8, -1.05), along(2.3, -1.05)].forEach(([px, py], i) => (i ? c.lineTo(px, py) : c.moveTo(px, py))); c.closePath(); };
    outline();
    c.globalCompositeOperation = 'destination-out';
    c.fillStyle = c.strokeStyle = `rgba(0, 0, 0, ${on})`;
    c.lineWidth = 1.6;
    c.fill();
    c.stroke();
    c.globalCompositeOperation = 'source-over';
    c.strokeStyle = c.fillStyle = bright(on);
    c.lineWidth = 0.8;
    c.stroke();
    line(c, bright(on), 0.8, along(2.3, 1.05), along(2.3, -1.05));
    c.beginPath();
    [along(0), along(1.3, 0.6), along(1.3, -0.6)].forEach(([px, py]) => c.lineTo(px, py));
    c.fill();
    c.lineCap = 'butt';
    c.lineJoin = 'miter';
  },
};

/** One globe throughout: its edge stands, and what goes on in it passes from one act to the next. */
export const paintChalk: Paint = (c, now, was, k) => {
  const on = was ? ease(k) : 1;
  if (was && on < 1) DRAW[was.act](c, was.t, was.age, 1 - on);
  DRAW[now.act](c, now.t, now.age, on);
  c.globalCompositeOperation = 'destination-over';
  c.strokeStyle = chalk(0.68);
  c.lineWidth = 0.95;
  circle(c, 0, 0, R);
  c.stroke();
  c.globalCompositeOperation = 'source-over';
};
