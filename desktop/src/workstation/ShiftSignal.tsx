import { useId, type CSSProperties } from 'react';
import type { Worldline } from './shiftTransaction';
import './ShiftSignal.css';

/**
 * The workstation's own signal faults at the two ends of a shift. `depart`: the picture on screen loses its
 * hold just before the shift takes it. `settle`: what is left of the fault after landing, dying out as the
 * new line locks. Decoration only: it takes no pointer, holds no state and nothing waits for it.
 *
 * Displaced lines and split colours are the live page seen through backdrop filters. Every element is drawn
 * once and only its opacity moves, so the compositor plays it without the main thread.
 */

/** Whole effect, ms. `depart` ends with the takeover; `settle` starts under the white, as it lifts (SHIFT_TIMING.exit). */
export const SIGNAL_MS = { depart: 420, settle: { steins_gate: 740, beta: 840 } } as const;

type Window = { at: number; ms: number };
/** Colour split: over the whole picture going in, only at its two sides after landing. */
type Split = Window & { px: number };
/** A line of the picture out of place. */
type Slip = Window & { top: number; h: number; px: number };
/** A small piece of the picture not back in its place yet. x/top in %, w/h in px. */
type Patch = Window & { x: number; top: number; w: number; h: number; px: number };
/** A small flat block, thin enough to see the page through (`a`). x/top in %, w/h in px. */
type Block = Window & { x: number; top: number; w: number; h: number; ink: Ink; a: number };
/** A hair-thin, broken vertical line. All in % of the picture. */
type Arc = Window & { x: number; top: number; len: number; ink: Ink; shape: number; a: number };
type Ink = 'cool' | 'warm' | 'pale' | 'deep';
type Score = { splits: Split[]; slips: Slip[]; patches: Patch[]; blocks: Block[]; arcs: Arc[] };

/** Rising: single lines slip first, then wider ones further, while the bands (shiftBands) begin to take it. */
const DEPART: Score = {
  splits: [
    { px: 1.5, at: 0, ms: 96 },
    { px: 4, at: 96, ms: 112 },
    { px: 8, at: 208, ms: 212 },
  ],
  slips: [
    { top: 47, h: 1.6, px: 14, at: 16, ms: 64 },
    { top: 21, h: 2.4, px: -14, at: 64, ms: 64 },
    { top: 62, h: 5, px: 14, at: 80, ms: 80 },
    { top: 33, h: 7, px: -38, at: 128, ms: 64 },
    { top: 78, h: 4, px: 38, at: 144, ms: 96 },
    { top: 9, h: 8, px: 38, at: 192, ms: 96 },
    { top: 52, h: 9, px: -72, at: 192, ms: 80 },
    { top: 84, h: 10, px: -72, at: 240, ms: 180 },
    { top: 18, h: 6, px: 72, at: 272, ms: 148 },
  ],
  patches: [],
  blocks: [
    { x: 8, top: 46.4, w: 34, h: 6, ink: 'cool', a: .5, at: 48, ms: 64 },
    { x: 71, top: 61, w: 22, h: 5, ink: 'warm', a: .45, at: 80, ms: 80 },
    { x: 38, top: 34, w: 46, h: 4, ink: 'pale', a: .4, at: 128, ms: 64 },
    { x: 84, top: 25, w: 28, h: 7, ink: 'deep', a: .5, at: 160, ms: 80 },
    { x: 19, top: 81, w: 40, h: 5, ink: 'warm', a: .4, at: 192, ms: 80 },
  ],
  arcs: [
    { x: 63.4, top: 4, len: 56, ink: 'cool', shape: 0, a: .55, at: 96, ms: 96 },
    { x: 27.8, top: 40, len: 60, ink: 'warm', shape: 1, a: .45, at: 176, ms: 112 },
  ],
};

/** SG relocks like a clock: cool, in clean steps, over sooner. */
const SETTLE_SG: Score = {
  splits: [
    { px: 3, at: 0, ms: 330 },
    { px: 2, at: 330, ms: 130 },
    { px: 1, at: 460, ms: 130 },
    { px: .5, at: 590, ms: 150 },
  ],
  slips: [],
  patches: [
    { x: 11.5, top: 27, w: 74, h: 9, px: 5, at: 0, ms: 420 },
    { x: 68, top: 17.5, w: 118, h: 6, px: -9, at: 0, ms: 360 },
    { x: 85.5, top: 58, w: 62, h: 13, px: 5, at: 80, ms: 440 },
    { x: 31, top: 77, w: 96, h: 5, px: -9, at: 160, ms: 300 },
    { x: 60.5, top: 44, w: 44, h: 8, px: 5, at: 260, ms: 330 },
  ],
  blocks: [
    { x: 7.2, top: 33, w: 26, h: 6, ink: 'cool', a: .34, at: 40, ms: 420 },
    { x: 19.4, top: 71.5, w: 14, h: 5, ink: 'pale', a: .26, at: 0, ms: 380 },
    { x: 38.6, top: 11.8, w: 34, h: 4, ink: 'cool', a: .28, at: 90, ms: 330 },
    { x: 57.3, top: 86.4, w: 18, h: 7, ink: 'deep', a: .4, at: 0, ms: 460 },
    { x: 71.8, top: 31.2, w: 11, h: 4, ink: 'warm', a: .32, at: 120, ms: 300 },
    { x: 79.1, top: 73.6, w: 38, h: 9, ink: 'cool', a: .2, at: 60, ms: 470 },
    { x: 92.4, top: 46.3, w: 16, h: 5, ink: 'pale', a: .24, at: 170, ms: 360 },
    { x: 26.8, top: 52.7, w: 9, h: 3, ink: 'warm', a: .36, at: 220, ms: 280 },
    { x: 66.2, top: 62.9, w: 22, h: 3, ink: 'deep', a: .36, at: 260, ms: 330 },
    { x: 3.9, top: 88.2, w: 20, h: 4, ink: 'cool', a: .24, at: 300, ms: 340 },
  ],
  arcs: [
    { x: 21.7, top: 0, len: 62, ink: 'cool', shape: 0, a: .5, at: 0, ms: 400 },
    { x: 63.3, top: 38, len: 62, ink: 'warm', shape: 1, a: .34, at: 70, ms: 350 },
    { x: 88.6, top: 6, len: 48, ink: 'cool', shape: 2, a: .4, at: 200, ms: 400 },
  ],
};

/** β settles like a tube: warm, and every mark sinks away instead of being cut (ShiftSignal.css). */
const SETTLE_BETA: Score = {
  splits: [
    { px: 3, at: 0, ms: 340 },
    { px: 2, at: 340, ms: 160 },
    { px: 1, at: 500, ms: 160 },
    { px: .5, at: 660, ms: 180 },
  ],
  slips: [],
  patches: [
    { x: 76, top: 24, w: 104, h: 7, px: -9, at: 0, ms: 460 },
    { x: 8, top: 48.5, w: 66, h: 12, px: 5, at: 40, ms: 480 },
    { x: 54, top: 70, w: 82, h: 5, px: -9, at: 140, ms: 420 },
    { x: 89, top: 66, w: 52, h: 9, px: 5, at: 240, ms: 440 },
  ],
  blocks: [
    { x: 12.6, top: 24.8, w: 22, h: 6, ink: 'warm', a: .36, at: 0, ms: 560 },
    { x: 29.3, top: 82.1, w: 32, h: 4, ink: 'pale', a: .2, at: 60, ms: 520 },
    { x: 43.7, top: 16.4, w: 12, h: 5, ink: 'deep', a: .4, at: 0, ms: 600 },
    { x: 61.9, top: 55.2, w: 17, h: 4, ink: 'warm', a: .34, at: 110, ms: 520 },
    { x: 74.5, top: 78.8, w: 40, h: 8, ink: 'warm', a: .2, at: 40, ms: 640 },
    { x: 83.2, top: 12.9, w: 14, h: 3, ink: 'cool', a: .34, at: 160, ms: 460 },
    { x: 94.1, top: 39.5, w: 24, h: 6, ink: 'deep', a: .34, at: 200, ms: 540 },
    { x: 5.4, top: 66.7, w: 10, h: 4, ink: 'cool', a: .3, at: 260, ms: 440 },
    { x: 35.8, top: 61.3, w: 19, h: 3, ink: 'warm', a: .3, at: 320, ms: 480 },
  ],
  arcs: [
    { x: 56.4, top: 30, len: 70, ink: 'warm', shape: 1, a: .42, at: 0, ms: 560 },
    { x: 70.8, top: 0, len: 54, ink: 'cool', shape: 2, a: .34, at: 90, ms: 500 },
    { x: 95.3, top: 34, len: 50, ink: 'warm', shape: 0, a: .36, at: 260, ms: 540 },
  ],
};

/** Broken hairlines, x in px (they never lean more than one), y 0-100. */
const ARC_PATHS = [
  'M1.5 0V19M1.5 21V24M2.5 24V31M1.5 44V72M1.5 74V75M1.5 86V100',
  'M2.5 0V8M2.5 13V37M1.5 37V41M2.5 58V61M2.5 63V90M2.5 97V100',
  'M1.5 0V3M1.5 9V34M2.5 34V46M2.5 49V50M1.5 68V93',
];

const css = (vars: Record<string, string | number>) => vars as CSSProperties;
const play = ({ at, ms }: Window) => ({ animationDelay: `${at}ms`, animationDuration: `${ms}ms` });

export function ShiftSignal({ mode, line }: {
  mode: 'depart' | 'settle';
  /** The worldline on screen: the one being left, or the one just reached. */
  line: Worldline;
}) {
  const id = useId();
  const score = mode === 'depart' ? DEPART : line === 'beta' ? SETTLE_BETA : SETTLE_SG;
  const splitId = (px: number) => `${id}split${px}`;
  const slipId = (px: number) => `${id}slip${px}`;
  const slips = [...new Set([...score.slips, ...score.patches].map(s => s.px))];
  return (
    <div className="shift-signal" data-signal={mode} data-line={line} aria-hidden="true">
      <svg width="0" height="0">
        {score.splits.map(({ px }) => (
          // Red one way, green and blue the other; the unmoved picture stays underneath so no edge is left bare.
          <filter key={px} id={splitId(px)} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
            <feOffset in="SourceGraphic" dx={-px} result="l" />
            <feMerge result="L"><feMergeNode in="SourceGraphic" /><feMergeNode in="l" /></feMerge>
            <feColorMatrix in="L" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="red" />
            <feOffset in="SourceGraphic" dx={px} result="r" />
            <feMerge result="R"><feMergeNode in="SourceGraphic" /><feMergeNode in="r" /></feMerge>
            <feColorMatrix in="R" values="0 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 1 0" result="cyan" />
            <feComposite in="red" in2="cyan" operator="arithmetic" k2="1" k3="1" />
          </filter>
        ))}
        {slips.map(px => (
          <filter key={px} id={slipId(px)} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
            <feOffset in="SourceGraphic" dx={px} result="moved" />
            <feMerge><feMergeNode in="SourceGraphic" /><feMergeNode in="moved" /></feMerge>
          </filter>
        ))}
      </svg>
      {score.splits.flatMap(s => (mode === 'depart' ? ['all'] : ['left', 'right']).map(part => (
        <i key={`${s.px}${part}`} className="sig sig-split" data-part={part} style={{ ...play(s), backdropFilter: `url("#${splitId(s.px)}")` }} />
      )))}
      {score.slips.map((s, i) => (
        <i key={i} className="sig sig-slip" style={{ ...play(s), top: `${s.top}%`, height: `${s.h}%`, backdropFilter: `url("#${slipId(s.px)}")` }} />
      ))}
      {score.patches.map((p, i) => (
        <i key={i} className="sig sig-patch" style={{ ...play(p), left: `${p.x}%`, top: `${p.top}%`, width: p.w, height: p.h, backdropFilter: `url("#${slipId(p.px)}")` }} />
      ))}
      {score.blocks.map((b, i) => (
        <i key={i} className="sig sig-block" data-ink={b.ink} style={{ ...play(b), left: `${b.x}%`, top: `${b.top}%`, width: b.w, height: b.h, ...css({ '--a': b.a }) }} />
      ))}
      {score.arcs.map((a, i) => (
        <svg key={i} className="sig sig-arc" data-ink={a.ink} viewBox="0 0 4 100" preserveAspectRatio="none"
          style={{ ...play(a), left: `${a.x}%`, top: `${a.top}%`, height: `${a.len}%`, ...css({ '--a': a.a }) }}>
          <path d={ARC_PATHS[a.shape]} />
        </svg>
      ))}
    </div>
  );
}
