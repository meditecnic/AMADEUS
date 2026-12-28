/*
 * What β's wake comes to. The butterfly's touch runs back along the ribbon (wake.ts) and every line of it falls to sand;
 * the sand hangs in the air for a moment, thread by thread as it lay, and runs together into words. When the butterfly
 * is sent off, the beat of its wings carries them off with it.
 *
 * Lengths are the wake's own, from the landing with y down; times are milliseconds.
 */

import { STEPS, STRANDS, bright, strandAt } from './wake';

/** How long the touch takes to run back to where the ribbon begins. */
const RUN_MS = 420;
/** From its touch until a grain lies where it belongs, more or less. */
const FALL_MS = 880;
/** The words go up from left to right, each grain in this long. */
const LIFT_MS = 600;
/** Grains to a line of the ribbon; the two outer ones are drawn stronger. */
const INNER = 540;
const OUTER = 1700;
/** Between two grains of a stroke, in CSS px. */
const PITCH = 0.6;

export interface Words { text: string; font: string; size: number; /** Between characters, in em. */ gap: number }

export interface Sand {
  /** How far back along the ribbon the touch has got, as a step of the wake. */
  front: (ms: number) => number;
  /** Draws the grains `ms` after the landing and `gust` after they were sent off (negative: not yet). */
  draw: (ctx: CanvasRenderingContext2D, ms: number, gust: number) => void;
  /** At rest from here on; and, once sent off, gone after `blown`. */
  still: number;
  blown: number;
}

type Place = [x: number, y: number];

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
 *  lie over each other. */
function inOrder(places: Place[]): Place[] {
  const all = [...places].sort((a, b) => a[0] - b[0]);
  const column = Math.ceil(Math.sqrt(all.length) * 2);
  const out: Place[] = [];
  for (let i = 0; i < all.length; i += column) out.push(...all.slice(i, i + column).sort((a, b) => a[1] - b[1]));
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
  const start = inOrder(from.map(({ place }) => place));
  const goal = inOrder(start.map((_, i) => lie[i % Math.max(1, lie.length)]));

  const x0 = new Float32Array(count); const y0 = new Float32Array(count);
  const x1 = new Float32Array(count); const y1 = new Float32Array(count);
  const driftX = new Float32Array(count); const driftY = new Float32Array(count);
  const at = new Float32Array(count); const life = new Float32Array(count);
  const glow = new Float32Array(count); const rest = new Float32Array(count);
  const hang = new Float32Array(count);
  const offX = new Float32Array(count); const offY = new Float32Array(count);
  const lift = new Float32Array(count);
  const isLit = new Uint8Array(count);
  for (let i = 0; i < count; i += 1) {
    const [x, y] = start[i];
    const t = when.get(start[i]) ?? 0;
    [x0[i], y0[i]] = [x, y];
    [x1[i], y1[i]] = goal[i];
    const spilt = next() < 0.018; // not everything stays on the strokes
    if (spilt) { x1[i] += (22 * (next() - 0.5)) / scale; y1[i] += (3 + 20 * next() ** 2) / scale; }
    // The air turns slowly, and the same way for all that hang near each other.
    driftX[i] = 38 * Math.sin(y * 0.016 + 1.3 * Math.sin(x * 0.011)) + 9 * (next() - 0.5);
    driftY[i] = 30 * Math.cos(x * 0.014 + 1.3 * Math.sin(y * 0.010)) + 16 + 9 * (next() - 0.5);
    at[i] = RUN_MS * (1 - t) ** 0.85 + 30 * next();
    life[i] = FALL_MS * (0.88 + 0.24 * next());
    hang[i] = 0.26 * next() ** 1.5;
    // Up and to the right, as the butterfly goes.
    const across = (x1[i] - middle[0]) * scale;
    offX[i] = (134 + 38 * Math.sin(y1[i] * scale * 0.06 + across * 0.019) + 168 * next() ** 2) / scale;
    offY[i] = (-78 - 34 * Math.cos(across * 0.04) - 146 * next() ** 2) / scale;
    lift[i] = 0.8 * (across + 170) + 40 * next();
    glow[i] = 0.34 + 0.56 * bright(t);
    rest[i] = (spilt ? 0.5 : 0.62 + 0.38 * next()) / (spilt ? 1 : deep);
    isLit[i] = next() < 0.62 ? 1 : 0;
  }

  const sand: Sand = {
    front: (ms) => Math.round(STEPS * (1 - Math.min(1, ms / RUN_MS) ** (1 / 0.85))),
    still: RUN_MS + 30 + FALL_MS * 1.12,
    blown: 0.8 * 340 + 40 + LIFT_MS,
    draw(ctx, ms, gust) {
      const side = dot / scale;
      ctx.globalCompositeOperation = 'lighter';
      for (const pass of [0, 1]) {
        ctx.fillStyle = pass ? lit : dim;
        for (let i = 0; i < count; i += 1) {
          if (isLit[i] !== pass) continue;
          const u = Math.min(1, (ms - at[i]) / life[i]);
          if (u <= 0) continue;
          const pull = smooth(Math.max(0, (u - hang[i]) / (1 - hang[i])));
          const loose = (1 - pull) * u * (2 - u);
          let x = x0[i] + (x1[i] - x0[i]) * pull + driftX[i] * loose;
          let y = y0[i] + (y1[i] - y0[i]) * pull + driftY[i] * loose;
          let alpha = glow[i] + (rest[i] - glow[i]) * pull * pull;
          if (gust >= 0) {
            const v = Math.max(0, Math.min(1, (gust - lift[i]) / LIFT_MS));
            x += offX[i] * v * v;
            y += offY[i] * v * v;
            alpha = (alpha + (0.62 - alpha) * Math.min(1, 5 * v)) * (1 - v) * Math.sqrt(1 - v);
          }
          if (alpha < 0.01) continue;
          ctx.globalAlpha = alpha;
          ctx.fillRect(x - side / 2, y - side / 2, side, side);
        }
      }
      ctx.globalAlpha = 1;
    },
  };
  last = { key, sand };
  return sand;
}
