// Two world lines, one geometry. The shaders write a hex's working-space channels straight out.
import { Color } from 'three';

import type { Worldline } from '../types';
import type { RGB } from './frame';

export type Theme = {
  paper: string;
  ink: string;
  acc: string;
  her: string;
  /** Where the reader is, and what is kept or found. */
  pencil: string;
  /** Structure lines: paper-white ink on SG, rust copper on β. */
  struct: string;
  structA: number;
  /** How solid the skin is. */
  skin: number;
  /** β draws its rings dotted. */
  dots: boolean;
  /** Springs: frequency in Hz and damping ratio. */
  spring: { f: number; z: number };
  /** β moves 1.3 times slower. */
  k: number;
};

export const THEMES: Record<Worldline, Theme> = {
  steins_gate: {
    paper: '#5e6467', ink: '#ecebe7', acc: '#8fdcff', her: '#ff9cc3', pencil: '#e5484d', struct: '#ecebe7',
    structA: 1.15, skin: 0.062, dots: false, spring: { f: 1.55, z: 1 }, k: 1,
  },
  beta: {
    paper: '#495551', ink: '#ede6dd', acc: '#e98a4f', her: '#f28ca8', pencil: '#ff6a3c', struct: '#e98a4f',
    structA: 1.55, skin: 0.1, dots: true, spring: { f: 1.2, z: 0.74 }, k: 1.3,
  },
};

/** Shader colours are the working-space channels of the hex, as in the approved mock-up. */
export function rgb(hex: string): RGB {
  const c = new Color(hex);
  return [c.r, c.g, c.b];
}

export const BEZEL_PAPER_GAIN = 1.18;
export const BEZEL_INK_MIX = 0.012;
