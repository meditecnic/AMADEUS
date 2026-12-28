import type { CSSProperties } from 'react';

/** Chips off the line where it gives way: how they are cut, how far each flies, how much it turns. */
const CHIPS: [string, number, number, number][] = [
  ['M-1 -1L2.4 -1.6L1 .8Z', -13, -15, -140], ['M0 0L2 -1L2.6 .7Z', 5, -21, 200], ['M-1 0L1.4 -.9L.6 1.2Z', 17, -11, 160], ['M0 0L1.6 -.6L1 .9Z', 11, 8, -90],
];

/** Steins;Gate: a field's line in two halves, for when it is refused (.sl-snap in SalieriLogin.css). */
export function Snap() {
  return (
    <span className="sl-snap" aria-hidden="true">
      <i className="a" /><i className="b" />
      <svg>{CHIPS.map(([d, x, y, r]) => <path key={d} d={d} style={{ '--x': `${x}px`, '--y': `${y}px`, '--r': `${r}deg` } as CSSProperties} />)}</svg>
    </span>
  );
}
