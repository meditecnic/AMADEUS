/*
 * The sound, heaped up under the words while she listens (design session 12-09; the idea of a heap of characters
 * driven by the voice comes from a third-party demo, the heap is ours): one column per band of the spectrum, stacked
 * from small glyphs that rise fast and settle slowly.
 *
 * - SG stacks chalk figures of the lab bench — digits and the signs of a working sheet — with the top of each column
 *   in the lab's cyan, sparks of chalk dust flying off a column that jumps.
 * - β stacks amber nixie digits that glow, the tops running white-hot.
 *
 * `settle()` lets the heap fall into one ruled line and fade, which is how listening ends.
 */

export type PileKind = 'chalk' | 'nixie';

const SG_GLYPHS = '0123456789+−×÷=∿∫√Δ·';
const BETA_GLYPHS = '0123456789';
const CELL_W = 9;
const CELL_H = 11;

function hash(n: number): number {
  const s = Math.sin(n * 91.345) * 47453.5453;
  return s - Math.floor(s);
}

interface Spark { x: number; y: number; vy: number; ch: string; life: number; age: number }

export function paintPile(canvas: HTMLCanvasElement, kind: PileKind, analyser: AnalyserNode | null, reduced: boolean) {
  const ctx = canvas.getContext('2d');
  let raf = 0;
  let w = 0;
  let h = 0;
  let dpr = 1;
  let heights = new Float32Array(0);
  const sparks: Spark[] = [];
  const bins = analyser ? new Uint8Array(analyser.frequencyBinCount) : null;
  let settling = -1;
  let last = 0;
  const glyphs = kind === 'chalk' ? SG_GLYPHS : BETA_GLYPHS;
  const font = kind === 'chalk' ? '500 10px "JetBrains Mono", ui-monospace, monospace' : '600 10px "JetBrains Mono", ui-monospace, monospace';

  const size = () => {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    if (rect.width !== w || rect.height !== h) {
      w = rect.width; h = rect.height;
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      heights = new Float32Array(Math.max(1, Math.floor(w / CELL_W)));
    }
    return true;
  };

  /** Energy for column i of n, 0…1: from the microphone, or a breathing stand-in when there is none. */
  const energy = (i: number, n: number, t: number) => {
    if (bins && analyser) {
      // Low bands are wide and loud; map columns on a log scale over the speech range.
      const lo = 2;
      const hi = Math.min(bins.length - 1, 150);
      const f = lo * Math.pow(hi / lo, i / Math.max(1, n - 1));
      const k = Math.floor(f);
      const v = (bins[k] + bins[Math.min(hi, k + 1)]) / 510;
      return Math.max(0, (v - 0.12) / 0.88);
    }
    const voice = 0.5 + 0.5 * Math.sin(t * 2.3) * Math.sin(t * 0.9 + 1);
    const shape = Math.exp(-((i / n - 0.35) ** 2) * 6) * 0.8 + 0.2;
    return Math.max(0, voice * shape * (0.55 + 0.45 * Math.sin(i * 0.7 + t * 5 + hash(i) * 6)));
  };

  const frame = (now: number) => {
    raf = 0;
    if (!ctx || !size()) { raf = requestAnimationFrame(frame); return; }
    const t = now / 1000;
    const dt = last ? Math.min(0.08, t - last) : 1 / 60;
    last = t;
    if (bins && analyser) analyser.getByteFrequencyData(bins);
    const n = heights.length;
    const fall = settling < 0 ? 0 : Math.min(1, (t - settling) / 0.55);
    // A ridge, not a wall: each band is pressed by a slow envelope and smoothed with its neighbours.
    const raw = new Float32Array(n);
    for (let i = 0; i < n; i += 1) raw[i] = energy(i, n, t);
    for (let i = 0; i < n; i += 1) {
      const e = (raw[Math.max(0, i - 1)] + 2 * raw[i] + raw[Math.min(n - 1, i + 1)]) / 4;
      const ridge = 0.35 + 0.65 * Math.pow(Math.sin(Math.PI * Math.min(1, (i + 0.5) / n)), 0.8) * (0.75 + 0.25 * Math.sin(i * 0.31 + t * 0.7));
      const target = settling < 0 ? Math.pow(Math.min(1, e * ridge), 1.9) * (h - 6) : 0;
      const was = heights[i];
      const k = target > was ? 1 - Math.pow(0.0005, dt) : 1 - Math.pow(settling < 0 ? 0.08 : 0.0002, dt);
      heights[i] = was + (target - was) * k;
      if (!reduced && settling < 0 && target - was > CELL_H * 1.5 && Math.random() < 0.5) {
        sparks.push({ x: i * CELL_W + CELL_W / 2, y: h - heights[i], vy: -(30 + Math.random() * 60), ch: glyphs[(Math.random() * glyphs.length) | 0], life: 0.5 + Math.random() * 0.4, age: 0 });
      }
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = font;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'bottom';
    const ink = kind === 'chalk' ? [236, 235, 231] : [255, 168, 96];
    const top = kind === 'chalk' ? [143, 220, 255] : [255, 236, 206];
    if (kind === 'nixie') { ctx.shadowColor = 'rgba(255, 140, 60, .8)'; ctx.shadowBlur = 6; }
    for (let i = 0; i < n; i += 1) {
      const stack = Math.floor(heights[i] / CELL_H);
      const x = i * CELL_W + CELL_W / 2;
      for (let r = 0; r <= stack; r += 1) {
        const isTop = r === stack;
        if (isTop && heights[i] - stack * CELL_H < 2) continue;
        const seed = i * 31 + r * 7 + Math.floor(t * (isTop ? 9 : 1.5) + hash(i + r));
        const ch = glyphs[Math.floor(hash(seed) * glyphs.length)];
        const depth = r / Math.max(1, stack);
        // The heap thins towards its foot, like dust settling under a pile.
        if (!isTop && hash(i * 13 + r * 3) > 0.35 + 0.65 * depth) continue;
        const a = (isTop ? 1 : 0.18 + 0.45 * depth) * (1 - fall);
        const c = isTop ? top : ink;
        ctx.fillStyle = `rgba(${c[0]},${c[1]},${c[2]},${a.toFixed(3)})`;
        ctx.fillText(ch, x, h - 2 - r * CELL_H + fall * fall * 8);
      }
    }
    ctx.shadowBlur = 0;
    for (let s = sparks.length - 1; s >= 0; s -= 1) {
      const p = sparks[s];
      p.age += dt; p.vy += 90 * dt; p.y += p.vy * dt;
      if (p.age > p.life) { sparks.splice(s, 1); continue; }
      ctx.fillStyle = `rgba(${top[0]},${top[1]},${top[2]},${(0.8 * (1 - p.age / p.life)).toFixed(3)})`;
      ctx.fillText(p.ch, p.x, p.y);
    }
    // The rule the heap stands on, which is all that is left once it has fallen.
    const lineA = settling < 0 ? 0.35 : 0.35 + 0.65 * Math.sin(Math.min(1, fall) * Math.PI);
    ctx.fillStyle = `rgba(${top[0]},${top[1]},${top[2]},${lineA.toFixed(3)})`;
    ctx.fillRect(0, h - 1, w, 1);
    if (settling >= 0 && fall >= 1 && t - settling > 0.75) return;
    // A live level stays live under reduced motion; only the sparks are left out.
    raf = requestAnimationFrame(frame);
  };

  raf = requestAnimationFrame(frame);
  return {
    settle: () => { if (settling < 0) settling = performance.now() / 1000; if (!raf) raf = requestAnimationFrame(frame); },
    stop: () => { if (raf) cancelAnimationFrame(raf); raf = 0; },
  };
}
