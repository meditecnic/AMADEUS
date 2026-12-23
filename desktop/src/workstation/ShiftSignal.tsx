import { useId, useState } from 'react';
import { CELL, faultsOf, type Span } from './shiftFaults';
import type { Worldline } from './shiftTransaction';
import './ShiftSignal.css';

/** Broken hairlines, x in px (they never lean more than one), y 0-100. */
const HAIR_PATHS = [
  'M1.5 0V19M1.5 21V24M2.5 24V31M1.5 44V72M1.5 74V75M1.5 86V100',
  'M2.5 0V8M2.5 13V37M1.5 37V41M2.5 58V61M2.5 63V90M2.5 97V100',
  'M1.5 0V3M1.5 9V34M2.5 34V46M2.5 49V50M1.5 68V93',
];
/** Height of the workstation's header, px. */
const HEADER = 60;
/** How far above the page each kind is lit: gain, then lift. */
const LIT = { page: [1, 0], tear: [1.7, .025], over: [2.8, .05], burnt: [5, .3], block: [2.2, .03] } as const;

const last = ({ at, ms }: Span) => ({ animationDelay: `${at}ms`, animationDuration: `${ms}ms` });
const lit = ([k, up]: readonly [number, number]) => `${k} 0 0 0 ${up}  0 ${k} 0 0 ${up}  0 0 ${k} 0 ${up}  0 0 0 1 0`;

/** The picture read with its channels out of step. The unmoved picture stays underneath so no edge is left bare. */
function Channels({ id, shift, apart }: { id: string; shift: number; apart: number }) {
  const [gain, lift] = shift ? LIT.tear : LIT.page;
  return (
    <filter id={id} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
      {[[-1, `${gain} 0 0 0 ${lift}  0 0 0 0 0  0 0 0 0 0`], [.25, `0 0 0 0 0  0 ${gain} 0 0 ${lift}  0 0 0 0 0`], [1, `0 0 0 0 0  0 0 0 0 0  0 0 ${gain} 0 ${lift}`]].flatMap(([way, only], i) => [
        <feOffset key={`o${i}`} in="SourceGraphic" dx={shift + Number(way) * apart} result={`o${i}`} />,
        <feMerge key={`m${i}`} result={`m${i}`}><feMergeNode in="SourceGraphic" /><feMergeNode in={`o${i}`} /></feMerge>,
        <feColorMatrix key={`c${i}`} in={`m${i}`} values={`${only}  0 0 0 1 0`} result={`c${i}`} />,
      ])}
      <feComposite in="c0" in2="c1" operator="arithmetic" k2="1" k3="1" result="rg" />
      <feComposite in="rg" in2="c2" operator="arithmetic" k2="1" k3="1" />
    </filter>
  );
}

/**
 * The workstation's own signal faults at the two ends of a shift. `depart`: the picture on screen loses its
 * hold just before the shift takes it. `settle`: the fault dying out after landing, as the new line locks.
 * Decoration only: it takes no pointer, holds no state and nothing waits for it.
 *
 * The faults are the live page seen through backdrop filters. Each is drawn once and only its opacity moves,
 * so the compositor plays it without the main thread.
 */
export function ShiftSignal({ mode, line }: {
  mode: 'depart' | 'settle';
  /** The worldline on screen: the one being left, or the one just reached. */
  line: Worldline;
}) {
  const id = useId();
  const [faults] = useState(() => faultsOf(mode, line));
  const channels = (shift: number, apart: number) => `${id}c${shift}_${apart}`;
  const through = (filter: string) => ({ backdropFilter: `url("#${filter}")` });
  const readings = new Map<string, readonly [number, number]>();
  faults.slips.forEach(s => readings.set(channels(s.shift, s.apart), [s.shift, s.apart]));
  faults.pieces.forEach(p => { if (p.kind === 'tear') readings.set(channels(p.shift, p.apart), [p.shift, p.apart]); });
  return (
    <div className="shift-signal" data-signal={mode} data-line={line} aria-hidden="true">
      <svg width="0" height="0">
        {[...readings].map(([key, [shift, apart]]) => <Channels key={key} id={key} shift={shift} apart={apart} />)}
        {(['over', 'burnt'] as const).map(kind => (
          <filter key={kind} id={id + kind} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
            <feColorMatrix values={lit(LIT[kind])} />
          </filter>
        ))}
        {/* One dot of every cell, spread over it. */}
        <filter id={`${id}block`} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
          <feFlood x={CELL / 2 - 1} y={CELL / 2 - 1} width="2" height="2" result="dot" />
          <feComposite in="dot" in2="dot" operator="over" x="0" y="0" width={CELL} height={CELL} result="cell" />
          <feTile in="cell" result="grid" />
          <feComposite in="SourceGraphic" in2="grid" operator="in" />
          <feMorphology operator="dilate" radius={CELL / 2 - 1} />
          <feColorMatrix values={lit(LIT.block)} />
        </filter>
      </svg>
      {faults.slips.map((s, i) => (
        <i key={i} className="sig" style={{ ...last(s), left: `${s.x}%`, width: `${s.w}%`, top: `${s.top}%`, height: `${s.h}%`, ...through(channels(s.shift, s.apart)) }} />
      ))}
      {faults.pieces.map((p, i) => (
        <i key={i} className="sig sig-piece" data-kind={p.kind}
          style={{
            ...last(p), left: `${p.x}%`, top: `calc(${p.y}% + ${HEADER * (1 - p.y / 100)}px)`,
            width: p.kind === 'block' ? Math.round(p.w) * CELL : `${p.w}%`, height: p.kind === 'block' ? CELL : p.h,
            ...(p.kind === 'gone' ? {} : through(p.kind === 'tear' ? channels(p.shift, p.apart) : `${id}${p.kind}`)),
          }} />
      ))}
      {faults.strikes.map((s, i) => (
        <svg key={i} className="sig sig-strike" data-hue={s.hue} viewBox="0 0 4 100" preserveAspectRatio="none" style={{ ...last(s), left: `${s.x}%`, top: `${s.top}%`, height: `${s.len}%` }}>
          <path d={HAIR_PATHS[s.shape]} />
        </svg>
      ))}
    </div>
  );
}
