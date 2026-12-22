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

/** Whole effect, ms. `depart` ends with the takeover; `settle` starts with the hand-over (SHIFT_TIMING.exit). */
export const SIGNAL_MS = { depart: 420, settle: { steins_gate: 680, beta: 780 } } as const;

type Window = { at: number; ms: number };
/** Colour split: over the whole picture going in, only at its two sides after landing. */
type Split = Window & { px: number };
/** A line of the picture out of place. */
type Slip = Window & { top: number; h: number; px: number };
/** A flat block of colour. x/top in %, w/h in px. */
type Block = Window & { x: number; top: number; w: number; h: number; ink: Ink };
/** A hair-thin vertical discharge. x/top in %, length in px. */
type Arc = Window & { x: number; top: number; len: number; ink: Ink; shape: number };
type Ink = 'cool' | 'warm' | 'pale';
type Score = { splits: Split[]; slips: Slip[]; blocks: Block[]; arcs: Arc[] };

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
  blocks: [
    { x: 8, top: 46.4, w: 96, h: 6, ink: 'cool', at: 48, ms: 48 },
    { x: 71, top: 61, w: 54, h: 7, ink: 'warm', at: 96, ms: 48 },
    { x: 38, top: 34, w: 128, h: 5, ink: 'pale', at: 144, ms: 32 },
    { x: 84, top: 25, w: 72, h: 4, ink: 'cool', at: 176, ms: 48 },
    { x: 19, top: 81, w: 110, h: 6, ink: 'warm', at: 208, ms: 48 },
  ],
  arcs: [
    { x: 63.4, top: 12, len: 210, ink: 'cool', shape: 0, at: 112, ms: 48 },
    { x: 27.8, top: 48, len: 260, ink: 'warm', shape: 1, at: 192, ms: 64 },
  ],
};

/** SG relocks like a clock: hard steps, cool, over sooner. */
const SETTLE_SG: Score = {
  splits: [
    { px: 4, at: 0, ms: 330 },
    { px: 2.5, at: 330, ms: 110 },
    { px: 1.5, at: 440, ms: 110 },
    { px: .75, at: 550, ms: 130 },
  ],
  slips: [
    { top: 30, h: 2.2, px: 14, at: 240, ms: 80 },
    { top: 66, h: 1.4, px: -14, at: 304, ms: 64 },
    { top: 18, h: .9, px: 5, at: 384, ms: 64 },
    { top: 74, h: .7, px: -5, at: 480, ms: 48 },
  ],
  blocks: [
    { x: 6, top: 30.4, w: 88, h: 6, ink: 'cool', at: 256, ms: 64 },
    { x: 57, top: 19, w: 40, h: 3, ink: 'pale', at: 272, ms: 48 },
    { x: 81, top: 66.8, w: 74, h: 8, ink: 'cool', at: 304, ms: 64 },
    { x: 24, top: 71, w: 26, h: 7, ink: 'warm', at: 336, ms: 48 },
    { x: 91, top: 40, w: 46, h: 5, ink: 'cool', at: 368, ms: 64 },
    { x: 13, top: 55, w: 60, h: 2, ink: 'pale', at: 416, ms: 48 },
    { x: 66, top: 83, w: 34, h: 3, ink: 'cool', at: 464, ms: 48 },
    { x: 3, top: 78, w: 22, h: 2, ink: 'warm', at: 528, ms: 48 },
    { x: 87, top: 22, w: 18, h: 2, ink: 'cool', at: 592, ms: 40 },
  ],
  arcs: [
    { x: 21.2, top: 14, len: 240, ink: 'cool', shape: 1, at: 272, ms: 48 },
    { x: 77.6, top: 52, len: 190, ink: 'warm', shape: 0, at: 336, ms: 48 },
    { x: 77.6, top: 52, len: 190, ink: 'cool', shape: 2, at: 400, ms: 32 },
    { x: 95.2, top: 30, len: 120, ink: 'cool', shape: 2, at: 496, ms: 40 },
  ],
};

/** β settles like a tube: fewer strikes, warm, each one leaving a little afterglow (ShiftSignal.css). */
const SETTLE_BETA: Score = {
  splits: [
    { px: 4, at: 0, ms: 340 },
    { px: 2.5, at: 340, ms: 140 },
    { px: 1.5, at: 480, ms: 140 },
    { px: .75, at: 620, ms: 160 },
  ],
  slips: [
    { top: 58, h: 3, px: -14, at: 240, ms: 96 },
    { top: 24, h: 1.6, px: 14, at: 320, ms: 80 },
    { top: 70, h: 1, px: 5, at: 432, ms: 80 },
  ],
  blocks: [
    { x: 74, top: 58.8, w: 84, h: 7, ink: 'warm', at: 256, ms: 150 },
    { x: 10, top: 25, w: 58, h: 5, ink: 'warm', at: 304, ms: 150 },
    { x: 46, top: 76, w: 28, h: 7, ink: 'cool', at: 336, ms: 110 },
    { x: 90, top: 34, w: 44, h: 4, ink: 'pale', at: 384, ms: 140 },
    { x: 4, top: 64, w: 84, h: 2, ink: 'warm', at: 448, ms: 150 },
    { x: 61, top: 14, w: 28, h: 3, ink: 'warm', at: 528, ms: 130 },
    { x: 84, top: 80, w: 20, h: 2, ink: 'cool', at: 608, ms: 110 },
  ],
  arcs: [
    { x: 24.6, top: 44, len: 250, ink: 'warm', shape: 0, at: 272, ms: 140 },
    { x: 69.2, top: 10, len: 170, ink: 'cool', shape: 1, at: 368, ms: 100 },
    { x: 93.8, top: 48, len: 130, ink: 'warm', shape: 2, at: 512, ms: 140 },
  ],
};

/** Hand-placed kinks, x 0-10 over y 0-100. */
const ARC_PATHS = [
  'M5 0V17L6.6 19 4.2 23V41L6 43V58M5.4 61 3.8 66V83L5.8 86V100',
  'M4 0 5.4 9V30L3.6 33 6.4 37V52L5 55V74M4.6 78 6 82V100',
  'M6 0V26L4.4 29 5.6 35V63M5 67 6.4 71 4.6 75V100',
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
  const slips = [...new Set(score.slips.map(s => s.px))];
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
      {score.blocks.map((b, i) => (
        <i key={i} className="sig sig-block" data-ink={b.ink} style={{ ...play(b), left: `${b.x}%`, top: `${b.top}%`, width: b.w, height: b.h, ...css({ '--a': 1 - .6 * i / score.blocks.length }) }} />
      ))}
      {score.arcs.map((a, i) => (
        <svg key={i} className="sig sig-arc" data-ink={a.ink} viewBox="0 0 10 100" preserveAspectRatio="none"
          style={{ ...play(a), left: `${a.x}%`, top: `${a.top}%`, height: a.len, ...css({ '--a': 1 - .5 * i / score.arcs.length }) }}>
          <path d={ARC_PATHS[a.shape]} />
        </svg>
      ))}
    </div>
  );
}
