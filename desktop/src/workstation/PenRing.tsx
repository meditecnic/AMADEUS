import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { penRing } from './penStroke';
import './penStroke.css';

/*
 * What is current is ringed by hand (penStroke.ts): SG in plain red pen, β in the same stroke of burnt metal
 * (assets/burnt-metal.py). Both are in the drawing; penStroke.css shows the worldline's own.
 */

/** How much of the metal's tile a ring sees, in its own units. */
const TILE = 170;

function Pen({ seed, rx, ry, width, state = 'on' }: { seed: string; rx: number; ry: number; width: number; state?: 'on' | 'gone' }) {
  const id = useId().replace(/[^\w-]/g, '');
  const { shape, spine } = useMemo(() => penRing(seed, rx, ry, width), [seed, rx, ry, width]);
  // each ring is cut from another part of the sheet
  const [ox, oy, turn] = useMemo(() => {
    let h = 5381;
    for (const c of seed) h = (Math.imul(h, 33) ^ c.charCodeAt(0)) >>> 0;
    return [h % TILE, (h >>> 8) % TILE, (h >>> 16) % 360];
  }, [seed]);
  const w = Math.ceil(rx * 1.2 + 6);
  const h = Math.ceil(ry * 1.3 + 8);
  return (
    <svg className="ws2-ring" data-state={state} width={w * 2} height={h * 2} viewBox={`${-w} ${-h} ${w * 2} ${h * 2}`} aria-hidden="true" focusable="false">
      <defs>
        <mask id={`${id}w`} maskUnits="userSpaceOnUse" x={-w} y={-h} width={w * 2} height={h * 2}>
          <path className="way" d={spine} pathLength={1} style={{ strokeWidth: width * 2.2 }} />
        </mask>
        <pattern id={`${id}m`} patternUnits="userSpaceOnUse" width={TILE} height={TILE} patternTransform={`translate(${-ox} ${-oy}) rotate(${turn})`}>
          <image href="/assets/sheet/ember.webp" width={TILE} height={TILE} />
        </pattern>
      </defs>
      <g mask={`url(#${id}w)`}>
        <path className="pen" d={shape} />
        <g className="metal">
          <path className="soot" d={shape} />
          <path d={shape} fill={`url(#${id}m)`} />
          <path className="heat" d={shape} />
        </g>
      </g>
    </svg>
  );
}

/** A ring of a set size, centred on its parent, one unit to the pixel: a glyph, a number. */
export function PencilRing({ seed, rx = 17.5, ry = 14 }: { seed: string; rx?: number; ry?: number }) {
  return <Pen seed={seed} rx={rx} ry={ry} width={Math.min(3.2, 1.6 + ry * 0.115)} />;
}

/** A ring round the word it stands in, taken off that word's own box: round the chosen one of a few. It is drawn when
 *  the word is chosen and goes when another is. */
export function WordRing({ seed, on }: { seed: string; on: boolean }) {
  const at = useRef<HTMLSpanElement>(null);
  const [box, setBox] = useState({ w: 52, h: 32 });
  const [drawn, setDrawn] = useState(on);
  if (on && !drawn) setDrawn(true);
  useLayoutEffect(() => {
    const word = at.current?.parentElement;
    if (!word || !drawn) return undefined;
    const measure = () => {
      const w = word.offsetWidth;
      const h = word.offsetHeight;
      if (w && h) setBox((was) => (was.w === w && was.h === h ? was : { w, h }));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(measure);
    ro.observe(word);
    return () => ro.disconnect();
  }, [drawn]);
  return (
    <span ref={at} className="ws2-word-ring" aria-hidden="true">
      {drawn ? <Pen seed={seed} rx={box.w / 2 + 3} ry={box.h / 2 + 0.5} width={3.3} state={on ? 'on' : 'gone'} /> : null}
    </span>
  );
}
