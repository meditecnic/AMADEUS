import { useEffect } from 'react';

/*
 * What never ends on the page (the clock, her breathing, β's butterfly standing, a mark that waits) is drawn again at
 * every refresh, and the whole window with it: 300 times a second on a 300 Hz screen, where 60 look the same. On a fast
 * screen all of it moves on one beat of a sixtieth of a second, along the curve it had. An ordinary screen, and whatever
 * comes to an end, is left alone.
 */
const BEAT = 1000 / 60;
const FAST = 10;             // ms from one refresh to the next, or less
const FRAMES = 30;           // refreshes looked at to tell

function keepTime(animation: Animation, fast: boolean) {
  const { duration, iterations } = animation.effect?.getTiming() ?? {};
  if (iterations !== Infinity || typeof duration !== 'number') return;
  animation.effect!.updateTiming({ easing: fast ? `steps(${Math.max(1, Math.round(duration / BEAT))})` : 'linear' });
  if (fast && typeof animation.startTime === 'number') animation.startTime = Math.round(animation.startTime / BEAT) * BEAT;
}

export function useEvenPace(root: HTMLElement | null) {
  useEffect(() => {
    if (!root?.getAnimations) return undefined;
    let fast = false, raf = 0;
    const all = (from: Element) => from.getAnimations({ subtree: true }).forEach((animation) => keepTime(animation, fast));
    const started = (event: AnimationEvent) => { if (fast) all(event.target as Element); };
    // The window may have been carried to another screen while it was away.
    const look = () => {
      cancelAnimationFrame(raf);
      if (document.hidden) return;
      const gaps: number[] = [];
      let last = 0;
      const frame = (now: number) => {
        if (last) gaps.push(now - last);
        last = now;
        if (gaps.length < FRAMES) { raf = requestAnimationFrame(frame); return; }
        // A busy page skips refreshes, so the shorter gaps are the screen's own.
        const quick = gaps.sort((a, b) => a - b)[FRAMES >> 2] <= FAST;
        if (quick !== fast) { fast = quick; all(root); }
      };
      raf = requestAnimationFrame(frame);
    };
    look();
    root.addEventListener('animationstart', started);
    document.addEventListener('visibilitychange', look);
    return () => {
      cancelAnimationFrame(raf);
      root.removeEventListener('animationstart', started);
      document.removeEventListener('visibilitychange', look);
    };
  }, [root]);
}
