import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { chalkOn } from './sectionChalk';
import { METAL, lightOn } from './sectionLight';
import { GROUND, LINES } from './sectionLines';
import type { Remains } from './sectionRemains';
import { MENU_SECTIONS, type MenuSection } from './SystemMenu';
import './sectionWord.css';

/** How far the pen runs along the frame's line before the name and after it, in 1/1000 em. */
const BEFORE = 180;
const AFTER = 700;

const placeOf = (section: MenuSection) => MENU_SECTIONS.findIndex((s) => s.key === section);

/** The name as one line that leaves the frame's lower line, goes up round every letter and comes back down to it. Between
 *  the letters' feet the frame's own line is the line. */
function Name({ section, back, turned, leaving, onGone }: {
  section: MenuSection;
  /** Written from its end: the list was gone up. */
  back: boolean;
  /** Written in place of another. */
  turned: boolean;
  leaving?: 'on' | 'back' | 'shut';
  onGone?: () => void;
}) {
  const { w, len, line, holes } = LINES[section];
  const all = BEFORE + len + AFTER;
  const along = (at: number, length: number) => ({ '--at': (BEFORE + at) / all, '--len': length / all }) as CSSProperties;
  const run = `M${-BEFORE} ${GROUND}${line.replace('M', 'L')}L${w + AFTER} ${GROUND}`;
  return (
    <svg
      viewBox="0 -1000 1000 1000"
      className={[back && 'is-back', turned && 'is-turned', leaving && `is-gone-${leaving}`].filter(Boolean).join(' ')}
      onAnimationEnd={(e) => { if (e.animationName.startsWith('ws2-name-gone')) onGone?.(); }}
    >
      <g className="name" mask="url(#ws2-name-foot)">
        <path pathLength={1} d={line} style={along(0, len)} />
        {holes.map((h) => <path key={h.d} pathLength={1} d={h.d} style={along(h.at, h.len)} />)}
      </g>
      {leaving ? null : (
        <g className="fresh">
          <path pathLength={1} d={run} />
          <path className="nib" pathLength={1} d={run} />
        </g>
      )}
    </svg>
  );
}

/** The open system page's English name, along the foot of the page on the frame's line, behind everything. Going from page
 *  to page the old name goes and the new one is written: SG's is chalk, and comes off the board as dust (sectionChalk.ts);
 *  β's is light, and comes loose as points of it (sectionLight.ts). */
export function SectionWord({ section, open, chalk }: { section: MenuSection; open: boolean; chalk: boolean }) {
  const now = open ? section : null;
  const [shown, setShown] = useState({ now, back: false, turned: false, old: null as MenuSection | null, oldBack: false, oldTurned: false, seq: 0 });
  if (now !== shown.now) {
    const turned = Boolean(now && shown.now);
    setShown({
      now, turned, back: turned && placeOf(now!) < placeOf(shown.now!),
      old: shown.now, oldBack: shown.back, oldTurned: shown.turned, seq: shown.seq + 1,
    });
  }
  const { back, turned, seq } = shown;
  const reduced = useReducedMotion();
  const old = reduced ? null : shown.old;
  const empty = !shown.now && !old;
  const wall = useRef<HTMLDivElement>(null);
  const board = useRef<HTMLCanvasElement>(null);
  const remains = useRef<Remains | null>(null);

  useLayoutEffect(() => {
    remains.current = board.current && (chalk ? chalkOn : lightOn)(board.current);
    return () => remains.current?.stop();
  }, [chalk, empty]);
  useLayoutEffect(() => {
    const name = wall.current?.querySelector<SVGSVGElement>('svg[class*=is-gone]');
    if (turned && name) remains.current?.take(name, back);
  }, [seq, turned, back]);

  return (
    <div ref={wall} className="ws2-name-wall" data-surface="page-name" aria-hidden="true">
      <svg className="defs">
        <linearGradient id="ws2-name-sg" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="0" y2="0"><stop offset="0" stopColor="#e6eef2" stopOpacity=".56" /><stop offset="1" stopColor="#c3d2da" stopOpacity=".24" /></linearGradient>
        <linearGradient id="ws2-name-beta" gradientUnits="userSpaceOnUse" spreadMethod="reflect" x1={METAL.from[0]} y1={METAL.from[1]} x2={METAL.to[0]} y2={METAL.to[1]}>{METAL.stops.map(([at, ink, strong]) => <stop key={at} offset={at} stopColor={`rgb(${ink.join(' ')})`} stopOpacity={strong} />)}</linearGradient>
        {/* The feet go over into the frame's line. */}
        <linearGradient id="ws2-name-fade" gradientUnits="userSpaceOnUse" x1="0" y1="-190" x2="0" y2="-13"><stop offset="0" stopColor="#fff" /><stop offset="1" stopColor="#fff" stopOpacity=".16" /></linearGradient>
        <mask id="ws2-name-foot" maskUnits="userSpaceOnUse" x="-100" y="-800" width="7000" height="900"><rect x="-100" y="-800" width="7000" height="900" fill="url(#ws2-name-fade)" /></mask>
      </svg>
      {empty ? null : <canvas key={chalk ? 'chalk' : 'light'} ref={board} className={shown.now ? undefined : 'is-shut'} />}
      {old ? (
        <Name
          key={seq - 1} section={old} back={shown.oldBack} turned={shown.oldTurned} leaving={!shown.now ? 'shut' : back ? 'back' : 'on'}
          onGone={() => setShown((s) => (s.seq === seq ? { ...s, old: null } : s))}
        />
      ) : null}
      {shown.now ? <Name key={seq} section={shown.now} back={back} turned={turned} /> : null}
    </div>
  );
}
