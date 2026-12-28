/*
 * The way β's butterfly comes in, kept on the wall as a long exposure keeps it: in from the attractor's side, up over the
 * empty page and down onto the composer's edge. Its two wing tips and the parts between them each leave a line; where
 * the wings meet the lines meet, so every leaf of the ribbon is one opening of the wings.
 *
 * The way is laid backwards from the landing by its curvature alone (a run of arcs with eased joints), so nothing in
 * it can kink. Lengths are CSS px from the landing, y down; `t` runs from 0, far off, to 1, landed.
 */

export const STEPS = 960;
const LENGTH = 1460;
const SPAN = 92;
export const STRANDS = 12;
/** An arc: how far it turns, and where along the way back it begins and ends. */
const ARCS = [[104, 30, 290, 150], [186, 500, 940, 240], [-150, 960, 1220, 180]] as const;
/** The box the ribbon stays in, from the landing. */
export const WAKE_BOX = { left: 290, right: 520, up: 580, down: 24 };

const ease = (from: number, to: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - from) / (to - from)));
  return t * t * t * (t * (6 * t - 15) + 10);
};

function curvature(back: number): number {
  let k = 0;
  for (const [turn, from, to, joint] of ARCS) {
    const half = joint / 2;
    k += ((turn * Math.PI) / 180 / (to - from)) * (ease(from - half, from + half, back) - ease(to - half, to + half, back));
  }
  return k;
}

interface Place { x: number; y: number; heading: number; k: number }

const WAY: Place[] = (() => {
  const step = LENGTH / STEPS;
  const back: Place[] = [];
  let x = 0;
  let y = 0;
  let away = Math.PI;
  for (let i = 0; i <= STEPS; i += 1) {
    const k = curvature(i * step);
    back.push({ x, y, heading: away + Math.PI, k });
    away += k * step;
    x += Math.cos(away) * step;
    y += Math.sin(away) * step;
  }
  return back.reverse();
})();

const spread = (t: number) => Math.cos(0.38 + t * Math.PI * 4);

/** The butterfly at `t`: where it is, which way it flies, and how far its wings are open (0 shut, 1 flat). */
export function flightAt(t: number) {
  const { x, y, heading } = WAY[Math.round(Math.max(0, Math.min(1, t)) * STEPS)];
  return { x, y, heading, open: Math.abs(spread(t)) };
}

/** Where the part of the wings `r` (-1 one tip, 1 the other) is at step `i`. */
export function strandAt(i: number, r: number): [number, number] {
  const { x, y, heading, k } = WAY[i];
  const t = i / STEPS;
  let out = spread(t) * SPAN * r * (0.75 + 0.25 * ease(0, 0.5, t)) * (1 - 0.97 * ease(0.74, 1, t));
  // On the inside of a turn the wing is seen shorter, or its line would crease.
  if (out * k < 0) out /= (1 + (2.1 * SPAN * Math.abs(k)) ** 4) ** 0.25;
  return [x - Math.sin(heading) * out, y + Math.cos(heading) * out];
}

/** How strong the ribbon is drawn at `t`: at first as faint as the attractor it comes from. */
export const bright = (t: number) => ease(0, 0.46, t) * (0.34 + 0.66 * t * t);

const CHUNK = 8;

/** Draws the ribbon from step to step, in the context's own stroke colour, with the landing as its origin. Returns the
 *  step it got to. */
export function drawWake(ctx: CanvasRenderingContext2D, fromStep: number, t: number): number {
  const last = Math.round(Math.min(1, t) * STEPS);
  let from = fromStep;
  ctx.globalCompositeOperation = 'lighter';
  while (from < last) {
    const to = Math.min(last, from + CHUNK);
    const fresh = bright((from + to) / 2 / STEPS);
    for (let s = -STRANDS; s <= STRANDS; s += 1) {
      const r = s / STRANDS;
      const tip = Math.abs(s) === STRANDS;
      ctx.globalAlpha = fresh * (tip ? 0.82 : 0.14 + 0.2 * Math.abs(r));
      ctx.lineWidth = tip ? 1.05 : 0.7;
      ctx.beginPath();
      for (let i = from; i <= to; i += 1) ctx.lineTo(...strandAt(i, r));
      ctx.stroke();
    }
    from = to;
  }
  return from;
}

/** Takes the ribbon off again between two steps. */
export function clearWake(ctx: CanvasRenderingContext2D, from: number, to: number): void {
  if (to <= from) return;
  ctx.globalCompositeOperation = 'destination-out';
  ctx.globalAlpha = 1;
  ctx.lineWidth = 3;
  ctx.beginPath();
  for (let i = from; i <= to; i += 1) ctx.lineTo(...strandAt(i, 1));
  for (let i = to; i >= from; i -= 1) ctx.lineTo(...strandAt(i, -1));
  ctx.closePath();
  ctx.fill();
  ctx.stroke();
}
