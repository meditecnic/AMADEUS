import { useEffect, useRef, useState } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import './actGlyph.css';
import './motionTrial.css';

/*
 * What she is doing while a reply is under way, as one small globe that moves differently for each act
 * ("思考时的状态就是包括工具调用…可以做多种形态", English words are fine). The idea of one mark with many motions comes
 * from a third-party demo; the marks are ours:
 *
 * - SG draws a chalk globe on the slate — meridians and parallels — and acts on its lines: it turns while thinking,
 *   a lens sweeps it while searching, its parallels are read off line by line, rings draw in to its centre while
 *   recalling, a pen writes across it.
 * - β lights the same globe as an amber dot matrix and plays each act as a field over its cells; a long think also
 *   makes the matrix finer.
 *
 * Every act stands for something she is really doing (no state without a signal behind it). Tool names from
 * the backend are free strings (contract: ws_status_frame.tool); it sends web_search, web_fetch,
 * recall_memory and draw_sheet. Only the known ones are mapped; an unknown tool reads as thinking, and a raw tool
 * name is never shown (Q14).
 */

export type Act = 'thinking' | 'searching' | 'reading' | 'recalling' | 'writing';

export const ACT_WORDS: Record<Act, { en: string; zh: string }> = {
  thinking: { en: 'Thinking', zh: '思考中' },
  searching: { en: 'Searching', zh: '正在搜索网页' },
  reading: { en: 'Reading', zh: '正在阅读' },
  recalling: { en: 'Recalling', zh: '正在回想' },
  writing: { en: 'Writing', zh: '正在起草' },
};

const TOOLS: Record<string, Act> = {
  web_search: 'searching',
  web_fetch: 'reading',
  recall_memory: 'recalling',
  draw_sheet: 'writing',
};

/** The act a known tool stands for; null for none or an unknown one. */
export function knownAct(tool: string | null | undefined): Act | null {
  return tool ? TOOLS[tool] ?? null : null;
}

export function actOf(tool: string | null | undefined, thinking: boolean): Act | null {
  if (tool) return TOOLS[tool] ?? 'thinking';
  return thinking ? 'thinking' : null;
}

const SIZE = 24;
const R = 10;

/** `t`: seconds this act has run; `age`: seconds she has been at work on this reply, which deepens the thinking. */
type Paint = (c: CanvasRenderingContext2D, t: number, age: number) => void;

const ramp = (a: number, b: number, u: number) => { const k = Math.min(1, Math.max(0, (u - a) / (b - a))); return k * k * (3 - 2 * k); };
/** The longer she thinks, the more the globe does: a second orbit, then links between them, then a third and a halo. */
const depthOf = (age: number) => [ramp(3, 5, age), ramp(8, 11, age), ramp(16, 20, age)] as const;
const sparkHash = (a: number, b: number) => { const v = Math.sin(a * 127.1 + b * 311.7) * 43758.5453; return v - Math.floor(v); };

function chalk(act: Act): Paint {
  const ink = (a: number) => `rgba(236,235,231,${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  const silver = (a: number) => `rgba(205,216,218,${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  return (c, t, age) => {
    c.lineWidth = 1;
    c.lineCap = 'round';
    const rim = () => { c.strokeStyle = ink(0.42); c.beginPath(); c.arc(0, 0, R, 0, Math.PI * 2); c.stroke(); };
    const meridians = (rot: number, alpha: (k: number) => number) => {
      for (let k = 0; k < 6; k += 1) {
        const a = rot + (k * Math.PI) / 6;
        const rx = Math.abs(Math.cos(a)) * R;
        c.strokeStyle = ink(alpha(k) * (0.25 + 0.5 * Math.abs(Math.sin(a))));
        c.beginPath(); c.ellipse(0, 0, Math.max(0.3, rx), R, 0, 0, Math.PI * 2); c.stroke();
      }
    };
    const parallel = (lat: number, from = -1, to = 1, alpha = 0.3, color = ink) => {
      const y = Math.sin(lat) * R;
      const w = Math.cos(lat) * R;
      c.strokeStyle = color(alpha);
      c.beginPath(); c.moveTo(w * from, y); c.lineTo(w * to, y); c.stroke();
    };
    const lats = [-0.95, -0.5, 0, 0.5, 0.95];
    if (act === 'thinking') {
      const [d1, d2, d3] = depthOf(age);
      if (d3 > 0) {
        // deep: a dashed halo turns outside the rim
        c.save();
        c.setLineDash([1.5, 2.5]); c.lineDashOffset = -t * 6;
        c.strokeStyle = silver(0.4 * d3 * (0.75 + 0.25 * Math.sin(t * 2.4)));
        c.beginPath(); c.arc(0, 0, R + 1.6, 0, Math.PI * 2); c.stroke();
        c.restore();
      }
      rim();
      meridians(t * (0.7 + 0.5 * d1), () => 0.7);
      if (d2 > 0) meridians(t * (0.7 + 0.5 * d1) + Math.PI / 12, () => 0.45 * d2);
      lats.forEach((lat) => parallel(lat, -1, 1, 0.18 + 0.17 * d2));
      // satellites: one from the start, a tilted second, then a third the other way
      const orbits = [
        { speed: 2.1, tilt: 0, phase: 0, on: 1, color: silver },
        { speed: -1.6, tilt: 1.05, phase: 1.9, on: d1, color: ink },
        { speed: 1.3, tilt: -0.9, phase: 4.1, on: d3, color: silver },
      ];
      const at = orbits.map((o) => {
        const a = t * o.speed + o.phase;
        const ox = Math.cos(a) * R * 0.98;
        const oy = Math.sin(a) * R * 0.3;
        return { x: ox * Math.cos(o.tilt) - oy * Math.sin(o.tilt), y: ox * Math.sin(o.tilt) + oy * Math.cos(o.tilt), front: Math.sin(a) > 0, o };
      });
      if (d2 > 0) {
        // links between the satellites: the ideas meeting (faint while one of them is round the back)
        for (let i = 0; i < at.length; i += 1) {
          for (let j = i + 1; j < at.length; j += 1) {
            const on = Math.min(at[i].o.on, at[j].o.on);
            if (on <= 0.05) continue;
            c.strokeStyle = silver((at[i].front && at[j].front ? 0.75 : 0.3) * d2 * on);
            c.beginPath(); c.moveTo(at[i].x, at[i].y); c.lineTo(at[j].x, at[j].y); c.stroke();
          }
        }
      }
      at.forEach(({ x, y, front, o }) => {
        if (o.on <= 0.02) return;
        c.globalAlpha = o.on;
        c.fillStyle = front ? o.color(1) : ink(0.3);
        c.beginPath(); c.arc(x, y, front ? 1.6 : 1, 0, Math.PI * 2); c.fill();
      });
      c.globalAlpha = 1;
      if (d3 > 0) {
        // now and then a crossing of the grid lights up
        const k = Math.floor(t * 5);
        if (sparkHash(k, 3) < 0.45 * d3) {
          const lat = lats[Math.floor(sparkHash(k, 7) * lats.length)];
          const lon = (sparkHash(k, 11) - 0.5) * 2 * Math.cos(lat) * R * 0.9;
          c.fillStyle = silver(1 - ((t * 5) % 1));
          c.beginPath(); c.arc(lon, Math.sin(lat) * R, 1.1, 0, Math.PI * 2); c.fill();
        }
      }
    } else if (act === 'searching') {
      rim();
      const sweep = Math.sin(t * 2.2);
      meridians(0.2, () => 0.35);
      lats.forEach((lat) => parallel(lat, -1, 1, 0.15));
      const lx = sweep * R * 0.55;
      const ly = Math.sin(t * 3.1) * R * 0.35;
      c.strokeStyle = silver(0.95); c.lineWidth = 1.3;
      c.beginPath(); c.arc(lx, ly, 3.6, 0, Math.PI * 2); c.stroke();
      c.beginPath(); c.moveTo(lx + 2.6, ly + 2.6); c.lineTo(lx + 5, ly + 5); c.stroke();
    } else if (act === 'reading') {
      rim();
      meridians(0.5, () => 0.22);
      const lines = [-0.75, -0.38, 0, 0.38, 0.75];
      const p = (t * 0.9) % lines.length;
      lines.forEach((lat, i) => {
        const done = i < Math.floor(p);
        const now = i === Math.floor(p);
        parallel(lat, -1, 1, 0.14);
        if (done) parallel(lat, -1, 1, 0.75);
        if (now) parallel(lat, -1, -1 + 2 * (p % 1), 1, silver);
      });
    } else if (act === 'recalling') {
      rim();
      meridians(0.9, () => 0.2);
      for (let i = 0; i < 3; i += 1) {
        const f = (t * 0.55 + i / 3) % 1;
        const r = R * (1 - f) * 0.95;
        c.strokeStyle = (f > 0.7 ? silver : ink)(0.15 + 0.85 * f);
        c.beginPath(); c.arc(0, 0, Math.max(0.4, r), 0, Math.PI * 2); c.stroke();
      }
      c.fillStyle = silver(0.6 + 0.4 * Math.sin(t * 5)); c.beginPath(); c.arc(0, 0, 1.2, 0, Math.PI * 2); c.fill();
    } else {
      rim();
      lats.forEach((lat) => parallel(lat, -1, 1, 0.12));
      const span = 1.6;
      const head = (t % span) / span;
      c.strokeStyle = ink(0.9); c.lineWidth = 1.2;
      c.beginPath();
      const steps = 40;
      for (let i = 0; i <= steps * head; i += 1) {
        const u = i / steps;
        const x = -R * 0.8 + u * R * 1.6;
        const y = Math.sin(u * Math.PI * 5) * R * 0.28 + Math.sin(u * 11) * 0.8;
        if (i === 0) c.moveTo(x, y); else c.lineTo(x, y);
      }
      c.stroke();
      const u = head;
      c.fillStyle = silver(1);
      c.beginPath(); c.arc(-R * 0.8 + u * R * 1.6, Math.sin(u * Math.PI * 5) * R * 0.28 + Math.sin(u * 11) * 0.8, 1.5, 0, Math.PI * 2); c.fill();
    }
  };
}

function matrix(act: Act): Paint {
  return (c, t, age) => {
    const [deep1, deep2, deep3] = depthOf(age);
    const breath = 1 - 0.18 * deep3 * (0.5 + 0.5 * Math.sin(t * 2.2));
    const chase = (t * 1.4) % 1;
    const spark = Math.floor(t * 8);
    // The longer she thinks, the finer the matrix: 9 cells across, then 11, then 13, each fading into the next.
    const layers: Array<[number, number]> = act === 'thinking'
      ? [[9, 1 - deep2], [11, deep2 * (1 - deep3)], [13, deep3]]
      : [[9, 1]];
    layers.forEach(([N, weight]) => { if (weight > 0.01) layer(N, weight); });
    function layer(N: number, weight: number) {
    const cell = (2 * R) / N;
    const gap = Math.min(0.35, cell * 0.16);
    for (let i = 0; i < N; i += 1) {
      for (let j = 0; j < N; j += 1) {
        const x = ((i + 0.5) / N) * 2 - 1;
        const y = ((j + 0.5) / N) * 2 - 1;
        const d2 = x * x + y * y;
        if (d2 > 1) continue;
        const z = Math.sqrt(1 - d2);
        const d = Math.sqrt(d2);
        let v: number;
        if (act === 'thinking') {
          const rot = t * (0.9 + 0.5 * deep1);
          v = 0.5 + 0.5 * Math.sin(4 * (x * Math.cos(rot) + z * Math.sin(rot)) + y * 1.5);
          v = v * v;
          if (deep1 > 0) {
            // a second wave across the first: the stripes start to interfere
            const rot2 = -t * 0.7 + 1.3;
            const w = 0.5 + 0.5 * Math.sin(5 * (y * Math.cos(rot2) + z * Math.sin(rot2)) - x * 1.2);
            v = Math.max(v, w * w * 0.8 * deep1);
          }
          if (deep2 > 0 && sparkHash(spark, i * N + j) < 0.07 * deep2) v = 1;
          if (deep3 > 0 && d > 0.72) {
            const ang = (Math.atan2(y, x) / (Math.PI * 2) + 1) % 1;
            const gap = Math.min(Math.abs(ang - chase), 1 - Math.abs(ang - chase));
            v = Math.max(v, (gap < 0.12 ? 1 - gap / 0.12 : 0) * deep3);
          }
          v *= breath;
        } else if (act === 'searching') {
          const sweep = Math.sin(t * 2.4) * 1.1;
          v = Math.exp(-((x - sweep) ** 2) * 14) + 0.12;
        } else if (act === 'reading') {
          const p = (t * 3.2) % (N + 2);
          v = j < Math.floor(p) ? 0.75 : j === Math.floor(p) ? ((x + 1) / 2 < p % 1 ? 1 : 0.1) : 0.08;
        } else if (act === 'recalling') {
          const ring = 1 - ((t * 0.7) % 1);
          v = Math.exp(-((d - ring) ** 2) * 36) + (d < 0.2 ? 0.6 + 0.4 * Math.sin(t * 6) : 0.06);
        } else {
          const order = j % 2 === 0 ? i : N - 1 - i;
          const k = j * N + order;
          const head = (t * 22) % (N * N + 12);
          const lag = head - k;
          v = lag >= 0 && lag < 14 ? 1 - lag / 14 : 0.06;
        }
        const lit = Math.max(0, Math.min(1, v)) * (0.35 + 0.65 * z) * weight;
        if (lit < 0.04) continue;
        const hot = lit > 0.85;
        c.fillStyle = hot ? `rgba(255,236,206,${lit.toFixed(3)})` : `rgba(255,${(150 + 40 * lit) | 0},${(80 + 30 * lit) | 0},${lit.toFixed(3)})`;
        c.fillRect(-R + i * cell + gap, -R + j * cell + gap, cell - 2 * gap, cell - 2 * gap);
      }
    }
    }
  };
}

/** Points of light on the globe, evenly spread. */
const SPREAD = Array.from({ length: 170 }, (_, i) => {
  const y = 1 - 2 * ((i * 0.7548777 + 0.5) % 1);
  const turn = Math.PI * 2 * ((i * 0.5698403 + 0.5) % 1);
  const r = Math.sqrt(1 - y * y);
  return [Math.cos(turn) * r, y, Math.sin(turn) * r] as const;
});

function lights(act: Act): Paint {
  return (c, t, age) => {
    const [deep1, deep2, deep3] = depthOf(age);
    const dot = (x: number, y: number, v: number, size = 0.42 + 0.3 * Math.min(1, v)) => {
      if (v < 0.03) return;
      const a = Math.min(1, v);
      c.fillStyle = `rgba(255,${(132 + 96 * a * a) | 0},${(66 + 124 * a * a * a) | 0},${a.toFixed(3)})`;
      c.beginPath(); c.arc(x * R, y * R, size, 0, Math.PI * 2); c.fill();
    };
    c.strokeStyle = 'rgba(232,112,58,.38)'; c.lineWidth = 0.5;
    c.beginPath(); c.arc(0, 0, R, 0, Math.PI * 2); c.stroke();
    if (act === 'thinking') {
      // The globe turns with its points and a light goes round it; the longer she thinks the more of them there are.
      const turn = t * (0.5 + 0.35 * deep1);
      const [lx, lz] = [-Math.cos(t * 2.1), Math.sin(t * 2.1)];
      const many = 100 + 34 * deep2 + 36 * deep3;
      const spark = Math.floor(t * 8);
      SPREAD.forEach(([px, py, pz], i) => {
        if (i >= many) return;
        const x = px * Math.cos(turn) + pz * Math.sin(turn);
        const z = pz * Math.cos(turn) - px * Math.sin(turn);
        let v = Math.max(0, x * lx + z * lz) ** 4;
        if (deep1 > 0) v = Math.max(v, deep1 * 0.7 * Math.max(0, py * Math.cos(t * 1.3) + x * Math.sin(t * 1.3)) ** 6);
        if (deep2 > 0 && sparkHash(spark, i) < 0.05 * deep2) v = 1;
        dot(x, py, (0.42 + 0.58 * v) * (z > 0 ? 0.68 + 0.32 * z : 0.36));
      });
    } else if (act === 'searching') {
      // One meridian is lit, and goes from side to side.
      const lit = Math.sin(t * 2.2) * 1.2;
      SPREAD.forEach(([px, py, pz]) => {
        if (pz < 0) return;
        dot(px, py, 0.22 + 0.78 * Math.exp(-((Math.atan2(px, pz) - lit) ** 2) * 22));
      });
      for (let i = 0; i <= 16; i += 1) {
        const lat = (i / 16 - 0.5) * 2.7;
        dot(Math.cos(lat) * Math.sin(lit), Math.sin(lat), 0.85 * Math.cos(lat * 0.7), 0.5);
      }
    } else if (act === 'reading') {
      const rows = 5;
      const p = (t * 0.9) % rows;
      for (let j = 0; j < rows; j += 1) {
        const y = -0.7 + j * 0.35;
        const w = Math.sqrt(1 - y * y) * 0.86;
        const n = Math.round(w * 12);
        for (let i = 0; i <= n; i += 1) {
          const u = i / n;
          const read = j < Math.floor(p) || (j === Math.floor(p) && u < p % 1);
          const now = j === Math.floor(p) ? Math.exp(-((u - (p % 1)) ** 2) * 50) : 0;
          dot(-w + 2 * w * u, y, (read ? 0.55 : 0.2) + 0.5 * now);
        }
      }
    } else if (act === 'recalling') {
      // They wind in to the middle along two arms, as round the attractor.
      SPREAD.slice(0, 72).forEach(([px, py], i) => {
        const far = 1 - ((t * 0.3 + i * 0.618034) % 1);
        const angle = (i % 2) * Math.PI + 3.1 * (1 - far) + t * 0.5 + 0.07 * px;
        dot(Math.cos(angle) * far * (0.92 + 0.03 * py), Math.sin(angle) * far * (0.92 + 0.03 * py), (0.25 + 0.6 * (1 - far)) * Math.min(1, (1 - far) * 7) * Math.min(1, far * 5));
      });
      dot(0, 0, 0.8 + 0.2 * Math.sin(t * 3), 1.15);
    } else {
      const span = 1.6;
      const head = (t % span) / span;
      const many = 40;
      for (let i = 0; i <= many; i += 1) {
        const u = i / many;
        const lag = head - u;
        const y = Math.sin(u * Math.PI * 5) * 0.28 + Math.sin(u * 11) * 0.08;
        dot(-0.76 + 1.52 * u, y, lag < 0 ? 0.26 : 0.45 + 0.55 * Math.exp(-lag * 12));
      }
    }
  };
}

/** The globe alone; the words beside it are the caller's (ActStatus). */
export function ActGlyph({ act, worldline, since }: { act: Act; worldline: 'steins_gate' | 'beta'; since?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const reduced = useReducedMotion();
  useEffect(() => {
    const canvas = ref.current;
    // No layout (a test DOM): nothing to paint, and no canvas context is asked for.
    if (!canvas || !canvas.clientWidth) return undefined;
    const ctx = canvas.getContext('2d');
    if (!ctx) return undefined;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = SIZE * dpr;
    canvas.height = SIZE * dpr;
    const paint = worldline === 'beta' ? (document.documentElement.dataset.trial ? lights(act) : matrix(act)) : chalk(act);
    let raf = 0;
    const start = performance.now();
    const from = since ?? start;
    const frame = (now: number) => {
      ctx.setTransform(dpr, 0, 0, dpr, (SIZE / 2) * dpr, (SIZE / 2) * dpr);
      ctx.clearRect(-SIZE / 2, -SIZE / 2, SIZE, SIZE);
      paint(ctx, reduced ? 0.6 : (now - start) / 1000, (now - from) / 1000);
      if (!reduced) raf = requestAnimationFrame(frame);
    };
    frame(start);
    return () => cancelAnimationFrame(raf);
  }, [act, worldline, reduced, since]);
  return <canvas ref={ref} key={act} className="ws2-act-glyph" width={SIZE} height={SIZE} aria-hidden="true" />;
}

/** The act under way: the globe and its word in English, read out in Chinese, and what a lookup sends out. */
export function ActStatus({ act, detail, worldline, testId }: {
  act: Act; detail?: string | null; worldline: 'steins_gate' | 'beta'; testId?: string;
}) {
  const words = ACT_WORDS[act];
  // From the moment she set to work on this reply: what the thinking deepens with, across her other acts.
  const [since] = useState(() => performance.now());
  return (
    <>
      <ActGlyph act={act} worldline={worldline} since={since} />
      <span className="ws2-thinking-label ws2-act-label" data-testid={testId} data-act={act}>
        <span className="en" key={act} aria-hidden="true">{words.en}</span>
        <span className="ws2-vh">{words.zh}</span>
      </span>
      {detail && <span className="ws2-act-detail" title={detail}>{detail}</span>}
    </>
  );
}
