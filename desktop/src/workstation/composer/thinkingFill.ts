/*
 * The thinking slider's fill, painted on a canvas behind the track (v0.2 design session 12-09, U: "滑块的矢量动画可以
 * 费些心思"). The idea of a living, textured fill comes from a third-party demo; the texture itself is ours:
 *
 * - SG (`chalk`): chalk hatching on the slate. Short strokes are laid and fade like a hand still shading; higher
 *   levels lay them denser and start cross-hatching, and the strokes warm from chalk white to the lab's cyan. The top
 *   level shades in the divergence pink.
 * - β (`phosphor`): an amber dot matrix that flickers like a warm tube. Higher levels burn more cells and brighter;
 *   the top level runs white-hot with a scan sweeping through it.
 *
 * The fill dissolves into the empty track near its edge instead of ending on a line, eases to a new level, and
 * flares briefly when the level changes. Under reduced motion it paints one still frame per change.
 */

export type FillKind = 'chalk' | 'phosphor';
export interface FillTarget {
  /** Fill width in CSS px (up to the knob's centre). */
  width: number;
  /** 0 … 1 along the levels. */
  level: number;
  max: boolean;
  /** Bumped on every change of level: the fill flares once. */
  pulse: number;
}

type RGB = readonly [number, number, number];
const mix = (a: RGB, b: RGB, t: number): RGB => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
const rgba = (c: RGB, a: number) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`;

const CHALK = { lo: [176, 182, 190] as RGB, mid: [236, 235, 231] as RGB, hi: [143, 220, 255] as RGB, max: [255, 156, 195] as RGB };
const AMBER = { lo: [150, 96, 52] as RGB, mid: [233, 138, 79] as RGB, hi: [255, 186, 112] as RGB, max: [255, 240, 214] as RGB };

function ramp(p: typeof CHALK, level: number): RGB {
  return level < 0.5 ? mix(p.lo, p.mid, level / 0.5) : mix(p.mid, p.hi, (level - 0.5) / 0.5);
}

/** A cheap repeatable noise for the dissolving edge. */
function hash(n: number): number {
  const s = Math.sin(n * 127.1) * 43758.5453;
  return s - Math.floor(s);
}

interface Stroke { x: number; y: number; len: number; slant: number; born: number; life: number; tint: number }

export function paintFill(
  canvas: HTMLCanvasElement,
  kind: FillKind,
  read: () => FillTarget,
  reduced: boolean,
): { refresh: () => void; stop: () => void } {
  let ctx: CanvasRenderingContext2D | null = null;
  let cssW = 0;
  let cssH = 0;
  let dpr = 1;
  let raf = 0;
  let stopped = false;
  let width = read().width;
  let pulse = read().pulse;
  let burst = 0;
  let sweep = -1;
  let last = 0;
  const strokes: Stroke[] = [];
  let cells = new Float32Array(0);
  let cols = 0;
  let rows = 0;
  const CELL = 3;

  const size = () => {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    dpr = Math.min(2, window.devicePixelRatio || 1);
    if (cssW !== rect.width || cssH !== rect.height) {
      cssW = rect.width;
      cssH = rect.height;
      canvas.width = Math.round(cssW * dpr);
      canvas.height = Math.round(cssH * dpr);
      cols = Math.ceil(cssW / CELL);
      rows = Math.max(1, Math.floor(cssH / CELL));
      cells = new Float32Array(cols * rows);
    }
    if (!ctx) ctx = canvas.getContext('2d');
    return Boolean(ctx);
  };

  /** How much of the fill reaches x: full well inside, dissolving over the last stretch before its edge. */
  const reach = (x: number, w: number, t: number) => {
    const span = Math.min(26, Math.max(10, w * 0.22));
    if (x <= w - span) return 1;
    if (x >= w) return 0;
    const f = (w - x) / span;
    return Math.max(0, Math.min(1, f * 1.15 - 0.35 * hash(Math.floor(x / 2) + Math.floor(t * 9))));
  };

  /*
   * SG: hatching ruled in chalk, marching along the slot. The rule tightens and quickens with the level; each line is
   * laid in short pieces that catch the slate unevenly, as chalk does. Loose strokes flick over it (cyan from 高 on).
   * The top level hatches in pink and now and then a band of it slips sideways for a beat.
   */
  const chalk = (c: CanvasRenderingContext2D, t: number, dt: number, target: FillTarget) => {
    const { level, max } = target;
    const color = ramp(CHALK, level);
    const clock = reduced ? 0 : t;
    const wash = c.createLinearGradient(0, 0, Math.max(1, width), 0);
    wash.addColorStop(0, rgba(color, 0.06 + 0.08 * level));
    wash.addColorStop(Math.max(0, 1 - 24 / Math.max(24, width)), rgba(color, 0.06 + 0.08 * level));
    wash.addColorStop(1, rgba(color, 0));
    c.fillStyle = wash;
    c.fillRect(0, 0, width, cssH);

    const gap = 8.5 - 5.2 * level;
    const lean = cssH * 0.58;
    const march = clock * (10 + 46 * level) * (1 + 1.5 * burst);
    const piece = 3;
    const slip = max && !reduced && hash(Math.floor(t * 7)) > 0.82 ? 1 + Math.floor(hash(Math.floor(t * 7) + 0.5) * 3) : 0;
    c.lineWidth = 1.1;
    c.lineCap = 'butt';
    const first = Math.floor((-lean - march) / gap) - 1;
    const last = Math.ceil((width - march) / gap) + 1;
    for (let k = first; k <= last; k += 1) {
      const x0 = k * gap + march;
      const ink = max && k % 2 === 0 ? CHALK.max : level > 0.6 && k % 5 === 0 ? CHALK.hi : color;
      for (let y = 0; y < cssH; y += piece) {
        const x = x0 + lean * (1 - y / cssH);
        const shift = slip && y >= (slip - 1) * 6 && y < slip * 6 + 4 ? 3 : 0;
        const r = reach(x, width, clock);
        if (r <= 0.01 || x < -2) continue;
        const grain = hash(k * 13.7 + y * 0.91 + Math.floor(clock * 5) * 0.37);
        if (grain < 0.16 - 0.1 * level) continue;
        c.strokeStyle = rgba(ink, (0.22 + 0.55 * level) * (0.55 + 0.45 * grain) * r);
        c.beginPath();
        c.moveTo(x + shift, y);
        c.lineTo(x + shift - lean * (piece / cssH), y + piece);
        c.stroke();
      }
    }

    if (reduced) return;
    // Loose strokes flicked over the hatching.
    const rate = (6 + 34 * level) * (1 + 3 * burst) * dt;
    let spawn = Math.floor(rate) + (Math.random() < rate % 1 ? 1 : 0);
    while (spawn-- > 0 && width > 2) {
      strokes.push({
        x: Math.random() * width,
        y: 2 + Math.random() * (cssH - 4),
        len: 3 + Math.random() * (3 + 4 * level),
        slant: Math.random() < 0.5 ? 1 : -1,
        born: t,
        life: 0.25 + Math.random() * 0.45,
        tint: max ? 2 : level > 0.55 ? 1 : 0,
      });
    }
    c.lineCap = 'round';
    c.lineWidth = 1.2;
    for (let i = strokes.length - 1; i >= 0; i -= 1) {
      const s = strokes[i];
      const age = (t - s.born) / s.life;
      if (age >= 1 || s.x > width + 2) { strokes.splice(i, 1); continue; }
      const fade = (1 - age) * reach(s.x, width, t);
      if (fade <= 0.01) continue;
      const ink = s.tint === 2 ? CHALK.max : s.tint === 1 ? CHALK.hi : CHALK.mid;
      c.strokeStyle = rgba(ink, 0.85 * fade);
      const dx = s.len * 0.5 * s.slant;
      c.beginPath();
      c.moveTo(s.x - dx, s.y + s.len * 0.3);
      c.lineTo(s.x + dx, s.y - s.len * 0.3);
      c.stroke();
    }
    if (strokes.length > 400) strokes.splice(0, strokes.length - 400);
  };

  const phosphor = (c: CanvasRenderingContext2D, t: number, dt: number, target: FillTarget) => {
    const { level, max } = target;
    const color = ramp(AMBER, level);
    const step = Math.min(3, dt * 60);
    const keep = Math.pow(0.86, step);
    const p = reduced ? 0.42 + 0.3 * level : (0.03 + 0.15 * level) * (1 + 3 * burst) * step;
    if (max && sweep < 0 && Math.random() < 0.012 * step) sweep = 0;
    if (sweep >= 0) sweep += dt * 1.6;
    if (sweep > 1.25) sweep = -1;
    const sweepX = sweep >= 0 ? sweep * width : -99;
    for (let col = 0; col < cols; col += 1) {
      const x = col * CELL + 1;
      const r = reach(x, width, t);
      for (let row = 0; row < rows; row += 1) {
        const k = col * rows + row;
        let v = cells[k] * (r > 0 ? keep : 0.6);
        if (r > 0 && Math.random() < p * r) v = Math.max(v, 0.45 + Math.random() * 0.55);
        if (Math.abs(x - sweepX) < 4 && r > 0) v = Math.max(v, 0.95);
        cells[k] = v;
        if (v < 0.07) continue;
        const hot = max && v > 0.82;
        c.fillStyle = rgba(hot ? AMBER.max : color, v * (0.3 + 0.7 * level) * (0.4 + 0.6 * r));
        c.fillRect(x, row * CELL + 1, 2, 2);
      }
    }
  };

  const frame = (now: number) => {
    raf = 0;
    if (stopped) return;
    if (!size() || !ctx) { if (!reduced) raf = requestAnimationFrame(frame); return; }
    const t = now / 1000;
    const dt = last ? Math.min(0.1, t - last) : 1 / 60;
    last = t;
    const target = read();
    if (target.pulse !== pulse) { pulse = target.pulse; burst = 1; if (kind === 'phosphor') sweep = 0; }
    width = reduced ? target.width : width + (target.width - width) * (1 - Math.pow(0.0009, dt));
    burst = Math.max(0, burst - dt * 2.2);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    (kind === 'chalk' ? chalk : phosphor)(ctx, t, dt, target);
    if (!reduced) raf = requestAnimationFrame(frame);
  };

  const refresh = () => {
    if (stopped || raf) return;
    if (reduced) frame(performance.now());
    else raf = requestAnimationFrame(frame);
  };

  // A still frame has to wait for layout; a moving one picks a new size up on its next tick anyway.
  const observer = reduced && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => refresh()) : null;
  observer?.observe(canvas);
  refresh();
  return {
    refresh,
    stop: () => { stopped = true; observer?.disconnect(); if (raf) cancelAnimationFrame(raf); },
  };
}
