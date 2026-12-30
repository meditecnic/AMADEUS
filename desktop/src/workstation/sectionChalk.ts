/*
 * SG's names are chalk. The stick sheds a little as it writes, and what it sheds falls onto the frame's lower line, which is
 * chalk too, and goes into it: the line lights where it lands, and the light runs off along it to both sides and sinks
 * back (as the empty conversation's words do on the composer, composer/dust.ts).
 */
import { chance } from './composer/chance';

const GRAVITY = 900, PIECE = 3, FADE_MS = 420, STEP_MS = 1000 / 60, RUN = 260;

type Grain = { x: number; y: number; u: number; v: number; wait: number; drag: number; glow: number; size: number };
type Pen = { svg: SVGSVGElement; way: Float32Array; at: number; len: number; back: boolean; was: number; over: number };

const POINTS = 900;

export class Chalk {
  private ctx: CanvasRenderingContext2D;
  private grains: Grain[] = [];
  private left: Float32Array; private right: Float32Array;
  private pens: Pen[] = [];
  private next = chance(11);
  private frame = 0; private clock = 0; private box: DOMRect; private floor: number;
  constructor(canvas: HTMLCanvasElement, foot: number) {
    this.ctx = canvas.getContext('2d')!;
    this.box = canvas.getBoundingClientRect(); this.floor = this.box.height - foot;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.ceil(this.box.width * dpr); canvas.height = Math.ceil(this.box.height * dpr); this.ctx.scale(dpr, dpr);
    const n = Math.ceil(this.box.width / PIECE) + 1; this.left = new Float32Array(n); this.right = new Float32Array(n);
  }
  /** `n` places along the outline (or one every `apart` px), a fixed distance from one to the next, in px of the canvas. */
  private wayOf(path: SVGPathElement, n: number, apart = 0) {
    const m = path.getScreenCTM()!; const [ox, oy] = [m.e - this.box.left, m.f - this.box.top];
    const flat: number[] = []; let [x, y] = [0, 0];
    for (const [, c, rest] of path.getAttribute('d')!.matchAll(/([MLHVQC])([^A-Z]*)/g)) {
      const a = rest.trim().split(/[\s,]+/).map(Number); const to: [number, number][] = [];
      if (c === 'H') to.push([a[0], y]); else if (c === 'V') to.push([x, a[0]]); else for (let j = 0; j < a.length; j += 2) to.push([a[j], a[j + 1]]);
      if (c === 'Q') for (let s = 1; s <= 6; s += 1) { const q = s / 6; const r = 1 - q; flat.push(r * r * x + 2 * r * q * to[0][0] + q * q * to[1][0], r * r * y + 2 * r * q * to[0][1] + q * q * to[1][1]); }
      else if (c === 'C') for (let s = 1; s <= 8; s += 1) { const q = s / 8; const r = 1 - q; flat.push(r ** 3 * x + 3 * r * r * q * to[0][0] + 3 * r * q * q * to[1][0] + q ** 3 * to[2][0], r ** 3 * y + 3 * r * r * q * to[0][1] + 3 * r * q * q * to[1][1] + q ** 3 * to[2][1]); }
      else for (const p of to) flat.push(...p);
      [x, y] = to[to.length - 1];
    }
    const far = [0]; for (let j = 2; j < flat.length; j += 2) far.push(far[far.length - 1] + Math.hypot(flat[j] - flat[j - 2], flat[j + 1] - flat[j - 1]));
    const all = far[far.length - 1]; const count = apart ? Math.max(2, Math.round((all * m.a) / apart)) : n; const out = new Float32Array(count * 2);
    for (let j = 0, at = 1; j < count; j += 1) { const d = (all * j) / (count - 1); while (at < far.length - 1 && far[at] < d) at += 1; const q = (d - far[at - 1]) / Math.max(1e-6, far[at] - far[at - 1]); const b = at * 2; out[j * 2] = m.a * (flat[b - 2] + (flat[b] - flat[b - 2]) * q) + ox; out[j * 2 + 1] = m.d * (flat[b - 1] + (flat[b + 1] - flat[b - 1]) * q) + oy; }
    return out;
  }
  write(svg: SVGSVGElement, back: boolean) {
    const path = svg.querySelector<SVGPathElement>('g path')!; const st = getComputedStyle(path);
    this.pens = [{ svg, way: this.wayOf(path, POINTS), at: parseFloat(st.getPropertyValue('--at')), len: parseFloat(st.getPropertyValue('--len')), back, was: 0, over: 0 }];
    this.go();
  }
  /** The whole name lets go of the board at once, from the side the page is turned from. */
  crumble(svg: SVGSVGElement, back: boolean) {
    for (const path of svg.querySelectorAll<SVGPathElement>('g path')) {
      if (path.closest('.guides')) continue; const way = this.wayOf(path, 0, .42);
      for (let i = 0; i < way.length; i += 2) {
        const [x, y] = [way[i], way[i + 1]]; if (this.next() < .2) continue;
        const across = Math.min(1, x / 1000);
        this.grains.push({ x: x + (this.next() - .5) * 1.3, y: y + (this.next() - .5) * 1.3, u: 16 * (this.next() + this.next() - 1), v: 0, wait: 20 + 240 * (back ? 1 - across : across) + 60 * Math.max(0, 1 - (this.floor - y) / 120) + 150 * this.next() ** 1.7, drag: .9 + 1.9 * this.next() ** 2, glow: (.16 + .5 * this.next()) * (.35 + .65 * Math.min(1, Math.max(0, (this.floor - y) / 70))), size: .45 + .35 * this.next() + .5 * this.next() ** 9 });
      }
    }
    this.go();
  }
  stop() { cancelAnimationFrame(this.frame); }
  private go() { cancelAnimationFrame(this.frame); const began = performance.now() - this.clock; const run = (now: number) => { if (this.draw(now - began)) this.frame = requestAnimationFrame(run); else { this.clock = 0; this.ctx.clearRect(0, 0, this.box.width, this.box.height); } }; this.frame = requestAnimationFrame(run); }
  private shed() {
    for (const pen of this.pens) {
      const st = getComputedStyle(pen.svg); const v = parseFloat(st.getPropertyValue(pen.back ? '--line-a' : '--line-b'));
      const part = Math.max(0, Math.min(1, (v - pen.at) / pen.len)); const now = pen.back ? 1 - part : part; const n = POINTS - 1;
      const steps = Math.max(1, Math.round((now - pen.was) * n));
      if (now > pen.was) for (let k = 1; k <= steps; k += 1) {
        const f = pen.was + ((now - pen.was) * k) / steps; const i = Math.round((pen.back ? 1 - f : f) * n) * 2; pen.over += 1.9;
        while (pen.over > 0) { pen.over -= 1; const y = pen.way[i + 1]; if (this.floor - y < 3) continue;
          this.grains.push({ x: pen.way[i] + (this.next() - .5) * 2.4, y: y + (this.next() - .5) * 2, u: 18 * (this.next() + this.next() - 1), v: 20 * this.next(), wait: 60 * this.next() ** 2, drag: 1.1 + 2.6 * this.next() ** 1.5, glow: .1 + .36 * this.next(), size: .45 + .35 * this.next() + .5 * this.next() ** 10 }); }
      }
      pen.was = Math.max(pen.was, now);
    }
    if (this.pens.length && this.pens[0].was >= 1) this.pens = [];
  }
  private step() {
    const s = STEP_MS / 1000; const fade = Math.exp(-STEP_MS / FADE_MS); const go = (RUN * s) / PIECE;
    for (const [lit, way] of [[this.left, 1], [this.right, -1]] as const) { const was = lit.slice(); for (let n = 0; n < lit.length; n += 1) { const from = n + way * go; const a = Math.floor(from); lit[n] = fade * ((was[a] ?? 0) + ((was[a + 1] ?? 0) - (was[a] ?? 0)) * (from - a)); } }
    const keep: Grain[] = [];
    for (const g of this.grains) {
      if (g.wait > 0) { g.wait -= STEP_MS; keep.push(g); continue; }
      g.v += (GRAVITY - g.v * g.drag * 2) * s; g.u -= g.u * 1.6 * s; g.x += g.u * s; g.y += g.v * s;
      if (g.y < this.floor) { keep.push(g); continue; }
      const n = Math.round(g.x / PIECE); if (n >= 0 && n < this.left.length) { const l = .11 * g.glow; this.left[n] += l; this.right[n] += l; }
    }
    this.grains = keep;
  }
  private draw(ms: number) {
    this.shed();
    for (let n = 0; n < 12 && this.clock + STEP_MS <= ms; n += 1) { this.clock += STEP_MS; this.step(); }
    if (this.clock + STEP_MS <= ms) this.clock = ms;
    const { ctx } = this; ctx.clearRect(0, 0, this.box.width, this.box.height); ctx.fillStyle = '#e9f0f3'; let lit = 0;
    for (const g of this.grains) { ctx.globalAlpha = g.glow; const tail = Math.min(1.6, g.v * .004); ctx.fillRect(g.x - g.size / 2, g.y - g.size / 2 - tail, g.size, g.size + tail); }
    for (let n = 0; n < this.left.length; n += 1) { const l = this.left[n] + this.right[n]; if (l < .01) continue; lit = Math.max(lit, l); ctx.globalAlpha = Math.min(.8, l); ctx.fillRect(n * PIECE, this.floor - .5, PIECE, 1); }
    ctx.globalAlpha = 1;
    return this.pens.length > 0 || this.grains.length > 0 || lit > .012;
  }
}
