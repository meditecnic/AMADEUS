import { useEffect, useRef, useState } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { paintChalk } from './actChalk';
import { paintLight } from './actLight';
import type { Act } from './actPaint';
import './actGlyph.css';

/*
 * What she is doing while a reply is under way, as one small globe that moves differently for each act
 * ("思考时的状态就是包括工具调用…可以做多种形态", English words are fine). The idea of one mark with many motions comes
 * from a third-party demo; the marks are ours:
 *
 * - SG draws a chalk globe on the slate (actChalk.ts): it turns while thinking, a lens is held over it while searching, its
 *   parallels are lines of words while reading, broken rings wind in while recalling, a pencil writes across it.
 * - β lights the same globe as points on a grid and plays each act as light over them (actLight.ts).
 *
 * It is one globe from act to act: only what goes on in it changes. The longer she thinks, the more goes on.
 *
 * Every act stands for something she is really doing (no state without a signal behind it). Tool names from
 * the backend are free strings (contract: ws_status_frame.tool); it sends web_search, web_fetch,
 * recall_memory and draw_sheet. Only the known ones are mapped; an unknown tool reads as thinking, and a raw tool
 * name is never shown (Q14).
 */

export type { Act };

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
/** How long it takes to pass from one act to the next. */
const PASS_MS = 420;
/** Under reduced motion it stands still, this many seconds into the act. */
const STILL: Record<Act, number> = { thinking: 0.45, searching: 1.3, reading: 1.6, recalling: 1.2, writing: 1.6 };

/** The globe alone; the words beside it are the caller's (ActStatus). */
export function ActGlyph({ act, worldline, since }: { act: Act; worldline: 'steins_gate' | 'beta'; since?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const reduced = useReducedMotion();
  const turns = useRef<{ act: Act; from: number }[]>([]);
  useEffect(() => {
    const canvas = ref.current;
    // No layout (a test DOM): nothing to paint, and no canvas context is asked for.
    if (!canvas || !canvas.clientWidth) return undefined;
    const ctx = canvas.getContext('2d');
    if (!ctx) return undefined;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    canvas.width = SIZE * dpr;
    canvas.height = SIZE * dpr;
    const paint = worldline === 'beta' ? paintLight : paintChalk;
    const start = performance.now();
    if (turns.current[0]?.act !== act) turns.current = [{ act, from: start }, ...turns.current.slice(0, 1)];
    const [now, was] = turns.current;
    let raf = 0;
    const frame = (at: number) => {
      const age = (at - (since ?? start)) / 1000;
      const turn = (of: typeof now) => ({ act: of.act, t: reduced ? STILL[of.act] : Math.max(0, at - of.from) / 1000, age });
      const passed = reduced || !was ? 1 : Math.max(0, at - now.from) / PASS_MS;
      ctx.setTransform(dpr, 0, 0, dpr, (SIZE / 2) * dpr, (SIZE / 2) * dpr);
      ctx.clearRect(-SIZE / 2, -SIZE / 2, SIZE, SIZE);
      paint(ctx, turn(now), passed < 1 ? turn(was) : null, passed, dpr);
      if (!reduced) raf = requestAnimationFrame(frame);
    };
    frame(start);
    return () => cancelAnimationFrame(raf);
  }, [act, worldline, reduced, since]);
  return <canvas ref={ref} className="ws2-act-glyph" width={SIZE} height={SIZE} aria-hidden="true" />;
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
