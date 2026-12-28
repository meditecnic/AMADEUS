/*
 * What becomes of SG's chalk once there is something to answer it. The marks let go of the board and fall straight down,
 * lie a moment in a low heap on the composer's edge, and a draught from the left takes them away.
 *
 * Lengths are CSS px from the sheet's top left corner; times are milliseconds, speeds px a second.
 */

import { chance } from './chance';

const GRAVITY = 1500;
/** When the draught comes in at the left, and how fast it crosses the page. */
const WIND_MS = 1090;
const WIND_SPEED = 860;
const GONE_MS = 2700;
const STEP_MS = 1000 / 60;
/** How many times finer than the page the marks are looked at, and so how fine the dust is. */
export const FINE = 2;

export interface Dust {
  /** Moves it on to `ms` after the marks let go, and draws it. False once it is all gone. */
  draw: (ctx: CanvasRenderingContext2D, ms: number) => boolean;
}

export interface Sheet { width: number; height: number; /** Where the composer's edge is, and where it ends on the right. */ edge: number; end: number }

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

/** Eddies of the draught: how wide, which way they lie, how fast they turn, and how fast the air goes in them. */
const EDDIES = [[240, 0.5, 0.6, 210], [130, 2.2, -0.9, 200], [70, 3.9, 1.3, 150]] as const;

/** `marks`: the note as traced. */
export function dustOf(marks: ImageData, { edge, end, width }: Sheet): Dust {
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
  const [x, y, u, v, at, floor, fine, lift, glow, size, gone] = [list(), list(), list(), list(), list(), list(), list(), list(), list(), list(), list()];
  /** 0 on the board, 1 falling, 2 lying, 3 in the wind. */
  const stage = new Uint8Array(count);
  const lost = new Uint8Array(count);
  const landing: [number, number][] = [];
  from.forEach(([x0, y0], i) => {
    x[i] = x0;
    y[i] = y0;
    // The lower marks go first, so nothing falls through what still hangs; every mark crumbles rather than drops.
    at[i] = 30 + 190 * Math.max(0, 1 - y0 / edge) + 330 * next() ** 1.7;
    fine[i] = next() ** 2;
    u[i] = 26 * (next() + next() - 1);
    glow[i] = 0.4 + 0.6 * next();
    size[i] = 0.55 + 0.4 * next() + 0.7 * next() ** 9;
    landing.push([i, at[i] - y0 * 2]);
  });
  const first = from.reduce((least, [x0]) => Math.min(least, x0), width);
  // The heap: whoever comes later lies higher, and it slides out to the sides.
  const heap = new Float32Array(Math.ceil(width) + 2);
  for (const [i] of landing.sort((a, b) => a[1] - b[1])) {
    let bin = Math.max(1, Math.min(heap.length - 2, Math.round(x[i] + 50 * (next() + next() + next() - 1.5))));
    for (let n = 0; n < 60; n += 1) {
      const lower = heap[bin - 1] < heap[bin + 1] ? bin - 1 : bin + 1;
      if (heap[bin] - heap[lower] < 0.5 || lower < 1 || lower > heap.length - 2) break;
      bin = lower;
    }
    // The finest never comes to rest there: it is lost on the way down.
    if (fine[i] < 0.45) heap[bin] += 0.13;
    else lost[i] = 1;
    floor[i] = edge - heap[bin] - 0.4;
    u[i] += (bin - x[i]) * 1.1;
    // What lies on top goes first.
    lift[i] = WIND_MS + 90 + ((bin - first) / WIND_SPEED) * 1000 + 420 * next() ** 2.4 + 12 * Math.max(0, 5 - heap[bin]);
    gone[i] = 420 + 620 * next();
  }
  let clock = 0;

  const step = () => {
    const s = STEP_MS / 1000;
    const t = clock / 1000;
    for (let i = 0; i < count; i += 1) {
      if (stage[i] === 0) { if (clock < at[i]) continue; stage[i] = 1; }
      if (stage[i] !== 3 && clock >= lift[i]) {
        // Knocked loose, it is ground finer still.
        if (stage[i] === 2) { fine[i] = next(); v[i] = -30 - 230 * fine[i] * next(); }
        stage[i] = 3;
      }
      if (stage[i] === 2) continue;
      if (stage[i] === 1) {
        v[i] += (GRAVITY - v[i] * (1.2 + 3.4 * fine[i])) * s;
        u[i] -= u[i] * 1.1 * s;
      } else {
        let airX = 640;
        let airY = -70;
        for (const [wide, angle, turns, speed] of EDDIES) {
          const [kx, ky] = [Math.cos(angle), Math.sin(angle)];
          const wave = speed * Math.cos(((kx * x[i] + ky * y[i]) * 2 * Math.PI) / wide - turns * 6.283 * t);
          airX += ky * wave;
          airY -= kx * wave;
        }
        // The finer it is the sooner it goes with the air; the coarse only hops along the edge.
        const take = Math.min(1, s * (3.2 + 9 * fine[i]));
        u[i] += (airX * (0.62 + 0.5 * fine[i]) - u[i]) * take;
        v[i] += (airY * (0.35 + 1.5 * fine[i]) - v[i]) * take + 560 * (1 - fine[i]) * s;
      }
      x[i] += u[i] * s;
      y[i] += v[i] * s;
      if (y[i] < floor[i] || x[i] > end) continue;
      if (stage[i] === 1) {
        y[i] = floor[i];
        if (v[i] > 260 && next() < 0.35) { v[i] *= -0.16 * next(); u[i] = 70 * (next() - 0.5); } else stage[i] = 2;
      } else { y[i] = edge - 0.6; v[i] = -(40 + 120 * next()); }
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
        let left = stage[i] === 3 ? 1 - (clock - lift[i]) / gone[i] : 1;
        if (lost[i] && stage[i]) left = Math.min(left, 1.3 - (clock - at[i]) / 620);
        if (left <= 0) continue;
        ctx.globalAlpha = glow[i] * Math.min(1, left * 1.5) * (stage[i] === 2 ? 0.26 : 1);
        // Quick ones are seen as short streaks.
        const long = Math.min(2.4, Math.abs(v[i]) * 0.004);
        const wide = stage[i] === 3 ? Math.min(3, Math.abs(u[i]) * 0.005) : 0;
        if (long > wide) ctx.fillRect(x[i], y[i] - long, size[i], size[i] + long);
        else ctx.fillRect(x[i] - wide, y[i] - size[i], size[i] + wide, size[i]);
      }
      return true;
    },
  };
}
