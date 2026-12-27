import type { CSSProperties } from 'react';
import { gearOutline } from './drafting';

/*
 * The send key, one for each sheet (the login keeps its own dial):
 *  - Steins;Gate: a clock hand on a toothed bezel. Every key you press winds the bezel on by one tooth, a ratchet
 *    rather than a count; hovering nudges the hand, pressing lets it tick forward. In stop mode the bezel holds
 *    still and the hand converges into a solid square.
 *  - β: the fixed point the console's line winds round (OrbitFrame.tsx). The arrow is a filament: cold while there is
 *    nothing to send, warming as the line grows. In stop mode the loose rounds settle into one ring about a square.
 * Styles in log.css. `wound` is the number of keys pressed in this composer; `length` the characters in the line.
 */
const BEZEL = gearOutline(24, 26.5);

export function SendKey({
  worldline,
  wound,
  length,
  mode = 'send',
}: {
  worldline: 'steins_gate' | 'beta';
  wound: number;
  length: number;
  mode?: 'send' | 'stop';
}) {
  if (worldline === 'beta') {
    const warm = length ? Math.min(1, 0.45 + length / 40) : 0;
    return (
      <svg viewBox="0 0 64 64" className="ws2-key is-orbit" data-mode={mode} aria-hidden="true" style={{ '--warm': warm } as CSSProperties}>
        <g className="rounds">
          <ellipse cx="31.4" cy="32.4" rx="28" ry="25" transform="rotate(-34 32 32)" />
          <ellipse cx="32.4" cy="31.8" rx="25.4" ry="22.6" transform="rotate(-22 32 32)" />
          <ellipse cx="31.8" cy="32" rx="22.6" ry="20.4" transform="rotate(-46 32 32)" />
        </g>
        <path className="arrow" d="M21 32H43M36.5 25.5L43 32l-6.5 6.5" />
        <path className="arrow glow" d="M21 32H43M36.5 25.5L43 32l-6.5 6.5" />
        <path className="arrow hot" d="M21 32H43M36.5 25.5L43 32l-6.5 6.5" />
        <circle cx="32" cy="32" r="24" className="round" />
        <rect x="26" y="26" width="12" height="12" rx="1" className="stop-square" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 64 64" className="ws2-key is-clock" data-mode={mode} aria-hidden="true">
      <circle cx="32" cy="32" r="31" className="halo" />
      <g transform="translate(32 32)">
        <g className="bezel" style={{ '--wind': `${wound * 15}deg` } as CSSProperties}><path d={BEZEL} /></g>
        <circle r="19.5" className="face" />
        {/* XII, VI and IX; III is where the hand points */}
        <path className="ticks" d="M0 -17.5V-14.5M0 14.5V17.5M-17.5 0H-14.5" />
      </g>
      {/* the stage clock's hour hand, a tapered blade, pointing at III */}
      <g className="hand">
        <path d="M17.5 29.7L41 30.5L49.5 32L41 33.5L17.5 34.3Z" />
        <circle cx="24.5" cy="32" r="3.4" className="pivot" />
      </g>
      <rect x="25.5" y="25.5" width="13" height="13" rx="1" className="stop-square" />
    </svg>
  );
}
