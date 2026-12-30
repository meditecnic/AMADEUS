import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { chalkOn, type Chalk } from './sectionChalk';
import { GROUND, LINES } from './sectionLines';
import { Threads } from './sectionThreads';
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
 *  to page the old name leaves as the new one is written; SG's is chalk, and comes off the board as dust (sectionChalk.ts). */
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
  const wall = useRef<HTMLDivElement>(null);
  const board = useRef<HTMLCanvasElement>(null);
  const dust = useRef<Chalk | null>(null);

  useLayoutEffect(() => {
    const name = wall.current?.querySelector<SVGSVGElement>('svg[class*=is-gone]');
    if (!chalk || !turned || !name || !board.current) return;
    dust.current ??= chalkOn(board.current);
    dust.current?.crumble(name, back);
  }, [seq, chalk, turned, back]);
  const threads = useRef<Threads | null>(null);
  useLayoutEffect(() => {
    const kind = document.documentElement.dataset.beta;
    const name = wall.current?.querySelector<SVGSVGElement>('svg[class*=is-gone]');
    const canvas = wall.current?.querySelector<HTMLCanvasElement>('canvas.threads');
    if (chalk || !turned || !name || !canvas || !kind) return;
    threads.current ??= new Threads(canvas);
    threads.current.loosen(name, kind === 'a' ? wall.current!.querySelector<SVGSVGElement>('svg:not(.defs, [class*=is-gone])') : null, back);
  }, [seq, chalk, turned, back]);
  useLayoutEffect(() => () => dust.current?.stop(), []);

  return (
    <div ref={wall} className="ws2-name-wall" data-surface="page-name" aria-hidden="true">
      <svg className="defs">
        <linearGradient id="ws2-name-sg" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="0" y2="0"><stop offset="0" stopColor="#e6eef2" stopOpacity=".56" /><stop offset="1" stopColor="#c3d2da" stopOpacity=".24" /></linearGradient>
        <linearGradient id="ws2-name-beta" gradientUnits="userSpaceOnUse" spreadMethod="reflect" x1="0" y1="-690" x2="420" y2="0"><stop offset="0" stopColor="#f0875a" stopOpacity=".9" /><stop offset=".36" stopColor="#c44a2c" stopOpacity=".74" /><stop offset=".56" stopColor="#f29a6c" stopOpacity=".8" /><stop offset="1" stopColor="#a83a24" stopOpacity=".58" /></linearGradient>
        {/* The feet go over into the frame's line. */}
        <linearGradient id="ws2-name-fade" gradientUnits="userSpaceOnUse" x1="0" y1="-190" x2="0" y2="-13"><stop offset="0" stopColor="#fff" /><stop offset="1" stopColor="#fff" stopOpacity=".16" /></linearGradient>
        <mask id="ws2-name-foot" maskUnits="userSpaceOnUse" x="-100" y="-800" width="7000" height="900"><rect x="-100" y="-800" width="7000" height="900" fill="url(#ws2-name-fade)" /></mask>
      </svg>
      <canvas ref={board} />
      <canvas className="threads" />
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
