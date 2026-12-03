import { useRef, type ReactElement } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { useExitPresence } from './useExitPresence';

/** One candidate for the slot; `key` names the kind of notice, so a notice whose text changes (a retry count)
 *  stays in place instead of entering again. */
export interface SlotNotice {
  key: string;
  node: ReactElement;
}

/**
 * The one notice line between the log and the composer. Candidates arrive in priority order and only the first
 * present one is shown; the rest wait their turn and need no state of their own. A notice rises in on the B-pack
 * enter tier (--dur-base / --ease-enter) and leaves on the shorter exit tier, inert and hidden from assistive tech
 * while it fades; under reduced motion both are the 120ms opacity-only fade. A higher notice replaces a lower one at
 * once (it enters; the replaced one does not linger behind it).
 */
export function NoticeSlot({ notices }: { notices: Array<SlotNotice | null | false | undefined | ''> }) {
  const top = notices.find((notice): notice is SlotNotice => Boolean(notice)) ?? null;
  const reducedMotion = useReducedMotion();
  const presence = useExitPresence(top?.key ?? null, reducedMotion, { keepOnReduced: true });
  const last = useRef<SlotNotice | null>(null);
  if (top) last.current = top;
  const shown = top ?? (presence.leaving && last.current?.key === presence.shown ? last.current : null);
  if (!shown) return null;
  const leaving = presence.leaving;
  return (
    <div
      key={shown.key}
      className={`ws2-notice-slot${leaving ? ' leaving' : ''}`}
      data-notice={shown.key}
      data-reduced-fade={leaving ? 'out' : 'in'}
      inert={leaving}
      aria-hidden={leaving || undefined}
      onAnimationEnd={(event) => {
        if (leaving && event.target === event.currentTarget && /^(ws2-notice-out|amadeus-fade-out)$/.test(event.animationName)) presence.done();
      }}
    >
      {shown.node}
    </div>
  );
}
