import { useState, type CSSProperties } from 'react';
import { DraftWord } from './DraftWord';
import { MENU_SECTIONS, type MenuSection } from './SystemMenu';
import { LETTERS, WORDS } from './sectionLetters';
import './sectionWord.css';

const ORDER = Object.keys(WORDS) as MenuSection[];

function Word({ section, leaving }: { section: MenuSection; leaving?: boolean }) {
  const { text, w, at } = WORDS[section];
  return (
    <svg className={leaving ? 'is-leaving' : undefined} viewBox={`0 -700 ${w} 720`} style={{ '--w': w / 1000, '--n': text.length } as CSSProperties}>
      {[...text].map((c, i) => (
        <g key={i} transform={`translate(${at[i]} 0)`}>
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

/** The open page's English name, in outline on the wall behind everything. Turning the page, the pen's line runs out of the
 *  old name and into the new one, the way the list was gone through. */
export function SectionWord({ section, open }: { section: MenuSection; open: boolean }) {
  const now = open ? section : null;
  const [shown, setShown] = useState<{ now: MenuSection | null; old: MenuSection | null; seq: number; back: boolean }>({ now, old: null, seq: 0, back: false });
  if (now !== shown.now) {
    setShown({ now, old: shown.now, seq: shown.seq + 1, back: Boolean(now && shown.now && ORDER.indexOf(now) < ORDER.indexOf(shown.now)) });
  }
  return (
    <div className={`ws2-word${shown.back ? ' is-back' : ''}${shown.old && shown.now ? ' is-turned' : ''}`} aria-hidden="true">
      <svg className="defs">
        <linearGradient id="ws2-word-sg" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="0" y2="0"><stop offset="0" stopColor="#e6eef2" stopOpacity=".56" /><stop offset="1" stopColor="#c3d2da" stopOpacity=".24" /></linearGradient>
        <linearGradient id="ws2-word-beta" gradientUnits="userSpaceOnUse" x1="0" y1="-690" x2="240" y2="0"><stop offset="0" stopColor="#f0875a" stopOpacity=".86" /><stop offset=".38" stopColor="#c44a2c" stopOpacity=".7" /><stop offset=".56" stopColor="#f29a6c" stopOpacity=".72" /><stop offset="1" stopColor="#9c3420" stopOpacity=".4" /></linearGradient>
      </svg>
      {shown.old ? <Word key={`${shown.seq - 1}`} section={shown.old} leaving /> : null}
      {shown.now ? <Word key={`${shown.seq}`} section={shown.now} /> : null}
      {shown.now ? <div className="trytitle" key={`t${shown.seq}`}><span className="no">{String(ORDER.indexOf(shown.now) + 1).padStart(2, '0')}</span><span className="zh"><DraftWord text={MENU_SECTIONS[ORDER.indexOf(shown.now)].zh} step={55} /></span></div> : null}
    </div>
  );
}
