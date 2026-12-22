import { useId, type CSSProperties } from 'react';
import { CELL, faultsOf, type Hue, type Span } from './shiftFaults';
import type { Worldline } from './shiftTransaction';
import './ShiftSignal.css';

/** Broken hairlines, x in px (they never lean more than one), y 0-100. */
const HAIR_PATHS = [
  'M1.5 0V19M1.5 21V24M2.5 24V31M1.5 44V72M1.5 74V75M1.5 86V100',
  'M2.5 0V8M2.5 13V37M1.5 37V41M2.5 58V61M2.5 63V90M2.5 97V100',
  'M1.5 0V3M1.5 9V34M2.5 34V46M2.5 49V50M1.5 68V93',
];

/** What is left of red, green and blue when a macroblock's colour is lost. */
const CAST: Record<Hue, [number, number, number]> = {
  cyan: [.04, .82, 1], magenta: [1, .06, .62], yellow: [1, .76, .04], green: [.08, .9, .42], blue: [.2, .3, 1], orange: [1, .4, .06],
};
/** The page's own light and dark is what tells one square from the next: raised, over a little glow. */
const GAIN = 3.4;
const GLOW = .12;
/** A tear is lit a little above the page. */
const TEAR_GAIN = 1.4;

const vars = (values: Record<string, string | number>) => values as CSSProperties;
const last = ({ at, ms }: Span) => ({ animationDelay: `${at}ms`, animationDuration: `${ms}ms` });
/** In place, then on the way out: two animations end to end. */
const leave = ({ at, ms, out }: Span & { out: number }) => ({ animationDelay: `${at}ms, ${at + ms}ms`, animationDuration: `${ms}ms, ${out}ms` });

/** The picture read with its channels out of step. The unmoved picture stays underneath so no edge is left bare. */
function Channels({ id, shift, apart, gain }: { id: string; shift: number; apart: number; gain: number }) {
  return (
    <filter id={id} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
      {[[-1, `${gain} 0 0 0 0  0 0 0 0 0  0 0 0 0 0`], [.25, `0 0 0 0 0  0 ${gain} 0 0 0  0 0 0 0 0`], [1, `0 0 0 0 0  0 0 0 0 0  0 0 ${gain} 0 0`]].flatMap(([way, only], i) => [
        <feOffset key={`o${i}`} in="SourceGraphic" dx={shift + Number(way) * apart} result={`o${i}`} />,
        <feMerge key={`m${i}`} result={`m${i}`}><feMergeNode in="SourceGraphic" /><feMergeNode in={`o${i}`} /></feMerge>,
        <feColorMatrix key={`c${i}`} in={`m${i}`} values={`${only}  0 0 0 1 0`} result={`c${i}`} />,
      ])}
      <feComposite in="c0" in2="c1" operator="arithmetic" k2="1" k3="1" result="rg" />
      <feComposite in="rg" in2="c2" operator="arithmetic" k2="1" k3="1" />
    </filter>
  );
}

/** One pixel of every cell, spread over it, then the colour cast. */
function Macroblocks({ id, hue }: { id: string; hue: Hue }) {
  const channel = (cast: number) => `${[.3, .59, .11].map(k => (k * GAIN * cast).toFixed(3)).join(' ')} 0 ${(GLOW * cast).toFixed(3)}`;
  return (
    <filter id={id} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
      <feFlood x={CELL / 2 - 1} y={CELL / 2 - 1} width="2" height="2" result="dot" />
      <feComposite in="dot" in2="dot" operator="over" x="0" y="0" width={CELL} height={CELL} result="cell" />
      <feTile in="cell" result="grid" />
      <feComposite in="SourceGraphic" in2="grid" operator="in" />
      <feMorphology operator="dilate" radius={CELL / 2 - 1} />
      <feColorMatrix values={`${CAST[hue].map(channel).join('  ')}  0 0 0 1 0`} />
    </filter>
  );
}

/**
 * The workstation's own signal faults at the two ends of a shift. `depart`: the picture on screen loses its
 * hold just before the shift takes it. `settle`: what is left of the fault after landing, put right piece by
 * piece as the new line locks. Decoration only: it takes no pointer, holds no state and nothing waits for it.
 *
 * The faults are the live page seen through backdrop filters. Only opacity and transform move, so the
 * compositor plays it without the main thread.
 */
export function ShiftSignal({ mode, line }: {
  mode: 'depart' | 'settle';
  /** The worldline on screen: the one being left, or the one just reached. */
  line: Worldline;
}) {
  const id = useId();
  const faults = faultsOf(mode, line);
  const channels = (shift: number, apart: number) => `${id}c${shift}_${apart}`;
  const through = (filter: string) => ({ backdropFilter: `url("#${filter}")` });
  const readings = new Map([...faults.splits.map(s => [0, s.apart]), ...faults.tears.map(t => [t.shift, t.apart])].map(([s, a]) => [channels(s, a), [s, a]]));
  return (
    <div className="shift-signal" data-signal={mode} data-line={line} aria-hidden="true">
      <svg width="0" height="0">
        {[...readings].map(([key, [shift, apart]]) => <Channels key={key} id={key} shift={shift} apart={apart} gain={shift ? TEAR_GAIN : 1} />)}
        {[...new Set(faults.macros.map(m => m.hue))].map(hue => <Macroblocks key={hue} id={`${id}${hue}`} hue={hue} />)}
      </svg>
      {faults.splits.flatMap(s => (mode === 'depart' ? ['all'] : ['left', 'right']).map(part => (
        <i key={`${s.apart}${part}`} className="sig sig-split" data-part={part} style={{ ...last(s), ...through(channels(0, s.apart)) }} />
      )))}
      {faults.tears.map((t, i) => (
        <i key={i} className="sig sig-tear" style={{ ...last(t), left: `${t.x}%`, top: `${t.top}%`, width: `${t.w}%`, height: `${t.h}%`, ...through(channels(t.shift, t.apart)) }} />
      ))}
      {faults.macros.map((m, i) => (
        <i key={i} className="sig sig-macro" style={{ ...leave(m), left: `${m.x}%`, top: `calc(${m.edge}% - ${m.over ? CELL : 0}px)`, width: m.cols * CELL, height: CELL, ...through(`${id}${m.hue}`) }} />
      ))}
      {faults.hairs.map((h, i) => (
        <svg key={i} className="sig sig-hair" data-hue={h.hue} viewBox="0 0 4 100" preserveAspectRatio="none"
          style={{ ...leave(h), left: `${h.x}%`, top: `${h.top}%`, height: `${h.len}%`, ...vars({ '--a': h.a }) }}>
          <path className="glow" d={HAIR_PATHS[h.shape]} />
          <path d={HAIR_PATHS[h.shape]} />
        </svg>
      ))}
    </div>
  );
}
