import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { DraftWord } from './DraftWord';
import { MENU_SECTIONS, type MenuSection } from './SystemMenu';
import { LETTERS, WORDS } from './sectionLetters';
import { GROUND, LINES } from './sectionLines';
import './sectionWord.css';

const ORDER = Object.keys(WORDS) as MenuSection[];

/** The widest name sets the measure every name is spread to in one of the trials. */
const MEASURE = 6049;

function Word({ section, leaving }: { section: MenuSection; leaving?: boolean }) {
  const place = document.documentElement.dataset.word;
  const { text, w: own, at } = WORDS[section];
  const spread = place === '5';
  const w = spread ? MEASURE : own;
  // spread: the first letter keeps the left edge, the last the right, and what is left over is shared out between them
  const gap = spread ? (MEASURE - own) / (text.length - 1) : 0;
  return (
    <svg className={leaving ? 'is-leaving' : undefined} viewBox={`0 -700 ${w} 720`} style={{ '--w': w / 1000, '--n': text.length } as CSSProperties}>
      {[...text].map((c, i) => (
        <g key={i} transform={`translate(${at[i] + gap * i} 0)`}>
          <g className="l" style={{ '--i': i } as CSSProperties}>
            <path className="b" pathLength={1} d={LETTERS[c]} />
            <path className="a" pathLength={1} d={LETTERS[c]} />
            <path className="h" pathLength={1} d={LETTERS[c]} />
          </g>
        </g>
      ))}
    </svg>
  );
}

/** One line from the window's edge, up round every letter and on along the ground to the line under her name. */
function LineWord({ section, back, leaving }: { section: MenuSection; back: boolean; leaving?: 'on' | 'back' }) {
  const ref = useRef<SVGSVGElement>(null);
  const [run, setRun] = useState<{ k: number; from: number; to: number } | null>(null);
  useLayoutEffect(() => {
    const svg = ref.current;
    if (!svg) return;
    const measure = () => {
      const style = getComputedStyle(svg);
      const k = parseFloat(style.fontSize) / 1000;
      const left = parseFloat(style.paddingLeft);
      setRun({ k, from: -left / k, to: (svg.getBoundingClientRect().width - left) / k });
    };
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(svg);
    return () => watch.disconnect();
  }, []);
  const { w, len, line, holes } = LINES[section];
  const all = run ? len - run.from + run.to - w : 1;
  const d = run ? `M${run.from.toFixed(1)} ${GROUND}${line}L${run.to.toFixed(1)} ${GROUND}` : '';
  return (
    <svg ref={ref} className={`line${back ? ' in-back' : ''}${leaving ? ` out-${leaving}` : ''}`} style={{ '--at': 0, '--len': 1 } as CSSProperties}>
      {run ? (
        <g style={{ transform: `scale(${run.k}) translateY(${-GROUND}px)`, '--px': 1 / run.k } as CSSProperties}>
          <path pathLength={1} d={d} />
          {holes.map((h) => <path key={h.at} pathLength={1} d={h.d} style={{ '--at': (h.at - run.from) / all, '--len': h.len / all } as CSSProperties} />)}
          <path className="glow" pathLength={1} d={d} />
          <path className="glow tip" pathLength={1} d={d} />
        </g>
      ) : null}
    </svg>
  );
}

/** The open page's English name, in outline on the wall behind everything. Turning the page, the pen's line runs out of the
 *  old name and into the new one, the way the list was gone through. */
export function SectionWord({ section, open }: { section: MenuSection; open: boolean }) {
  const now = open ? section : null;
  const [shown, setShown] = useState<{ now: MenuSection | null; old: MenuSection | null; seq: number; back: boolean; was: boolean }>({ now, old: null, seq: 0, back: false, was: false });
  if (now !== shown.now) {
    setShown({ now, old: shown.now, seq: shown.seq + 1, was: shown.back, back: Boolean(now && shown.now && ORDER.indexOf(now) < ORDER.indexOf(shown.now)) });
  }
  const line = document.documentElement.dataset.word === '8';
  return (
    <div className={`ws2-word${shown.back ? ' is-back' : ''}${shown.old && shown.now ? ' is-turned' : ''}`} aria-hidden="true">
      <svg className="defs">
        <linearGradient id="ws2-word-sg" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="0" y2="0"><stop offset="0" stopColor="#e6eef2" stopOpacity=".56" /><stop offset="1" stopColor="#c3d2da" stopOpacity=".24" /></linearGradient>
        <linearGradient id="ws2-word-beta" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="240" y2="0"><stop offset="0" stopColor="#f0875a" stopOpacity=".86" /><stop offset=".38" stopColor="#c44a2c" stopOpacity=".7" /><stop offset=".56" stopColor="#f29a6c" stopOpacity=".72" /><stop offset="1" stopColor="#9c3420" stopOpacity=".4" /></linearGradient>
        <linearGradient id="ws2-line-beta" gradientUnits="userSpaceOnUse" spreadMethod="reflect" x1="0" y1="-690" x2="420" y2="0"><stop offset="0" stopColor="#f0875a" stopOpacity=".9" /><stop offset=".36" stopColor="#c44a2c" stopOpacity=".74" /><stop offset=".56" stopColor="#f29a6c" stopOpacity=".8" /><stop offset="1" stopColor="#a83a24" stopOpacity=".58" /></linearGradient>
      </svg>
      {line && shown.old ? <LineWord key={`${shown.seq - 1}`} section={shown.old} back={shown.was} leaving={shown.back ? 'back' : 'on'} /> : null}
      {line && shown.now ? <LineWord key={`${shown.seq}`} section={shown.now} back={shown.back} /> : null}
      {!line && shown.old ? <Word key={`${shown.seq - 1}`} section={shown.old} leaving /> : null}
      {!line && shown.now ? <Word key={`${shown.seq}`} section={shown.now} /> : null}
      {shown.now ? <div className="trytitle" key={`t${shown.seq}`}><span className="no">{String(ORDER.indexOf(shown.now) + 1).padStart(2, '0')}</span><span className="zh"><DraftWord text={MENU_SECTIONS[ORDER.indexOf(shown.now)].zh} step={55} /></span></div> : null}
    </div>
  );
}
