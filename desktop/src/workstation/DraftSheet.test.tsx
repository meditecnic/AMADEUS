import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DraftSheet } from './DraftSheet';

/** The screen: frames come when a test asks for them, at the rate it asks for. */
let frames: Map<number, FrameRequestCallback>;
let now: number;
let look: IntersectionObserverCallback;
const show = (seconds: number, hz: number) => {
  for (let i = 0; i < Math.round(seconds * hz); i++) {
    now += 1000 / hz;
    const due = [...frames.values()];
    frames.clear();
    due.forEach((frame) => frame(now));
  }
};
const onScreen = (isIntersecting: boolean) => act(() => look([{ isIntersecting } as IntersectionObserverEntry], {} as IntersectionObserver));
const windowHidden = (hidden: boolean) => act(() => {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden);
  document.dispatchEvent(new Event('visibilitychange'));
});

function drawn(container: HTMLElement) {
  const tail = container.querySelector('polyline')!.getAttribute('points')!.split(' ').map((p) => p.split(',').map(Number));
  const head = container.querySelector('polyline ~ circle')!;
  return { tail, head: [Number(head.getAttribute('cx')), Number(head.getAttribute('cy'))], opacity: Number((head.parentElement as Element as SVGGElement).style.opacity) };
}
const apart = ([ax, ay]: number[], [bx, by]: number[]) => Math.hypot(ax - bx, ay - by);

beforeEach(() => {
  frames = new Map(); now = 1000;
  let id = 0;
  vi.stubGlobal('requestAnimationFrame', (frame: FrameRequestCallback) => { frames.set(++id, frame); return id; });
  vi.stubGlobal('cancelAnimationFrame', (n: number) => frames.delete(n));
  vi.stubGlobal('IntersectionObserver', class { constructor(seen: IntersectionObserverCallback) { look = seen; } observe() {} disconnect() {} });
  vi.spyOn(Math, 'random').mockReturnValue(0.37);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const beta = (props: { covered?: boolean } = {}) => <DraftSheet worldline="beta" {...props} />;

describe('the two points on β\'s attractor', () => {
  it.each([60, 144, 300])('leave the same tail on a %i Hz screen', (hz) => {
    const { container } = render(beta());
    onScreen(true);
    show(8, hz);
    // where the head was, frame by frame: the tail's far end is where it was 1.82 s ago
    const was: [number, number[]][] = [];
    for (let i = 0; i < 2.5 * hz; i++) { show(1 / hz, hz); was.push([now, drawn(container).head]); }
    const { tail } = drawn(container);
    const [then] = was.reduce((best, at) => (apart(at[1], tail[0]) < apart(best[1], tail[0]) ? at : best));
    expect((now - then) / 1000).toBeGreaterThan(1.78);
    expect((now - then) / 1000).toBeLessThan(1.87);
    expect(new Set(tail.map(String)).size).toBeGreaterThanOrEqual(110);
  });

  it.each<[string, () => void, () => void]>([
    ['the window is minimised', () => windowHidden(true), () => windowHidden(false)],
    ['her portrait stands in their place', () => onScreen(false), () => onScreen(true)],
  ])('stand still while %s, and go on from there', (_, leave, back) => {
    const { container } = render(beta());
    onScreen(true);
    show(40, 60);
    const before = drawn(container);
    leave();
    expect(frames.size).toBe(0);
    now += 200_000;
    back();
    show(0.1, 60);
    const after = drawn(container);
    expect(after.opacity).toBe(1);
    expect(after.tail.length).toBe(before.tail.length);
    expect(apart(after.head, before.head)).toBeLessThan(40);
  });

  it('stand still once another page has come over the sheet, and go on from there', async () => {
    const { container, rerender } = render(beta());
    onScreen(true);
    show(40, 60);
    const before = drawn(container);
    await act(async () => rerender(beta({ covered: true })));
    expect(frames.size).toBe(0);
    now += 200_000;
    await act(async () => rerender(beta()));
    show(0.1, 60);
    const after = drawn(container);
    expect(after.opacity).toBe(1);
    expect(apart(after.head, before.head)).toBeLessThan(40);
  });

  it('do not hurry to make up for a stall', () => {
    const { container } = render(beta());
    onScreen(true);
    show(10, 60);
    const before = drawn(container);
    now += 450;
    show(1 / 60, 60);
    expect(apart(drawn(container).head, before.head)).toBeLessThan(60);
  });
});

describe('Steins;Gate\'s clock', () => {
  const sg = (props: { still?: boolean; covered?: boolean } = {}) => <DraftSheet worldline="steins_gate" {...props} />;
  /** Hours and minutes as the two hands stand, set from the sheet's clock. */
  const hands = (container: HTMLElement) => {
    const angle = (hand: string) => parseFloat(([...container.querySelectorAll<HTMLElement>('.ds-part')].find((part) => part.querySelector(`path[d^="${hand}"]`)))!.style.getPropertyValue('--a0'));
    return `${Math.floor(angle('M-7 34') / 30)}:${String(Math.round(angle('M-5 40') / 6)).padStart(2, '0')}`;
  };
  const caption = (container: HTMLElement) => container.querySelector('.cap.sub')!.textContent!.slice(0, 5);

  beforeEach(() => { vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] }); vi.setSystemTime(new Date(2026, 11, 31, 10, 5)); });
  afterEach(() => { vi.useRealTimers(); });

  it('stops at the time the line went down, its hands with its caption', () => {
    const { container, rerender } = render(sg());
    act(() => { vi.advanceTimersByTime(40 * 60_000); });
    rerender(sg({ still: true }));
    act(() => { vi.advanceTimersByTime(10 * 60_000); });
    expect(caption(container)).toBe('10:45');
    expect(hands(container)).toBe('10:45');
  });

  it('stands still once another page has come over the sheet, and shows the time again when it goes', async () => {
    const { container, rerender } = render(sg());
    await act(async () => rerender(sg({ covered: true })));
    act(() => { vi.advanceTimersByTime(40 * 60_000); });
    expect(caption(container)).toBe('10:05');
    expect(container.querySelector('.ds-part.run, .ds-part.rock')).toBeNull();
    await act(async () => rerender(sg()));
    expect(caption(container)).toBe('10:45');
    expect(hands(container)).toBe('10:45');
    expect(container.querySelector('.ds-part.run')).not.toBeNull();
  });
});
