import { useCallback, useEffect, useState } from 'react';

/** Upper bound for an exit that never reports its end (hidden tab, removed animation). Longer than any β exit. */
export const EXIT_FALLBACK_MS = 400;

/** Upper bound for the 120ms opacity-only exit fade under prefers-reduced-motion. */
export const REDUCED_EXIT_FALLBACK_MS = 220;

export interface ExitPresenceOptions {
  /**
   * Keep the inert exit ghost under prefers-reduced-motion so surfaces opted into
   * the 120ms opacity-only cross-fade (--dur-reduced-fade) do not 0ms hard-cut.
   * Defaults to false to preserve legacy direct-hook callers.
   */
  keepOnReduced?: boolean;
  /** Override safety fallback timeout (ms). */
  fallbackMs?: number;
}

export interface ExitPresence<T> {
  /** What to render: the live value, or the last one while it plays its exit. */
  shown: T | null;
  /** True only for the exit ghost; the business value is already gone and the ghost must be inert. */
  leaving: boolean;
  /** Ends the exit early (animationend). */
  done: () => void;
}

/**
 * Keeps the last value of a closing surface on screen for its exit animation only. Business state has
 * already moved on, so nothing here can delay a selection or deletion. A reopen, a direct swap to
 * another value or unmount drops a stale ghost immediately.
 */
export function useExitPresence<T>(
  value: T | null,
  reduced: boolean,
  options?: ExitPresenceOptions,
): ExitPresence<T> {
  const keepOnReduced = options?.keepOnReduced ?? false;
  const fallbackMs = options?.fallbackMs ?? (reduced ? REDUCED_EXIT_FALLBACK_MS : EXIT_FALLBACK_MS);

  const [previous, setPrevious] = useState<T | null>(value);
  const [ghost, setGhost] = useState<T | null>(null);
  if (value !== previous) {
    setPrevious(value);
    setGhost(value === null && (!reduced || keepOnReduced) ? previous : null);
  }
  const done = useCallback(() => setGhost(null), []);
  useEffect(() => {
    if (ghost === null) return;
    const timer = window.setTimeout(done, fallbackMs);
    return () => window.clearTimeout(timer);
  }, [ghost, done, fallbackMs]);
  return { shown: value ?? ghost, leaving: value === null && ghost !== null, done };
}
