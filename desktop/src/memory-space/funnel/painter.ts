import type { PerspectiveCamera } from 'three';
import type { Layers, Seg } from './build';
import type { ConeFrame, Viewport } from './frame';
import type { Plan } from './layout';
import type { Theme } from './theme';

/** How far the pen has got with each part; 2 and more is done. */
export type Reveal = { struct: number; points: number; world: number; rim: number };
export const DRAWN: Reveal = { struct: 2, points: 2, world: 2, rim: 2 };

export type View = {
  camera: PerspectiveCamera;
  viewport: Viewport;
  /** 1 lies flat on the disc, 0 stands. */
  flat: number;
  /** Distance from the eye to what it looks at. */
  away: number;
  reveal: Reveal;
  /** The part that only shows from further back. */
  far: number;
  /** The thread between two days, as far as it has run. */
  thread: number;
  /** Index of a subject; the others step back. */
  focus: number;
  hover: string | null;
  lit: ReadonlySet<string> | null;
};

export type Painter = {
  setPlan: (plan: Plan, frame: ConeFrame, theme: Theme, layers: Layers) => void;
  setOver: (over: { thread: Seg[]; plumb: Seg[] }) => void;
  resize: (width: number, height: number, ratio: number) => void;
  draw: (view: View) => void;
  dispose: () => void;
};
