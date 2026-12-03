import { useEffect, useState } from 'react';

/** Below this threshold, loading stays completely silent (no text, no spinner, no flash). */
export const LOADING_INDICATOR_DELAY_MS = 300;

/** From indicatorMs to copyMs only a quiet visual indicator is shown; waiting copy appears here. */
export const LOADING_COPY_DELAY_MS = 500;

export type LoadingStage = 'idle' | 'silent' | 'indicator' | 'copy';

export interface DelayedLoadingOptions {
  /** Delay before showing a lightweight silent indicator (default 300ms). */
  indicatorMs?: number;
  /** Delay before showing visible waiting copy text (default 500ms). */
  copyMs?: number;
}

export interface DelayedLoadingState {
  stage: LoadingStage;
  /** True once loading has persisted for at least indicatorMs (300ms). */
  showIndicator: boolean;
  /** True once loading has persisted for at least copyMs (500ms). */
  showCopy: boolean;
}

/**
 * Motion constitution §2.3 loading silence threshold:
 * - < 300ms: 'silent' (nothing rendered, prevents flash on fast local calls)
 * - 300–500ms: 'indicator' (quiet visual indicator only, no waiting copy)
 * - >= 500ms: 'copy' (indicator + waiting copy text)
 */
export function useDelayedLoading(
  loading: boolean,
  options?: DelayedLoadingOptions,
): DelayedLoadingState {
  const indicatorMs = Math.max(0, options?.indicatorMs ?? LOADING_INDICATOR_DELAY_MS);
  const copyMs = Math.max(indicatorMs, options?.copyMs ?? LOADING_COPY_DELAY_MS);

  const [stage, setStage] = useState<LoadingStage>(() => (loading ? 'silent' : 'idle'));

  useEffect(() => {
    if (!loading) {
      setStage('idle');
      return;
    }

    setStage(indicatorMs === 0 ? (copyMs === 0 ? 'copy' : 'indicator') : 'silent');

    const timers: number[] = [];
    if (indicatorMs > 0) {
      timers.push(
        window.setTimeout(() => {
          setStage((current) => (current === 'silent' ? 'indicator' : current));
        }, indicatorMs),
      );
    }
    if (copyMs > 0) {
      timers.push(
        window.setTimeout(() => {
          setStage('copy');
        }, copyMs),
      );
    }

    return () => {
      timers.forEach((id) => window.clearTimeout(id));
    };
  }, [loading, indicatorMs, copyMs]);

  const effectiveStage: LoadingStage = loading ? (stage === 'idle' ? 'silent' : stage) : 'idle';
  return {
    stage: effectiveStage,
    showIndicator: effectiveStage === 'indicator' || effectiveStage === 'copy',
    showCopy: effectiveStage === 'copy',
  };
}
