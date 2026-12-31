import { gearOutline } from './drafting';

export { PencilRing } from './PenRing';

/*
 * Parts of the header band, the sheet's top margin (styles in topbar.css).
 * MEMORY and SYSTEM are one pair of keys: a drawn glyph and a word. MEMORY's is in MemoryMark.tsx; SYSTEM is the
 * original settings page's gear dial. The key whose page is open is ringed by hand (PenRing.tsx).
 */

const DIAL = gearOutline(16, 11.2);

/** The settings dial: a toothed ring that turns a tooth when pointed at, a face and its index. */
export function GearDial() {
  return (
    <svg className="ws2-dial" viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <g transform="translate(16 16)">
        <g className="dl-teeth"><path d={DIAL} fill="none" stroke="currentColor" strokeWidth="1" /></g>
        <circle r="6" fill="none" stroke="var(--ws-accent)" strokeWidth="1.2" />
        <path d="M0 -1.5V-6" stroke="var(--ws-accent)" strokeWidth="1.2" strokeLinecap="round" />
        <circle r="1.6" fill="currentColor" />
      </g>
    </svg>
  );
}

/** A new node on the worldline: a ring on the spine with a cross in it. */
export function NewNode() {
  return (
    <svg className="ws2-new-node" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 6.2V13.8M6.2 10H13.8" />
    </svg>
  );
}

/** The search glyph, drawn like the rest: a lens and its handle. */
export function Lens() {
  return (
    <svg className="ws2-lens" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <circle cx="6.8" cy="6.8" r="4.6" />
      <path d="M10.3 10.3L14 14" />
    </svg>
  );
}
