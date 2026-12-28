import { useLayoutEffect, useRef, useState } from 'react';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { FINE, dustOf, trace } from './dust';

/** SG's empty conversation: with the first thing written, the chalked words come off the board as dust
 *  (dust.ts). The note itself hides and is written again by the stylesheet (sheet.css). */
export function FallingChalk({ written, waiting }: {
  written: boolean;
  /** Nothing is said yet and she can be spoken to: the words are up. */
  waiting: boolean;
}) {
  const up = waiting && !written;
  const [was, setWas] = useState(up);
  const [falls, setFalls] = useState(false);
  const reduced = useReducedMotion();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  if (up !== was) {
    setWas(up);
    setFalls(was && waiting && !reduced);
  }

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const composer = canvas?.closest('form');
    const talk = composer?.parentElement;
    const note = talk?.querySelector('.ws2-chalk[data-asking]');
    const ctx = canvas?.getContext?.('2d');
    const marks = document.createElement('canvas');
    const pen = marks.getContext?.('2d', { willReadFrequently: true });
    if (!canvas || !talk || !note || !ctx || !pen) return undefined;
    const at = canvas.parentElement!.getBoundingClientRect();
    const page = talk.getBoundingClientRect();
    const top = note.querySelector('h2')!.getBoundingClientRect().top - 40;
    const edge = at.top - top;
    const [width, height] = [page.width, edge + at.height + 4];
    marks.width = Math.ceil(width * FINE);
    marks.height = Math.ceil(edge * FINE);
    trace(pen, note, page.left, top);
    const dust = dustOf(pen.getImageData(0, 0, marks.width, marks.height), {
      left: at.left - page.left + 0.5, right: at.right - page.left - 0.5, top: edge + 0.5, bottom: edge + at.height - 0.5, cut: 11,
    });
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.ceil(width * dpr);
    canvas.height = Math.ceil(height * dpr);
    canvas.style.cssText = `left:${page.left - at.left}px;top:${top - at.top}px;width:${width}px;height:${height}px`;
    ctx.scale(dpr, dpr);
    ctx.fillStyle = getComputedStyle(note).getPropertyValue('--chalk');
    ctx.strokeStyle = ctx.fillStyle;
    dust.draw(ctx, 0);
    const began = performance.now();
    let frame = requestAnimationFrame(function fall(now) {
      if (dust.draw(ctx, now - began)) frame = requestAnimationFrame(fall);
      else setFalls(false);
    });
    return () => cancelAnimationFrame(frame);
  }, [falls]);

  return falls && <canvas ref={canvasRef} className="ws2-chalk-dust" />;
}
