import { createElement, forwardRef, type ForwardRefExoticComponent, type ReactNode, type RefAttributes } from 'react';

const STRIPPED_PROPS = new Set([
  'layout', 'layoutId', 'layoutDependency', 'layoutScroll', 'layoutRoot',
  'initial', 'animate', 'exit', 'transition', 'variants',
  'whileHover', 'whileTap', 'whileFocus', 'whileDrag', 'whileInView',
  'viewport', 'drag', 'dragConstraints', 'onLayoutAnimationStart', 'onLayoutAnimationComplete',
]);

function stripMotionProps(props: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(props)) {
    if (!STRIPPED_PROPS.has(key)) out[key] = value;
  }
  return out;
}

type LightComp = ForwardRefExoticComponent<Record<string, unknown> & RefAttributes<HTMLElement>>;
const tagCache = new Map<string, LightComp>();

export const motion = new Proxy(
  {},
  {
    get(_target, prop: string) {
      const existing = tagCache.get(prop);
      if (existing) return existing;
      const created: LightComp = forwardRef<HTMLElement, Record<string, unknown>>((props, ref) =>
        createElement(prop, { ...stripMotionProps(props), ref }),
      );
      created.displayName = `LightMotion(${prop})`;
      tagCache.set(prop, created);
      return created;
    },
  },
);

export function MotionConfig({ children }: { children: ReactNode }) {
  return children;
}

export function useReducedMotion(): boolean {
  return false;
}

export function motionValue<T>(initial: T) {
  let current = initial;
  return {
    get: () => current,
    set: (next: T) => { current = next; },
    jump: (next: T) => { current = next; },
    on: () => () => {},
    destroy: () => {},
  };
}

export function springValue(source: ReturnType<typeof motionValue<number>>) {
  return motionValue(source.get());
}

export function animate() {
  return {
    stop: () => {},
    complete: () => {},
    cancel: () => {},
    then: (resolve?: () => void) => Promise.resolve().then(resolve),
  };
}
