import type { ReactNode } from 'react';
import { useExitPresence } from './useExitPresence';
import { useReducedMotion } from './useReducedMotion';

export interface ModalPresence {
  /** True only while the committed/cancelled dialog plays its inert exit animation. */
  leaving: boolean;
  /** Call when the exit animation ends (onAnimationEnd). */
  done: () => void;
  /** Current prefers-reduced-motion setting. */
  reducedMotion: boolean;
}

type ValueModalProps<T> = {
  value: T | null | undefined;
  open?: never;
  fallbackMs?: number;
  children: (value: T, presence: ModalPresence) => ReactNode;
};

type BooleanModalProps = {
  open: boolean;
  value?: never;
  fallbackMs?: number;
  children: (presence: ModalPresence) => ReactNode;
};

export type PresenceModalProps<T = boolean> = ValueModalProps<T> | BooleanModalProps;

/**
 * Shared enter/exit presence wrapper for modal dialogs (T31).
 * Keeps the last payload mounted as an inert exit ghost until the exit animation ends
 * (including the 120ms opacity-only fade-out under prefers-reduced-motion).
 */
export function PresenceModal<T>(props: ValueModalProps<T>): ReactNode;
export function PresenceModal(props: BooleanModalProps): ReactNode;
export function PresenceModal<T>(props: PresenceModalProps<T>): ReactNode {
  const reducedMotion = useReducedMotion();
  const isBooleanMode = 'open' in props && props.open !== undefined;
  const rawValue: unknown = isBooleanMode ? (props.open ? true : null) : (props.value ?? null);

  const presence = useExitPresence(rawValue, reducedMotion, {
    keepOnReduced: true,
    fallbackMs: props.fallbackMs,
  });

  if (presence.shown === null) return null;

  const state: ModalPresence = {
    leaving: presence.leaving,
    done: presence.done,
    reducedMotion,
  };

  if (isBooleanMode) {
    return (props as BooleanModalProps).children(state);
  }
  return (props as ValueModalProps<T>).children(presence.shown as T, state);
}
