/*
 * What becomes of SG's chalk once there is something to answer it. The marks let go of the board and fall straight down
 * onto the composer's frame, which is a chalk line itself, and go into it: the line lights up where they land, and the
 * light runs along it to both sides, round the corners, and sinks back into the line.
 *
 * Lengths are CSS px from the sheet's top left corner; times are milliseconds, speeds px a second.
 */

import { chance } from './chance';

const GRAVITY = 1500;
/** The frame's line is looked at in pieces this long. */
const PIECE = 3;
/** In how long the light in it falls to a third. */
const FADE_MS = 400;
const STEP_MS = 1000 / 60;
/** How many times finer than the page the marks are looked at, and so how fine the dust is. */
export const FINE = 2;

export interface Dust {
  /** Moves it on to `ms` after the marks let go, and draws it. False once it is all gone. */
  draw: (ctx: CanvasRenderingContext2D, ms: number) => boolean;
}

/** The composer's frame. Its upper left corner is cut. */
export interface Frame { left: number; right: number; top: number; bottom: number; cut: number }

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

type Place = [x: number, y: number];

/** The way along the frame from the middle of its upper edge to the middle of the lower one, a place every PIECE. */
function wayRound(corners: Place[]): Place[] {
  const out: Place[] = [corners[0]];
  let over = 0;
  for (let n = 1; n < corners.length; n += 1) {
    const [[x0, y0], [x1, y1]] = [corners[n - 1], corners[n]];
    const long = Math.hypot(x1 - x0, y1 - y0);
    let at = PIECE - over;
    for (; at <= long; at += PIECE) out.push([x0 + ((x1 - x0) * at) / long, y0 + ((y1 - y0) * at) / long]);
    over = long - (at - PIECE);
  }
  return out;
}

/** `marks`: the note as traced. */
export function dustOf(marks: ImageData, { left, right, top, bottom, cut }: Frame): Dust {
  const next = chance(5);
  const from: Place[] = [];
  for (let y = 0, at = 3; y < marks.height; y += 1) {
    for (let x = 0; x < marks.width; x += 1, at += 4) {
      // A mark is full of holes, as the board's tooth leaves it.
      if (marks.data[at] > 40 + 330 * next()) from.push([(x + next()) / FINE, (y + next()) / FINE]);
    }
  }
  const count = from.length;
  const list = () => new Float32Array(count);
  const [x, y, u, v, at, fine, glow, size, landed] = [list(), list(), list(), list(), list(), list(), list(), list(), list()];
  /** 0 on the board, 1 falling, 2 in the line. */
  const stage = new Uint8Array(count);
  from.forEach(([x0, y0], i) => {
    x[i] = x0;
    y[i] = y0;
    // Every mark crumbles rather than drops.
    at[i] = 30 + 60 * Math.max(0, 1 - y0 / top) + 300 * next() ** 1.6;
    fine[i] = next() ** 2;
    u[i] = 30 * (next() + next() - 1);
    glow[i] = 0.4 + 0.6 * next();
    size[i] = 0.55 + 0.4 * next() + 0.7 * next() ** 9;
  });

  const middle = (left + right) / 2;
  const ways = [
    wayRound([[middle, top], [left + cut, top], [left, top + cut], [left, bottom], [middle, bottom]]),
    wayRound([[middle, top], [right, top], [right, bottom], [middle, bottom]]),
  ].map((places) => ({
    places,
    lit: new Float32Array(places.length),
    grain: places.map(() => 0.65 + 0.35 * next()), // chalk takes light unevenly
  }));
  /** What one grain brings to its piece of the line. */
  const each = (110 * PIECE) / Math.max(1, count);
  let clock = 0;
  let falling = count;

  const step = () => {
    const s = STEP_MS / 1000;
    for (const { lit } of ways) {
      const was = lit.slice();
      const fade = Math.exp(-STEP_MS / FADE_MS);
      for (let n = 0; n < lit.length; n += 1) {
        // It sets out slowly from the middle and runs quicker the further it has come.
        const back = Math.max(0, n - (Math.min(780, 90 + 2.3 * n * PIECE) * s) / PIECE);
        const whole = Math.floor(back);
        lit[n] = fade * (was[whole] + ((was[whole + 1] ?? 0) - was[whole]) * (back - whole));
      }
    }
    for (let i = 0; i < count; i += 1) {
      if (stage[i] === 0) { if (clock < at[i]) continue; stage[i] = 1; }
      if (stage[i] === 2) continue;
      v[i] += (GRAVITY - v[i] * (0.9 + 1.9 * fine[i])) * s;
      u[i] -= u[i] * 1.1 * s;
      x[i] += u[i] * s;
      y[i] += v[i] * s;
      if (y[i] < top) continue;
      y[i] = top;
      stage[i] = 2;
      landed[i] = clock;
      falling -= 1;
      const { lit } = ways[x[i] < middle ? 0 : 1];
      const piece = Math.round(Math.abs(x[i] - middle) / PIECE);
      if (piece < lit.length) lit[piece] += each;
    }
  };

  return {
    draw(ctx, ms) {
      // In even steps, so that it goes the same on every screen; after a long pause it only catches up so far.
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) { clock += STEP_MS; step(); }
      if (clock + STEP_MS <= ms) clock = ms;
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      for (let i = 0; i < count; i += 1) {
        const stays = stage[i] === 2 ? 1 - (clock - landed[i]) / 130 : 1;
        if (stays <= 0) continue;
        ctx.globalAlpha = glow[i] * stays;
        const long = stage[i] === 1 ? Math.min(2.4, v[i] * 0.004) : 0; // quick ones are seen as short streaks
        ctx.fillRect(x[i], y[i] - long, size[i], size[i] + long);
      }
      let brightest = 0;
      for (const { places, lit, grain } of ways) {
        for (let n = 1; n < places.length; n += 1) {
          const light = 1 - Math.exp(-lit[n]);
          brightest = Math.max(brightest, light);
          if (light < 0.01) continue;
          ctx.beginPath();
          ctx.moveTo(...places[n - 1]);
          ctx.lineTo(...places[n]);
          // The line itself, and the haze of chalk about it.
          for (const [wide, share] of [[13, 0.035], [6, 0.07], [3, 0.16], [1.5, grain[n]]]) {
            ctx.globalAlpha = light * share;
            ctx.lineWidth = wide;
            ctx.stroke();
          }
        }
      }
      return falling > 0 || brightest > 0.01;
    },
  };
}
