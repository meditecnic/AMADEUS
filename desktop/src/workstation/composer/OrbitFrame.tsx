import { useLayoutEffect, useRef, useState } from 'react';

/** The send key's middle, this far in from the right and the bottom; the line turns about it. */
export const ORBIT = 24;
const TURN = 2;

/** One line, as the attractor beside it is one line: in from the right along the top, down the left where her rule comes
 *  down, along the foot, round the send key and up, where it thins out before it would close. */
function orbit(w: number, h: number) {
  const quarter = Math.PI / 2;
  const top = w - TURN;
  const left = h - TURN * 2;
  const foot = w - TURN - ORBIT;
  const leftAt = top + quarter * TURN;
  const footAt = leftAt + left + quarter * TURN;
  const turnAt = footAt + foot;
  const t = TURN - 0.5;
  const o = ORBIT - 0.5;
  return {
    d: `M${w} .5H${TURN}A${t} ${t} 0 0 0 .5 ${TURN}V${h - TURN}A${t} ${t} 0 0 0 ${TURN} ${h - 0.5}H${w - ORBIT}A${o} ${o} 0 0 0 ${w - 0.5} ${h - ORBIT}`,
    up: `M${w - 0.5} ${h - ORBIT}V0`,
    length: turnAt + quarter * ORBIT,
    left: (y: number) => leftAt + Math.max(0, Math.min(left, y - TURN)),
    foot: (x: number) => footAt + Math.max(0, Math.min(foot, x - TURN)),
    turn: turnAt + (quarter * ORBIT) / 2,
  };
}

/** The strands that leave the line to wind closer round the key, and come back to it. */
function winding(w: number, h: number) {
  const cx = w - ORBIT;
  const cy = h - ORBIT;
  return [1, 2, 3, 4].map((k) => {
    const r = ORBIT - 0.5 - k * 2.1;
    const from = w - ORBIT - 26 - (5 - k) * 17;
    const to = h - ORBIT - 10 - (5 - k) * 9;
    return `M${from} ${h - 0.5}C${from + (cx - from) * 0.55} ${h - 0.5} ${cx - r * 0.7} ${cy + r} ${cx} ${cy + r}A${r} ${r} 0 0 0 ${cx + r} ${cy}C${cx + r} ${cy - r * 0.7} ${w - 0.5} ${to + (cy - to) * 0.45} ${w - 0.5} ${to}`;
  });
}

/** A line taken back: the way it shares with the first one, and where it goes another way, wider round the key and up past
 *  the frame. */
function parting(w: number, h: number) {
  const y = h - 0.5;
  const t = TURN - 0.5;
  const from = w - ORBIT - 40;
  return {
    shared: `M${w} .5H${TURN}A${t} ${t} 0 0 0 .5 ${TURN}V${h - TURN}A${t} ${t} 0 0 0 ${TURN} ${y}H${from}`,
    other: `M${from} ${y}H${w - 18}C${w + 4} ${y} ${w + 11} ${y - 12} ${w + 11} ${y - 34}V${Math.min(34, h * 0.4)}C${w + 11} 8 ${w + 20} -8 ${w + 21} -24`,
  };
}

interface Light { at: number; reach: number; on: boolean }

/** Where the light rests: beside the line being written, under the key the focus is on, or nowhere. */
function lightOf(form: HTMLElement, frame: DOMRect, scale: number, path: ReturnType<typeof orbit>): Light | null {
  const on = document.activeElement as HTMLElement | null;
  // Among the models it stands beside the row pointed at (modelDeck.css): one light, never two.
  if (!on || !form.contains(on) || on.closest('.ws2-deck')) return null;
  const box = on.getBoundingClientRect();
  if (on instanceof HTMLTextAreaElement) {
    const from = path.left((box.top - frame.top) / scale + 14);
    const to = path.left((box.bottom - frame.top) / scale - 14);
    return { at: (from + to) / 2, reach: to - from, on: true };
  }
  if (on.closest('.ws2-send-box')) return { at: path.turn, reach: ORBIT * 1.5, on: true };
  // A panel that is open over a key still belongs to it.
  const key = on.closest('.ws2-think-slot')?.querySelector('.ws2-think-key') ?? on;
  const at = key.getBoundingClientRect();
  return { at: path.foot((at.left + at.width / 2 - frame.left) / scale), reach: Math.max(18, at.width / scale - 8), on: true };
}

export function OrbitFrame() {
  const ref = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 432, h: 116 });
  const [light, setLight] = useState<Light>({ at: 0, reach: 0, on: false });
  const path = orbit(size.w, size.h);
  const part = parting(size.w, size.h);

  useLayoutEffect(() => {
    const svg = ref.current;
    const form = svg?.closest('form');
    if (!svg || !form) return undefined;
    const look = () => {
      const frame = svg.getBoundingClientRect();
      // Its own size: while the room is being drawn in, the composer is still a little smaller on the screen.
      const w = svg.clientWidth;
      const h = svg.clientHeight;
      if (!w || !h) return;
      setSize((was) => (was.w === w && was.h === h ? was : { w, h }));
      const next = lightOf(form, frame, frame.width / w, orbit(w, h));
      setLight((was) => (next ? (was.on && was.at === next.at && was.reach === next.reach ? was : next) : was.on ? { ...was, on: false } : was));
    };
    look();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(look);
    observer?.observe(svg);
    const later = () => requestAnimationFrame(look);
    form.addEventListener('focusin', look);
    form.addEventListener('focusout', later);
    return () => {
      observer?.disconnect();
      form.removeEventListener('focusin', look);
      form.removeEventListener('focusout', later);
    };
  }, []);

  const dash = (reach: number) => ({ strokeDasharray: `${reach} ${path.length * 2}`, strokeDashoffset: reach / 2 - light.at });
  return (
    <svg ref={ref} className="ws2-orbit" data-lit={light.on || undefined}>
      <defs>
        <linearGradient id="ws2-orbit-come" gradientUnits="userSpaceOnUse" x1={size.w} x2={size.w + 34} y1="0" y2="0">
          <stop offset="0" stopOpacity=".56" /><stop offset="1" stopOpacity="0" />
        </linearGradient>
        <linearGradient id="ws2-orbit-go" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1={size.h - ORBIT} y2="6">
          <stop offset="0" stopOpacity=".56" /><stop offset="1" stopOpacity="0" />
        </linearGradient>
        <linearGradient id="ws2-orbit-part" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1={size.h - 20} y2="-26">
          <stop offset="0" stopOpacity=".95" /><stop offset=".55" stopOpacity=".6" /><stop offset="1" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path className="come" d={`M${size.w} .5h34`} stroke="url(#ws2-orbit-come)" />
      <path className="way" d={path.d} />
      <path className="come" d={path.up} stroke="url(#ws2-orbit-go)" />
      <path className="shared" d={part.shared} />
      <path className="parting" pathLength={1} d={part.other} stroke="url(#ws2-orbit-part)" />
      <g className="winding">{winding(size.w, size.h).map((d) => <path key={d} d={d} />)}</g>
      <g className="light">
        <path className="glow" d={path.d} style={dash(light.reach * 0.8)} />
        {[1.3, 1, 0.7, 0.4].map((part) => <path key={part} className="ray" d={path.d} style={dash(light.reach * part)} />)}
      </g>
    </svg>
  );
}
