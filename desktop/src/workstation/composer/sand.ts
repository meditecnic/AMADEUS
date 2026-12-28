/*
 * What β's wake comes to. The butterfly's touch runs back along the ribbon (wake.ts) and every line of it falls to dust.
 * The dust is carried: the air under it turns in slow eddies, takes the light grains at once and the heavy ones late, and
 * little by little each is drawn to its place in the words. When the butterfly is sent off, the beat of its wings wears
 * the words away and carries them after it.
 *
 * Lengths are the wake's own, from the landing with y down; times are milliseconds, speeds px a second.
 */

import { STEPS, STRANDS, WAKE_BOX, bright, strandAt } from './wake';

/** How long the touch takes to run back to where the ribbon begins. */
const RUN_MS = 460;
/** From its touch until a grain lies where it belongs, more or less. */
const FALL_MS = 1240;
const STILL_MS = RUN_MS + 40 + FALL_MS * 1.12;
/** The words are gone this long after the butterfly is sent off; it is out of sight a little later (butterfly.css). */
const BLOWN_MS = 1950;
const STEP_MS = 1000 / 60;
/** What is left of a grain's light where it was a step ago: it is seen as a short thread, not as a dot. */
const AFTERGLOW = 0.46;
/** Grains to a line of the ribbon; the two outer ones are drawn stronger. */
const INNER = 540;
const OUTER = 1700;
/** Between two grains of a stroke, in CSS px. */
const PITCH = 0.6;

export interface Words { text: string; font: string; size: number; /** Between characters, in em. */ gap: number }

export interface Sand {
  /** How far back along the ribbon the touch has got, as a step of the wake. */
  front: (ms: number) => number;
  /** Back on the ribbon, for another landing. */
  reset: () => void;
  /** Lets the air work until `ms` after the landing and `gust` after they were sent off (negative: not yet), and draws
   *  the grains over what is fading of the last frame. False once nothing moves any more. */
  draw: (ctx: CanvasRenderingContext2D, ms: number, gust: number) => boolean;
  /** Draws the words as they lie. */
  lie: (ctx: CanvasRenderingContext2D) => void;
}

type Place = [x: number, y: number];

const unit = (t: number) => Math.max(0, Math.min(1, t));
const smooth = (t: number) => t * t * t * (t * (6 * t - 15) + 10);

/** Even chance, the same every time. */
function chance(seed: number) {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** A place for a grain on every bit of the strokes, in CSS px from the middle of the words. */
function strokes({ text, font, size, gap }: Words, next: () => number): Place[] {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) return [];
  const face = `400 ${size / PITCH}px ${font}`;
  const step = (gap * size) / PITCH;
  ctx.font = face;
  const wide = [...text].map((char) => ctx.measureText(char).width + step);
  const width = Math.ceil(wide.reduce((sum, w) => sum + w, step));
  const height = Math.ceil((size / PITCH) * 1.4);
  canvas.width = width;
  canvas.height = height;
  ctx.font = face;
  ctx.textBaseline = 'middle';
  let at = step;
  [...text].forEach((char, i) => { ctx.fillText(char, at, height / 2); at += wide[i]; });
  const { data } = ctx.getImageData(0, 0, width, height);
  const out: Place[] = [];
  for (let i = 0; i < width * height; i += 1) {
    if (data[i * 4 + 3] < 40 + next() * 160) continue;
    out.push([((i % width) + next() - width / 2) * PITCH, (Math.floor(i / width) + next() - height / 2) * PITCH]);
  }
  return out;
}

/** The places in columns from left to right, each from top to bottom: two clouds of the same number, taken in this order,
 *  lie over each other. `stray`: how far over the edge of its column a place may be counted. */
function inOrder(places: Place[], stray: () => number): Place[] {
  const all = places.map((place) => ({ place, x: place[0] + stray() })).sort((a, b) => a.x - b.x);
  const column = Math.ceil(Math.sqrt(all.length) * 2);
  const out: Place[] = [];
  for (let i = 0; i < all.length; i += column) {
    for (const { place } of all.slice(i, i + column).sort((a, b) => a.place[1] - b.place[1])) out.push(place);
  }
  return out;
}

/** The ribbon as grains: evenly along each of its lines, the closer the brighter it is there. */
function threads(next: () => number): { place: Place; t: number }[] {
  const reach = [0];
  for (let i = 1; i <= STEPS; i += 1) reach.push(reach[i - 1] + bright(i / STEPS) + 0.1);
  const out: { place: Place; t: number }[] = [];
  for (let s = -STRANDS; s <= STRANDS; s += 1) {
    const count = Math.abs(s) === STRANDS ? OUTER : INNER;
    for (let j = 0, i = 0; j < count; j += 1) {
      const far = ((j + next()) / count) * reach[STEPS];
      while (reach[i + 1] < far) i += 1;
      out.push({ place: strandAt(i, s / STRANDS), t: i / STEPS });
    }
  }
  return out;
}

/** The air: eddies of several sizes, each drifting its own way. [across, angle, turns a second, speed] */
const EDDIES = [[310, 0.5, 0.18, 74], [205, 2.2, -0.24, 78], [128, 3.9, 0.34, 66], [84, 1.3, -0.5, 46], [54, 5.1, 0.7, 28]] as const;
const CELL = 18;
const AIR = { left: -340, top: -640, across: 52, down: 40 };

/** Fills `flow` with the speed of the air at every corner of a grid, `t` seconds on. No air is made or lost in it, so
 *  dust neither heaps up nor thins out by itself. */
function stir(flow: Float32Array, t: number) {
  for (let j = 0, at = 0; j < AIR.down; j += 1) {
    for (let i = 0; i < AIR.across; i += 1, at += 2) {
      const x = AIR.left + i * CELL;
      const y = AIR.top + j * CELL;
      let u = 0;
      let v = 0;
      for (const [size, angle, turns, speed] of EDDIES) {
        const kx = Math.cos(angle);
        const ky = Math.sin(angle);
        const wave = (2 * Math.PI) / size;
        // Two crossing waves to a size, or it would blow in stripes.
        const one = speed * Math.cos((kx * x + ky * y) * wave + turns * 6.283 * t);
        const two = speed * Math.cos((ky * x - kx * y) * wave * 0.87 - turns * 5.1 * t + size);
        u += ky * one - kx * two;
        v += -kx * one - ky * two;
      }
      flow[at] = u;
      flow[at + 1] = v;
    }
  }
}

let last: { key: string; sand: Sand } | undefined;

/** `scale`: CSS px to one of the wake's. `middle`: where the middle of the words is. `dot`: a grain, in CSS px. */
export function sandOf(words: Words, scale: number, middle: Place, [dim, lit]: [string, string], dot: number): Sand {
  // Called back over an emptied line it is the same sand.
  const key = JSON.stringify([words, scale, middle, dim, lit, dot]);
  if (last?.key === key) return last.sand;
  const next = chance(7);
  const lie = strokes(words, next).map(([x, y]): Place => [middle[0] + x / scale, middle[1] + y / scale]);
  const from = threads(next);
  const count = lie.length ? from.length : 0;
  // How many times over the strokes are covered: on a coarse screen a grain is bigger, and as many would glare.
  const deep = Math.max(1, (count / lie.length) * (dot / 0.72) ** 1.7);
  const when = new Map(from.map(({ place, t }) => [place, t]));
  const start = inOrder(from.map(({ place }) => place), () => 70 * (next() + next() - 1));
  const goal = inOrder(start.map((_, i) => lie[i % Math.max(1, lie.length)]), () => 0);

  const list = () => new Float32Array(count);
  const [x0, y0, x1, y1, x, y, u, v] = [list(), list(), list(), list(), list(), list(), list(), list()];
  const [at, life, hang, heavy, glow, rest, size, lift, gone, turn, asideX, asideY] = [list(), list(), list(), list(), list(), list(), list(), list(), list(), list(), list(), list()];
  const isLit = new Uint8Array(count);
  for (let i = 0; i < count; i += 1) {
    const t = when.get(start[i]) ?? 0;
    [x0[i], y0[i]] = start[i];
    [x1[i], y1[i]] = goal[i];
    const spilt = next() < 0.018; // not everything stays on the strokes
    if (spilt) { x1[i] += (22 * (next() - 0.5)) / scale; y1[i] += (3 + 20 * next() ** 2) / scale; }
    at[i] = RUN_MS * (1 - t) ** 0.85 + 40 * next();
    life[i] = FALL_MS * (0.82 + 0.3 * next());
    hang[i] = 0.1 + 0.3 * next();
    heavy[i] = next() ** 2;
    glow[i] = 0.62 + 0.38 * bright(t);
    rest[i] = (spilt ? 0.5 : 0.62 + 0.38 * next()) / (spilt ? 1 : deep);
    size[i] = 0.85 + 0.35 * next() + 0.8 * next() ** 8;
    turn[i] = 6.283 * next();
    // No two are in quite the same air, or they would drift as one cloth.
    const far = 62 * next() ** 1.5;
    asideX[i] = far * Math.cos(turn[i]);
    asideY[i] = far * Math.sin(turn[i]);
    isLit[i] = next() < 0.62 ? 1 : 0;
    // The words wear away from the left, a patch here before a patch there.
    const across = (x1[i] - middle[0]) * scale;
    const up = (y1[i] - middle[1]) * scale;
    const patch = Math.sin(across * 0.11 + 2 * Math.sin(up * 0.09)) + Math.sin(up * 0.16 - across * 0.05 + 1);
    lift[i] = 0.95 * (across + 170) + 55 * (patch + 2) + 190 * next() ** 2;
    gone[i] = 620 + 900 * next() ** 1.4;
  }

  const flow = new Float32Array(AIR.across * AIR.down * 2);
  let clock = 0;
  let blown = 0;

  const step = (dt: number, gust: number) => {
    stir(flow, clock / 1000);
    const s = dt / 1000;
    // Up and to the right, as the butterfly goes, in the strokes of its wings.
    const beat = gust < 0 ? 0 : (1 + 0.45 * Math.sin(gust * 0.017)) / scale;
    for (let i = 0; i < count; i += 1) {
      const age = clock - at[i];
      if (age <= 0) continue;
      const off = gust < 0 ? -1 : gust - lift[i];
      const part = Math.min(1, age / life[i]);
      if (off < 0 && part === 1) { x[i] = x1[i]; y[i] = y1[i]; u[i] = 0; v[i] = 0; continue; }
      const apart = off < 0 ? 1 : 0.35; // the words come off in wisps
      const gx = Math.max(0, Math.min(AIR.across - 1.01, (x[i] + asideX[i] * apart - AIR.left) / CELL));
      const gy = Math.max(0, Math.min(AIR.down - 1.01, (y[i] + asideY[i] * apart - AIR.top) / CELL));
      const cx = Math.floor(gx); const cy = Math.floor(gy);
      const fx = gx - cx; const fy = gy - cy;
      const a = (cy * AIR.across + cx) * 2; const b = a + AIR.across * 2;
      const airX = (flow[a] * (1 - fx) + flow[a + 2] * fx) * (1 - fy) + (flow[b] * (1 - fx) + flow[b + 2] * fx) * fy;
      const airY = (flow[a + 1] * (1 - fx) + flow[a + 3] * fx) * (1 - fy) + (flow[b + 1] * (1 - fx) + flow[b + 3] * fx) * fy;
      if (off >= 0) {
        const wind = beat * unit(off / 380) * (1 - 0.45 * heavy[i]);
        const take = Math.min(1, s / (0.07 + 0.22 * heavy[i]));
        u[i] += (airX * 1.15 + 215 * wind - u[i]) * take;
        v[i] += (airY * 1.15 - 165 * wind + 60 * heavy[i] - v[i]) * take;
      } else {
        const pull = smooth(unit((part - hang[i]) / (0.92 - hang[i])));
        const take = Math.min(1, s / (0.07 + 0.3 * heavy[i])) * (1 - pull);
        const hold = 13 * pull;
        const toX = hold * hold * (x1[i] - x[i]);
        const toY = hold * hold * (y1[i] - y[i]);
        const round = 0.75 * (1 - pull); // it comes in on a curve
        u[i] += (airX - u[i]) * take + (toX - round * toY - 2 * hold * u[i]) * s;
        v[i] += (airY - 14 + 56 * heavy[i] - v[i]) * take + (toY + round * toX - 2 * hold * v[i]) * s;
        if (part > 0.86) { // the last of the way it only settles
          const near = Math.min(1, s * 14);
          x[i] += (x1[i] - x[i]) * near;
          y[i] += (y1[i] - y[i]) * near;
        }
      }
      x[i] += u[i] * s;
      y[i] += v[i] * s;
    }
  };

  const paint = (ctx: CanvasRenderingContext2D, ms: number, gust: number, light = 1) => {
    const side = dot / scale;
    ctx.globalCompositeOperation = 'lighter';
    for (const pass of [0, 1]) {
      ctx.fillStyle = pass ? lit : dim;
      for (let i = 0; i < count; i += 1) {
        if (isLit[i] !== pass || ms <= at[i]) continue;
        const lain = unit((ms - at[i]) / life[i]);
        const pull = lain * lain * lain;
        let alpha = glow[i] + (rest[i] - glow[i]) * pull;
        let loose = 1 - pull;
        const off = gust < 0 ? -1 : gust - lift[i];
        if (off >= 0) {
          const left = 1 - off / gone[i];
          if (left <= 0) continue;
          const free = Math.min(1, off / 160);
          alpha = (alpha + (0.8 - alpha) * free) * left * Math.sqrt(left);
          loose = Math.max(loose, free);
        }
        // Tumbling, it catches the light now and then.
        if (loose > 0.02) alpha *= 1 - loose * 0.38 * (1 + Math.sin(turn[i] + ms * 0.011));
        if (alpha < 0.01) continue;
        const a = side * (1 + (size[i] - 1) * loose);
        ctx.globalAlpha = Math.min(1, alpha * light * (1 + 0.8 * loose));
        ctx.fillRect(x[i] - a / 2, y[i] - a / 2, a, a);
      }
    }
    ctx.globalAlpha = 1;
  };

  const sand: Sand = {
    front: (ms) => Math.round(STEPS * (1 - Math.min(1, ms / RUN_MS) ** (1 / 0.85))),
    reset() {
      clock = 0;
      blown = 0;
      x.set(x0); y.set(y0); u.fill(0); v.fill(0);
    },
    draw(ctx, ms, gust) {
      // In even steps, so that it falls the same on every screen; after a long pause it only catches up so far.
      const { left, right, up, down } = WAKE_BOX;
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) {
        clock += STEP_MS;
        if (gust >= 0) blown += STEP_MS;
        step(STEP_MS, gust >= 0 ? blown : -1);
        ctx.globalCompositeOperation = 'destination-out';
        ctx.globalAlpha = 1 - AFTERGLOW;
        ctx.fillRect(-left, -up, left + right, up + down);
        paint(ctx, clock, gust < 0 ? -1 : blown, 1 - AFTERGLOW);
      }
      if (clock + STEP_MS <= ms) clock = ms;
      if (gust >= 0 && gust - blown > STEP_MS * 2) blown = gust;
      const moving = gust < 0 ? ms < STILL_MS : gust < BLOWN_MS;
      if (!moving) {
        ctx.clearRect(-left, -up, left + right, up + down);
        if (gust < 0) paint(ctx, STILL_MS, -1);
      }
      return moving;
    },
    lie(ctx) {
      clock = STILL_MS;
      x.set(x1); y.set(y1); u.fill(0); v.fill(0);
      paint(ctx, STILL_MS, -1);
    },
  };
  sand.reset();
  last = { key, sand };
  return sand;
}
