import type { Worldline } from './shiftTransaction';

/**
 * What is wrong with the picture at the two ends of a shift, and when each part of it is put right. Pure data for
 * ShiftSignal, placed by hand. Nothing is laid over the page: every fault but the hairlines is the page itself, read
 * wrongly, so its colours are whatever the page's own channels throw when they come apart.
 */

/** On screen from `at` for `ms`, both in ms from the start of the effect. */
export type Span = { at: number; ms: number };
/** The whole picture, or its two sides, with the channels `apart` px. */
type Split = Span & { apart: number };
/** A tear: a line of the picture `shift` px out of place with its channels `apart` px. All else in %. */
type Tear = Span & { x: number; w: number; top: number; h: number; shift: number; apart: number };
/** A row of macroblocks that did not decode, on the edge of a tear: the page in `CELL` px squares, its colour gone
 *  one way. x in %, `edge` is the tear's edge in % and the row stands `over` or under it. */
type Macro = Span & { x: number; edge: number; over?: boolean; cols: number; hue: Hue; out: number };
/** A broken hairline, drawn back to its upper end in `out` ms. x/top/len in %. */
type Hair = Span & { x: number; top: number; len: number; hue: Hue; a: number; shape: number; out: number };
export type Hue = 'cyan' | 'magenta' | 'yellow' | 'green' | 'blue' | 'orange';
type Faults = { splits: Split[]; tears: Tear[]; macros: Macro[]; hairs: Hair[] };

export const CELL = 12;

/** One tear finding its place: thrown far, then short, then only its colours are out. */
function relock(place: Pick<Tear, 'x' | 'w' | 'top' | 'h'>, steps: [shift: number, apart: number, until: number][], from = 0): Tear[] {
  let at = from;
  return steps.map(([shift, apart, until]) => {
    const tear = { ...place, shift, apart, at, ms: until - at };
    at = until;
    return tear;
  });
}
const line = (top: number, h: number, shift: number, apart: number, at: number, ms: number): Tear => ({ x: 0, w: 100, top, h, shift, apart, at, ms });

/** Rising: single lines slip first, then wider ones further, while the bands (shiftBands) begin to take the page. */
const DEPART: Faults = {
  splits: [
    { apart: 1.5, at: 0, ms: 96 },
    { apart: 4, at: 96, ms: 112 },
    { apart: 8, at: 208, ms: 212 },
  ],
  tears: [
    line(47, 1.6, 14, 6, 16, 64),
    line(21, 2.4, -14, 6, 64, 64),
    line(62, 5, 14, 6, 80, 80),
    line(33, 7, -38, 12, 128, 64),
    line(78, 4, 38, 12, 144, 96),
    line(9, 8, 38, 12, 192, 96),
    line(52, 9, -72, 12, 192, 80),
    line(84, 10, -72, 12, 240, 180),
    line(18, 6, 72, 12, 272, 148),
  ],
  macros: [
    { x: 9, edge: 67, cols: 7, hue: 'cyan', at: 80, ms: 80, out: 48 },
    { x: 70, edge: 33, over: true, cols: 9, hue: 'magenta', at: 128, ms: 80, out: 48 },
    { x: 42, edge: 82, cols: 5, hue: 'yellow', at: 160, ms: 96, out: 48 },
  ],
  hairs: [
    { x: 63.4, top: 4, len: 56, hue: 'cyan', a: .7, shape: 0, at: 96, ms: 96, out: 60 },
    { x: 27.8, top: 40, len: 60, hue: 'orange', a: .6, shape: 1, at: 176, ms: 112, out: 60 },
  ],
};

/** SG: every part snaps into place and is gone. */
const SETTLE_SG: Faults = {
  splits: [
    { apart: 3, at: 0, ms: 480 },
    { apart: 2, at: 480, ms: 180 },
    { apart: 1, at: 660, ms: 200 },
    { apart: .5, at: 860, ms: 220 },
  ],
  tears: [
    ...relock({ x: 40, w: 60, top: 53.2, h: 2.6 }, [[-34, 12, 400], [10, 7, 700], [2, 3, 980]]),
    ...relock({ x: 64, w: 36, top: 20.6, h: 2 }, [[26, 12, 500], [-10, 7, 820], [2, 3, 1080]]),
    ...relock({ x: 60, w: 32, top: 63, h: 1.2 }, [[26, 12, 440], [-10, 7, 760]]),
    ...relock({ x: 17.7, w: 40, top: 31.4, h: 1 }, [[-10, 7, 420], [2, 3, 640]]),
  ],
  macros: [
    { x: 61.6, edge: 55.8, cols: 8, hue: 'cyan', at: 0, ms: 820, out: 160 },
    { x: 66.2, edge: 53.2, over: true, cols: 3, hue: 'magenta', at: 0, ms: 640, out: 160 },
    { x: 88.4, edge: 55.8, cols: 4, hue: 'yellow', at: 0, ms: 720, out: 160 },
    { x: 73.6, edge: 22.6, cols: 5, hue: 'blue', at: 0, ms: 900, out: 160 },
    { x: 87.2, edge: 20.6, over: true, cols: 6, hue: 'magenta', at: 0, ms: 760, out: 160 },
    { x: 79.4, edge: 64.2, cols: 3, hue: 'green', at: 0, ms: 560, out: 140 },
  ],
  hairs: [
    { x: 18.9, top: 9, len: 74, hue: 'cyan', a: .62, shape: 0, at: 0, ms: 640, out: 260 },
    { x: 74.2, top: 9, len: 66, hue: 'orange', a: .5, shape: 1, at: 0, ms: 860, out: 280 },
  ],
};

/** β: the same faults, slower, each sinking away. */
const SETTLE_BETA: Faults = {
  splits: [
    { apart: 3, at: 0, ms: 520 },
    { apart: 2, at: 520, ms: 220 },
    { apart: 1, at: 740, ms: 240 },
    { apart: .5, at: 980, ms: 280 },
  ],
  tears: [
    ...relock({ x: 56, w: 44, top: 53.4, h: 2.8 }, [[34, 12, 460], [-10, 7, 800], [-2, 3, 1120]]),
    ...relock({ x: 70, w: 30, top: 15.4, h: 2.2 }, [[-26, 12, 540], [10, 7, 920], [-2, 3, 1200]]),
    ...relock({ x: 36, w: 40, top: 47.8, h: 1.2 }, [[-26, 12, 380], [10, 7, 680], [-2, 3, 920]]),
    ...relock({ x: 17.7, w: 36, top: 37.7, h: 1 }, [[10, 7, 460], [-2, 3, 720]]),
  ],
  macros: [
    { x: 60.4, edge: 56.2, cols: 7, hue: 'orange', at: 0, ms: 800, out: 360 },
    { x: 64.6, edge: 53.4, over: true, cols: 4, hue: 'cyan', at: 0, ms: 620, out: 320 },
    { x: 86.8, edge: 56.2, cols: 5, hue: 'magenta', at: 0, ms: 700, out: 340 },
    { x: 79.2, edge: 17.6, cols: 6, hue: 'yellow', at: 0, ms: 860, out: 360 },
    { x: 91, edge: 15.4, over: true, cols: 3, hue: 'cyan', at: 0, ms: 700, out: 320 },
    { x: 57.8, edge: 49, cols: 3, hue: 'green', at: 0, ms: 540, out: 300 },
  ],
  hairs: [
    { x: 71.4, top: 9, len: 62, hue: 'orange', a: .56, shape: 1, at: 0, ms: 720, out: 400 },
    { x: 19.4, top: 9, len: 70, hue: 'cyan', a: .54, shape: 2, at: 0, ms: 880, out: 420 },
  ],
};

export const faultsOf = (mode: 'depart' | 'settle', worldline: Worldline): Faults => (
  mode === 'depart' ? DEPART : worldline === 'beta' ? SETTLE_BETA : SETTLE_SG
);

const endOf = (f: Faults) => Math.max(...[...f.splits, ...f.tears].map(s => s.at + s.ms), ...[...f.macros, ...f.hairs].map(s => s.at + s.ms + s.out));

/** Whole effect, ms. `depart` ends with the takeover; `settle` starts under the white, as it lifts (SHIFT_TIMING.exit). */
export const SIGNAL_MS = { depart: 420, settle: { steins_gate: endOf(SETTLE_SG), beta: endOf(SETTLE_BETA) } } as const;
