/*
 * SG's page names are chalk. When the page is turned the old one lets go of the board, falls onto the frame's lower line,
 * which is chalk too, and goes into it: the line lights where it lands, and the light runs off along it to both sides and
 * sinks back. (The empty conversation's words do the same on the composer: composer/dust.ts.)
 *
 * Lengths are CSS px of the canvas, which stands on the window's lower edge; times are milliseconds, speeds px a second.
 */

import { chance } from './composer/chance';
import { outlineOf, type Remains } from './sectionRemains';

const GRAVITY = 900;
/** One grain to this much of the outline. */
const GRAIN = 0.42;
/** The frame's line is looked at in pieces this long. */
const PIECE = 3;
const RUN = 260;
/** In how long the light in it falls to a third. */
const FADE_MS = 420;
/** Towards the canvas's right end, which is short of her caption, the light gives out. */
const SHORE = 140;
const STEP_MS = 1000 / 60;

interface Grain { x: number; y: number; u: number; v: number; wait: number; drag: number; glow: number; size: number }

export function chalkOn(canvas: HTMLCanvasElement): Remains | null {
  const ctx = canvas.getContext?.('2d');
  if (!ctx) return null;
  const next = chance(11);
  let grains: Grain[] = [];
  let [toRight, toLeft] = [new Float32Array(0), new Float32Array(0)];
  let [width, height, ground, clock, frame] = [0, 0, 0, 0, 0];

  const step = () => {
    const s = STEP_MS / 1000;
    const fade = Math.exp(-STEP_MS / FADE_MS);
    const far = (RUN * s) / PIECE;
    const ran = (lit: Float32Array, way: number) => lit.map((_, n) => {
      const from = n + way * far;
      const whole = Math.floor(from);
      const here = lit[whole] ?? 0;
      return fade * (here + ((lit[whole + 1] ?? 0) - here) * (from - whole));
    });
    [toRight, toLeft] = [ran(toRight, -1), ran(toLeft, 1)];
    grains = grains.filter((g) => {
      if (g.wait > 0) { g.wait -= STEP_MS; return true; }
      g.v += (GRAVITY - g.v * g.drag) * s;
      g.u -= g.u * 1.6 * s;
      g.x += g.u * s;
      g.y += g.v * s;
      if (g.y < ground) return true;
      const n = Math.round(g.x / PIECE);
      if (n >= 0 && n < toRight.length) { toRight[n] += 0.11 * g.glow; toLeft[n] += 0.11 * g.glow; }
      return false;
    });
  };

  /** False once it is all gone. */
  const draw = () => {
    let lit = 0;
    ctx.clearRect(0, 0, width, height);
    for (const g of grains) {
      const tail = Math.min(1.6, g.v * 0.004);
      ctx.globalAlpha = g.glow;
      ctx.fillRect(g.x - g.size / 2, g.y - g.size / 2 - tail, g.size, g.size + tail);
    }
    for (let n = 0; n < toRight.length; n += 1) {
      const light = (toRight[n] + toLeft[n]) * Math.min(1, (width - n * PIECE) / SHORE);
      if (light < 0.01) continue;
      lit = Math.max(lit, light);
      ctx.globalAlpha = Math.min(0.75, light);
      ctx.fillRect(n * PIECE, ground - 0.5, PIECE, 1);
    }
    return grains.length > 0 || lit > 0;
  };

  const run = () => {
    const began = performance.now() - clock;
    const fall = (now: number) => {
      const ms = now - began;
      // In even steps, so that it goes the same on every screen; after a long pause it only catches up so far.
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) { clock += STEP_MS; step(); }
      if (clock + STEP_MS <= ms) clock = ms;
      frame = draw() ? requestAnimationFrame(fall) : 0;
    };
    frame = requestAnimationFrame(fall);
  };

  return {
    take(name, back) {
      const outline = outlineOf(name, canvas, GRAIN);
      if (!outline) return;
      const { places, foot } = outline;
      const box = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      if (box.width !== width || box.height !== height || canvas.width !== Math.ceil(box.width * dpr)) {
        [width, height, grains] = [box.width, box.height, []];
        canvas.width = Math.ceil(width * dpr);
        canvas.height = Math.ceil(height * dpr);
        ctx.scale(dpr, dpr);
        ctx.fillStyle = '#e9f0f3';
        toRight = new Float32Array(Math.ceil(width / PIECE));
        toLeft = new Float32Array(toRight.length);
      }
      ground = outline.ground;
      for (const [x, y] of places) {
        if (next() < 0.2) continue; // chalk is full of holes, as the board's tooth leaves it
        const across = Math.min(1, x / 1000);
        const up = Math.max(0, ground - y);
        grains.push({
          x: x + (next() - 0.5) * 1.3,
          y: y + (next() - 0.5) * 1.3,
          u: 16 * (next() + next() - 1),
          v: 0,
          // It crumbles from the side the page is turned from, the feet a little after the heads.
          wait: 20 + 240 * (back ? 1 - across : across) + 60 * Math.max(0, 1 - up / 120) + 150 * next() ** 1.7,
          drag: 1.8 + 3.8 * next() ** 2,
          glow: (0.18 + 0.52 * next()) * (0.16 + 0.84 * Math.min(1, up / foot)),
          size: 0.45 + 0.35 * next() + 0.5 * next() ** 9,
        });
      }
      name.style.visibility = 'hidden';
      draw();
      if (!frame) run();
    },
    stop() { cancelAnimationFrame(frame); },
  };
}
