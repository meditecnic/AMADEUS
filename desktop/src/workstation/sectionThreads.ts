/* TRIAL: β's page names come loose as threads of light (composer/particles.ts has the same air and the same tracks). */
import { chance } from './composer/chance';
import { GROUND } from './sectionLines';
import { placesOn } from './sectionChalk';

const STEP_MS = 1000 / 60;
const AFTERGLOW = 0.9;
const HEATS = ['196, 74, 44', '222, 92, 36', '240, 116, 38', '248, 142, 52', '252, 168, 76', '255, 194, 112'];
const FAINT = 9;
const EDDIES = [[330, 0.5, 0.16, 92], [215, 2.2, -0.22, 84], [130, 3.9, 0.3, 46]] as const;
const unit = (t: number) => Math.max(0, Math.min(1, t));
const smooth = (t: number) => t * t * t * (t * (6 * t - 15) + 10);

type Place = [x: number, y: number, along?: number, down?: number];
const tangents = (run: Place[]) => run.map(([x, y], i): Place => { const a = run[Math.max(0, i - 2)]; const b = run[Math.min(run.length - 1, i + 2)]; const d = Math.hypot(b[0] - a[0], b[1] - a[1]); return d > 0 && d < 12 ? [x, y, (b[0] - a[0]) / d, (b[1] - a[1]) / d] : [x, y, 1, 0]; });
interface Bit { x: number; y: number; u: number; v: number; px: number; py: number; sx: number; sy: number; ax: number; ay: number; tx: number; ty: number; at: number; life: number; hang: number; heavy: number; glow: number; tone: number; aside: number; rest: number }

function air(x: number, y: number, t: number): Place {
  let u = 0; let v = 0;
  for (const [size, angle, turns, speed] of EDDIES) {
    const [kx, ky] = [Math.cos(angle), Math.sin(angle)]; const wave = (2 * Math.PI) / size;
    const one = speed * Math.cos((kx * x + ky * y) * wave + turns * 6.283 * t);
    const two = speed * Math.cos((ky * x - kx * y) * wave * 0.87 - turns * 5.1 * t + size);
    u += ky * one - kx * two; v += -kx * one - ky * two;
  }
  return [u, v];
}
function inOrder(all: Place[], stray: () => number): Place[] {
  const line = all.map((p) => ({ p, x: p[0] + stray() })).sort((a, b) => a.x - b.x); const column = Math.ceil(Math.sqrt(line.length) * 1.1); const out: Place[] = [];
  for (let i = 0; i < line.length; i += column) for (const { p } of line.slice(i, i + column).sort((a, b) => a.p[1] - b.p[1])) out.push(p);
  return out;
}
const outline = (name: SVGSVGElement, apart: number, box: DOMRect) => {
  const out: Place[] = []; const style = getComputedStyle(name); const [a, b] = ['--line-a', '--line-b'].map((p) => Number(style.getPropertyValue(p)));
  for (const path of name.querySelectorAll<SVGPathElement>('.name path')) { const [at, len] = ['--at', '--len'].map((p) => Number(path.style.getPropertyValue(p))); const w = (p: number) => unit((p - at) / len); out.push(...tangents(placesOn(path, apart, w(a), w(b), box) as Place[])); }
  return out;
};
const whole = (name: SVGSVGElement, apart: number, box: DOMRect) => { const out: Place[] = []; for (const path of name.querySelectorAll<SVGPathElement>('.name path')) out.push(...placesOn(path, apart, 0, 1, box)); return out; };

export class Threads {
  private ctx: CanvasRenderingContext2D; private trail = document.createElement('canvas'); private pen = this.trail.getContext('2d')!; private bits: Bit[] = []; private frame = 0; private clock = 0; private w = 0; private h = 0; private ground = 0; private next = chance(7); private gather = false; private way = 1; private middle = 0;
  constructor(private canvas: HTMLCanvasElement) { this.ctx = canvas.getContext('2d')!; }
  stop() { cancelAnimationFrame(this.frame); }
  loosen(old: SVGSVGElement, now: SVGSVGElement | null, back: boolean) {
    const box = this.canvas.getBoundingClientRect(); const dpr = window.devicePixelRatio || 1; const { next } = this;
    this.canvas.width = Math.ceil(box.width * dpr); this.canvas.height = Math.ceil(box.height * dpr); this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0); this.trail.width = this.canvas.width; this.trail.height = this.canvas.height; this.pen.setTransform(dpr, 0, 0, dpr, 0, 0); [this.w, this.h] = [box.width, box.height];
    const m = old.getScreenCTM()!; this.ground = m.d * GROUND + m.f - box.top; this.gather = Boolean(now); this.way = back ? -1 : 1; this.middle = this.ground - 0.33 * parseFloat(getComputedStyle(old).fontSize); this.clock = 0;
    const from = inOrder(outline(old, now ? 0.85 : 0.95, box), () => 30 * (next() + next() - 1)); let goal: Place[] = [];
    if (now) { const all = whole(now, 0.5, box); goal = inOrder(from.map((_, i) => all[Math.floor(((i + next()) / from.length) * all.length)]), () => 0); }
    const foot = 0.177 * parseFloat(getComputedStyle(old).fontSize);
    this.bits = from.map(([x, y, along = 1, down = 0], i) => {
      const turn = along * (back ? -1 : 1) < 0 ? -1 : 1; // every thread is pulled the way the page is turned
      const across = unit(x / 1000); const t = goal[i] ?? [x, y]; const fade = (py: number) => 0.2 + 0.8 * unit((this.ground - py) / foot);
      return { x, y, u: 0, v: 0, px: x, py: y, sx: x, sy: y, ax: along * turn, ay: down * turn, tx: t[0], ty: t[1], at: (now ? 200 : 170) * (back ? 1 - across : across) + (now ? 26 : 150) * next() ** 1.6, life: now ? 960 * (0.97 + 0.06 * next()) : 420 + 420 * next(), hang: 0.05 + 0.2 * next(), heavy: next() ** 2, glow: ((0.1 + 0.2 * next()) + (next() < 0.07 ? 0.34 : 0)) * fade(y), tone: next(), aside: (now ? 20 : 46) * (next() + next() - 1), rest: 0.75 * fade(t[1]) };
    });
    old.style.visibility = 'hidden'; cancelAnimationFrame(this.frame); const began = performance.now(); this.paint(true);
    const run = (n: number) => { this.frame = this.draw(n - began) ? requestAnimationFrame(run) : 0; }; this.frame = requestAnimationFrame(run);
  }
  private step() {
    const s = STEP_MS / 1000; const sec = this.clock / 1000;
    for (const b of this.bits) {
      const age = this.clock - b.at; if (age <= 0) continue; const part = unit(age / b.life);
      const [ax, ay] = air(b.x + b.aside, b.y - b.aside, sec);
      if (!this.gather) { const draw = smooth(unit(age / 420)); const take = Math.min(1, s / (0.12 + 0.16 * b.heavy)); const pull = 1 - smooth(unit((age - 40) / 180)); const [px, py] = [b.ax * 150 * unit(age / 90) * pull, b.ay * 150 * unit(age / 90) * pull];
        b.u += (ax * 0.6 * (1 - pull) + this.way * 200 * draw * (1 - pull) + px - b.u) * take; b.v += (ay * 0.5 * (1 - pull) - 60 * draw * (1 - pull) + py - b.v) * take; }
      else {
        if (part === 1) { b.x = b.tx; b.y = b.ty; b.u = 0; b.v = 0; continue; }
        // Drawn together into one ribbon that runs the way the page is turned, and out of it again into the new name.
        const e = smooth(part); const bell = Math.sin(Math.PI * part) ** 1.3;
        const loose = 34 * smooth(unit(part / 0.34)) * (1 - e);
        const sway = 0.5 + 0.5 * Math.sin(b.sx * 0.013 + 0.6);
        const ix = b.sx + b.ax * loose + (b.tx - b.sx) * e + this.way * bell * (26 + 30 * sway) + bell * 640 * (b.hang - 0.15);
        const y0 = b.sy + b.ay * loose + (b.ty - b.sy) * e;
        const band = this.middle + 13 * Math.sin(ix * 0.0105 - this.way * this.clock * 0.0042) + 5 * Math.sin(ix * 0.027 + 1.3) + b.aside * 0.95 + (y0 - this.middle) * 0.2;
        const iy = y0 + (band - y0) * bell ** 1.15;
        b.u += ((ix - b.x) * 300 - b.u * 32) * s + ax * 0.5 * s; b.v += ((iy - b.y) * 300 - b.v * 32) * s + ay * 0.4 * s;
        if (part > 0.86) { const near = Math.min(1, s * 14); b.x += (b.tx - b.x) * near; b.y += (b.ty - b.y) * near; }
      }
      b.x += b.u * s; b.y += b.v * s; if (b.y > this.ground) b.y = this.ground;
    }
  }
  private paint(points: boolean) {
    const ctx = this.pen; const on = this.ctx; if (points) { on.globalCompositeOperation = 'source-over'; on.globalAlpha = 1; on.clearRect(0, 0, this.w, this.h); on.globalCompositeOperation = 'lighter'; } ctx.globalCompositeOperation = 'lighter'; const tracks = HEATS.map(() => Array.from({ length: FAINT }, () => new Path2D())); let ink = -1;
    for (const b of this.bits) {
      const age = this.clock - b.at; const way = unit(age / b.life); const home = this.gather ? smooth(unit((way - 0.62) / 0.36)) : 0;
      const shore = unit((this.w - b.x) / 120) * unit((b.y - 8) / 46) * unit((b.x + 6) / 40);
      const left = 1 - way; const loose = this.gather ? 1 - smooth(unit((Math.sin(Math.PI * way) - 0.74) / 0.24)) : unit(1.3 - way * 1.3);
      // Loose from the stroke it is a point of light; only in the stream does it go quick enough to leave a track.
      let stands = age <= 0 ? b.rest : b.rest * Math.max(loose, this.gather ? 0.5 : 0) * (this.gather ? (home > 0 ? 1 : 0.3 + 0.7 * b.tone) : (0.3 + 0.7 * b.tone) * left ** 0.6);
      const flies = (this.gather ? b.glow * 0.7 * (1 - loose) : (b.glow * 0.7 + 0.03) * unit(way * 5) * left * Math.sqrt(left)) * shore; const heat = this.gather ? 3.4 * way + 1.8 * b.tone : 0.8 + 3.6 * unit(way * 2.2) * b.tone;
      stands *= shore;
      if (this.gather && this.clock > 1080) stands *= unit(1 - (this.clock - 1080) / 420);
      if (points && stands > 0.01) { const shade = age <= 0 ? 1 : Math.floor(1 + b.tone * 3.6 * unit(way * 3)); if (shade !== ink) { on.fillStyle = `rgb(${HEATS[shade]})`; ink = shade; } on.globalAlpha = Math.min(1, stands * (age > 0 && home < 0.5 ? 1.35 : 1)); const d = age <= 0 || home > 0.5 ? 1 : 0.7 + 0.6 * b.heavy; on.fillRect(b.x - d / 2, b.y - d / 2, d, d); }
      if (flies > 0.01 && age > 0) { const far = Math.hypot(b.x - b.px, b.y - b.py); const level = far > 0 ? (Math.abs(b.x - b.px) / far) ** 5 : 0; const faint = Math.min(FAINT, Math.round(flies * level * Math.min(1, far * 0.8) * Math.min(1, 2.6 / far) * FAINT * 2.2)); if (faint > 0) { const track = tracks[Math.min(5, Math.floor(heat))][faint - 1]; track.moveTo(b.px, b.py); track.lineTo(b.x, b.y); } }
      b.px = b.x; b.py = b.y;
    }
    ctx.lineWidth = 0.6; tracks.forEach((shades, heat) => { ctx.strokeStyle = `rgb(${HEATS[heat]})`; shades.forEach((track, faint) => { ctx.globalAlpha = (faint + 1) / FAINT / 2.2; ctx.stroke(track); }); }); ctx.globalAlpha = 1; if (points) { on.globalAlpha = 1; on.drawImage(this.trail, 0, 0, this.w, this.h); }
  }
  private draw(ms: number) {
    const ctx = this.pen; const steps = Math.min(12, Math.floor((ms - this.clock) / STEP_MS));
    for (let n = 0; n < 12 && this.clock + STEP_MS <= ms; n += 1) {
      this.clock += STEP_MS; this.step(); ctx.globalCompositeOperation = 'destination-out'; ctx.globalAlpha = 1 - AFTERGLOW; ctx.fillRect(0, 0, this.w, this.h); this.paint(n === steps - 1);
    }
    if (this.clock + STEP_MS <= ms) this.clock = ms;
    const on = this.clock < (this.gather ? 1650 : 1500); if (!on) this.ctx.clearRect(0, 0, this.w, this.h); return on;
  }
}
