/*
 * The way back down to the latest line, one for each sheet (log.css):
 *  - Steins;Gate: the send key's clock hand (SendKey.tsx), swung from III down to VI. With something new below it is red.
 *  - β: a thread of light let down onto the line below, and the ripple where it touches. With something new it burns.
 */
export function LatestKey({ worldline }: { worldline: 'steins_gate' | 'beta' }) {
  if (worldline === 'beta') {
    return (
      <svg viewBox="0 0 40 46" className="is-thread" aria-hidden="true" focusable="false">
        <defs>
          <linearGradient id="ws2-latest-thread" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="36">
            <stop offset="0" stopOpacity="0" /><stop offset=".6" /><stop offset="1" className="lit" />
          </linearGradient>
        </defs>
        {[5.5, 11, 17].map((r) => <ellipse key={r} cx="20" cy="38.5" rx={r} ry={r * 0.32} className="ring" />)}
        <g className="drop">
          <path className="thread" d="M19.99 0L20.01 36" pathLength={1} stroke="url(#ws2-latest-thread)" />
          <path className="tip" d="M16.2 32.2L20 36l3.8-3.8" />
        </g>
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 40 46" className="is-hand" aria-hidden="true" focusable="false">
      <path className="ticks" d="M20 40V44M12.9 38.7L11.5 42.4M27.1 38.7L28.5 42.4" />
      <g className="hand">
        <path d="M20 2.5L21.9 13L20 37L18.1 13Z" />
        <circle cx="20" cy="13" r="2.7" />
      </g>
    </svg>
  );
}
