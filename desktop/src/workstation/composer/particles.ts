/*
 * What β's wake comes to. The butterfly's touch runs back along the ribbon (wake.ts) and its lines come loose: every
 * particle of them is carried off by the air, as fine as a hair and seen by the long track it leaves, and the tracks
 * close in on one another until they are the words. They set out in the ribbon's red and are amber when they arrive.
 * When the butterfly is sent off the words are drawn out into threads again, after it.
 *
 * Lengths are the wake's own, from the landing with y down; times are milliseconds, speeds px a second.
 */

import { chance } from './chance';
import { STEPS, STRANDS, WAKE_BOX, bright, strandAt } from './wake';

/** How long the touch takes to run back to where the ribbon begins. */
const RUN_MS = 480;
/** From its touch until a particle is where it belongs, more or less. */
const FLY_MS = 1250;
const STILL_MS = RUN_MS + 40 + FLY_MS * 1.1;
/** The words are gone this long after the butterfly is sent off; it is out of sight a little later (butterfly.css). */
const PARTED_MS = 1950;
const STEP_MS = 1000 / 60;
/** What is left of a track a step after it was drawn. */
export const AFTERGLOW = 0.9;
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
function beads(count: number, next: () => number): { place: Place; t: number }[] {
  const reach = [0];
  for (let i = 1; i <= STEPS; i += 1) reach.push(reach[i - 1] + bright(i / STEPS) + 0.1);
  const out: { place: Place; t: number }[] = [];
  const share = count / (STRANDS * 2 - 1 + 2 * 3);
  for (let s = -STRANDS, due = 0; s <= STRANDS; s += 1) {
    due += share * (Math.abs(s) === STRANDS ? 3 : 1);
    const here = (s === STRANDS ? count : Math.round(due)) - out.length;
    const offset = next();
    for (let j = 0, i = 0; j < here; j += 1) {
      const far = ((j + offset) / here) * reach[STEPS];
      while (reach[i + 1] < far) i += 1;
      out.push({ place: strandAt(i, s / STRANDS), t: i / STEPS });
    }
  }
  return out;
}

/** The air's eddies: how wide, which way they lie, how fast they turn, how fast the air goes in them. Only wide ones, so
 *  that what drifts side by side stays side by side. */
const EDDIES = [[330, 0.5, 0.16, 92], [215, 2.2, -0.22, 84], [130, 3.9, 0.3, 46]] as const;
const CELL = 24;
const AIR = { left: -340, top: -640, across: 39, down: 30 };

/** The speed of the air at a place, `t` seconds on. No air is made or lost in it, so the tracks neither heap up nor thin
 *  out by themselves. */
export function airAt(x: number, y: number, t: number): [u: number, v: number] {
  let u = 0;
  let v = 0;
  for (const [size, angle, turns, speed] of EDDIES) {
    const [kx, ky] = [Math.cos(angle), Math.sin(angle)];
    const wave = (2 * Math.PI) / size;
    // Two crossing waves to a size, or it would blow in stripes.
    const one = speed * Math.cos((kx * x + ky * y) * wave + turns * 6.283 * t);
    const two = speed * Math.cos((ky * x - kx * y) * wave * 0.87 - turns * 5.1 * t + size);
    u += ky * one - kx * two;
    v += -kx * one - ky * two;
  }
  return [u, v];
}

/** Fills `flow` with the air at every corner of a grid. */
function stir(flow: Float32Array, t: number) {
  for (let j = 0, at = 0; j < AIR.down; j += 1) {
    for (let i = 0; i < AIR.across; i += 1, at += 2) {
      [flow[at], flow[at + 1]] = airAt(AIR.left + i * CELL, AIR.top + j * CELL, t);
    }
  }
}

/** From the ribbon's red to amber, by how far along a particle is. */
export const HEATS = ['196, 74, 44', '222, 92, 36', '240, 116, 38', '248, 142, 52', '252, 168, 76', '255, 194, 112'];
/** How many shades of faintness the tracks are drawn in. */
export const FAINT = 9;

let last: { key: string; particles: Particles } | undefined;

/** `scale`: CSS px to one of the wake's. `middle`: where the middle of the words is. `dot`: across a point, in CSS px. */
export function particlesOf(words: Words, scale: number, middle: Place, dot: number): Particles {
  // Called back over an emptied line they are the same.
  const key = JSON.stringify([words, scale, middle, dot]);
  if (last?.key === key) return last.particles;
  const next = chance(7);
  const spots = strokes(words).map(({ place: [x, y], ink }) => ({ place: [middle[0] + x / scale, middle[1] + y / scale] as Place, ink }));
  const from = inOrder(beads(spots.length, next), () => 44 * (next() + next() - 1));
  const goal = inOrder(spots, () => 0);

  const count = from.length;
  const list = () => new Float32Array(count);
  const [x0, y0, x1, y1, x, y, u, v] = [list(), list(), list(), list(), list(), list(), list(), list()];
  /** Where each was when it was last drawn. */
  const [xWas, yWas] = [list(), list()];
  const [at, life, hang, heavy, glow, rest, tone, lift, gone, aside] = [list(), list(), list(), list(), list(), list(), list(), list(), list(), list()];
  for (let i = 0; i < count; i += 1) {
    const { place, t } = from[i];
    [x0[i], y0[i]] = place;
    [x1[i], y1[i]] = goal[i].place;
    at[i] = RUN_MS * (1 - t) ** 0.85 + 30 * next();
    life[i] = FLY_MS * (0.86 + 0.22 * next());
    hang[i] = 0.06 + 0.24 * next();
    heavy[i] = next() ** 2;
    // Most are barely there; a few carry the line.
    glow[i] = (0.1 + 0.26 * bright(t)) * (0.5 + next()) + (next() < 0.07 ? 0.34 : 0);
    rest[i] = goal[i].ink * (0.86 + 0.14 * next());
    tone[i] = next();
    aside[i] = 26 * (next() + next() - 1);
    // The words are drawn out from the left, a strand here before a strand there.
    const across = (x1[i] - middle[0]) * scale;
    const up = (y1[i] - middle[1]) * scale;
    lift[i] = 0.9 * (across + 170) + 60 * (1 + Math.sin(up * 0.21 + across * 0.035)) + 90 * next() ** 2;
    gone[i] = 760 + 620 * next();
  }

  const flow = new Float32Array(AIR.across * AIR.down * 2);
  let clock = 0;
  let since = 0;

  const step = (parted: number) => {
    stir(flow, clock / 1000);
    const s = STEP_MS / 1000;
    for (let i = 0; i < count; i += 1) {
      const age = clock - at[i];
      if (age <= 0) continue;
      const off = parted < 0 ? -1 : parted - lift[i];
      const part = Math.min(1, age / life[i]);
      if (off < 0 && part === 1) { x[i] = x1[i]; y[i] = y1[i]; u[i] = 0; v[i] = 0; continue; }
      const apart = off < 0 ? aside[i] : aside[i] * 0.5;
      const gx = Math.max(0, Math.min(AIR.across - 1.01, (x[i] + apart - AIR.left) / CELL));
      const gy = Math.max(0, Math.min(AIR.down - 1.01, (y[i] - apart - AIR.top) / CELL));
      const cx = Math.floor(gx); const cy = Math.floor(gy);
      const fx = gx - cx; const fy = gy - cy;
      const a = (cy * AIR.across + cx) * 2; const b = a + AIR.across * 2;
      const airX = (flow[a] * (1 - fx) + flow[a + 2] * fx) * (1 - fy) + (flow[b] * (1 - fx) + flow[b + 2] * fx) * fy;
      const airY = (flow[a + 1] * (1 - fx) + flow[a + 3] * fx) * (1 - fy) + (flow[b + 1] * (1 - fx) + flow[b + 3] * fx) * fy;
      if (off >= 0) {
        // Up and to the right, as the butterfly goes, slowly at first.
        const draw = smooth(unit(off / 620)) / scale;
        const take = Math.min(1, s / (0.12 + 0.16 * heavy[i]));
        u[i] += (airX * 0.9 + 250 * draw - u[i]) * take;
        v[i] += (airY * 0.9 - 170 * draw - v[i]) * take;
      } else {
        const pull = smooth(unit((part - hang[i]) / (0.94 - hang[i])));
        const take = Math.min(1, s / (0.08 + 0.2 * heavy[i])) * (1 - pull);
        const hold = 12.5 * pull;
        const toX = hold * hold * (x1[i] - x[i]);
        const toY = hold * hold * (y1[i] - y[i]);
        const round = 0.9 * (1 - pull); // it comes in on a curve
        u[i] += (airX * 1.3 - u[i]) * take + (toX - round * toY - 2 * hold * u[i]) * s;
        v[i] += (airY * 1.3 - 12 - v[i]) * take + (toY + round * toX - 2 * hold * v[i]) * s;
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

  /** `light`: how much of a thing that stands still is laid down each time, so that it comes to its own brightness. */
  const paint = (ctx: CanvasRenderingContext2D, ms: number, parted: number, light = 1) => {
    ctx.globalCompositeOperation = 'lighter';
    const across = dot / scale;
    const tracks = HEATS.map(() => Array.from({ length: FAINT }, () => new Path2D()));
    let ink = -1;
    for (let i = 0; i < count; i += 1) {
      if (ms <= at[i]) continue;
      const way = unit((ms - at[i]) / life[i]);
      const home = smooth(unit((way - 0.62) / 0.36));
      const off = parted < 0 ? -1 : parted - lift[i];
      let stands = Math.max(rest[i] * home, 1.6 * glow[i] * unit(1 - way * 5));
      let flies = glow[i] * (1 - home) * unit(way * 8);
      let heat = 3.4 * way + 1.8 * tone[i];
      if (off >= 0) {
        const left = unit(1 - off / gone[i]);
        stands *= 1 - smooth(unit(off / 240));
        flies = (glow[i] * 0.7 + 0.12) * unit(off / 120) * left * Math.sqrt(left);
        heat = 2 + 2.6 * left * tone[i];
      }
      if (stands > 0.01) {
        const shade = Math.floor((2 + tone[i] * 3.99) * unit(way * 2));
        if (shade !== ink) { ctx.fillStyle = `rgb(${HEATS[shade]})`; ink = shade; }
        ctx.globalAlpha = stands * light;
        ctx.fillRect(x[i] - across / 2, y[i] - across / 2, across, across);
      }
      if (flies > 0.01) {
        // As on a plate: the quicker it goes the less light it leaves, and standing still it leaves no track.
        const far = Math.hypot(x[i] - xWas[i], y[i] - yWas[i]);
        const faint = Math.min(FAINT, Math.ceil(flies * Math.min(1, far * 0.8) * Math.min(1, 2.6 / far) * FAINT * 2.2));
        if (faint > 0) {
          const track = tracks[Math.min(HEATS.length - 1, Math.floor(heat))][faint - 1];
          track.moveTo(xWas[i], yWas[i]);
          track.lineTo(x[i], y[i]);
        }
      }
      xWas[i] = x[i];
      yWas[i] = y[i];
    }
    ctx.lineWidth = Math.max(0.55, dot * 0.55) / scale;
    tracks.forEach((shades, heat) => {
      ctx.strokeStyle = `rgb(${HEATS[heat]})`;
      shades.forEach((track, faint) => { ctx.globalAlpha = (faint + 1) / FAINT / 2.2; ctx.stroke(track); });
    });
    ctx.globalAlpha = 1;
  };

  const { left, right, up, down } = WAKE_BOX;
  const particles: Particles = {
    front: (ms) => Math.round(STEPS * (1 - Math.min(1, ms / RUN_MS) ** (1 / 0.85))),
    reset() {
      clock = 0;
      since = 0;
      x.set(x0); y.set(y0); u.fill(0); v.fill(0);
      xWas.set(x0); yWas.set(y0);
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
