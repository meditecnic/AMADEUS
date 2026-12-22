/**
 * The data over the β sheet (BetaScope.tsx): columns of ones and zeros down the whole of it, as on a terminal reading
 * a memory out. Every column is a fixed line of cells; what moves is light. Drops of it run down each column, hot at
 * the head and cooling behind, and the bits they pass flip as they go, so the glyphs themselves stay sharp while the
 * data flows. The rain covers the sheet edge to edge in sparse columns (U 12-08: the sheet was too crowded), much
 * thinner over the word and the form in the middle; the far columns are smaller, dimmer and slower than the near
 * ones.
 *
 * Two canvases: a still one with the faint residue every column leaves (redrawn only when it changes) and one for
 * the drops, drawn at up to 30 frames a second. The sheet drives it: typing quickens the rain while the keys keep
 * coming (each key also sends one fast drop down a near column), checking speeds it up further, a refusal stalls it
 * red for a moment. Reduced motion draws one still frame. Without a
 * 2-D context (tests) there is no engine and the sheet has no rain.
 */

/** A part of the sheet the rain keeps mostly clear of (the equations), in the sheet's px. */
export interface Quiet { x: number; y: number; w: number; h: number }

export interface Flow {
  layout: (w: number, h: number, quiet?: Quiet[]) => void;
  busy: (on: boolean) => void;
  key: () => void;
  jam: () => void;
  dispose: () => void;
}

type Tint = 'hot' | 'warm' | 'ember' | 'faint' | 'red' | 'redhot';
const TINTS: Record<Tint, { fill: string; glow: string; blur: number }> = {
  hot: { fill: '#fff4e4', glow: 'rgba(255, 178, 100, .95)', blur: 8 },
  warm: { fill: '#f7b577', glow: 'rgba(240, 140, 60, .45)', blur: 3 },
  ember: { fill: '#c27238', glow: 'rgba(0, 0, 0, 0)', blur: 0 },
  faint: { fill: '#d99458', glow: 'rgba(0, 0, 0, 0)', blur: 0 },
  red: { fill: '#e8705c', glow: 'rgba(255, 70, 50, .5)', blur: 3 },
  redhot: { fill: '#ffd2c4', glow: 'rgba(255, 70, 50, .95)', blur: 8 },
};

interface Drop { head: number; v: number; len: number; key: boolean }
interface Column { x: number; near: boolean; size: number; rows: number; lh: number; a: number; bits: number[]; drops: Drop[]; rest: number; w: Float32Array }

const FPS = 30;

function rng(seed: number) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(s ^ (s >>> 15), 2246822507) + 0x9e3779b9) >>> 0; return s / 4294967296; };
}
const smooth = (a: number, b: number, x: number) => {
  const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

export function createFlow(still: HTMLCanvasElement, live: HTMLCanvasElement, reduced: boolean): Flow | null {
  let sctx: CanvasRenderingContext2D | null = null;
  let lctx: CanvasRenderingContext2D | null = null;
  try {
    sctx = still.getContext('2d');
    lctx = live.getContext('2d');
  } catch {
    return null;
  }
  if (!sctx || !lctx) return null;
  const S = sctx, L = lctx;

  const rnd = rng(1129848);
  const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
  const font = getComputedStyle(live).fontFamily || 'monospace';

  const sprites = new Map<string, HTMLCanvasElement>();
  const sprite = (bit: number, tint: Tint, size: number) => {
    const id = `${bit}${tint}${size}`;
    let c = sprites.get(id);
    if (c) return c;
    const t = TINTS[tint];
    const pad = Math.ceil((t.blur + 2) * dpr);
    c = document.createElement('canvas');
    c.width = Math.ceil(size * 0.7 * dpr) + pad * 2;
    c.height = Math.ceil(size * 1.2 * dpr) + pad * 2;
    const g = c.getContext('2d');
    if (g) {
      g.font = `${size * dpr}px ${font}`;
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillStyle = t.fill;
      if (t.blur) { g.shadowColor = t.glow; g.shadowBlur = t.blur * dpr; g.fillText(String(bit), c.width / 2, c.height / 2); g.shadowBlur = 0; }
      g.fillText(String(bit), c.width / 2, c.height / 2);
    }
    sprites.set(id, c);
    return c;
  };
  const stamp = (ctx: CanvasRenderingContext2D, bit: number, tint: Tint, size: number, x: number, y: number, a: number) => {
    if (a <= 0.012) return;
    const c = sprite(bit, tint, size);
    ctx.globalAlpha = Math.min(1, a);
    ctx.drawImage(c, Math.round(x * dpr - c.width / 2), Math.round(y * dpr - c.height / 2));
  };

  let W = 0, H = 0;
  let cols: Column[] = [];
  let nearCols: Column[] = [];
  let quiet: Quiet[] = [];
  let speed = 1, target = 1;
  /** typing: the rain runs quicker until this time */
  let surgeUntil = 0;
  let stallUntil = 0, redUntil = 0;
  let now = 0, raf = 0, last = 0, drawn = 0, flipAt = 0, pendingDt = 0;
  let residueCol = 0;
  const RESIDUE_COLS_PER_FRAME = 14;
  const dirtyCells: Array<[Column, number]> = [];

  /** How much of the rain a point of the sheet carries: all of it everywhere, about a fifth over the word and the
   *  form in the middle, a fifth behind the verse in the lower right and a quarter behind the equations, fading in at
   *  the top and out at the foot. Worked out once per cell when the sheet is laid out. */
  const weight = (x: number, y: number) => {
    const dx = (x - W / 2) / Math.max(300, W * 0.27), dy = (y - H * 0.47) / (H * 0.24);
    const middle = Math.exp(-(dx * dx + dy * dy) * 1.1);
    const vf = Math.min(13, Math.max(10, W * 0.0054)); // the verse's type size (SalieriLogin.css .sl-verse)
    const verse = smooth(W - 90 - vf * 66, W - 50 - vf * 60, x) * smooth(H - 70 - vf * 7.4, H - 44 - vf * 7, y);
    let still = 1;
    for (const q of quiet) {
      const inX = smooth(q.x - 14, q.x + 4, x) * (1 - smooth(q.x + q.w - 4, q.x + q.w + 14, x));
      const inY = smooth(q.y - 14, q.y + 4, y) * (1 - smooth(q.y + q.h - 4, q.y + q.h + 14, y));
      still *= 1 - 0.75 * inX * inY;
    }
    return (1 - 0.8 * middle) * (1 - 0.8 * verse) * still * smooth(0, 0.05, y / H) * (1 - smooth(0.9, 1, y / H));
  };

  const drop = (c: Column, head: number, key = false): Drop => ({
    head, key,
    v: key ? 52 : (c.near ? 5 : 3) + rnd() * (c.near ? 5 : 3),
    len: key ? 14 : 10 + Math.floor(rnd() * (c.near ? 22 : 16)),
  });

  const layout = (w: number, h: number, q: Quiet[] = []) => {
    W = w; H = h; quiet = q;
    for (const c of [still, live]) {
      c.width = Math.max(1, Math.round(w * dpr));
      c.height = Math.max(1, Math.round(h * dpr));
    }
    cols = [];
    /* near and far columns interleaved across the sheet, the far ones a step smaller */
    for (let x = 9; x < w - 6;) {
      const near = rnd() < 0.4;
      const size = near ? 10.5 : 8;
      const lh = size * 1.36;
      const rows = Math.ceil(h / lh) + 1;
      const col: Column = {
        x, near, size, lh, rows,
        a: near ? 0.48 : 0.24,
        bits: Array.from({ length: rows }, () => (rnd() < 0.5 ? 0 : 1)),
        drops: [], rest: rnd() * 6,
        w: new Float32Array(rows),
      };
      for (let r = 0; r < rows; r++) col.w[r] = weight(x, (r + 0.5) * lh);
      /* already raining when the sheet comes up */
      const n = rnd() < 0.7 ? 1 : 2;
      for (let i = 0; i < n; i++) col.drops.push(drop(col, rnd() * rows * 1.2));
      cols.push(col);
      x += size * (near ? 2.7 : 2.5) + rnd() * 10;
    }
    nearCols = cols.filter((c) => c.near);
    S.setTransform(1, 0, 0, 1, 0, 0);
    S.clearRect(0, 0, still.width, still.height);
    residueCol = 0;
    dirtyCells.length = 0;
    draw();
  };

  const advance = (dt: number) => {
    const goal = Math.max(target, now < surgeUntil ? 2.3 : 1);
    speed += (goal - speed) * Math.min(1, dt * (goal > speed ? 5 : 1.6));
    const k = now < stallUntil ? 0 : speed;
    for (const c of cols) {
      let writeIdx = 0;
      let nonKeyCount = 0;
      for (let i = 0; i < c.drops.length; i++) {
        const d = c.drops[i];
        d.head += d.v * dt * (d.key ? 1 : k);
        if (d.head - d.len < c.rows + 2) {
          c.drops[writeIdx++] = d;
          if (!d.key) nonKeyCount++;
        }
      }
      c.drops.length = writeIdx;
      c.rest -= dt * k;
      if (c.rest <= 0 && nonKeyCount < 2) {
        c.drops.push(drop(c, -rnd() * 4));
        c.rest = (c.near ? 1.5 : 2.5) + rnd() * 7;
      }
      /* bits under the light flip as it passes */
      for (const d of c.drops) {
        if (rnd() < dt * (d.key ? 14 : 5)) {
          const r = Math.floor(d.head - rnd() * d.len);
          if (r >= 0 && r < c.rows) c.bits[r] ^= 1;
        }
      }
    }
    if (now > flipAt && cols.length) {
      /* the residue changes now and then, a few bits at a time */
      flipAt = now + 700;
      for (let i = 0; i < 6; i++) {
        const colIdx = Math.floor(rnd() * cols.length);
        const c = cols[colIdx];
        const r = Math.floor(rnd() * c.rows);
        c.bits[r] ^= 1;
        if (colIdx < residueCol) dirtyCells.push([c, r]);
      }
    }
  };

  const draw = () => {
    if (!W) return;
    const red = now < redUntil;
    if (residueCol < cols.length) {
      S.setTransform(1, 0, 0, 1, 0, 0);
      const end = reduced ? cols.length : Math.min(cols.length, residueCol + RESIDUE_COLS_PER_FRAME);
      for (; residueCol < end; residueCol++) {
        const c = cols[residueCol];
        for (let r = 0; r < c.rows; r++) {
          const y = (r + 0.5) * c.lh;
          stamp(S, c.bits[r], 'faint', c.size, c.x, y, 0.06 * c.a * c.w[r]);
        }
      }
      S.globalAlpha = 1;
    }
    if (dirtyCells.length) {
      S.setTransform(1, 0, 0, 1, 0, 0);
      for (const [c, r] of dirtyCells) {
        const y = (r + 0.5) * c.lh;
        const sp = sprite(c.bits[r], 'faint', c.size);
        const sx = Math.round(c.x * dpr - sp.width / 2);
        const sy = Math.round(y * dpr - sp.height / 2);
        S.clearRect(sx, sy, sp.width, sp.height);
        stamp(S, c.bits[r], 'faint', c.size, c.x, y, 0.06 * c.a * c.w[r]);
      }
      S.globalAlpha = 1;
      dirtyCells.length = 0;
    }
    L.setTransform(1, 0, 0, 1, 0, 0);
    L.clearRect(0, 0, live.width, live.height);
    for (const c of cols) {
      for (const d of c.drops) {
        const top = Math.max(0, Math.floor(d.head - d.len));
        const bottom = Math.min(c.rows - 1, Math.floor(d.head));
        for (let r = bottom; r >= top; r--) {
          const y = (r + 0.5) * c.lh;
          const wgt = c.w[r];
          if (wgt <= 0.01) continue;
          const behind = (d.head - r) / d.len;
          const head = r === bottom;
          const tint: Tint = red ? (head ? 'redhot' : 'red') : head || d.key ? (head ? 'hot' : 'warm') : behind < 0.35 ? 'warm' : 'ember';
          const a = (head ? 1 : Math.pow(1 - behind, 1.7)) * c.a * wgt * (d.key ? 1.15 : 1);
          stamp(L, c.bits[r], tint, c.size, c.x, y, a);
        }
      }
    }
    L.globalAlpha = 1;
  };

  const frame = (t: number) => {
    raf = requestAnimationFrame(frame);
    if (!last) { last = drawn = t; return; }
    const dt = Math.min(0.1, (t - last) / 1000);
    last = t;
    if (document.hidden) return;
    pendingDt += dt;
    if (t - drawn < 1000 / FPS - 2) return;
    drawn = t;
    const stepDt = Math.min(0.1, pendingDt);
    pendingDt = 0;
    now += stepDt * 1000;
    advance(stepDt);
    draw();
  };
  if (!reduced && typeof requestAnimationFrame === 'function') raf = requestAnimationFrame(frame);

  return {
    layout,
    busy: (on) => { target = on ? 3.4 : 1; },
    key: () => {
      if (reduced || !nearCols.length) return;
      const c = nearCols[Math.floor(rnd() * nearCols.length)];
      c.drops.push(drop(c, -1, true));
      surgeUntil = now + 650;
    },
    jam: () => {
      if (reduced) return;
      stallUntil = now + 420;
      redUntil = now + 640;
    },
    dispose: () => { if (raf) cancelAnimationFrame(raf); raf = 0; },
  };
}
