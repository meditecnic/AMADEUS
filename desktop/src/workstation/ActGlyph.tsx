import { useEffect, useRef } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import './actGlyph.css';

/*
 * What she is doing while a reply is under way, as one small globe that moves differently for each act (U 12-09:
 * "思考时的状态就是包括工具调用…可以做多种形态", English words are fine). The idea of one mark with many motions comes
 * from a third-party demo; the marks are ours:
 *
 * - SG draws a chalk globe on the slate — meridians and parallels — and acts on its lines: it turns while thinking,
 *   a lens sweeps it while searching, its parallels are read off line by line, rings draw in to its centre while
 *   recalling, a pen writes across it, two points weigh each other until one holds.
 * - β lights the same globe as an amber dot matrix and plays each act as a field over its cells.
 *
 * Tool names from the backend are free strings (contract: ws_status_frame.tool): only the known ones are mapped, and
 * an unknown tool reads as thinking — a raw tool name is never shown (Q14).
 */

export type Act = 'thinking' | 'searching' | 'reading' | 'recalling' | 'writing' | 'deciding';

export const ACT_WORDS: Record<Act, { en: string; zh: string }> = {
  thinking: { en: 'Thinking', zh: '思考中' },
  searching: { en: 'Searching', zh: '正在搜索网页' },
  reading: { en: 'Reading', zh: '正在阅读' },
  recalling: { en: 'Recalling', zh: '正在回想' },
  writing: { en: 'Writing', zh: '正在起草' },
  deciding: { en: 'Deciding', zh: '正在斟酌' },
};

const TOOLS: Record<string, Act> = {
  web_search: 'searching', search: 'searching',
  web_fetch: 'reading', fetch: 'reading', read_url: 'reading', read_file: 'reading',
  memory_search: 'recalling', recall: 'recalling',
  draft_sheet: 'writing', write_sheet: 'writing',
  decide: 'deciding', plan: 'deciding',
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

type Paint = (c: CanvasRenderingContext2D, t: number) => void;

function chalk(act: Act): Paint {
  const ink = (a: number) => `rgba(236,235,231,${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  const cyan = (a: number) => `rgba(143,220,255,${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  return (c, t) => {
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
      rim();
      meridians(t * 0.7, () => 0.7);
      lats.forEach((lat) => parallel(lat, -1, 1, 0.18));
      const a = t * 2.1;
      const x = Math.cos(a) * R * 0.98;
      const front = Math.sin(a) > 0;
      c.fillStyle = front ? cyan(1) : ink(0.3);
      c.beginPath(); c.arc(x, 0, front ? 1.7 : 1.1, 0, Math.PI * 2); c.fill();
    } else if (act === 'searching') {
      rim();
      const sweep = Math.sin(t * 2.2);
      meridians(0.2, () => 0.35);
      lats.forEach((lat) => parallel(lat, -1, 1, 0.15));
      const lx = sweep * R * 0.55;
      const ly = Math.sin(t * 3.1) * R * 0.35;
      c.strokeStyle = cyan(0.95); c.lineWidth = 1.3;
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
        if (now) parallel(lat, -1, -1 + 2 * (p % 1), 1, cyan);
      });
    } else if (act === 'recalling') {
      rim();
      meridians(0.9, () => 0.2);
      for (let i = 0; i < 3; i += 1) {
        const f = (t * 0.55 + i / 3) % 1;
        const r = R * (1 - f) * 0.95;
        c.strokeStyle = (f > 0.7 ? cyan : ink)(0.15 + 0.85 * f);
        c.beginPath(); c.arc(0, 0, Math.max(0.4, r), 0, Math.PI * 2); c.stroke();
      }
      c.fillStyle = cyan(0.6 + 0.4 * Math.sin(t * 5)); c.beginPath(); c.arc(0, 0, 1.2, 0, Math.PI * 2); c.fill();
    } else if (act === 'writing') {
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
      c.fillStyle = cyan(1);
      c.beginPath(); c.arc(-R * 0.8 + u * R * 1.6, Math.sin(u * Math.PI * 5) * R * 0.28 + Math.sin(u * 11) * 0.8, 1.5, 0, Math.PI * 2); c.fill();
    } else {
      rim();
      meridians(0, () => 0.2);
      const cycle = t % 2.4;
      const locked = cycle > 1.8;
      const flip = Math.floor(t * (3 + cycle * 3)) % 2 === 0;
      [-1, 1].forEach((side) => {
        const on = locked ? side === 1 : (side === 1) === flip;
        c.fillStyle = on ? cyan(1) : ink(0.3);
        c.beginPath(); c.arc(side * R * 0.45, 0, on ? 2 : 1.4, 0, Math.PI * 2); c.fill();
      });
      if (locked) {
        const k = (cycle - 1.8) / 0.6;
        c.strokeStyle = cyan(1 - k); c.beginPath(); c.arc(R * 0.45, 0, 2 + k * 5, 0, Math.PI * 2); c.stroke();
      }
    }
  };
}

function matrix(act: Act): Paint {
  const N = 9;
  const cell = (2 * R) / N;
  return (c, t) => {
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
          const rot = t * 0.9;
          v = 0.5 + 0.5 * Math.sin(4 * (x * Math.cos(rot) + z * Math.sin(rot)) + y * 1.5);
          v = v * v;
        } else if (act === 'searching') {
          const sweep = Math.sin(t * 2.4) * 1.1;
          v = Math.exp(-((x - sweep) ** 2) * 14) + 0.12;
        } else if (act === 'reading') {
          const p = (t * 3.2) % (N + 2);
          v = j < Math.floor(p) ? 0.75 : j === Math.floor(p) ? ((x + 1) / 2 < p % 1 ? 1 : 0.1) : 0.08;
        } else if (act === 'recalling') {
          const ring = 1 - ((t * 0.7) % 1);
          v = Math.exp(-((d - ring) ** 2) * 36) + (d < 0.2 ? 0.6 + 0.4 * Math.sin(t * 6) : 0.06);
        } else if (act === 'writing') {
          const order = j % 2 === 0 ? i : N - 1 - i;
          const k = j * N + order;
          const head = (t * 22) % (N * N + 12);
          const age = head - k;
          v = age >= 0 && age < 14 ? 1 - age / 14 : 0.06;
        } else {
          const cycle = t % 2.4;
          const flip = Math.floor(t * (3 + cycle * 3)) % 2 === 0;
          const side = x < -0.08 ? -1 : x > 0.08 ? 1 : 0;
          const on = cycle > 1.8 ? side === 1 : side !== 0 && (side === 1) === flip;
          v = on ? 0.95 : 0.1;
        }
        const lit = Math.max(0, Math.min(1, v)) * (0.35 + 0.65 * z);
        if (lit < 0.04) continue;
        const hot = lit > 0.85;
        c.fillStyle = hot ? `rgba(255,236,206,${lit.toFixed(3)})` : `rgba(255,${(150 + 40 * lit) | 0},${(80 + 30 * lit) | 0},${lit.toFixed(3)})`;
        c.fillRect(-R + i * cell + 0.35, -R + j * cell + 0.35, cell - 0.7, cell - 0.7);
      }
    }
  };
}

/** The globe alone; the words beside it are the caller's (ActStatus). */
export function ActGlyph({ act, worldline }: { act: Act; worldline: 'steins_gate' | 'beta' }) {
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
    const paint = worldline === 'beta' ? matrix(act) : chalk(act);
    let raf = 0;
    const start = performance.now();
    const frame = (now: number) => {
      ctx.setTransform(dpr, 0, 0, dpr, (SIZE / 2) * dpr, (SIZE / 2) * dpr);
      ctx.clearRect(-SIZE / 2, -SIZE / 2, SIZE, SIZE);
      paint(ctx, reduced ? 0.6 : (now - start) / 1000);
      if (!reduced) raf = requestAnimationFrame(frame);
    };
    frame(start);
    return () => cancelAnimationFrame(raf);
  }, [act, worldline, reduced]);
  return <canvas ref={ref} key={act} className="ws2-act-glyph" width={SIZE} height={SIZE} aria-hidden="true" />;
}

/** The act under way: the globe and its word in English, read out in Chinese. */
export function ActStatus({ act, worldline, testId }: { act: Act; worldline: 'steins_gate' | 'beta'; testId?: string }) {
  const words = ACT_WORDS[act];
  return (
    <>
      <ActGlyph act={act} worldline={worldline} />
      <span className="ws2-thinking-label ws2-act-label" data-testid={testId} data-act={act}>
        <span className="en" key={act} aria-hidden="true">{words.en}</span>
        <span className="ws2-vh">{words.zh}</span>
      </span>
    </>
  );
}
