import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useEvenPace } from './useEvenPace';

let frames: FrameRequestCallback[];
let now: number;
/** A screen of `hz`; while the page is busy it sees only every third refresh for a while. */
const screen = (hz: number, busy = 0) => {
  for (let i = 0; i < 60; i++) {
    now += (i < busy ? 3 : 1) * 1000 / hz;
    const due = frames;
    frames = [];
    due.forEach((frame) => frame(now));
  }
};
const motion = (duration: number, iterations: number, startTime = 1005) => {
  const timing = { duration, iterations, easing: 'linear' };
  return { timing, startTime, effect: { getTiming: () => timing, updateTiming: (next: object) => Object.assign(timing, next) } };
};
let running: ReturnType<typeof motion>[];
const root = () => Object.assign(document.createElement('div'), { getAnimations: () => running as unknown as Animation[] });

beforeEach(() => {
  frames = []; now = 1000; running = [];
  vi.stubGlobal('requestAnimationFrame', (frame: FrameRequestCallback) => frames.push(frame));
  vi.stubGlobal('cancelAnimationFrame', () => { frames = []; });
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it.each([[144, 0], [300, 0], [300, 20]])('moves what never ends sixty times a second on a %i Hz screen, all on one beat', (hz, busy) => {
  const second = motion(60_000, Infinity, 1005), breath = motion(5500, Infinity, 1011), entrance = motion(900, 1);
  running = [second, breath, entrance];
  renderHook(() => useEvenPace(root()));
  screen(hz, busy);
  expect(second.timing.easing).toBe('steps(3600)');
  expect(breath.timing.easing).toBe('steps(330)');
  const beats = [second, breath].map((m) => (m.startTime * 60) / 1000);
  beats.forEach((beat) => expect(beat).toBeCloseTo(Math.round(beat), 6));
  expect(entrance.timing.easing).toBe('linear');
  expect(entrance.startTime).toBe(1005);
});

it('leaves an ordinary screen alone', () => {
  const second = motion(60_000, Infinity);
  running = [second];
  renderHook(() => useEvenPace(root()));
  screen(60);
  expect(second.timing.easing).toBe('linear');
  expect(second.startTime).toBe(1005);
});

it('takes in what starts later, and looks at the screen again when the window comes back', () => {
  const el = root();
  renderHook(() => useEvenPace(el));
  screen(300);
  const waiting = motion(1000, Infinity);
  const child = el.appendChild(Object.assign(document.createElement('i'), { getAnimations: () => [waiting] as unknown as Animation[] }));
  child.dispatchEvent(new Event('animationstart', { bubbles: true }));
  expect(waiting.timing.easing).toBe('steps(60)');
  running = [waiting];
  document.dispatchEvent(new Event('visibilitychange'));
  screen(60);
  expect(waiting.timing.easing).toBe('linear');
});
