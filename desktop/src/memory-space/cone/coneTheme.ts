// Two world lines, same geometry (DIRECTION 15.6). The colours match the sheet's --m-* roles. The memory sheet is
// laid in the paper's tone (the matte band, hollow stars): the shaders take a hex's working-space channels, so these
// hexes are the ones whose linear values come out as that sheet (SG about #222729 on screen, β about #141b19).
// SHEET_PAPER below works the exact tone out of the band's own formula; MemorySpace paints the sheet with it.
import { Color } from 'three';

import type { RGB } from './coneFrame';

export type ConeWorldline = 'steins_gate' | 'beta';

export type ConeTheme = {
  paper: string;
  ink: string;
  acc: string;
  her: string;
  /** Structure lines: paper-white ink on SG, rust copper on β. */
  struct: string;
  structA: number;
  /** β draws its rings dotted. */
  dots: boolean;
  /** Springs: frequency in Hz and damping ratio. */
  spring: { f: number; z: number };
  /** β moves 1.3 times slower. */
  k: number;
};

export const CONE_THEMES: Record<ConeWorldline, ConeTheme> = {
  steins_gate: {
    paper: '#5e6467', ink: '#ecebe7', acc: '#8fdcff', her: '#ff9cc3', struct: '#ecebe7',
    structA: 1, dots: false, spring: { f: 1.55, z: 1 }, k: 1,
  },
  beta: {
    paper: '#495551', ink: '#ede6dd', acc: '#e98a4f', her: '#f28ca8', struct: '#e98a4f',
    structA: 1.25, dots: true, spring: { f: 1.2, z: 0.74 }, k: 1.3,
  },
};

/** Shader colours are the working-space channels of the hex, as in the approved mock-up. */
export function rgb(hex: string): RGB {
  const c = new Color(hex);
  return [c.r, c.g, c.b];
}

/** The matte band's tone (BEZEL_FRAG): the paper lifted a little and touched with ink, in working-space channels. */
export const BEZEL_PAPER_GAIN = 1.18;
export const BEZEL_INK_MIX = 0.012;

/** The band's tone as it lands on screen. The shader writes its working-space channels straight out, so these
 *  bytes are what the sheet under the cone must be for the band to have no edge. */
function bandOnScreen(theme: ConeTheme): string {
  const paper = new Color(theme.paper);
  const ink = new Color(theme.ink);
  const byte = (p: number, i: number) => Math.round(Math.min(1, p * BEZEL_PAPER_GAIN + i * BEZEL_INK_MIX) * 255);
  return `#${[byte(paper.r, ink.r), byte(paper.g, ink.g), byte(paper.b, ink.b)].map((b) => b.toString(16).padStart(2, '0')).join('')}`;
}

/** The memory sheet's ground, one per world line: exactly the cone's paper as drawn. */
export const SHEET_PAPER: Record<ConeWorldline, string> = {
  steins_gate: bandOnScreen(CONE_THEMES.steins_gate),
  beta: bandOnScreen(CONE_THEMES.beta),
};
