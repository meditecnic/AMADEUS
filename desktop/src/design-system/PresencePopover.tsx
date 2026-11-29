import type { AnimationEventHandler, ReactNode } from 'react';
import { useExitPresence } from './useExitPresence';
import { useReducedMotion } from './useReducedMotion';

export type PopoverSide = 'bottom' | 'top';

const POPOVER_EXIT_ANIMATIONS = new Set([
  'amadeus-pop-out-down',
  'amadeus-pop-out-up',
  'amadeus-fade-out',
]);

export interface PopoverPresenceProps {
  className: string;
  'data-presence': 'open' | 'leaving';
  'data-popover-side': PopoverSide;
  'data-reduced-fade': 'in' | 'out';
  inert: boolean;
  'aria-hidden': true | undefined;
  onAnimationEnd: AnimationEventHandler<HTMLElement>;
}

export interface PopoverPresence {
  leaving: boolean;
  done: () => void;
  reducedMotion: boolean;
  side: PopoverSide;
  /** Ready-to-spread attributes implementing enter/exit/reduced-motion on the popover root element. */
  presenceProps: PopoverPresenceProps;
}

type ValuePopoverProps<T> = {
  value: T | null | undefined;
  open?: never;
  side?: PopoverSide | ((value: T) => PopoverSide);
  fallbackMs?: number;
  children: (value: T, presence: PopoverPresence) => ReactNode;
};

type BooleanPopoverProps = {
  open: boolean;
  value?: never;
  side?: PopoverSide;
  fallbackMs?: number;
  children: (presence: PopoverPresence) => ReactNode;
};

export type PresencePopoverProps<T = boolean> = ValuePopoverProps<T> | BooleanPopoverProps;

/**
 * Shared enter/exit presence wrapper for downward/upward popovers and dropdown menus
 * (SalieriSelect T17, ReferencedMarks, and future menus in C2/D/E).
 * Keeps the closing surface mounted as an inert ghost until its exit animation finishes.
 */
export function PresencePopover<T>(props: ValuePopoverProps<T>): ReactNode;
export function PresencePopover(props: BooleanPopoverProps): ReactNode;
export function PresencePopover<T>(props: PresencePopoverProps<T>): ReactNode {
  const reducedMotion = useReducedMotion();
  const isBooleanMode = 'open' in props && props.open !== undefined;
  const rawValue: unknown = isBooleanMode ? (props.open ? true : null) : (props.value ?? null);

  const presence = useExitPresence(rawValue, reducedMotion, {
    keepOnReduced: true,
    fallbackMs: props.fallbackMs,
  });

  if (presence.shown === null) return null;

  const side: PopoverSide = typeof props.side === 'function'
    ? props.side(presence.shown as T)
    : (props.side ?? 'bottom');

  const leaving = presence.leaving;
  const presenceProps: PopoverPresenceProps = {
    className: leaving ? 'am-popover leaving' : 'am-popover',
    'data-presence': leaving ? 'leaving' : 'open',
    'data-popover-side': side,
    'data-reduced-fade': leaving ? 'out' : 'in',
    inert: leaving,
    'aria-hidden': leaving || undefined,
    onAnimationEnd: (event) => {
      if (
        leaving
        && event.target === event.currentTarget
        && POPOVER_EXIT_ANIMATIONS.has(event.animationName)
      ) {
        presence.done();
      }
    },
  };

  const state: PopoverPresence = {
    leaving,
    done: presence.done,
    reducedMotion,
    side,
    presenceProps,
  };

  if (isBooleanMode) {
    return (props as BooleanPopoverProps).children(state);
  }
  return (props as ValuePopoverProps<T>).children(presence.shown as T, state);
}
