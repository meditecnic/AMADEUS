import { useLayoutEffect, useRef, useState } from 'react';
import { ChalkGrain } from './ChalkGrain';

interface Row { left: number; right: number; top: number; bottom: number }

/** The rows the words of `text` are set in, from its own upper left corner. */
function rowsOf(text: HTMLElement): Row[] {
  const range = document.createRange();
  range.selectNodeContents(text);
  const box = text.getBoundingClientRect();
  const rows: Row[] = [];
  for (const at of range.getClientRects?.() ?? []) {
    if (!at.width) continue;
    const row = { left: at.left - box.left, right: at.right - box.left, top: at.top - box.top, bottom: at.bottom - box.top };
    const last: Row | undefined = rows[rows.length - 1];
    if (last && row.top < last.bottom - 4) { last.left = Math.min(last.left, row.left); last.right = Math.max(last.right, row.right); } else rows.push(row);
  }
  return rows;
}

/** On a sent line that is being changed on the composer. SG: struck through in chalk, row by row. β: a thread of light
 *  under it that parts at the end, as the composer's own line does (OrbitFrame.tsx). Goes inside the line's text. */
export function EditMark({ worldline }: { worldline: 'steins_gate' | 'beta' }) {
  const ref = useRef<SVGSVGElement>(null);
  const [rows, setRows] = useState<Row[]>([]);

  useLayoutEffect(() => {
    const text = ref.current?.parentElement;
    if (!text) return undefined;
    const look = () => setRows(rowsOf(text));
    look();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(look);
    observer?.observe(text);
    return () => observer?.disconnect();
  }, []);

  if (worldline === 'beta') {
    const left = Math.min(...rows.map((row) => row.left));
    const right = Math.max(...rows.map((row) => row.right));
    const y = Math.max(0, ...rows.map((row) => row.bottom)) + 3;
    const bend = Math.max(left, right - 80);
    const parts = (end: number) => `${bend} ${y + 0.01}C${bend + (right - bend) * 0.38} ${y} ${bend + (right - bend) * 0.68} ${y} ${right} ${y + end}`;
    return (
      <svg ref={ref} className="ws2-edit-mark is-thread" aria-hidden="true">
        {rows.length > 0 && (
          <>
            <linearGradient id="ws2-edit-thread" gradientUnits="userSpaceOnUse" x1={left} x2={left + 60} y1="0" y2="0">
              <stop offset="0" stopOpacity="0" /><stop offset="1" />
            </linearGradient>
            <path className="was" pathLength={1} d={`M${parts(-3.5)}`} />
            <path className="now" pathLength={1} d={`M${left} ${y}L${parts(5)}`} stroke="url(#ws2-edit-thread)" />
          </>
        )}
      </svg>
    );
  }
  return (
    <>
      <ChalkGrain />
      <svg ref={ref} className="ws2-edit-mark is-strike" aria-hidden="true">
        {rows.map(({ left, right, top, bottom }, n) => {
          const y = (top + bottom) / 2 + 0.5;
          const tilt = n % 2 ? -1.2 : 1.5; // no two strokes of a hand lie the same
          return <path key={n} pathLength={1} style={{ animationDelay: `${n * 0.16}s` }} d={`M${left - 7} ${y + tilt}C${left + (right - left) * 0.3} ${y - 0.8} ${left + (right - left) * 0.7} ${y + 0.8} ${right - 1} ${y - tilt}`} />;
        })}
      </svg>
    </>
  );
}
