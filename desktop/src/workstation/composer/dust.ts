/*
 * What becomes of SG's chalk once there is something to answer it. The marks let go of the board and fall straight down
 * onto the composer's edge, and there they run like water: slowly out to both sides, thinner and thinner, and off the ends.
 *
 * Lengths are CSS px from the sheet's top left corner; times are milliseconds, speeds px a second.
 */

import { chance } from './chance';

const GRAVITY = 1500;
/** How long a grain runs along the edge before it begins to go, if it has not come to the end by then, and until it has. */
const RUN_MS = [1500, 2700] as const;
const GONE_MS = 3900;
const STEP_MS = 1000 / 60;
/** How many times finer than the page the marks are looked at, and so how fine the dust is. */
export const FINE = 2;

export interface Dust {
  /** Moves it on to `ms` after the marks let go, and draws it. False once it is all gone. */
  draw: (ctx: CanvasRenderingContext2D, ms: number) => boolean;
}

export interface Sheet { /** Where the composer's edge is, and its two ends. */ edge: number; ends: [left: number, right: number] }

/** Draws the note's marks again, FINE times as large and without the chalk's grain, from `left` and `top` of the page. */
export function trace(ctx: CanvasRenderingContext2D, note: Element, left: number, top: number) {
  const head = note.querySelector('h2');
  const words = head?.firstChild;
  const said = words?.nodeValue;
  if (head && said) {
    const { fontWeight, fontSize, fontFamily } = getComputedStyle(head);
    ctx.setTransform(FINE, 0, 0, FINE, -left * FINE, -top * FINE);
    ctx.font = `${fontWeight} ${fontSize} ${fontFamily}`;
    const { fontBoundingBoxAscent } = ctx.measureText(said);
    const range = document.createRange();
    [...said].forEach((char, i) => {
      range.setStart(words, i);
      range.setEnd(words, i + 1);
      const at = range.getBoundingClientRect();
      ctx.fillText(char, at.left, at.top + fontBoundingBoxAscent);
    });
  }
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  for (const path of note.querySelectorAll('path')) {
    const m = path.getScreenCTM();
    if (!m) continue;
    ctx.setTransform(m.a * FINE, m.b * FINE, m.c * FINE, m.d * FINE, (m.e - left) * FINE, (m.f - top) * FINE);
    ctx.lineWidth = parseFloat(getComputedStyle(path).strokeWidth);
    ctx.stroke(new Path2D(path.getAttribute('d') ?? ''));
  }
}

/** `marks`: the note as traced. */
export function dustOf(marks: ImageData, { edge, ends }: Sheet): Dust {
  const next = chance(5);
  const from: [number, number][] = [];
  for (let y = 0, at = 3; y < marks.height; y += 1) {
    for (let x = 0; x < marks.width; x += 1, at += 4) {
      // A mark is full of holes, as the board's tooth leaves it.
      if (marks.data[at] > 40 + 330 * next()) from.push([(x + next()) / FINE, (y + next()) / FINE]);
    }
  }
  const count = from.length;
  const list = () => new Float32Array(count);
  const [x, y, u, v, at, fine, pace, deep, glow, size, landed] = [list(), list(), list(), list(), list(), list(), list(), list(), list(), list(), list()];
  /** 0 on the board, 1 falling, 2 running along the edge, 3 over the end of it. */
  const stage = new Uint8Array(count);
  const middle = (ends[0] + ends[1]) / 2;
  const half = (ends[1] - ends[0]) / 2;
  from.forEach(([x0, y0], i) => {
    x[i] = x0;
    y[i] = y0;
    // Every mark crumbles rather than drops.
    at[i] = 30 + 90 * Math.max(0, 1 - y0 / edge) + 380 * next() ** 1.6;
    fine[i] = next() ** 2;
    pace[i] = 0.7 + 0.6 * next();
    u[i] = 30 * (next() + next() - 1);
    // How high in the stream it goes; it is deepest in the middle.
    deep[i] = 5.5 * next() ** 1.8 * Math.max(0.2, 1 - ((x0 - middle) / half) ** 2);
    glow[i] = 0.4 + 0.6 * next();
    size[i] = 0.55 + 0.4 * next() + 0.7 * next() ** 9;
  });
  let clock = 0;

  const step = () => {
    const s = STEP_MS / 1000;
    for (let i = 0; i < count; i += 1) {
      if (stage[i] === 0) { if (clock < at[i]) continue; stage[i] = 1; }
      if (stage[i] === 2) {
        // The further out the quicker, as anything spreads that is poured; it takes a while to get going.
        const out = x[i] - middle;
        u[i] += ((out < 0 ? -1 : 1) * (22 + 0.95 * Math.abs(out)) * pace[i] - u[i]) * s * 2.2;
        y[i] = edge - 0.5 - deep[i] * Math.exp((landed[i] - clock) / 1100);
        if (x[i] < ends[0] || x[i] > ends[1]) { stage[i] = 3; landed[i] = clock; u[i] *= 0.45; v[i] = 0; }
      } else {
        v[i] += ((stage[i] === 1 ? GRAVITY : 420) - v[i] * (1.2 + 3.4 * fine[i])) * s;
        u[i] -= u[i] * 1.1 * s;
        y[i] += v[i] * s;
        if (stage[i] === 1 && y[i] >= edge - deep[i]) { stage[i] = 2; landed[i] = clock; }
      }
      x[i] += u[i] * s;
    }
  };

  return {
    draw(ctx, ms) {
      // In even steps, so that it goes the same on every screen; after a long pause it only catches up so far.
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) { clock += STEP_MS; step(); }
      if (clock + STEP_MS <= ms) clock = ms;
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      if (clock >= GONE_MS) return false;
      for (let i = 0; i < count; i += 1) {
        const age = clock - landed[i];
        let left = 1;
        if (stage[i] === 2) left = 0.5 * Math.min(1, (RUN_MS[1] - age * pace[i]) / (RUN_MS[1] - RUN_MS[0]));
        else if (stage[i] === 3) left = 0.5 * (1 - age / (280 + 260 * fine[i]));
        if (left <= 0) continue;
        ctx.globalAlpha = glow[i] * left;
        const long = Math.min(2.4, v[i] * 0.004) * (stage[i] === 2 ? 0 : 1); // quick ones are seen as short streaks
        ctx.fillRect(x[i], y[i] - long, size[i], size[i] + long);
      }
      return true;
    },
  };
}
