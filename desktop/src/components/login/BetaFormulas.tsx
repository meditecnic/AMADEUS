import { memo, type CSSProperties, type ReactNode } from 'react';
import '@fontsource/eb-garamond/greek-400.css';
import '@fontsource/eb-garamond/greek-400-italic.css';

/**
 * Equations written about the β sheet among the specimens, in the amber of the prints, set here in the sheet's own
 * serif (EB Garamond) rather than drawn as pictures. Each has a reason to be on this worldline's sheet:
 *  - the Lorentz transformation: time is not the same for everyone, the first step towards sending anything back;
 *  - the Lorenz system, whose attractor is the butterfly of the butterfly effect (and whose third constant is β).
 * Only these two (U 12-08: the sheet was too crowded). They are written in left to right as the sheet comes up.
 * Reduced motion: written already.
 */

const Fr = ({ n, d, s }: { n: ReactNode; d: ReactNode; s?: boolean }) => (
  <span className={`fr${s ? ' s' : ''}`}><span className="nu">{n}</span><span className="de">{d}</span></span>
);
/* the radical sign drawn to the height of what it covers, its stroke running on into the vinculum */
const Rad = ({ children }: { children: ReactNode }) => (
  <span className="rad">
    <svg className="rs" viewBox="0 0 10 24" preserveAspectRatio="none" aria-hidden="true"><path d="M0 14.2L2.4 12.6L5.4 23.4L9.4 .5H10.4" /></svg>
    <span className="ri">{children}</span>
  </span>
);
const V = ({ children }: { children: ReactNode }) => <i>{children}</i>;

interface Block { x: number; y: number; size: number; tone: 'lit' | 'flat'; at: number; turn?: number; lines: ReactNode[] }

const BLOCKS: Block[] = [
  {
    x: 4, y: 39, size: 1.62, tone: 'lit', at: 1.2,
    lines: [
      <><V>t</V><span className="pr">′</span> = <Fr n={<><V>t</V> − <Fr s n={<V>vx</V>} d={<><V>c</V><sup>2</sup></>} /></>} d={<Rad>1 − <Fr s n={<><V>v</V><sup>2</sup></>} d={<><V>c</V><sup>2</sup></>} /></Rad>} /></>,
      <><V>x</V><span className="pr">′</span> = <Fr n={<><V>x</V> − <V>vt</V></>} d={<Rad>1 − <Fr s n={<><V>v</V><sup>2</sup></>} d={<><V>c</V><sup>2</sup></>} /></Rad>} /></>,
    ],
  },
  {
    x: 77, y: 21, size: 1.12, tone: 'flat', at: 1.5,
    lines: [
      <><Fr n={<>d<V>x</V></>} d={<>d<V>t</V></>} /> = <V>σ</V> ( <V>y</V> − <V>x</V> )</>,
      <><Fr n={<>d<V>y</V></>} d={<>d<V>t</V></>} /> = <V>x</V> ( <V>ρ</V> − <V>z</V> ) − <V>y</V></>,
      <><Fr n={<>d<V>z</V></>} d={<>d<V>t</V></>} /> = <V>xy</V> − <V>β</V><V>z</V></>,
      <span className="small"><V>σ</V> = 10,&ensp;<V>ρ</V> = 28,&ensp;<V>β</V> = <Fr s n="8" d="3" /></span>,
    ],
  },
];

export const BetaFormulas = memo(function BetaFormulas() {
  return (
    <div className="bt-eqs" aria-hidden="true">
      {BLOCKS.map((b, i) => (
        <div key={i} className={`bt-eq ${b.tone}`}
          style={{ left: `${b.x}%`, top: `${b.y}%`, '--fs': b.size, '--at': `${b.at}s` } as CSSProperties}>
          {b.lines.map((l, k) => <div key={k} className="ln" style={{ '--k': k } as CSSProperties}>{l}</div>)}
        </div>
      ))}
    </div>
  );
});
