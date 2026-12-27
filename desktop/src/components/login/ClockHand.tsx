import type { CSSProperties } from 'react';

/*
 * Steins;Gate: what stands in the key's dial (KeyGlyph's box, 64 across, its ring at 23 about the middle) is a clock
 * hand pointing at III, a needle drawn out to a point at both ends, the shorter behind. It ticks round while the
 * password is checked, and runs back a whole turn when it is refused. Accepted, it goes round once; the dial is
 * graduated behind it, sixty to the turn, each mark struck in red and cooling to white; and the hand, which was two
 * lying together, opens into the check: needles, 45° each, square at the joint. Styles in SalieriLogin.css.
 */
const MARKS = Array.from({ length: 60 }, (_, i) => i);

export function ClockHand({ admitted }: { admitted: boolean }) {
  return (
    <>
      {admitted && MARKS.map((i) => (
        <path key={i} d={`M53.4 32h${i % 5 ? -1.9 : -3.4}`} transform={`rotate(${i * 6} 32 32)`} className="mark" style={{ '--i': i } as CSSProperties} />
      ))}
      {/* the hand is drawn about its own pivot */}
      <g className="hand">
        <g className="turn">
          <path d="M-13.5 0L0 -1.3V1.3Z" className="tail" />
          <path d="M-1.5 -1.5H1.5L10.5 0L1.5 1.5H-1.5Z" className="short" />
          <path d="M-1.5 -1.5H1.5L20.5 0L1.5 1.5H-1.5Z" className="long" />
          <circle r="2.3" className="hub" />
        </g>
      </g>
    </>
  );
}
