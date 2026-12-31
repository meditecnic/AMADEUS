/* What the two globes of ActGlyph.tsx share: SG's chalk (actChalk.ts) and β's points of light (actLight.ts). */

export type Act = 'thinking' | 'searching' | 'reading' | 'recalling' | 'writing';

/** An act under way: `t` seconds of it, `age` seconds she has been at work on this reply, which deepens the thinking. */
export interface Turn { act: Act; t: number; age: number }

/** Paints the globe round (0, 0) in CSS px. While `k` goes from 0 to 1 it turns from what it was doing into `now`. */
export type Paint = (c: CanvasRenderingContext2D, now: Turn, was: Turn | null, k: number, dpr: number) => void;

export const TAU = Math.PI * 2;
export const unit = (v: number) => Math.min(1, Math.max(0, v));
export const ease = (v: number) => { const k = unit(v); return k * k * (3 - 2 * k); };
export const between = (a: number, b: number, v: number) => ease((v - a) / (b - a));

/** A long think goes three steps deeper: after three, eight and sixteen seconds. */
export const depthOf = (age: number) => [between(3, 5, age), between(8, 11, age), between(16, 20, age)] as const;

/** A number from 0 to 1 that is always the same for the same two. */
export const lot = (a: number, b: number) => { const v = Math.sin(a * 127.1 + b * 311.7) * 43758.5453; return v - Math.floor(v); };
