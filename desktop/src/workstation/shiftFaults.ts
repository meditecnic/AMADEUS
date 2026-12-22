import type { Worldline } from './shiftTransaction';

/**
 * What goes wrong with the picture at the two ends of a shift. Pure data for ShiftSignal.
 *
 * A bad signal does not hold a pose: it chatters. Small pieces of the page are misread for a few frames each, here and
 * there, in uneven bursts with quiet between them, and it dies out. No two landings are the same. But for the
 * hairlines nothing brings a colour of its own: a piece is the page out of place with its channels apart, the page
 * overdriven, the page in the coarse squares of a lost block, or nothing at all.
 */

/** On screen from `at` for `ms`, both in ms from the start of the effect. */
export type Span = { at: number; ms: number };
/** One misread piece. x/w in %, `y` in % of the page below the header (the meter up there is left alone), h in px. A block
 *  comes in whole squares: `w` of them, one high. */
type Place = { x: number; y: number; w: number; h: number };
type Piece = Span & Place & ({ kind: 'tear'; shift: number; apart: number } | { kind: 'over' | 'burnt' | 'block' | 'gone' });
/** A hair-thin vertical discharge. x/top/len in %. */
type Strike = Span & { x: number; top: number; len: number; hue: 'cyan' | 'orange'; shape: number };
/** A stretch of the picture, header and all, `shift` px out with its channels `apart` px. x/w/top/h in %. */
type Slip = Span & { x: number; w: number; top: number; h: number; shift: number; apart: number };
export type Faults = { slips: Slip[]; pieces: Piece[]; strikes: Strike[] };

/** Side of a lost block's squares, px. */
export const CELL = 12;
const FRAME = 1000 / 60;
/** How far a torn piece is thrown, and its channels with it: few values, as each is a filter of its own. */
const THROWS: readonly (readonly [shift: number, apart: number])[] = [[-42, 13], [28, 10], [-16, 7], [9, 5], [-4, 3]];

type Burst = { from: number; to: number; count: number };
type Range = readonly [low: number, high: number];
type Spot = { x: Range; y: Range };
const pick = <T,>(from: readonly T[]): T => from[Math.floor(Math.random() * from.length)];
const between = (low: number, high: number) => low + (high - low) * Math.random();
const frames = (n: number) => Math.round(n * FRAME);
/** Draws without repeats until the bag is empty, so no landing comes out all of one kind or all in one place. */
function bag<T>(all: readonly T[]): () => T {
  let left: T[] = [];
  return () => {
    if (!left.length) left = [...all];
    return left.splice(Math.floor(Math.random() * left.length), 1)[0];
  };
}

/** Middles of pieces, in % as `Place`: over her side with its drawings, over the reading column, or anywhere. */
const HERS: Spot = { x: [58, 98], y: [4, 74] };
const COLUMN: Spot = { x: [18, 58], y: [22, 58] };
const ANYWHERE: Spot = { x: [2, 98], y: [1, 96] };
const SPOTS = [HERS, HERS, HERS, HERS, COLUMN, COLUMN, ANYWHERE, ANYWHERE, ANYWHERE];
const KINDS = ['tear', 'tear', 'tear', 'tear', 'tear', 'tear', 'over', 'over', 'over', 'burnt', 'block', 'block', 'gone', 'gone', 'line'] as const;

/** `pace` stretches how long a piece stays (β is slower). */
function chatter(bursts: readonly Burst[], pace: number): Piece[] {
  const pieces: Piece[] = [];
  const nextKind = bag(KINDS);
  const nextSpot = bag(SPOTS);
  bursts.forEach(({ from, to, count }) => {
    for (let i = 0; i < count; i++) {
      const at = Math.round(between(from, to));
      const life = frames(pick([2, 2, 3, 3, 4, 6]) * pace);
      const kind = nextKind();
      const spot = nextSpot();
      const y = between(...spot.y);
      const x = between(...spot.x);
      if (kind === 'tear') {
        const w = between(7, 34);
        const place = { x: x - w * between(.25, .75), y, w, h: Math.round(between(4, Math.random() < .3 ? 28 : 13)) };
        // A torn piece rarely finds its place at once: it is thrown, then thrown again, nearer.
        let start = at;
        let reach = Math.floor(Math.random() * 3);
        for (let step = Math.random() < .55 ? 2 : 1; step >= 0 && reach < THROWS.length; step--) {
          const [shift, apart] = THROWS[reach];
          pieces.push({ kind, ...place, shift, apart, at: start, ms: life });
          start += life;
          reach += 1 + Math.floor(Math.random() * 2);
        }
        continue;
      }
      const w = kind === 'line' ? between(16, 36) : between(1.6, 9);
      const piece = { kind: kind === 'line' ? 'gone' : kind, x: x - w / 2, y, w, h: kind === 'line' ? 2 : Math.round(between(4, 12)) } as const;
      pieces.push({ ...piece, at, ms: life });
      // Some come back once, a little to the side.
      if (Math.random() < .3) pieces.push({ ...piece, x: piece.x + between(-2.5, 2.5), at: at + life + frames(pick([1, 2, 4])), ms: frames(2) });
    }
  });
  return pieces;
}

/** A stretch of one side falls out of register and catches again, less each time. The meter and the reading column stay clear. */
function flutter(until: number): Slip[] {
  const slips: Slip[] = [];
  let at = 0;
  while (at < until) {
    const left = 1 - at / until;
    const ms = frames(pick([2, 3, 3, 5, 7]));
    const apart = Math.round(left * 4 * (.4 + .6 * Math.random()));
    const side = pick([{ x: 0, w: 24 }, { x: 85, w: 15 }]);
    // The top of the page and the bottom are where the sides have their lettering.
    const h = between(20, 38);
    if (apart > 0) slips.push({ ...side, top: Math.random() < .5 ? 0 : 100 - h, h, shift: 0, apart, at, ms });
    at += ms + (Math.random() < .4 ? frames(pick([2, 3, 6])) : 0);
  }
  return slips;
}

function strike(at: number, hue: Strike['hue']): Strike[] {
  const line = { x: between(4, 96), top: between(7, 40), len: between(26, 56), hue, shape: Math.floor(Math.random() * 3) };
  return [{ ...line, at, ms: frames(3) }, { ...line, at: at + frames(5), ms: frames(2) }];
}

/** Whole effect, ms. `depart` ends with the takeover; `settle` starts under the white, as it lifts (SHIFT_TIMING.exit). */
export const SIGNAL_MS = { depart: 420, settle: { steins_gate: 1300, beta: 1600 } } as const;

/** Going in: the whole picture loses register and lines slip, then wider ones further, while the bands (shiftBands) begin to take the page. */
function depart(): Faults {
  const slip = (top: number, h: number, shift: number, apart: number, at: number, ms: number): Slip => ({ x: 0, w: 100, top, h, shift, apart, at, ms });
  return {
    slips: [
      slip(0, 100, 0, 1, 16, 64), slip(0, 100, 0, 3, 96, 80), slip(0, 100, 0, 2, 176, 48), slip(0, 100, 0, 6, 224, 196),
      slip(47, 1.6, 9, 5, 16, 48), slip(21, 2.4, -16, 7, 64, 48), slip(62, 5, 9, 5, 96, 48), slip(33, 7, -42, 13, 128, 48),
      slip(78, 4, 28, 10, 160, 64), slip(9, 8, 28, 10, 208, 64), slip(52, 9, -42, 13, 208, 80), slip(84, 10, -42, 13, 256, 164), slip(18, 6, 28, 10, 288, 132),
    ],
    pieces: chatter([{ from: 20, to: 150, count: 5 }, { from: 150, to: 340, count: 10 }], 1),
    strikes: strike(120, 'cyan'),
  };
}

function settle(line: Worldline): Faults {
  const pace = line === 'beta' ? 1.3 : 1;
  const wide = SIGNAL_MS.settle[line] / SIGNAL_MS.settle.steins_gate;
  const burst = (from: number, to: number, count: number): Burst => ({ from: from * wide, to: to * wide, count });
  return {
    slips: flutter(900 * wide),
    // Thick at first, a breath, a second fit, a longer breath, one last twitch.
    pieces: chatter([burst(60, 380, 13), burst(500, 680, 8), burst(880, 960, 4), burst(1130, 1150, 1)], pace),
    strikes: [...strike(260 * wide, line === 'beta' ? 'orange' : 'cyan'), ...strike(580 * wide, line === 'beta' ? 'cyan' : 'orange')],
  };
}

export function faultsOf(mode: 'depart' | 'settle', line: Worldline): Faults {
  return mode === 'depart' ? depart() : settle(line);
}
