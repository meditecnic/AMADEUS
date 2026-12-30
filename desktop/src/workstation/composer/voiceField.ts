/*
 * Speaking a line, painted (design session 12-09, second pass after U rated the first 60/100 against the reference).
 * One canvas over the whole field: the sound heaps up into a mound on a measured floor, and every word she hears is
 * carried off the mound's peak as one ribbon of motes that arcs up to the line and fans out onto the word's own
 * strokes, so the line is visibly made of what was said. The word comes up out of a blur as the motes reach it.
 *
 * - SG, chalk on slate, with a speck of the red pencil in it: the mound is chalk symbols, heavier toward the core (· : ~ = + × ÷ √ ∫ Δ ∑ #), boiling as
 *   the voice moves, on a ruled axis with ticks; a word is written left to right, as a hand would.
 * - β, phosphor: the mound is a dot matrix that runs hot at the core, on a dotted trace; a word is scanned in line by
 *   line, as a raster would.
 *
 * The mound's height follows the microphone's loudness, its outline the voice's spectrum, and its peak drifts with
 * the pitch; each word it gives away dips it for a moment. Ending a line slumps the mound into the floor, which takes
 * its light and runs it toward the send key; dropping the line scatters the motes. Under reduced motion nothing
 * travels: the mound stands still and words appear in place.
 */

export type FieldKind = 'chalk' | 'phosphor';

export interface VoiceField {
  /** Carries a word off the mound onto `el`: `is-arriving` when the first motes reach it, `is-landed` when most have. */
  land(el: HTMLElement): void;
  /** The line is done: slump the mound, light the floor toward the send key; `done` runs when it has gone. */
  settle(done: () => void): void;
  /** The line is dropped: the motes scatter and the mound falls. */
  scatter(done: () => void): void;
  stop(): void;
}

interface Path { x0: number; y0: number; c1x: number; c1y: number; c2x: number; c2y: number; x3: number; y3: number }

interface Mote {
  path: Path; dx: number; dy: number; jx: number; jy: number; spread: number;
  at: number; dur: number; word: Word; trail: number[];
  arrivedAt: number;
  x: number; y: number; vx: number; vy: number; free: boolean; fadeFrom: number;
}

interface Word { el: HTMLElement; total: number; arrived: number; arriving: boolean; landed: boolean; landedAt: number }

const CHALK_RAMP = ['·', ':', '~', '=', '+', '×', '÷', '√', '∫', 'Δ', '∑', '#'];
const BANDS = 24;
const easeInOut = (u: number) => (u < 0.5 ? 4 * u * u * u : 1 - (-2 * u + 2) ** 3 / 2);
const easeIn = (u: number) => u * u;
const smooth = (a: number, b: number, u: number) => { const k = Math.min(1, Math.max(0, (u - a) / (b - a))); return k * k * (3 - 2 * k); };
const hash = (a: number, b: number) => {
  const s = Math.sin(a * 127.1 + b * 311.7) * 43758.5453;
  return s - Math.floor(s);
};
const bez = (p: Path, u: number): [number, number] => {
  const v = 1 - u;
  return [
    v * v * v * p.x0 + 3 * v * v * u * p.c1x + 3 * v * u * u * p.c2x + u * u * u * p.x3,
    v * v * v * p.y0 + 3 * v * v * u * p.c1y + 3 * v * u * u * p.c2y + u * u * u * p.y3,
  ];
};

export function createVoiceField(canvas: HTMLCanvasElement, kind: FieldKind, analyser: AnalyserNode | null, reduced: boolean): VoiceField | null {
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  const chalk = kind === 'chalk';
  const glow = document.createElement('canvas');
  const g = glow.getContext('2d');
  const mono = getComputedStyle(document.documentElement).getPropertyValue('--font-mono').trim() || 'ui-monospace, monospace';

  // ---- geometry ----
  let W = 0;
  let H = 0;
  let dpr = 1;
  const cellW = chalk ? 7 : 5;
  const cellH = chalk ? 9 : 5;
  const pad = 14;
  let cols = 0;
  let floorY = 0;
  let maxRows = 0;
  // glyph atlas (chalk): one row in white, one in the red pencil, per ramp symbol
  const atlas = document.createElement('canvas');
  let glyph = 0;
  const resize = () => {
    const r = canvas.getBoundingClientRect();
    dpr = Math.min(2, window.devicePixelRatio || 1);
    W = r.width; H = r.height;
    canvas.width = Math.max(1, Math.round(W * dpr)); canvas.height = Math.max(1, Math.round(H * dpr));
    glow.width = Math.max(1, Math.round(W * dpr / 2)); glow.height = Math.max(1, Math.round(H * dpr / 2));
    cols = Math.min(511, Math.max(8, Math.floor((W - pad * 2) / cellW)));
    floorY = H - 8;
    // Up to the line's underside: the peak may reach toward the words but never over them.
    maxRows = Math.max(3, Math.floor((floorY - 44) / cellH));
    if (chalk) {
      glyph = Math.round(cellH * dpr);
      atlas.width = glyph * CHALK_RAMP.length; atlas.height = glyph * 2;
      const a = atlas.getContext('2d');
      if (a) {
        a.clearRect(0, 0, atlas.width, atlas.height);
        a.font = `${Math.round(9.5 * dpr)}px ${mono}`;
        a.textAlign = 'center'; a.textBaseline = 'middle';
        CHALK_RAMP.forEach((ch, i) => {
          a.fillStyle = 'rgb(232,236,228)'; a.fillText(ch, i * glyph + glyph / 2, glyph / 2);
          a.fillStyle = 'rgb(216,52,59)'; a.fillText(ch, i * glyph + glyph / 2, glyph * 1.5);
        });
      }
    }
  };
  resize();
  const watch = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { resize(); if (reduced) paint(performance.now()); }) : null;
  watch?.observe(canvas);

  // ---- hearing ----
  const time = analyser ? new Uint8Array(analyser.fftSize) : null;
  const freq = analyser ? new Uint8Array(analyser.frequencyBinCount) : null;
  const bands = new Float32Array(BANDS);
  let level = 0;
  let pitch = 0.5; // the spectrum's centre of mass, 0..1, smoothed: where the peak stands
  let dip = 0;
  const hear = (t: number) => {
    let target: number;
    if (analyser && time && freq) {
      analyser.getByteTimeDomainData(time);
      let sum = 0;
      for (let i = 0; i < time.length; i += 1) { const v = (time[i] - 128) / 128; sum += v * v; }
      const rms = Math.sqrt(sum / time.length);
      target = Math.min(1, Math.max(0, (rms - 0.008) * 8));
      analyser.getByteFrequencyData(freq);
      const nyq = (analyser.context.sampleRate || 48000) / 2;
      for (let b = 0; b < BANDS; b += 1) {
        const lo = 110 * (6200 / 110) ** (b / BANDS);
        const hi = 110 * (6200 / 110) ** ((b + 1) / BANDS);
        const i0 = Math.floor((lo / nyq) * freq.length);
        const i1 = Math.max(i0 + 1, Math.ceil((hi / nyq) * freq.length));
        let m = 0;
        for (let i = i0; i < i1 && i < freq.length; i += 1) m = Math.max(m, freq[i]);
        bands[b] += ((m / 255) - bands[b]) * 0.35;
      }
    } else {
      // No microphone (refused, or a browser without one): the mound breathes on its own.
      target = 0.42 + 0.2 * Math.sin(t / 470) + 0.14 * Math.sin(t / 190 + 1.3);
      for (let b = 0; b < BANDS; b += 1) bands[b] = 0.5 + 0.35 * Math.sin(t / 300 + b * 0.7);
    }
    let mass = 0;
    let at = 0;
    for (let b = 0; b < BANDS; b += 1) { mass += bands[b]; at += bands[b] * b; }
    if (mass > 0.4) pitch += ((at / mass / (BANDS - 1)) - pitch) * 0.06;
    level += (target - level) * (target > level ? 0.4 : 0.08);
    dip *= 0.92;
  };

  // ---- the mound ----
  const heights = new Float32Array(512);
  const jag = new Float32Array(512);
  let drain = 1; // 1 while hearing; falls to 0 as the line settles
  let peakX = 0;
  let peakH = 0;
  const shape = (t: number) => {
    const sigma = (chalk ? 0.15 : 0.14) * W;
    const cx = W / 2 + (pitch - 0.42) * 0.5 * W;
    const span = W / 2 - pad;
    const amp = Math.max(0.06, Math.min(1, level - dip)) * drain;
    const bucket = Math.floor(t / 70);
    peakH = -1;
    for (let c = 0; c < cols; c += 1) {
      const x = pad + c * cellW + cellW / 2;
      const u = Math.min(1, Math.abs(x - W / 2) / span);
      const env = Math.exp(-(((x - cx) / sigma) ** 2)) * 0.88 + Math.exp(-(((x - cx) / (sigma * 2.4)) ** 2)) * 0.12;
      const band = bands[Math.min(BANDS - 1, Math.floor(u * BANDS))];
      // Every column keeps its own ragged edge, re-rolled a dozen times a second and eased toward.
      jag[c] += (hash(bucket, c) - jag[c]) * 0.32;
      heights[c] = maxRows * amp * env * (0.55 + 0.5 * band) * (0.7 + 0.6 * jag[c]);
      if (heights[c] > peakH) { peakH = heights[c]; peakX = x; }
    }
  };

  const drawMound = (t: number) => {
    const bucket = Math.floor(t / 80);
    for (let c = 0; c < cols; c += 1) {
      const h = heights[c];
      if (h < 0.15) continue;
      const x = pad + c * cellW;
      const rows = Math.ceil(h);
      for (let k = 0; k < rows; k += 1) {
        const top = k === rows - 1;
        const part = top ? h - k : 1;
        // Heavier toward the core of the heap: low in the column and where the column stands tall.
        const depth = 1 - k / Math.max(1, h);
        const tall = Math.min(1, h / (maxRows * 0.7));
        const density = Math.max(0, Math.min(1, depth ** 0.8 * (0.35 + 0.65 * tall))) * part;
        if (density < 0.05) continue;
        const y = floorY - (k + 1) * cellH;
        const n = hash(bucket + c * 0.37, k * 13 + c);
        if (chalk) {
          const idx = Math.max(0, Math.min(CHALK_RAMP.length - 1, Math.round(density * (CHALK_RAMP.length - 1) + (n - 0.5) * 3)));
          const red = !top && n > 0.965;
          ctx.globalAlpha = 0.2 + 0.8 * density;
          ctx.drawImage(atlas, idx * glyph, red ? glyph : 0, glyph, glyph, x, y, cellH, cellH);
        } else {
          const lit = density * (0.82 + 0.36 * n);
          const r = 0.5 + 1.25 * Math.min(1, lit);
          ctx.globalAlpha = Math.min(1, 0.2 + 0.8 * lit);
          ctx.fillStyle = lit > 0.92 ? 'rgb(255,238,212)' : lit > 0.6 ? 'rgb(255,192,122)' : 'rgb(255,150,78)';
          ctx.beginPath(); ctx.arc(x + cellW / 2, y + cellH / 2, r, 0, Math.PI * 2); ctx.fill();
        }
      }
    }
    ctx.globalAlpha = 1;
  };

  // ---- the floor ----
  let sweep = -1; // the settling light's head along the floor, 0..1; -1 when not settling
  let floorFade = 1;
  let charge = 0; // light the floor has taken from the slumping mound
  const drawFloor = (t: number) => {
    const left = pad;
    const right = W - pad;
    const step = chalk ? 7 : 5;
    for (let x = left; x <= right; x += step) {
      const u = (x - left) / (right - left);
      const near = Math.exp(-(((x - W / 2) / (0.32 * W)) ** 2));
      let a = (0.12 + 0.34 * near * Math.min(1, level * 1.6 + 0.2) + 0.7 * charge * near) * floorFade;
      if (sweep >= 0) {
        const d = sweep - u;
        a = d < 0 ? a : d < 0.07 ? 1 * (1 - d / 0.07) + a * (d / 0.07) : a * Math.max(0, 1 - d * 2.6);
      }
      if (a < 0.02) continue;
      ctx.globalAlpha = Math.min(1, a);
      if (chalk) {
        ctx.fillStyle = 'rgb(226,232,224)';
        const major = Math.round((x - left) / step) % 10 === 0;
        ctx.fillRect(x, floorY + (major ? -2 : 0), 1, major ? 5 : 3);
        if (hash(Math.floor(t / 140), x) < 0.08 * near) ctx.fillRect(x - 2, floorY - 5, 1, 1);
      } else {
        ctx.fillStyle = a > 0.6 ? 'rgb(255,236,206)' : 'rgb(255,168,96)';
        ctx.beginPath(); ctx.arc(x, floorY + 1, 0.9, 0, Math.PI * 2); ctx.fill();
      }
    }
    if (chalk) {
      ctx.globalAlpha = 0.16 * floorFade;
      ctx.fillStyle = 'rgb(226,232,224)';
      ctx.fillRect(left, floorY + 3, right - left, 1);
    }
    if (sweep >= 0 && sweep <= 1.1) {
      // the light the floor took from the heap, running off toward the send key
      const hx = left + (right - left) * Math.min(1, sweep);
      const fade = Math.max(0, 1 - Math.max(0, sweep - 0.85) / 0.25) * floorFade;
      const run = ctx.createLinearGradient(hx - 90, 0, hx, 0);
      run.addColorStop(0, chalk ? 'rgba(236,235,231,0)' : 'rgba(255,154,74,0)');
      run.addColorStop(1, chalk ? 'rgba(246,245,240,1)' : 'rgba(255,226,190,1)');
      ctx.globalAlpha = fade;
      ctx.fillStyle = run;
      ctx.fillRect(Math.max(left, hx - 90), floorY - 0.5, Math.min(90, hx - left), 2);
      ctx.fillRect(hx - 1.5, floorY - 2, 3, 5);
    }
    ctx.globalAlpha = 1;
  };

  // ---- motes ----
  const motes: Mote[] = [];
  const words: Word[] = [];
  let scattering = false;

  const glyphPoints = (el: HTMLElement): { points: Array<[number, number]>; cx: number; cy: number } | null => {
    const box = canvas.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const text = el.textContent ?? '';
    if (!text || r.width < 1) return null;
    const w = Math.ceil(r.width) + 8;
    const h = Math.ceil(r.height) + 8;
    const off = document.createElement('canvas');
    off.width = w; off.height = h;
    const o = off.getContext('2d', { willReadFrequently: true });
    if (!o) return null;
    o.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    (o as CanvasRenderingContext2D & { letterSpacing?: string }).letterSpacing = cs.letterSpacing === 'normal' ? '0px' : cs.letterSpacing;
    o.textBaseline = 'middle';
    o.fillStyle = '#fff';
    o.fillText(text, 4, 4 + r.height / 2 + 1);
    const data = o.getImageData(0, 0, w, h).data;
    const points: Array<[number, number]> = [];
    for (let y = 0; y < h; y += 2) {
      for (let x = 0; x < w; x += 2) {
        if (data[(y * w + x) * 4 + 3] > 110) points.push([r.left - box.left - 4 + x, r.top - box.top - 4 + y]);
      }
    }
    // Enough to read the strokes, few enough that the stream stays a ribbon.
    const cap = Math.min(120, 30 + [...text].length * 22);
    if (points.length > cap) {
      for (let i = points.length - 1; i > 0; i -= 1) { const j = Math.floor(Math.random() * (i + 1)); [points[i], points[j]] = [points[j], points[i]]; }
      points.length = cap;
    }
    return { points, cx: r.left - box.left + r.width / 2, cy: r.top - box.top + r.height / 2 };
  };

  const reveal = (word: Word, now: number) => {
    if (word.landed) return;
    word.landed = true; word.landedAt = now;
    word.el.classList.add('is-arriving', 'is-landed');
  };

  const land = (el: HTMLElement) => {
    const now = performance.now();
    const word: Word = { el, total: 0, arrived: 0, arriving: false, landed: false, landedAt: 0 };
    if (reduced || scattering) { reveal(word, now); return; }
    const found = glyphPoints(el);
    if (!found || !found.points.length) { reveal(word, now); return; }
    words.push(word);
    word.total = found.points.length;
    // One arc for the whole word: up off the peak, then over and down onto the line.
    const x0 = peakX;
    const y0 = floorY - Math.max(1.5, peakH) * cellH - 2;
    const x3 = found.cx;
    const y3 = found.cy;
    const lift = Math.max(18, (y0 - y3) * 0.95);
    const path: Path = {
      x0, y0, x3, y3,
      c1x: x0 + (x3 - x0) * 0.08, c1y: y0 - lift,
      c2x: x3 + (x0 - x3) * 0.42, c2y: y3 - 14,
    };
    // SG writes left to right; β scans line by line.
    const order = found.points.map((p) => ({ p, k: chalk ? p[0] + p[1] * 0.15 : p[1] * 4 + p[0] * 0.02 }));
    order.sort((a, b) => a.k - b.k);
    const span = 380 + Math.min(420, order.length * 3);
    order.forEach(({ p }, rank) => {
      motes.push({
        path, dx: p[0] - x3, dy: p[1] - y3,
        jx: Math.random() * 2 - 1, jy: Math.random() * 2 - 1, spread: 3 + Math.random() ** 2 * 13,
        at: now + (rank / order.length) * span + Math.random() * 60,
        dur: 560 + Math.random() * 340,
        word, trail: [], arrivedAt: 0, x: x0, y: y0, vx: 0, vy: 0, free: false, fadeFrom: 0,
      });
    });
    dip = Math.min(0.4, dip + 0.1 + order.length / 1200);
  };

  const drawMotes = (now: number) => {
    const head = chalk ? 'rgb(242,241,235)' : 'rgb(255,240,214)';
    const tail = chalk ? 'rgb(206,210,208)' : 'rgb(255,170,96)';
    ctx.lineWidth = 1;
    ctx.strokeStyle = tail;
    for (let i = motes.length - 1; i >= 0; i -= 1) {
      const m = motes[i];
      if (now < m.at) continue;
      let alpha = 1;
      if (m.free) {
        m.x += m.vx; m.y += m.vy; m.vy += 0.05; m.vx *= 0.97;
        alpha = Math.max(0, 1 - (now - m.fadeFrom) / 420);
      } else {
        const u = Math.min(1, (now - m.at) / m.dur);
        const e = easeInOut(u);
        const [bx, by] = bez(m.path, e);
        // A loose ribbon: each mote drifts off the arc by its own amount mid-flight, and fans out to its stroke at the end.
        const fan = smooth(0.55, 1, e);
        const loose = Math.sin(Math.PI * e) * m.spread * (1 - fan);
        m.x = bx + m.dx * fan + m.jx * loose;
        m.y = by + m.dy * fan + m.jy * loose * 0.7;
        if (u >= 1 && !m.arrivedAt) {
          m.arrivedAt = now;
          const w = m.word;
          w.arrived += 1;
          if (!w.arriving) { w.arriving = true; w.el.classList.add('is-arriving'); }
          if (w.arrived >= w.total * 0.75) reveal(w, now);
        }
        if (m.word.landed) {
          const from = Math.max(m.arrivedAt || now, m.word.landedAt + 120);
          if (now > from) alpha = Math.max(0, 1 - (now - from) / 260);
        }
      }
      if (alpha <= 0) { motes.splice(i, 1); continue; }
      const moving = !m.arrivedAt || m.free;
      m.trail.push(m.x, m.y);
      if (m.trail.length > 6) m.trail.splice(0, 2);
      if (moving && m.trail.length >= 4) {
        for (let k = 2; k < m.trail.length; k += 2) {
          ctx.globalAlpha = 0.45 * alpha * (k / m.trail.length);
          ctx.beginPath(); ctx.moveTo(m.trail[k - 2], m.trail[k - 1]); ctx.lineTo(m.trail[k], m.trail[k + 1]); ctx.stroke();
        }
      }
      ctx.globalAlpha = alpha * (moving ? 1 : 0.7);
      ctx.fillStyle = head;
      if (chalk) {
        const s = moving ? 2.2 : 1.4;
        ctx.fillRect(m.x - s / 2, m.y - s / 2, s, s);
      } else {
        ctx.beginPath(); ctx.arc(m.x, m.y, moving ? 1.35 : 0.8, 0, Math.PI * 2); ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
    for (let i = words.length - 1; i >= 0; i -= 1) {
      const w = words[i];
      // A word whose motes were cut short still lands.
      if (!motes.some((m) => m.word === w)) { reveal(w, now); words.splice(i, 1); }
    }
  };

  // ---- frame ----
  let raf = 0;
  let ending: { kind: 'settle' | 'scatter'; at: number; done: () => void } | null = null;
  const paint = (now: number) => {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (reduced) level = 0.5;
    else if (!ending) hear(now);
    shape(reduced ? 0 : now);
    drawFloor(now);
    drawMound(now);
    drawMotes(now);
    if (g && !reduced) {
      // bloom: the scene, halved and blurred, laid back over itself
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.clearRect(0, 0, glow.width, glow.height);
      g.drawImage(canvas, 0, 0, glow.width, glow.height);
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.globalCompositeOperation = 'lighter';
      ctx.globalAlpha = chalk ? 0.2 : 0.7;
      ctx.filter = `blur(${chalk ? 3 : 4}px)`;
      ctx.drawImage(glow, 0, 0, canvas.width, canvas.height);
      ctx.restore();
    }
  };

  const SETTLE = { slump: 720, sweepFrom: 520, sweepFor: 560, fadeFrom: 1080, fadeFor: 300 };
  const frame = (now: number) => {
    if (ending) {
      const k = now - ending.at;
      if (ending.kind === 'settle') {
        // The heap sinks into the floor, the floor takes its light, and the light runs off toward the send key.
        drain = 1 - easeIn(Math.min(1, k / SETTLE.slump));
        charge = Math.min(1, k / SETTLE.slump) * (k < SETTLE.sweepFrom ? 1 : Math.max(0, 1 - (k - SETTLE.sweepFrom) / SETTLE.sweepFor));
        sweep = k < SETTLE.sweepFrom ? -1 : Math.min(1.25, (k - SETTLE.sweepFrom) / SETTLE.sweepFor);
        floorFade = k < SETTLE.fadeFrom ? 1 : Math.max(0, 1 - (k - SETTLE.fadeFrom) / SETTLE.fadeFor);
        if (k > SETTLE.fadeFrom + SETTLE.fadeFor) { const done = ending.done; ending = null; stop(); done(); return; }
      } else {
        drain = Math.max(0, 1 - k / 260);
        floorFade = Math.max(0, 1 - k / 380);
        if (k > 460) { const done = ending.done; ending = null; stop(); done(); return; }
      }
    }
    paint(now);
    raf = requestAnimationFrame(frame);
  };

  const stop = () => {
    cancelAnimationFrame(raf);
    raf = 0;
    watch?.disconnect();
  };

  if (reduced) paint(performance.now());
  else raf = requestAnimationFrame(frame);

  return {
    land,
    settle(done) {
      const now = performance.now();
      // Whatever is still on its way lands now.
      motes.forEach((m) => {
        if (m.arrivedAt || m.free) return;
        const u = Math.min(1, Math.max(0, (now - m.at) / m.dur));
        m.dur = 240; m.at = now - u * m.dur;
      });
      words.forEach((w) => reveal(w, now));
      if (reduced) { stop(); done(); return; }
      // The heap slumps from where it stands; a line ended on a breath still leaves something to sink.
      level = Math.max(level, 0.4);
      dip = 0;
      ending = { kind: 'settle', at: now, done };
    },
    scatter(done) {
      const now = performance.now();
      scattering = true;
      motes.forEach((m) => {
        m.free = true; m.fadeFrom = now;
        const a = Math.random() * Math.PI * 2;
        m.vx = Math.cos(a) * (1 + Math.random() * 2.4); m.vy = Math.sin(a) * (1 + Math.random() * 2.4) - 1;
      });
      if (reduced) { stop(); done(); return; }
      ending = { kind: 'scatter', at: now, done };
    },
    stop,
  };
}
