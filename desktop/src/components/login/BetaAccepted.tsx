import type { CSSProperties } from 'react';

/*
 * β: the key when it has let you in (KeyGlyph's box, 64 across, its ring at 23 about the middle). Five arms wind in
 * from outside the ring like a ripple closing, each a golden ratio smaller for every whole turn, and fade towards the
 * middle. The arm on the field's side carries the light on: two turns in from the ring it is at 23/φ², which is where
 * the check begins. Mounted on acceptance, so the strokes start then (SalieriLogin.css).
 */
const PHI = (1 + Math.sqrt(5)) / 2;
const ARMS = 5;

/** From `a` to `b`, in turns; 0 is the ring's left, and it runs anticlockwise. */
function wind(a: number, b: number, shift = 0): string {
  const n = Math.ceil((b - a) * 72);
  return Array.from({ length: n + 1 }, (_, i) => {
    const t = a + ((b - a) * i) / n;
    const r = 23 * PHI ** -t;
    const at = (t + shift) * 2 * Math.PI;
    return `${i ? 'L' : 'M'}${(32 - r * Math.cos(at)).toFixed(2)} ${(32 + r * Math.sin(at)).toFixed(2)}`;
  }).join('');
}
const RIPPLE = Array.from({ length: ARMS }, (_, k) => wind(-0.42, 0.95, k / ARMS));
const LIGHT = wind(-0.42, 2);
/** The light's trail, laid one over another: how much of the way each covers, how strong it is. */
const TRAIL = [[0.17, 0.3], [0.13, 0.35], [0.095, 0.4], [0.065, 0.5], [0.04, 1]];

export function BetaAccepted() {
  return (
    <g className="bt-accepted">
      <radialGradient id="bt-ripple" gradientUnits="userSpaceOnUse" cx="32" cy="32" r="28.2">
        <stop offset=".5" stopOpacity="0" /><stop offset=".68" stopOpacity=".5" /><stop offset=".84" /><stop offset=".95" /><stop offset="1" stopOpacity=".3" />
      </radialGradient>
      <g className="ripple">{RIPPLE.map((d, k) => <path key={k} d={d} stroke="url(#bt-ripple)" pathLength={1} />)}</g>
      {TRAIL.map(([long, strong]) => <path key={long} d={LIGHT} className="light" pathLength={1} style={{ '--long': long, '--strong': strong } as CSSProperties} />)}
      <path d="M23.2 32.2L29 38L41.4 25.6" className="check" pathLength={1} />
    </g>
  );
}
