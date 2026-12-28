/*
 * What β's wake comes to. The butterfly's touch runs back along the ribbon (wake.ts) and breaks every line of it into
 * points of light. They come in pairs, one burnt orange and one amber, that curl away from each other as opposite charges do and
 * meet again in the words; only there, one upon the other, are they bright. When the butterfly is sent off the pairs
 * part, and some are flung out and leave their spirals behind.
 *
 * Lengths are the wake's own, from the landing with y down; times are milliseconds, speeds px a second.
 */

import { chance } from './chance';
import { STEPS, STRANDS, WAKE_BOX, bright, strandAt } from './wake';

/** How long the touch takes to run back to where the ribbon begins. */
const RUN_MS = 440;
/** From its touch until a particle is where it belongs, more or less. */
const FLY_MS = 1080;
const STILL_MS = RUN_MS + 40 + FLY_MS * 1.1;
/** The words are gone this long after the butterfly is sent off; it is out of sight a little later (butterfly.css). */
const PARTED_MS = 1700;
const STEP_MS = 1000 / 60;
/** What is left of a point's light where it was a step ago: in flight it is seen by its track. */
const AFTERGLOW = 0.68;
/** Between two points of a stroke, in CSS px. */
const PITCH = 0.85;

export interface Words { text: string; font: string; size: number; /** Between characters, in em. */ gap: number }

export interface Particles {
  /** How far back along the ribbon the touch has got, as a step of the wake. */
  front: (ms: number) => number;
  /** Back on the ribbon, for another landing. */
  reset: () => void;
  /** Moves them on to `ms` after the landing and `parted` after they were sent off (negative: not yet), and draws them
   *  over what is fading of the last frame. False once nothing moves any more. */
  draw: (ctx: CanvasRenderingContext2D, ms: number, parted: number) => boolean;
  /** Draws the words as they stand. */
  stand: (ctx: CanvasRenderingContext2D) => void;
}

type Place = [x: number, y: number];

const unit = (t: number) => Math.max(0, Math.min(1, t));
const smooth = (t: number) => t * t * t * (t * (6 * t - 15) + 10);

/** The points of the strokes, evenly set, in CSS px from the middle of the words, and how much of each is ink. */
function strokes({ text, font, size, gap }: Words): { place: Place; ink: number }[] {
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) return [];
  const fine = 3; // looked at this many times closer than the points are set
  const px = (size / PITCH) * fine;
  const face = `400 ${px}px ${font}`;
  const step = gap * px;
  ctx.font = face;
  const wide = [...text].map((char) => ctx.measureText(char).width + step);
  const across = Math.ceil(wide.reduce((sum, w) => sum + w, step) / fine);
  const down = Math.ceil((px * 1.4) / fine);
  canvas.width = across * fine;
  canvas.height = down * fine;
  ctx.font = face;
  ctx.textBaseline = 'middle';
  let at = step;
  [...text].forEach((char, i) => { ctx.fillText(char, at, canvas.height / 2); at += wide[i]; });
  const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
  const out: { place: Place; ink: number }[] = [];
  for (let j = 0; j < down; j += 1) {
    for (let i = 0; i < across; i += 1) {
      // Each point sits in the middle of what ink there is in its square.
      let ink = 0; let x = 0; let y = 0;
      for (let b = 0; b < fine; b += 1) {
        for (let a = 0; a < fine; a += 1) {
          const alpha = data[((j * fine + b) * canvas.width + i * fine + a) * 4 + 3];
          ink += alpha; x += alpha * (a + 0.5); y += alpha * (b + 0.5);
        }
      }
      const full = ink / (255 * fine * fine);
      if (full < 0.12) continue;
      out.push({ place: [(i + x / ink / fine - across / 2) * PITCH, (j + y / ink / fine - down / 2) * PITCH], ink: full });
    }
  }
  return out;
}

/** The places in columns from left to right, each from top to bottom: two clouds of the same number, taken in this order,
 *  lie over each other. `stray`: how far over the edge of its column a place may be counted. */
function inOrder<T extends { place: Place }>(all: T[], stray: () => number): T[] {
  const line = all.map((one) => ({ one, x: one.place[0] + stray() })).sort((a, b) => a.x - b.x);
  const column = Math.ceil(Math.sqrt(line.length) * 2);
  const out: T[] = [];
  for (let i = 0; i < line.length; i += column) {
    for (const { one } of line.slice(i, i + column).sort((a, b) => a.one.place[1] - b.one.place[1])) out.push(one);
  }
  return out;
}

/** `count` beads strung evenly along the lines of the ribbon, closer where it is brighter; more on the two outer ones. */
function beads(count: number, next: () => number): { place: Place; t: number; along: number }[] {
  const reach = [0];
  for (let i = 1; i <= STEPS; i += 1) reach.push(reach[i - 1] + bright(i / STEPS) + 0.1);
  const out: { place: Place; t: number; along: number }[] = [];
  const share = count / (STRANDS * 2 - 1 + 2 * 3);
  for (let s = -STRANDS, due = 0; s <= STRANDS; s += 1) {
    due += share * (Math.abs(s) === STRANDS ? 3 : 1);
    const here = (s === STRANDS ? count : Math.round(due)) - out.length;
    const offset = next();
    for (let j = 0, i = 0; j < here; j += 1) {
      const far = ((j + offset) / here) * reach[STEPS];
      while (reach[i + 1] < far) i += 1;
      const place = strandAt(i, s / STRANDS);
      const then = strandAt(Math.min(STEPS, i + 1), s / STRANDS);
      out.push({ place, t: i / STEPS, along: Math.atan2(then[1] - place[1], then[0] - place[0]) });
    }
  }
  return out;
}

/** A point of light, to be stamped. */
function spark([r, g, b]: number[]): HTMLCanvasElement {
  const canvas = document.createElement('canvas');
  canvas.width = 24;
  canvas.height = 24;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const light = ctx.createRadialGradient(12, 12, 0, 12, 12, 12);
    light.addColorStop(0, `rgb(${r}, ${g}, ${b})`);
    light.addColorStop(0.42, `rgba(${r}, ${g}, ${b}, .92)`);
    light.addColorStop(0.62, `rgba(${r}, ${g}, ${b}, .24)`);
    light.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
    ctx.fillStyle = light;
    ctx.fillRect(0, 0, 24, 24);
  }
  return canvas;
}

const BURNT = [255, 88, 20];
const AMBER = [255, 188, 66];

let last: { key: string; particles: Particles } | undefined;

/** `scale`: CSS px to one of the wake's. `middle`: where the middle of the words is. `dot`: across a point, in CSS px. */
export function particlesOf(words: Words, scale: number, middle: Place, dot: number): Particles {
  // Called back over an emptied line they are the same.
  const key = JSON.stringify([words, scale, middle, dot]);
  if (last?.key === key) return last.particles;
  const next = chance(7);
  const spots = strokes(words).map(({ place: [x, y], ink }) => ({ place: [middle[0] + x / scale, middle[1] + y / scale] as Place, ink }));
  const from = inOrder(beads(spots.length, next), () => 60 * (next() + next() - 1));
  const goal = inOrder(spots, () => 0);
  const stamps = [spark(BURNT), spark(AMBER)];
  const inks = [BURNT, AMBER].map((c) => `rgb(${c.join()})`);

  // Two by two: an even one is burnt, the one after it amber.
  const count = from.length * 2;
  const list = () => new Float32Array(count);
  const [x0, y0, x1, y1, x, y, u, v] = [list(), list(), list(), list(), list(), list(), list(), list()];
  const [rest, at, life, curl, glow, size, lift, fling, away, gone] = [list(), list(), list(), list(), list(), list(), list(), list(), list(), list()];
  /** Those that are drawn as lights in flight; the haze, and all of them once they are home, are plain dots. */
  const lamps: number[] = [];
  for (let pair = 0; pair < from.length; pair += 1) {
    const { place, t, along } = from[pair];
    const start = RUN_MS * (1 - t) ** 0.85 + 40 * next();
    const lasts = FLY_MS * (0.8 + 0.3 * next());
    const bend = 4 + 9 * next();
    const speed = 40 + 210 * next() ** 1.6;
    const heading = along + 2.4 * (next() + next() - 1);
    const beacon = next() < 0.2; // a few carry the light, and the rest are the haze about them
    const across = (goal[pair].place[0] - middle[0]) * scale;
    const off = 0.8 * (across + 170) + 190 * next() ** 1.5;
    const thrown = next() < 0.34;
    for (let side = 0; side < 2; side += 1) {
      const i = pair * 2 + side;
      const charge = side ? 1 : -1;
      [x0[i], y0[i]] = place;
      [x1[i], y1[i]] = goal[pair].place;
      // Together they burn unevenly, here orange and there gold.
      rest[i] = goal[pair].ink * (side ? 0.2 + 0.42 * next() : 0.82);
      at[i] = start;
      life[i] = lasts;
      curl[i] = charge * bend;
      u[i] = Math.cos(heading) * speed;
      v[i] = Math.sin(heading) * speed;
      if (beacon) lamps.push(i);
      glow[i] = (beacon ? 1 : 0.3 + 0.25 * bright(t)) * (side ? 0.72 : 1);
      size[i] = beacon ? 1.7 + 1.1 * next() : 0.8 + 0.3 * next();
      lift[i] = off;
      // Flung out up and to the right, as the butterfly goes; the others only drift apart.
      fling[i] = (thrown ? 250 + 330 * next() : 26 + 60 * next()) / scale;
      away[i] = -0.62 + charge * (0.18 + 0.5 * next()) + 0.5 * (next() - 0.5);
      gone[i] = thrown ? 620 + 480 * next() : 260 + 420 * next();
    }
  }
  const u0 = u.slice();
  const v0 = v.slice();
  const flung = new Uint8Array(count);
  let clock = 0;
  let since = 0;

  const step = (parted: number) => {
    const s = STEP_MS / 1000;
    for (let i = 0; i < count; i += 1) {
      const age = clock - at[i];
      if (age <= 0) continue;
      if (parted >= lift[i]) {
        if (!flung[i]) {
          flung[i] = 1;
          u[i] = Math.cos(away[i]) * fling[i];
          v[i] = Math.sin(away[i]) * fling[i];
        }
        // It loses speed and turns the tighter for it: a spiral.
        const t = (parted - lift[i]) / 1000;
        const turn = curl[i] * (0.35 + 1.5 * t) * s;
        const [cos, sin, slow] = [Math.cos(turn), Math.sin(turn), Math.exp(-2.1 * s)];
        [u[i], v[i]] = [(u[i] * cos - v[i] * sin) * slow, (u[i] * sin + v[i] * cos) * slow];
      } else {
        const part = Math.min(1, age / life[i]);
        if (part === 1) { x[i] = x1[i]; y[i] = y1[i]; u[i] = 0; v[i] = 0; continue; }
        const pull = smooth(unit((part - 0.08) / 0.8));
        const turn = curl[i] * (1 - pull) * s;
        const [cos, sin] = [Math.cos(turn), Math.sin(turn)];
        const hold = 15 * pull;
        const [a, b] = [u[i] * cos - v[i] * sin, u[i] * sin + v[i] * cos];
        u[i] = a + (hold * hold * (x1[i] - x[i]) - 2 * hold * a) * s;
        v[i] = b + (hold * hold * (y1[i] - y[i]) - 2 * hold * b) * s;
        if (part > 0.85) { // the last of the way it only settles
          const near = Math.min(1, s * 16);
          x[i] += (x1[i] - x[i]) * near;
          y[i] += (y1[i] - y[i]) * near;
        }
      }
      x[i] += u[i] * s;
      y[i] += v[i] * s;
    }
  };

  /** How bright each is, and how far from being one with the words, as last reckoned. */
  const alpha = list();
  const loose = list();
  const look = (ms: number, parted: number) => {
    for (let i = 0; i < count; i += 1) {
      alpha[i] = 0;
      if (ms <= at[i]) continue;
      const home = smooth(unit(((ms - at[i]) / life[i] - 0.3) / 0.66));
      let a = glow[i] + (rest[i] - glow[i]) * home;
      let far = 1 - home;
      const off = parted - lift[i];
      if (parted >= 0 && off >= 0) {
        const left = 1 - off / gone[i];
        if (left <= 0) continue;
        const free = smooth(unit(off / 260));
        a = (a + (glow[i] - a) * free) * left;
        far = Math.max(far, free);
      }
      alpha[i] = Math.min(1, a * (1 + 1.3 * far * far));
      loose[i] = far;
    }
  };

  const paint = (ctx: CanvasRenderingContext2D, ms: number, parted: number, light = 1) => {
    look(ms, parted);
    ctx.globalCompositeOperation = 'lighter';
    const across = dot / scale;
    for (const side of [0, 1]) {
      ctx.fillStyle = inks[side];
      for (let i = side; i < count; i += 2) {
        if (alpha[i] < 0.02) continue;
        ctx.globalAlpha = alpha[i] * light;
        ctx.fillRect(x[i] - across / 2, y[i] - across / 2, across, across);
      }
    }
    for (const i of lamps) {
      if (alpha[i] < 0.02 || loose[i] < 0.05) continue;
      const wide = across * 2.1 * (1 + (size[i] - 1) * loose[i]);
      ctx.globalAlpha = alpha[i] * loose[i] * light;
      ctx.drawImage(stamps[i % 2], x[i] - wide / 2, y[i] - wide / 2, wide, wide);
    }
    ctx.globalAlpha = 1;
  };

  const { left, right, up, down } = WAKE_BOX;
  const particles: Particles = {
    front: (ms) => Math.round(STEPS * (1 - Math.min(1, ms / RUN_MS) ** (1 / 0.85))),
    reset() {
      clock = 0;
      since = 0;
      flung.fill(0);
      x.set(x0); y.set(y0); u.set(u0); v.set(v0);
    },
    draw(ctx, ms, parted) {
      // In even steps, so that it goes the same on every screen; after a long pause it only catches up so far.
      let kept = 1;
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) {
        clock += STEP_MS;
        if (parted >= 0) since += STEP_MS;
        step(parted >= 0 ? since : -1);
        kept *= AFTERGLOW;
      }
      if (kept < 1) {
        ctx.globalCompositeOperation = 'destination-out';
        ctx.globalAlpha = 1 - kept;
        ctx.fillRect(-left, -up, left + right, up + down);
        paint(ctx, clock, parted >= 0 ? since : -1, 1 - kept);
      }
      if (clock + STEP_MS <= ms) clock = ms;
      if (parted - since > STEP_MS * 2) since = parted;
      const moving = parted < 0 ? ms < STILL_MS : parted < PARTED_MS;
      if (!moving) {
        ctx.clearRect(-left, -up, left + right, up + down);
        if (parted < 0) paint(ctx, STILL_MS, -1);
      }
      return moving;
    },
    stand(ctx) {
      clock = STILL_MS;
      x.set(x1); y.set(y1); u.fill(0); v.fill(0);
      paint(ctx, STILL_MS, -1);
    },
  };
  particles.reset();
  last = { key, particles };
  return particles;
}
