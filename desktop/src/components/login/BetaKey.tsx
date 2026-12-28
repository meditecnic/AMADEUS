import type { CSSProperties } from 'react';

/*
 * β: what stands in the key's dial (KeyGlyph's box, 64 across, its ring at 23 about the middle) is an arrow and one
 * light. While the password is checked the light goes round on the ring. Accepted, it converges: five arms wind in
 * from outside the ring like a ripple closing, each a golden ratio smaller for every whole turn, and the arm on the
 * field's side carries the light on; two turns in from the ring it is at 23/φ², which is where the check begins.
 * Refused, it does not: the arms get part of the way, lose hold and go to pieces outwards, and the light is thrown
 * off; the pieces hang there until the refusal is over. The key's image is split in red and teal as a projection is;
 * the split closes as the ripple does, and opens as it breaks. Strokes start as they are mounted (SalieriLogin.css).
 */
const PHI = (1 + Math.sqrt(5)) / 2;
const ARMS = 5;

/** Along `radius` from `a` to `b`, in turns; 0 is the ring's left, and it runs anticlockwise. */
function wind(a: number, b: number, shift = 0, radius = (t: number) => 23 * PHI ** -t): string {
  const n = Math.ceil((b - a) * 72);
  return Array.from({ length: n + 1 }, (_, i) => {
    const t = a + ((b - a) * i) / n;
    const r = radius(t);
    const at = (t + shift) * 2 * Math.PI;
    return `${i ? 'L' : 'M'}${(32 - r * Math.cos(at)).toFixed(2)} ${(32 + r * Math.sin(at)).toFixed(2)}`;
  }).join('');
}
const RIPPLE = Array.from({ length: ARMS }, (_, k) => wind(-0.42, 0.95, k / ARMS));
const LIGHT = wind(-0.42, 2);
const ORBIT = wind(0, 1, 0, () => 23);
/** In as far as three fifths of a turn past the ring, then out again, faster than it came. */
const THROWN = wind(-0.42, 1.1, 0, (t) => 23 * PHI ** (t < 0.6 ? -t : -0.6 + (t - 0.6) * 3.6));
/** The light's trail, laid one over another: how much of the way each covers, how strong it is. */
const TRAIL = [[0.17, 0.3], [0.13, 0.35], [0.095, 0.4], [0.065, 0.5], [0.04, 1]];

const ripple = <g className="ripple">{RIPPLE.map((d, k) => <path key={k} d={d} stroke="url(#bt-ripple)" pathLength={1} style={{ '--k': k } as CSSProperties} />)}</g>;
const light = (d: string) => (
  <g className="run">
    {TRAIL.map(([long, strong]) => <path key={long} d={d} className="light" pathLength={1} style={{ '--long': long, '--strong': strong } as CSSProperties} />)}
  </g>
);

/** What is left of the ripple once it has broken: pieces of rings, each farther out the less of it there is. They
 *  come off the ring, hang about the key for as long as it stays refused, and are gathered into the ring again. */
const WRECK = [[27.5, 14, 82], [27.5, 151, 58], [27.5, 262, 70], [34.5, 72, 44], [34.5, 196, 62], [34.5, 318, 34], [41, 28, 30], [41, 128, 22], [41, 238, 42], [48, 100, 15], [48, 214, 20], [48, 340, 26]]
  .map(([r, from, over]) => {
    const at = (deg: number) => `${(32 + r * Math.cos((deg * Math.PI) / 180)).toFixed(2)} ${(32 + r * Math.sin((deg * Math.PI) / 180)).toFixed(2)}`;
    return { d: `M${at(from)}A${r} ${r} 0 0 1 ${at(from + over)}`, ring: Math.round((r - 27.5) / 6.8), back: 23 / r, turn: over };
  });

/** `refused`: 0, or a number that is new for each refusal. */
export function BetaKey({ busy, admitted, refused }: { busy: boolean; admitted: boolean; refused: number }) {
  return (
    <>
      <radialGradient id="bt-ripple" gradientUnits="userSpaceOnUse" cx="32" cy="32" r="28.2">
        <stop offset=".5" stopOpacity="0" /><stop offset=".68" stopOpacity=".5" /><stop offset=".84" /><stop offset=".95" /><stop offset="1" stopOpacity=".3" />
      </radialGradient>
      {busy && <g className="bt-checking">{light(ORBIT)}</g>}
      <g className={`bt-wreck${refused ? ' is-out' : ''}`}>
        {WRECK.map(({ d, ring: k, back, turn }) => <path key={d} d={d} style={{ '--k': k, '--back': back, '--turn': `${-turn}deg` } as CSSProperties} />)}
      </g>
      {admitted ? (
        <g className="bt-accepted">
          {ripple}
          {light(LIGHT)}
          <path d="M23.2 32.2L29 38L41.4 25.6" className="check" pathLength={1} />
        </g>
      ) : (
        <g key={refused} className={refused ? 'bt-refused' : undefined}>
          <path d="M23.5 32h16M34 26.5l5.5 5.5-5.5 5.5" className="arrow" />
          {refused > 0 && <>{ripple}{light(THROWN)}</>}
        </g>
      )}
    </>
  );
}
