/*
 * β's page names are light. When the page is turned the old one comes loose as points: each slides on along its own stroke
 * for a moment, then the air takes it the way the page is turned, and it goes out. The air, the heats and the fine tracks
 * are those of the empty conversation (composer/particles.ts).
 *
 * Lengths are CSS px of the canvas, which stands on the window's lower edge; times are milliseconds, speeds px a second.
 */

import { chance } from './composer/chance';
import { AFTERGLOW, FAINT, HEATS, airAt } from './composer/particles';
import { outlineOf, type Remains } from './sectionRemains';

/** The metal of a name that stands, as a gradient over it in the name's own units; it runs on there and back. */
export const METAL = {
  from: [0, -690], to: [420, 0],
  stops: [[0, [240, 135, 90], 0.9], [0.36, [196, 74, 44], 0.74], [0.56, [242, 154, 108], 0.8], [1, [168, 58, 36], 0.58]],
} as const;

/** One point to this much of the outline. */
const PITCH = 0.95;
/** While they stand the points lie over each other; laid on this thin they come to the brightness of the line. */
const OVERLAP = 0.84;
/** Towards the canvas's right end, which is short of her caption, and towards its upper one the light gives out. */
const SHORE = 120;
const ROOF = 46;
const STEP_MS = 1000 / 60;
/** The last tracks are gone this many steps after the last point. */
const AFTER = 36;
/** The metal is laid down in this many shades. */
const SHADES = 12;

interface Point {
  x: number; y: number; u: number; v: number;
  /** Where it was a step ago. */
  xWas: number; yWas: number;
  /** Which way it slides off its stroke. */
  along: number; down: number;
  /** When it comes loose, and how long it lasts from then. */
  at: number; life: number;
  heavy: number; aside: number; tone: number; glow: number;
  /** Its shade of the metal while it stands, and how much of it there is. */
  shade: number; stands: number;
}

const unit = (t: number) => Math.max(0, Math.min(1, t));
const smooth = (t: number) => t * t * (3 - 2 * t);

const metal = Array.from({ length: SHADES }, (_, n) => {
  const t = n / (SHADES - 1);
  const i = METAL.stops.findIndex(([at]) => at >= t);
  const [[t0, one, strong], [t1, two, strong1]] = [METAL.stops[Math.max(0, i - 1)], METAL.stops[i]];
  const part = i ? (t - t0) / (t1 - t0) : 0;
  return { ink: `rgb(${one.map((c, k) => Math.round(c + (two[k] - c) * part)).join(', ')})`, strong: strong + (strong1 - strong) * part };
});

/** Which shade of the metal lies at a place of the name. */
function shadeAt([x, y]: [number, number]): number {
  const [dx, dy] = [METAL.to[0] - METAL.from[0], METAL.to[1] - METAL.from[1]];
  const t = Math.abs(((x - METAL.from[0]) * dx + (y - METAL.from[1]) * dy) / (dx * dx + dy * dy)) % 2;
  return Math.round((t > 1 ? 2 - t : t) * (SHADES - 1));
}

export function lightOn(canvas: HTMLCanvasElement): Remains | null {
  const ctx = canvas.getContext?.('2d');
  const film = document.createElement('canvas');
  const pen = film.getContext?.('2d');
  if (!ctx || !pen) return null;
  const next = chance(23);
  let points: Point[] = [];
  let [width, height, ground, clock, frame, way, quiet] = [0, 0, 0, 0, 0, 1, 0];

  const light = (p: Point) => unit((width - p.x) / SHORE) * unit((p.y - 8) / ROOF);

  const step = () => {
    const s = STEP_MS / 1000;
    points = points.filter((p) => clock - p.at < p.life);
    for (const p of points) {
      const age = clock - p.at;
      [p.xWas, p.yWas] = [p.x, p.y];
      if (age <= 0) continue;
      const loose = smooth(unit((age - 40) / 180));
      const slide = 150 * unit(age / 90) * (1 - loose);
      const wind = loose * smooth(unit(age / 420));
      const [airX, airY] = airAt(p.x + p.aside, p.y - p.aside, clock / 1000);
      const take = s / (0.12 + 0.16 * p.heavy);
      p.u += (airX * 0.6 * loose + way * 200 * wind + p.along * slide - p.u) * take;
      p.v += (airY * 0.5 * loose - 60 * wind + p.down * slide - p.v) * take;
      p.x += p.u * s;
      p.y = Math.min(ground, p.y + p.v * s);
    }
  };

  /** Lays the last step's tracks over what is fading of the others. Only what goes level leaves one. */
  const track = () => {
    pen.globalCompositeOperation = 'destination-out';
    pen.globalAlpha = 1 - AFTERGLOW;
    pen.fillRect(0, 0, width, height);
    pen.globalCompositeOperation = 'lighter';
    const tracks = HEATS.map(() => Array.from({ length: FAINT }, () => new Path2D()));
    for (const p of points) {
      const far = Math.hypot(p.x - p.xWas, p.y - p.yWas);
      if (far === 0) continue;
      const part = (clock - p.at) / p.life;
      const strong = p.glow * unit(part * 5) * (1 - part) ** 1.5 * light(p) * (Math.abs(p.x - p.xWas) / far) ** 5;
      const faint = Math.min(FAINT, Math.round(strong * Math.min(1, far * 0.8) * Math.min(1, 2.6 / far) * FAINT * 2.2));
      if (faint === 0) continue;
      const line = tracks[Math.floor(0.8 + 3.6 * unit(part * 2.2) * p.tone)][faint - 1];
      line.moveTo(p.xWas, p.yWas);
      line.lineTo(p.x, p.y);
    }
    tracks.forEach((shades, heat) => {
      pen.strokeStyle = `rgb(${HEATS[heat]})`;
      shades.forEach((line, faint) => { pen.globalAlpha = (faint + 1) / FAINT / 2.2; pen.stroke(line); });
    });
  };

  const draw = () => {
    ctx.clearRect(0, 0, width, height);
    ctx.globalAlpha = 1;
    ctx.drawImage(film, 0, 0, width, height);
    let ink = '';
    const dot = (p: Point, color: string, alpha: number, across: number) => {
      if (color !== ink) { ctx.fillStyle = color; ink = color; }
      ctx.globalAlpha = Math.min(1, alpha);
      ctx.fillRect(p.x - across / 2, p.y - across / 2, across, across);
    };
    for (const p of points) {
      const part = (clock - p.at) / p.life;
      if (part <= 0) dot(p, metal[p.shade].ink, OVERLAP * metal[p.shade].strong * p.stands, 1.2);
      else dot(p, `rgb(${HEATS[Math.floor(1 + p.tone * 3.6 * unit(part * 3))]})`, p.stands * (0.3 + 0.7 * p.tone) * (1 - part) ** 1.2 * light(p), 0.7 + 0.6 * p.heavy);
    }
  };

  const run = () => {
    const began = performance.now() - clock;
    const fly = (now: number) => {
      const ms = now - began;
      // In even steps, so that it goes the same on every screen; after a long pause it only catches up so far.
      for (let n = 0; n < 12 && clock + STEP_MS <= ms; n += 1) {
        clock += STEP_MS;
        step();
        track();
        quiet = points.length ? 0 : quiet + 1;
      }
      if (clock + STEP_MS <= ms) clock = ms;
      draw();
      frame = quiet < AFTER ? requestAnimationFrame(fly) : 0;
      if (!frame) { ctx.clearRect(0, 0, width, height); pen.clearRect(0, 0, width, height); }
    };
    frame = requestAnimationFrame(fly);
  };

  return {
    take(name, back) {
      const outline = outlineOf(name, canvas, PITCH);
      if (!outline) return;
      const { places, foot, inName } = outline;
      const box = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      if (box.width !== width || box.height !== height || canvas.width !== Math.ceil(box.width * dpr)) {
        [width, height, points] = [box.width, box.height, []];
        for (const [sheet, on] of [[canvas, ctx], [film, pen]] as const) {
          sheet.width = Math.ceil(width * dpr);
          sheet.height = Math.ceil(height * dpr);
          on.scale(dpr, dpr);
        }
        ctx.globalCompositeOperation = 'lighter';
        pen.lineWidth = 0.6;
      }
      ground = outline.ground;
      way = back ? -1 : 1;
      quiet = 0;
      const [left, right] = places.reduce(([a, b], [x]) => [Math.min(a, x), Math.max(b, x)], [Infinity, -Infinity]);
      const taken = places.map(([x, y, along, down]): Point => {
        const across = (x - left) / Math.max(1, right - left);
        const turn = along * way < 0 ? -1 : 1;
        const whole = 0.16 + 0.84 * unit((ground - y) / foot);
        return {
          x, y, u: 0, v: 0, xWas: x, yWas: y,
          along: along * turn, down: down * turn,
          // From the side the page is turned from, ahead of the pen that writes the next name.
          at: clock + 170 * (back ? 1 - across : across) + 150 * next() ** 1.6,
          life: 420 + 420 * next(),
          heavy: next() ** 2,
          aside: 46 * (next() + next() - 1),
          tone: next(),
          glow: 0.03 + 0.7 * whole * (0.1 + 0.2 * next() + (next() < 0.07 ? 0.34 : 0)),
          shade: shadeAt(inName(x, y)),
          stands: whole,
        };
      });
      points = points.concat(taken.sort((a, b) => a.shade - b.shade));
      name.style.visibility = 'hidden';
      draw();
      if (!frame) run();
    },
    stop() { cancelAnimationFrame(frame); },
  };
}
