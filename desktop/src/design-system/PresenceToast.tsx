import type { ReactNode } from 'react';
import { useExitPresence } from './useExitPresence';
import { useReducedMotion } from './useReducedMotion';

const TOAST_EXIT_ANIMATIONS = new Set(['amadeus-toast-out', 'amadeus-fade-out']);

export interface ToastPresence {
  leaving: boolean;
  done: () => void;
  reducedMotion: boolean;
}

type CommonToastProps = {
  role?: 'status' | 'alert';
  testId?: string;
  fallbackMs?: number;
};

type ValueToastProps<T> = CommonToastProps & {
  value: T | null | undefined;
  open?: never;
  className?: string | ((value: T) => string);
  children: (value: T, presence: ToastPresence) => ReactNode;
};

type BooleanToastProps = CommonToastProps & {
  open: boolean;
  value?: never;
  className?: string;
  children: (presence: ToastPresence) => ReactNode;
};

export type PresenceToastProps<T = boolean> = ValueToastProps<T> | BooleanToastProps;

/**
 * Shared enter/exit presence wrapper for toast notifications (T32).
 * Plays --dur-base/--ease-enter on mount and --dur-quick/--ease-exit on dismiss
 * (or 120ms opacity-only fade under prefers-reduced-motion).
 */
export function PresenceToast<T>(props: ValueToastProps<T>): ReactNode;
export function PresenceToast(props: BooleanToastProps): ReactNode;
export function PresenceToast<T>(props: PresenceToastProps<T>): ReactNode {
  const reducedMotion = useReducedMotion();
  const isBooleanMode = 'open' in props && props.open !== undefined;
  const rawValue: unknown = isBooleanMode ? (props.open ? true : null) : (props.value ?? null);

  const presence = useExitPresence(rawValue, reducedMotion, {
    keepOnReduced: true,
    fallbackMs: props.fallbackMs,
  });

  if (presence.shown === null) return null;

  const leaving = presence.leaving;
  const resolvedClass = typeof props.className === 'function'
    ? props.className(presence.shown as T)
    : (props.className ?? '');
  const className = [resolvedClass, 'am-toast', leaving ? 'leaving' : ''].filter(Boolean).join(' ');

  const state: ToastPresence = {
    leaving,
    done: presence.done,
    reducedMotion,
  };

  return (
    <div
      className={className}
      data-presence={leaving ? 'leaving' : 'open'}
      data-reduced-fade={leaving ? 'out' : 'in'}
      data-testid={leaving ? undefined : props.testId}
      role={leaving ? undefined : props.role}
      inert={leaving}
      aria-hidden={leaving || undefined}
      onAnimationEnd={(event) => {
        if (
          leaving
          && event.target === event.currentTarget
          && TOAST_EXIT_ANIMATIONS.has(event.animationName)
        ) {
          presence.done();
        }
      }}
    >
      {isBooleanMode
        ? (props as BooleanToastProps).children(state)
        : (props as ValueToastProps<T>).children(presence.shown as T, state)}
    </div>
  );
}
