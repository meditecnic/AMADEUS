import { pointAt, type Net, type Trace } from './betaNet';

/**
 * The data on the β screen (BetaScope.tsx), drawn on two canvases at up to 30 frames a second.
 *
 * - The deep field: faint rows of ones and zeros far behind the glass, each drifting in towards the form from its side,
 *   a few bits flipping as they go and now and then one caught bright, as if read.
 * - The flow: packets of bits running along the buses' traces into the form; each is hot at its head and cools along
 *   its tail, and as it reaches the field it is taken in at the via with a small flare.
 *
 * The terminal drives it: a key sends one fast packet in, checking speeds every bus up, a refusal stalls the buses and
 * turns their bits red for a moment. Reduced motion draws one still frame and nothing moves. Without a 2-D context
 * (tests) there is no engine and the screen keeps its drawing.
 */

export interface Flow {
  layout: (net: Net) => void;
  busy: (on: boolean) => void;
  key: () => void;
  jam: () => void;
  dispose: () => void;
}

type Tint = 'hot' | 'warm' | 'ember' | 'deep' | 'red';
const TINTS: Record<Tint, { fill: string; glow: string; blur: number }> = {
  hot: { fill: '#fff3e2', glow: 'rgba(255, 176, 96, .95)', blur: 7 },
  warm: { fill: '#f6b071', glow: 'rgba(240, 140, 60, .55)', blur: 4 },
  ember: { fill: '#b86a34', glow: 'rgba(0, 0, 0, 0)', blur: 0 },
  deep: { fill: '#e8a26a', glow: 'rgba(0, 0, 0, 0)', blur: 0 },
  red: { fill: '#ff8a76', glow: 'rgba(255, 70, 50, .9)', blur: 6 },
};

interface Packet { s: number; bits: number[]; v: number; key: boolean }
interface Lane { trace: Trace; len: number; v: number; packets: Packet[]; gap: number }
/** A row of the deep field: words of bits with gaps between them (-1), at one of two depths. */
interface Row { y: number; dir: 1 | -1; v: number; a: number; size: number; bits: number[]; off: number; strip: HTMLCanvasElement | null; dirty: boolean }
interface Spark { row: number; col: number; t: number }
interface Flare { x: number; y: number; t: number; k: number }

const FPS = 30;
const PITCH_K = 1.28;
const DEEP_GAP = 21;

function rng(seed: number) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(s ^ (s >>> 15), 2246822507) + 0x9e3779b9) >>> 0; return s / 4294967296; };
}

export function createFlow(deep: HTMLCanvasElement, flow: HTMLCanvasElement, still: boolean): Flow | null {
  let dctx: CanvasRenderingContext2D | null = null;
  let fctx: CanvasRenderingContext2D | null = null;
  try {
    dctx = deep.getContext('2d');
    fctx = flow.getContext('2d');
  } catch {
    return null;
  }
  if (!dctx || !fctx) return null;
  const D = dctx, F = fctx;

  const rnd = rng(1129848);
  const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
  const font = getComputedStyle(flow).fontFamily || 'monospace';
  const FS = 10.5; /* bits on the buses, css px */
  const DS = 9.5; /* bits in the deep field (the far rows a little smaller, the near ones larger) */

  /* Each bit is drawn once per tint, glow and all, then stamped. */
  const sprites = new Map<string, HTMLCanvasElement>();
  const sprite = (bit: number, tint: Tint, size: number) => {
    const id = `${bit}${tint}${size}`;
    let c = sprites.get(id);
    if (c) return c;
    const t = TINTS[tint];
    const pad = Math.ceil((t.blur + 2) * dpr);
    c = document.createElement('canvas');
    c.width = Math.ceil(size * 0.72 * dpr) + pad * 2;
    c.height = Math.ceil(size * 1.2 * dpr) + pad * 2;
    const g = c.getContext('2d');
    if (g) {
      g.font = `${size * dpr}px ${font}`;
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillStyle = t.fill;
      if (t.blur) { g.shadowColor = t.glow; g.shadowBlur = t.blur * dpr; }
      g.fillText(String(bit), c.width / 2, c.height / 2);
      if (t.blur) { g.shadowBlur = 0; g.fillText(String(bit), c.width / 2, c.height / 2); }
    }
    sprites.set(id, c);
    return c;
  };
  const stamp = (ctx: CanvasRenderingContext2D, bit: number, tint: Tint, size: number, x: number, y: number, a: number) => {
    if (a <= 0.01) return;
    const c = sprite(bit, tint, size);
    ctx.globalAlpha = Math.min(1, a);
    ctx.drawImage(c, x * dpr - c.width / 2, y * dpr - c.height / 2);
  };

  let net: Net | null = null;
  let lanes: Lane[] = [];
  let rows: Row[] = [];
  const sparks: Spark[] = [];
  const flares: Flare[] = [];
  let speed = 1;
  let target = 1;
  let stallUntil = 0;
  let redUntil = 0;
  let now = 0;
  let raf = 0;
  let last = 0;
  let drawn = 0;
  let flipAt = 0;
  let frames = 0;

  const pitch = FS * PITCH_K;
  const bits = (n: number) => Array.from({ length: n }, () => (rnd() < 0.5 ? 0 : 1));
  const packet = (s: number, v: number, key = false): Packet => ({ s, v, key, bits: bits(key ? 5 : 3 + Math.floor(rnd() * 11)) });

  const strip = (r: Row) => {
    if (!net) return;
    const cw = r.size * 0.86;
    const n = r.bits.length;
    let c = r.strip;
    if (!c) { c = document.createElement('canvas'); r.strip = c; }
    c.width = Math.ceil(n * cw * dpr);
    c.height = Math.ceil(r.size * 1.6 * dpr);
    const g = c.getContext('2d');
    if (!g) return;
    g.clearRect(0, 0, c.width, c.height);
    for (let i = 0; i < n; i++) {
      if (r.bits[i] < 0) continue;
      const sp = sprite(r.bits[i], 'deep', r.size);
      g.drawImage(sp, (i + 0.5) * cw * dpr - sp.width / 2, c.height / 2 - sp.height / 2);
    }
    r.dirty = false;
  };

  const layout = (n: Net) => {
    net = n;
    for (const c of [deep, flow]) {
      c.width = Math.max(1, Math.round(n.w * dpr));
      c.height = Math.max(1, Math.round(n.h * dpr));
    }
    /* the buses: each trace at its own calm pace, already carrying data when the screen comes on */
    lanes = n.traces.map((trace) => {
      const len = trace.at[trace.at.length - 1];
      const lane: Lane = { trace, len, v: 30 + rnd() * 34, packets: [], gap: 0 };
      let s = len - rnd() * 60;
      while (s > 0) {
        const p = packet(s, lane.v);
        lane.packets.push(p);
        s -= p.bits.length * pitch + 50 + rnd() * 190;
      }
      lane.gap = 50 + rnd() * 190;
      return lane;
    });
    /* the deep field: rows across the whole screen, each half drifting in towards the middle; the far rows smaller,
       dimmer and slower than the near ones, every row broken into words */
    rows = [];
    for (let y = DEEP_GAP * 0.6; y < n.h; y += DEEP_GAP) {
      for (const dir of [1, -1] as const) {
        const near = rnd() < 0.34;
        const size = near ? DS + 1.5 : DS - 1;
        const cols = Math.ceil(n.w / 2 / (size * 0.86)) + 8;
        const words: number[] = [];
        while (words.length < cols) {
          const run = 5 + Math.floor(rnd() * 22);
          for (let i = 0; i < run; i++) words.push(rnd() < 0.5 ? 0 : 1);
          const gap = 2 + Math.floor(rnd() * (near ? 16 : 9));
          for (let i = 0; i < gap; i++) words.push(-1);
        }
        rows.push({
          y: y + (near ? 0 : DEEP_GAP * 0.5), dir, size, bits: words, off: rnd() * cols * size, strip: null, dirty: true,
          v: near ? 11 + rnd() * 12 : 4 + rnd() * 7,
          a: near ? 0.08 + rnd() * 0.07 : 0.04 + rnd() * 0.05,
        });
      }
    }
    rows.forEach(strip);
    draw();
  };

  const advance = (dt: number) => {
    if (!net) return;
    speed += (target - speed) * Math.min(1, dt * 4);
    const k = now < stallUntil ? 0 : speed;
    for (const lane of lanes) {
      for (const p of lane.packets) {
        const before = p.s;
        p.s += (p.key ? p.v : lane.v * k) * dt;
        if (before < lane.len && p.s >= lane.len) {
          const [x, y] = lane.trace.pts[lane.trace.pts.length - 1];
          flares.push({ x, y, t: now, k: p.key ? 1 : 0.45 });
        }
        if (!p.key && rnd() < dt * 0.8) p.bits[Math.floor(rnd() * p.bits.length)] ^= 1;
      }
      lane.packets = lane.packets.filter((p) => p.s - (p.bits.length - 1) * pitch < lane.len);
      const tail = lane.packets.reduce((m, p) => (p.key ? m : Math.min(m, p.s - (p.bits.length - 1) * pitch)), Infinity);
      if (tail > lane.gap) {
        lane.packets.push(packet(0, lane.v));
        lane.gap = 50 + rnd() * 190;
      }
    }
    for (const r of rows) r.off += r.v * dt * (0.6 + 0.4 * k);
    /* a few deep bits flip; now and then one is read */
    if (now > flipAt && rows.length) {
      flipAt = now + 90;
      const r = rows[Math.floor(rnd() * rows.length)];
      for (let i = 0; i < 3; i++) {
        const j = Math.floor(rnd() * r.bits.length);
        if (r.bits[j] >= 0) r.bits[j] ^= 1;
      }
      r.dirty = true;
    }
    if (rnd() < dt * 3.2 && rows.length) sparks.push({ row: Math.floor(rnd() * rows.length), col: Math.floor(rnd() * 400), t: now });
    while (sparks.length && now - sparks[0].t > 900) sparks.shift();
    while (flares.length && now - flares[0].t > 520) flares.shift();
  };

  const draw = () => {
    if (!net) return;
    const { w, h } = net;
    const red = now < redUntil;

    /* deep field */
    D.setTransform(1, 0, 0, 1, 0, 0);
    D.clearRect(0, 0, deep.width, deep.height);
    const mid = (w / 2) * dpr;
    for (const r of rows) {
      if (r.dirty) strip(r);
      const c = r.strip;
      if (!c || !c.width) continue;
      const span = c.width;
      /* the left half drifts right, the right half left; each is a strip repeated across its half */
      const o = (((r.off * dpr) % span) + span) % span;
      D.save();
      D.beginPath();
      if (r.dir > 0) D.rect(0, 0, mid, deep.height); else D.rect(mid, 0, deep.width - mid, deep.height);
      D.clip();
      D.globalAlpha = r.a;
      const y = r.y * dpr - c.height / 2;
      const end = r.dir > 0 ? mid : deep.width;
      for (let x = r.dir > 0 ? o - span : mid - o; x < end; x += span) D.drawImage(c, x, y);
      D.restore();
    }
    for (const sp of sparks) {
      const r = rows[sp.row];
      if (!r?.strip) continue;
      const spanC = r.strip.width / dpr;
      const oC = ((r.off % spanC) + spanC) % spanC;
      const col = sp.col % r.bits.length;
      if (r.bits[col] < 0) continue;
      const cw = r.size * 0.86;
      let x = r.dir > 0 ? oC - spanC + (col + 0.5) * cw : w / 2 - oC + (col + 0.5) * cw;
      if (r.dir > 0 && x < 0) x += spanC;
      if (r.dir > 0 ? x > w / 2 : x < w / 2) continue;
      const a = Math.sin(Math.PI * Math.min(1, (now - sp.t) / 900)) * 0.7;
      stamp(D, r.bits[col], 'hot', r.size, x, r.y, a);
    }
    D.globalAlpha = 1;

    /* the buses: the glass keeps a little of each frame (phosphor persistence), so moving bits leave a short glow
       behind them and the fast ones streak; a still frame starts clean */
    F.setTransform(1, 0, 0, 1, 0, 0);
    if (still || ++frames % 90 === 0) {
      F.clearRect(0, 0, flow.width, flow.height);
    } else {
      F.globalCompositeOperation = 'destination-out';
      F.globalAlpha = 1;
      F.fillStyle = 'rgba(0, 0, 0, .66)';
      F.fillRect(0, 0, flow.width, flow.height);
      F.globalCompositeOperation = 'source-over';
    }
    for (const lane of lanes) {
      for (const p of lane.packets) {
        const n = p.bits.length;
        for (let i = n - 1; i >= 0; i--) {
          const s = p.s - i * pitch;
          if (s < -pitch || s > lane.len) continue;
          const [x, y] = pointAt(lane.trace, s);
          if (x < -10 || x > w + 10 || y < -10 || y > h + 10) continue;
          /* hot at the head, cooling along the tail; taken in over the last stretch before the via */
          const heat = i / Math.max(1, n - 1);
          const intake = Math.min(1, (lane.len - s) / 26);
          const enter = Math.min(1, (s + pitch) / 40);
          const tint: Tint = red ? 'red' : p.key || i === 0 ? 'hot' : heat < 0.45 ? 'warm' : 'ember';
          const a = (p.key ? 1 : 0.92 * Math.pow(1 - heat * 0.78, 1.4)) * intake * enter;
          stamp(F, p.bits[i], tint, FS, x, y, a);
        }
      }
    }
    for (const fl of flares) {
      const age = (now - fl.t) / 520;
      const a = (1 - age) * fl.k;
      if (a <= 0) continue;
      const r = (6 + 10 * age) * dpr;
      const g = F.createRadialGradient(fl.x * dpr, fl.y * dpr, 0, fl.x * dpr, fl.y * dpr, r);
      g.addColorStop(0, red ? `rgba(255, 120, 100, ${a})` : `rgba(255, 236, 200, ${a})`);
      g.addColorStop(0.35, red ? `rgba(255, 70, 50, ${a * 0.5})` : `rgba(255, 160, 80, ${a * 0.5})`);
      g.addColorStop(1, 'rgba(255, 140, 60, 0)');
      F.globalAlpha = 1;
      F.fillStyle = g;
      F.fillRect(fl.x * dpr - r, fl.y * dpr - r, r * 2, r * 2);
    }
    F.globalAlpha = 1;
  };

  const frame = (t: number) => {
    raf = requestAnimationFrame(frame);
    if (!last) { last = drawn = t; return; }
    const dt = Math.min(0.1, (t - last) / 1000);
    last = t;
    if (document.hidden) return;
    now += dt * 1000;
    advance(dt);
    if (t - drawn < 1000 / FPS - 2) return;
    drawn = t;
    draw();
  };

  if (!still && typeof requestAnimationFrame === 'function') raf = requestAnimationFrame(frame);

  return {
    layout,
    busy: (on) => { target = on ? 4.6 : 1; },
    key: () => {
      if (still || !lanes.length) return;
      const lane = lanes[Math.floor(rnd() * lanes.length)];
      lane.packets.push(packet(lane.len * (0.45 + rnd() * 0.2), 520 + rnd() * 160, true));
    },
    jam: () => {
      if (still) return;
      stallUntil = now + 420;
      redUntil = now + 560;
      for (const p of lanes.flatMap((l) => l.packets)) p.s -= pitch * 1.5;
    },
    dispose: () => { if (raf) cancelAnimationFrame(raf); raf = 0; },
  };
}
