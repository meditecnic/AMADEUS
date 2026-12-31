import { useId, useState, type FocusEvent } from 'react';
import { penCurl } from './penStroke';
import { focusShows } from './Tip';
import './memoryMark.css';

/*
 * 记忆: two strokes of the pen curling in on one point (memoryMark.css). SG prints them in plaster over a teal and a wine
 * that are a hair out of register; β's have caught fire. Both are in the drawing, as for the rings (PenRing.tsx). Ten
 * units to the settings dial's one, about the middle.
 */

const PRINTED = [penCurl(-60, 130, 15), penCurl(120, 130, 15)];
const BURNT = [penCurl(-60, 130, 18), penCurl(120, 130, 18)];

/** Pointed at, the mark winds back once and always finishes the turn, however briefly it was pointed at. */
export function useWinding() {
  const [winding, setWinding] = useState(false);
  return {
    winding,
    onWound: () => setWinding(false),
    over: {
      onPointerEnter: () => setWinding(true),
      onFocus: (event: FocusEvent<HTMLElement>) => { if (focusShows(event.currentTarget)) setWinding(true); },
    },
  };
}

export function MemoryMark({ winding, onWound }: { winding: boolean; onWound: () => void }) {
  const id = useId().replace(/[^\w-]/g, '');
  return (
    <svg
      className={`ws2-engram${winding ? ' is-winding' : ''}`}
      viewBox="-160 -160 320 320"
      aria-hidden="true"
      focusable="false"
      onAnimationEnd={(event) => { if (event.animationName === 'ws2-engram-wound') onWound(); }}
    >
      <defs>
        <radialGradient id={`${id}l`}>
          <stop offset=".24" stopColor="#eef4f1" stopOpacity=".62" /><stop offset=".45" stopColor="#eef4f1" stopOpacity=".29" />
          <stop offset=".7" stopColor="#eef4f1" stopOpacity=".08" /><stop offset="1" stopColor="#eef4f1" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}a`} gradientUnits="userSpaceOnUse" cx="0" cy="0" r="138">
          <stop offset=".36" stopColor="#ffc894" /><stop offset=".62" stopColor="#ea8a4a" /><stop offset="1" stopColor="#a9603a" />
        </radialGradient>
        <radialGradient id={`${id}b`} gradientUnits="userSpaceOnUse" cx="0" cy="0" r="138">
          <stop offset=".36" stopColor="#ff9062" /><stop offset=".6" stopColor="#ec4e2d" /><stop offset="1" stopColor="#b5301e" />
        </radialGradient>
        <radialGradient id={`${id}h`}>
          <stop offset=".2" stopColor="#ff4a34" stopOpacity=".8" /><stop offset="1" stopColor="#ff4632" stopOpacity="0" />
        </radialGradient>
        <clipPath id={`${id}c`}>{BURNT.map((stroke) => <path key={stroke.shape} d={stroke.shape} />)}</clipPath>
      </defs>
      <g className="eg-printed">
        <circle className="eg-light" r="50" fill={`url(#${id}l)`} />
        <g className="eg-plate teal"><path className="eg-arms" d={PRINTED[1].shape} /><circle r="17" /></g>
        <g className="eg-plate wine"><path className="eg-arms" d={PRINTED[0].shape} /><circle r="17" /></g>
        <g className="eg-arms">{PRINTED.map((stroke) => <path key={stroke.shape} d={stroke.shape} />)}</g>
      </g>
      <g className="eg-burnt">
        <circle className="eg-halo" r="46" fill={`url(#${id}h)`} />
        <g className="eg-arms">
          <path d={BURNT[0].shape} fill={`url(#${id}a)`} />
          <path d={BURNT[1].shape} fill={`url(#${id}b)`} />
          <g clipPath={`url(#${id}c)`}>
            {['glow', 'fire', 'head'].map((part) => (
              <g key={part} className={`eg-spark ${part}`}>{BURNT.map((stroke) => <path key={stroke.spine} d={stroke.spine} pathLength={1} />)}</g>
            ))}
          </g>
        </g>
      </g>
      <circle className="eg-point" r="17" />
    </svg>
  );
}
