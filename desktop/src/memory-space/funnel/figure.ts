// The funnel as a thing that stands somewhere, can be turned by hand, and moves only when something changes.
import { PerspectiveCamera } from 'three';
import type { Worldline } from '../types';
import { between, layers, plumb, type Seg } from './build';
import {
  EL_MAX, EL_MIN, PLATE_POSE, POSE_KEYS, Spring, clamp, coneFrame, easeInOut, easeOut, lerp, nearestAngle, placeCamera, projector, rad,
  type ConeFrame, type Pose, type Screen, type Vec3,
} from './frame';
import { glPainter } from './gl';
import { hiddenBy, inkPainter } from './ink';
import { WordLayer, words } from './labels';
import { winding, type Plan } from './layout';
import { DRAWN, type Painter, type Reveal } from './painter';
import { THEMES, rgb, type Theme } from './theme';

/** Where it stands, in the sheet's own pixels. */
export type Seat = { x: number; y: number; width: number; height: number };
export type Showing = {
  here: string | null;
  held: string | null;
  /** What was noted down on the day being read. */
  kin: readonly string[];
  hover: string | null;
  lit: ReadonlySet<string> | null;
};
export type FigureEvents = {
  onHover: (key: string | null) => void;
  /** Everything under the pointer, nearest first: more than one means they lie over each other. */
  onPick: (keys: string[]) => void;
  onTopic: (id: string) => void;
};

type Stance = Pose & { cx: number; cy: number; R: number; far: number };
const STANCE = [...POSE_KEYS, 'cx', 'cy', 'R', 'far'] as const;
const REACH = 11;
const IDLE_MS = 7000;
const IDLE_TURN = rad(1.8);
const ENTRANCE = 2600;
const span = (t: number, a: number, b: number) => clamp((t - a) / (b - a), 0, 1);

export class Figure {
  private canvas!: HTMLCanvasElement;
  private painter: Painter | null = null;
  private onCard = true;
  private words: WordLayer;
  private camera = new PerspectiveCamera(34, 1, 0.05, 200);
  private at: Record<keyof Stance, Spring>;
  private plan: Plan | null = null;
  private frame: ConeFrame = coneFrame({ thetaFit: 50, thetaToday: 50 });
  private theme: Theme = THEMES.steins_gate;
  private over: { thread: Seg[]; plumb: Seg[] } = { thread: [], plumb: [] };
  private width = 1;
  private height = 1;
  private ratio = 1;
  private finest = 2;
  /** The bearing it is meant to be seen from. */
  private facing = rad(24);
  private seat: Seat = { x: 0, y: 0, width: 1, height: 1 };
  private far = false;
  private reduced = false;
  private showing: Showing = { here: null, held: null, kin: [], hover: null, lit: null };
  private focus: string | null = null;
  private zoom = 1;
  private tilt = 0;
  private reveal: Reveal = { ...DRAWN };
  private wordy = 1;
  private entering: number | null = null;
  private threadFrom = -Infinity;
  private raf = 0;
  private resting = 0;
  private turning = false;
  private last = 0;
  private slow: number[] = [];
  private drag: { x: number; y: number; x0: number; y0: number; t: number; speed: number; moved: boolean } | null = null;
  private inertia = 0;
  private off: Array<() => void> = [];

  constructor(private host: HTMLElement, svg: SVGSVGElement, private events: FigureEvents) {
    const start: Stance = { ...PLATE_POSE, cx: 0, cy: 0, R: 100, far: 0 };
    this.at = Object.fromEntries(STANCE.map((key) => [key, new Spring(start[key])])) as Record<keyof Stance, Spring>;
    this.words = new WordLayer(svg, (id) => this.events.onTopic(id), (id) => { this.focus = id; this.wake(); });
    this.mount(true);
    this.listen();
  }

  // ---------- drawing with ----------

  private mount(card: boolean) {
    this.painter?.dispose();
    this.canvas?.remove();
    const fresh = () => {
      const canvas = document.createElement('canvas');
      canvas.className = 'mf-canvas';
      return canvas;
    };
    this.canvas = fresh();
    this.painter = card ? glPainter(this.canvas, () => this.mount(false)) : null;
    this.onCard = this.painter !== null;
    // A canvas that has been asked for one kind of drawing will not give another.
    if (!this.painter) { this.canvas = fresh(); this.painter = inkPainter(this.canvas); }
    this.host.prepend(this.canvas);
    this.slow = [];
    this.size();
    if (this.plan) this.painter?.setPlan(this.plan, this.frame, this.theme, layers(this.plan, this.frame, this.theme));
    this.painter?.setOver(this.over);
    this.wake();
  }

  private size() {
    this.ratio = Math.min(this.finest, window.devicePixelRatio || 1);
    Object.assign(this.canvas.style, { width: `${this.width}px`, height: `${this.height}px` });
    this.painter?.resize(this.width, this.height, this.ratio);
  }

  /** Twice too slow: first fewer pixels, then the plain painter. */
  private timed(gap: number) {
    if (!this.onCard || document.hidden) return;
    this.slow.push(gap);
    if (this.slow.length < 48) return;
    const median = [...this.slow].sort((a, b) => a - b)[24];
    this.slow = [];
    if (median < 34) return;
    if (this.ratio > 1) { this.finest = 1; this.size(); } else this.mount(false);
  }

  // ---------- told from outside ----------

  resize(width: number, height: number) {
    if (width === this.width && height === this.height) return;
    this.width = width;
    this.height = height;
    this.size();
    this.wake();
  }

  /** `enter`: seen for the first time, it draws itself flat and then lets itself down. */
  setPlan(plan: Plan, worldline: Worldline, enter: boolean) {
    this.plan = plan;
    this.theme = THEMES[worldline];
    this.frame = coneFrame(plan);
    this.painter?.setPlan(plan, this.frame, this.theme, layers(plan, this.frame, this.theme));
    this.words.build(plan);
    this.host.style.setProperty('--mf-acc', `rgb(${rgb(this.theme.acc).map((v) => Math.round(v * 255)).join(' ')})`);
    this.trace();
    this.aim(this.at.R.g === 100 && !enter);
    if (enter && !this.reduced) this.entering = performance.now();
    this.wake();
  }

  setReduced(reduced: boolean) {
    this.reduced = reduced;
    if (!reduced) return;
    this.settle();
    this.aim(true);
  }

  setSeat(seat: Seat, far: boolean) {
    const moved = far !== this.far;
    this.seat = seat;
    this.far = far;
    this.host.toggleAttribute('data-far', far);
    if (moved) { this.zoom = 1; this.tilt = 0; if (this.entering !== null && this.reveal.struct > 0) this.settle(); }
    this.aim(this.reduced || this.at.R.g === 100);
    this.wake();
  }

  show(next: Showing) {
    const before = this.showing;
    this.showing = next;
    if (before.here !== next.here || before.held !== next.held || before.kin !== next.kin) {
      if (before.here !== next.here || before.held !== next.held) this.threadFrom = this.reduced ? -Infinity : performance.now();
      this.trace();
      if (before.here !== next.here) this.aim(this.reduced);
    }
    this.wake();
  }

  private point(key: string | null) { return key === null ? null : this.plan?.byKey.get(key) ?? null; }

  private trace() {
    const [here, held] = [this.point(this.showing.here), this.point(this.showing.held)];
    const kin = here ? this.showing.kin.map((key) => this.point(key)).filter((point) => point !== null) : [];
    this.over = {
      thread: [
        ...(here && held && here !== held ? between(held.at < here.at ? winding(held, here) : winding(held, here).reverse(), this.frame, this.theme) : []),
        ...kin.flatMap((point) => between(winding(here!, point), this.frame, this.theme).map((seg) => ({ ...seg, w: 1.2, alpha: 0.7, kind: 3 }))),
      ],
      plumb: here ? plumb(here, this.frame, this.theme) : [],
    };
    this.painter?.setOver(this.over);
  }

  // ---------- where it stands ----------

  /** The size and the place at which all of it, rim and point, fits the seat. */
  private fit(pose: Pose): { cx: number; cy: number; R: number } {
    const side = this.far ? clamp(this.seat.width * 0.13, 30, 124) : 6;
    const [w, h] = [Math.max(60, this.seat.width - side * 2), Math.max(60, this.seat.height - (this.far ? 96 : 20))];
    const eye = new PerspectiveCamera();
    let R = 100;
    let box = { x0: 0, x1: 1, y0: 0, y1: 1 };
    for (let i = 0; i < 6; i += 1) {
      const view = { w: this.width, h: this.height, cx: 0, cy: 0, R };
      placeCamera(eye, pose, view);
      const project = projector(eye, view, 0);
      const seen = [this.frame.apex, ...Array.from({ length: 36 }, (_, k): Vec3 => [Math.sin(rad(k * 10)) * this.frame.rim, 0, Math.cos(rad(k * 10)) * this.frame.rim])].map(project);
      box = { x0: Math.min(...seen.map((p) => p.x)), x1: Math.max(...seen.map((p) => p.x)), y0: Math.min(...seen.map((p) => p.y)), y1: Math.max(...seen.map((p) => p.y)) };
      if (i < 5) R *= Math.min(w / (box.x1 - box.x0), h / (box.y1 - box.y0));
    }
    return { cx: this.seat.x + this.seat.width / 2 - (box.x0 + box.x1) / 2, cy: this.seat.y + this.seat.height / 2 - (box.y0 + box.y1) / 2, R };
  }

  private stance(): Stance {
    const here = this.point(this.showing.here);
    if (here) this.facing = nearestAngle(this.facing, rad(here.phi + 24));
    const pose: Pose = {
      yaw: this.facing,
      el: clamp(rad(this.far ? 17 : 14) + this.tilt, EL_MIN, EL_MAX), dist: 1, fov: 34, tx: 0, ty: -this.frame.hc * 0.47, tz: 0, flat: 0,
    };
    const seated = this.fit({ ...pose, el: rad(this.far ? 17 : 14) });
    // A young history is a smaller funnel, and grows into the room.
    const young = clamp(Math.sqrt(this.frame.rToday / 0.96), 0.62, 1);
    return { ...pose, ...seated, R: seated.R * young * this.zoom, far: this.far ? 1 : 0 };
  }

  private aim(snap: boolean) {
    const want = this.stance();
    for (const key of STANCE) { if (snap) this.at[key].snap(want[key]); else this.at[key].g = want[key]; }
  }

  /** Whatever was under way is done. */
  private settle() {
    this.entering = null;
    this.inertia = 0;
    this.reveal = { ...DRAWN };
    this.wordy = 1;
  }

  /** The first sight of it: drawn flat from above, then the point sinks away from the disc as the eye comes down. */
  private enter(now: number) {
    const t = (now - this.entering!) / this.theme.k;
    const to = this.stance();
    const down = easeInOut(span(t, 650, 1900));
    const shot: Stance = {
      ...to, flat: 1 - down, el: lerp(PLATE_POSE.el, to.el, down), ty: lerp(0, to.ty, down),
      yaw: lerp(to.yaw - rad(24), to.yaw, easeInOut(span(t, 650, 2100))), fov: lerp(PLATE_POSE.fov, 34, easeOut(span(t, 700, 1900))),
      R: to.R * lerp(this.far ? 0.92 : 0.96, 1, down), cy: lerp(this.seat.y + this.seat.height / 2, to.cy, down),
    };
    for (const key of STANCE) this.at[key].snap(shot[key]);
    this.reveal = { struct: span(t, 0, 900) + span(t, 900, 1700), points: span(t, 150, 1100) * 1.1, world: (t - 1500) / 900, rim: span(t, 600, 1500) };
    this.wordy = span(t, 1700, 2200);
    if (t >= ENTRANCE) this.settle();
  }

  // ---------- by hand ----------

  private listen() {
    const on = <K extends keyof HTMLElementEventMap>(type: K, run: (event: HTMLElementEventMap[K]) => void, options?: AddEventListenerOptions) => {
      this.host.addEventListener(type, run as EventListener, options);
      this.off.push(() => this.host.removeEventListener(type, run as EventListener));
    };
    const here = (event: MouseEvent) => { const box = this.host.getBoundingClientRect(); return { x: event.clientX - box.left, y: event.clientY - box.top }; };
    const named = (event: Event) => event.target instanceof Element && event.target.closest('.mf-name') !== null;
    on('pointerdown', (event) => {
      if (!this.far || event.button !== 0 || named(event)) return;
      if (this.entering !== null) this.settle();
      const p = here(event);
      this.host.setPointerCapture?.(event.pointerId);
      this.drag = { ...p, x0: p.x, y0: p.y, t: performance.now(), speed: 0, moved: false };
      this.inertia = 0;
      this.wake();
    });
    on('pointermove', (event) => {
      if (!this.far) return;
      const p = here(event);
      const d = this.drag;
      if (!d) { this.events.onHover(named(event) ? null : this.under(p.x, p.y)[0] ?? null); this.wake(); return; }
      if (Math.hypot(p.x - d.x0, p.y - d.y0) > 4) d.moved = true;
      if (d.moved) {
        const now = performance.now();
        const turn = -(p.x - d.x) * 0.0062;
        this.at.yaw.snap(this.at.yaw.v + turn);
        this.at.el.snap(clamp(this.at.el.v + (p.y - d.y) * 0.0045, EL_MIN, EL_MAX));
        this.tilt = this.at.el.v - rad(17);
        d.speed = lerp(d.speed, turn / Math.max(1, now - d.t), 0.5);
        d.t = now;
        this.events.onHover(null);
        this.wake();
      }
      d.x = p.x;
      d.y = p.y;
    });
    const up = (event: PointerEvent, cancelled: boolean) => {
      const d = this.drag;
      this.drag = null;
      if (!d || cancelled) return;
      if (!d.moved) { const p = here(event); const keys = this.under(p.x, p.y); if (keys.length) this.events.onPick(keys); return; }
      if (!this.reduced && performance.now() - d.t < 60) { this.inertia = d.speed * 1000; this.wake(); }
    };
    on('pointerup', (event) => up(event, false));
    on('pointercancel', (event) => up(event, true));
    on('pointerleave', () => { if (this.far && !this.drag) this.events.onHover(null); });
    on('wheel', (event) => {
      if (!this.far || this.entering !== null) return;
      event.preventDefault();
      this.zoom = clamp(this.zoom * Math.exp(-event.deltaY * 0.0012), 0.75, 2.2);
      this.aim(this.reduced);
      this.wake();
    }, { passive: false });
    on('dblclick', (event) => {
      if (!this.far || named(event) || this.under(here(event).x, here(event).y).length) return;
      this.zoom = 1; this.tilt = 0; this.aim(this.reduced); this.wake();
    });
    const seen = () => { if (!document.hidden) this.wake(); };
    document.addEventListener('visibilitychange', seen);
    this.off.push(() => document.removeEventListener('visibilitychange', seen));
  }

  private view() { return { w: this.width, h: this.height, cx: this.at.cx.v, cy: this.at.cy.v, R: this.at.R.v }; }
  private project(p: Vec3): Screen { return projector(this.camera, this.view(), this.at.flat.v)(p); }

  /** Everything within reach of the pointer, nearest first, the near side before the far. */
  private under(x: number, y: number): string[] {
    if (!this.plan) return [];
    const project = projector(this.camera, this.view(), this.at.flat.v);
    const eye = this.camera.position.toArray() as Vec3;
    return this.plan.points.map((point) => {
      const p = this.frame.pos(point.theta, point.phi);
      const s = project(p);
      const d = Math.hypot(s.x - x, s.y - y);
      return { key: point.key, d, rank: d + (d <= REACH && hiddenBy(eye, p, this.frame) ? 4 : 0) };
    }).filter((one) => one.d <= REACH).sort((a, b) => a.rank - b.rank).map((one) => one.key);
  }

  // ---------- the loop ----------

  /** Something changed. It turns by itself only after it has been left alone. */
  private wake() {
    this.turning = false;
    window.clearTimeout(this.resting);
    if (this.far && !this.reduced && this.onCard) this.resting = window.setTimeout(() => { if (!document.hidden && !this.drag) { this.turning = true; this.go(); } }, IDLE_MS);
    this.go();
  }

  private go() { if (!this.raf) { this.last = 0; this.raf = requestAnimationFrame(this.tick); } }

  private tick = (now: number) => {
    const dt = this.last ? Math.min(0.04, (now - this.last) / 1000) : 1 / 60;
    if (this.last) this.timed(now - this.last);
    this.last = now;
    let moving = false;
    if (this.entering !== null) { this.enter(now); moving = true; } else {
      const { f, z } = this.theme.spring;
      for (const key of STANCE) { const s = this.at[key]; if (s.moving) { s.step(dt, f, key === 'R' || key === 'cx' || key === 'cy' || key === 'far' ? 1 : z); moving = true; } }
      if (this.inertia && !this.drag) {
        this.at.yaw.snap(this.at.yaw.v + this.inertia * dt);
        this.inertia *= Math.exp(-dt / 0.45);
        if (Math.abs(this.inertia) < 0.01) this.inertia = 0;
        moving = true;
      }
      if (this.turning && !document.hidden && !this.showing.hover && !this.focus) { this.at.yaw.snap(this.at.yaw.v + IDLE_TURN * dt); moving = true; }
    }
    const run = clamp((performance.now() - this.threadFrom) / (620 * this.theme.k), 0, 1);
    if (run < 1) moving = true;
    this.draw(run >= 1 ? 2 : easeInOut(run));
    this.raf = moving ? requestAnimationFrame(this.tick) : 0;
  };

  private draw(thread: number) {
    const plan = this.plan;
    if (!plan) return;
    const pose = Object.fromEntries(POSE_KEYS.map((key) => [key, this.at[key].v])) as Pose;
    const viewport = this.view();
    const away = placeCamera(this.camera, pose, viewport);
    const focus = this.focus === null ? -1 : plan.arms.findIndex((arm) => arm.id === this.focus);
    const far = clamp(this.at.far.v, 0, 1);
    this.painter?.draw({ camera: this.camera, viewport, flat: pose.flat, away, reveal: this.reveal, far: far * this.wordy, thread, focus, hover: this.showing.hover, lit: this.showing.lit });
    this.words.place(words(plan, this.frame, (p) => this.project(p), pose.yaw, focus, this.width), this.focus);
    this.words.fade(far * this.wordy, this.reveal.points >= 1 ? 1 : 0);
    const spot = (key: string | null) => { const point = this.point(key); return point ? this.project(this.frame.pos(point.theta, point.phi)) : null; };
    this.words.spot('here', spot(this.showing.here));
    this.words.spot('held', spot(this.showing.held === this.showing.here ? null : this.showing.held));
    this.words.spot('hover', spot(this.showing.hover === this.showing.here ? null : this.showing.hover));
  }

  dispose() {
    cancelAnimationFrame(this.raf);
    window.clearTimeout(this.resting);
    for (const off of this.off) off();
    this.painter?.dispose();
    this.painter = null;
    this.canvas.remove();
    this.words.svg.replaceChildren();
  }
}
