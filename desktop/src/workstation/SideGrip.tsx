import {
  useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode,
} from 'react';

import { EXIT_FALLBACK_MS } from '../design-system/useExitPresence';

/* The session list's width (v0.1.1 audit #6): dragged on its right rule, remembered on this machine. Below 1240px the
 * list is the fixed 256px drawer and the grip is hidden (workstation.css). */
export const SIDE_DEFAULT = 256;
export const SIDE_MIN = 200;
/** The widest a remembered width can be. The list shows at most the header's second rule (sideLines), so the widest,
 * remembered as this, stays on that rule as the date's text moves it (#469). */
export const SIDE_MAX = 420;
/** A drag that comes within this of a header rule lands on it, with no ease (#469). */
export const SIDE_SNAP = 8;
export const SIDE_RAIL = 60;
/** Dragged narrower, the edge stops at the minimum; the list folds only once the pointer is over the rail (#467). */
export const SIDE_FOLD = 60;
/** A drag from the rail pulls the list out as soon as it moves 4px (less is a click), and the same drag sizes it. */
export const SIDE_PULL = 64;
/** The reading column keeps at least this much beside the stage when the list is widened. */
export const TALK_MIN = 480;
export const SIDE_WIDTH_KEY = 'amadeus_pc_sidebar_width';

export function loadSideWidth(): number {
  try {
    const stored = Number(localStorage.getItem(SIDE_WIDTH_KEY));
    if (stored) return Math.min(SIDE_MAX, Math.max(SIDE_MIN, Math.round(stored)));
  } catch {}
  return SIDE_DEFAULT;
}

/** The header's two rules as list widths (#469): the widths that put the list's right rule under the rule between the
 * wordmark and the date (the default) and under the one after the date (the widest). The second moves with the
 * date's text, so both are read from the page as laid out. A header that is not laid out has no rules, and the
 * default and SIDE_MAX take their places. */
export function sideLines(root: HTMLElement): [number, number] {
  const x0 = root.getBoundingClientRect().left;
  const rule = (selector: string, otherwise: number) => {
    const cell = root.querySelector(selector);
    if (!cell) return otherwise;
    // The rule is the cell's 1px ::before; the list's rule is the last pixel of its width.
    const x = cell.getBoundingClientRect().left - x0 + (parseFloat(getComputedStyle(cell, '::before').left) || 0) + 1;
    return x > SIDE_MIN ? x : otherwise;
  };
  return [rule('.ws2-date', SIDE_DEFAULT), rule('.ws2-title', SIDE_MAX)];
}

/** The widest the list may open in this window: the header's second rule, as long as the stage keeps its width and the
 * reading column 480px; widths up to the default always fit, so the default frame never changes. The CSS on .ws2
 * bounds a remembered width the same way while the window is narrower, and gives it back when it widens again. */
export function sideMax(root: HTMLElement): number {
  const stage = root.querySelector('.ws2-stage')?.getBoundingClientRect().width ?? 0;
  return Math.min(sideLines(root)[1], Math.max(SIDE_DEFAULT, Math.floor(window.innerWidth - stage - TALK_MIN)));
}

/** The width kept for one shown: on the second rule it is kept as the widest, so it stays on the rule (#469). */
const keep = (px: number, root: HTMLElement) => (px >= sideLines(root)[1] ? SIDE_MAX : Math.round(px));

type Props = {
  root: HTMLElement | null;
  width: number;
  collapsed: boolean;
  inert?: boolean;
  /** A width the grip settles on (release, double-click, keys), and whether the column has to move there. */
  onWidth: (width: number, ease: boolean) => void;
  onCollapsed: (collapsed: boolean) => void;
  onResizing: (resizing: boolean) => void;
};

type Drag = {
  id: number;
  x: number;
  from: number;
  max: number;
  /** The header's rules this drag lands on (sideLines), as far as the window lets the list reach. */
  lines: number[];
  /** The width the pointer asks for, within the minimum and the window's widest. */
  want: number | null;
  /** The column is the rail for this drag: it started there, or the drag folded it. */
  rail: boolean;
  /** A list just pulled out of the rail catching up with the pointer. */
  chase: { raf: number; t0: number; w0: number; ms: number } | null;
};

/** How long a pulled-out list takes to catch the pointer: the column's own opening time (--ws-side-in; 0 under
 * reduced motion, where it is there at once). */
function openMs(root: HTMLElement) {
  const value = getComputedStyle(root).getPropertyValue('--ws-side-in').trim();
  const n = parseFloat(value);
  if (!Number.isFinite(n)) return 0;
  return value.endsWith('ms') ? n : n * 1000;
}
const stopChase = (d: Drag) => {
  if (d.chase) cancelAnimationFrame(d.chase.raf);
  d.chase = null;
};

export function SideGrip({ root, width, collapsed, inert, onWidth, onCollapsed, onResizing }: Props) {
  const drag = useRef<Drag | null>(null);
  // Measured when used: the window may have narrowed since the last render, and a bound width is not a new choice.
  const shownNow = () => (root ? Math.min(width, sideMax(root)) : width);
  const shown = shownNow();
  const setLive = (px: number) => root?.style.setProperty('--ws-side-w', `${px}px`);
  const ours = (event: PointerEvent<HTMLDivElement>) => (drag.current?.id === event.pointerId ? drag.current : null);

  /** Leaves the drag without settling anything: the column goes back to the remembered width. */
  const cancel = () => {
    const d = drag.current;
    if (!d) return;
    drag.current = null;
    stopChase(d);
    setLive(width);
    onResizing(false);
  };
  // The list folding or opening from elsewhere (Ctrl+\, the header, a narrowed window) ends a drag; the grip's own fold
  // and pull-out belong to the drag and leave it going. An open list no drag holds shows its remembered width: a drag
  // that folded it left its last width on the column, so the list did not reflow while it went.
  useLayoutEffect(() => {
    const d = drag.current;
    if (d && d.rail !== collapsed) cancel();
    else if (!d && !collapsed) setLive(width);
  }, [collapsed]); // eslint-disable-line react-hooks/exhaustive-deps
  // The page being covered ends a drag.
  useEffect(cancel, [inert]); // eslint-disable-line react-hooks/exhaustive-deps
  // The column is never wider than the header's second rule (--ws-side-max on .ws2), which moves whenever the date's
  // cell changes width: its fonts arriving, the day turning.
  useLayoutEffect(() => {
    if (!root) return undefined;
    const publish = () => root.style.setProperty('--ws-side-max', `${sideLines(root)[1]}px`);
    publish();
    const date = root.querySelector('.ws2-date');
    if (!date || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(publish);
    observer.observe(date);
    return () => observer.disconnect();
  }, [root]);

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !root || drag.current) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    const from = collapsed ? SIDE_RAIL : shownNow();
    const max = sideMax(root);
    const lines = sideLines(root).filter((line) => line <= max);
    drag.current = { id: event.pointerId, x: event.clientX, from, max, lines, want: null, rail: collapsed, chase: null };
    onResizing(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const d = ours(event);
    if (!d || !root) return;
    // Below the breakpoint the grip is hidden and the list is a drawer: a drag still held there is spent.
    if (window.innerWidth < 1240) return cancel();
    const raw = d.from + event.clientX - d.x;
    // Near a header rule the edge sits on it until the pointer leaves the rule's reach; the widest rule is also a stop.
    const want = d.lines.find((line) => Math.abs(raw - line) <= SIDE_SNAP)
      ?? Math.min(d.max, Math.max(SIDE_MIN, Math.round(raw)));
    if (d.rail) {
      if (raw <= SIDE_PULL) return;
      // Out of the rail: the list opens at once from where the column is, catches the pointer over the column's
      // opening time, and from then on the same drag sizes it 1:1.
      d.rail = false;
      d.want = want;
      const w0 = Math.round(root.querySelector('.ws2-side')?.getBoundingClientRect().width || SIDE_RAIL);
      const ms = openMs(root);
      setLive(ms > 0 ? w0 : want);
      if (ms > 0) {
        const tick = (now: number) => {
          const c = d.chase;
          if (!c || drag.current !== d) return;
          const p = Math.min(1, Math.max(0, (now - c.t0) / c.ms));
          setLive(Math.round(c.w0 + ((d.want ?? c.w0) - c.w0) * (1 - (1 - p) ** 3)));
          if (p < 1) c.raf = requestAnimationFrame(tick);
          else d.chase = null;
        };
        d.chase = { raf: requestAnimationFrame(tick), t0: performance.now(), w0, ms };
      }
      onResizing(true);
      onCollapsed(false);
      return;
    }
    if (raw < SIDE_FOLD) {
      // Pushed on past the minimum until the pointer is over the rail: the list folds in the same short move as the
      // header's, keeping the width it had so nothing in it reflows; the drag goes on from the rail.
      stopChase(d);
      d.rail = true;
      d.want = null;
      onResizing(false);
      onCollapsed(true);
      return;
    }
    // Written straight to the column so its edge follows the pointer 1:1 without re-rendering the workstation; it
    // stops at the minimum rather than following the pointer on toward the rail.
    d.want = want;
    if (!d.chase) setLive(want);
  };
  // Only letting go settles a width; a lost capture or a cancelled pointer leaves things as they were.
  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    const d = ours(event);
    if (!d) return;
    drag.current = null;
    const chasing = Boolean(d.chase);
    stopChase(d);
    onResizing(false);
    // Let go over the rail: it stays folded, and the remembered width is kept for the next time it opens.
    if (d.rail) return;
    const next = d.want ?? d.from;
    // Ending where it started keeps the remembered width; a list let go while still catching up eases the rest.
    setLive(next === d.from ? width : next);
    if (next !== d.from && root) onWidth(keep(next, root), chasing);
  };
  const onPointerLost = (event: PointerEvent<HTMLDivElement>) => { if (ours(event)) cancel(); };
  // Keys and double-clicks wait for a drag to end: the drag owns the column until then.
  /** Double-click and Enter put the list back on the header's first rule, opening it from the rail. */
  const reset = () => {
    if (!root || drag.current) return;
    const home = Math.round(sideLines(root)[0]);
    onWidth(home, collapsed || shownNow() !== home);
    if (collapsed) onCollapsed(false);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!root || drag.current) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      reset();
      return;
    }
    if (collapsed) return;
    const from = shownNow();
    const step = event.shiftKey ? 48 : 16;
    let next: number;
    if (event.key === 'ArrowLeft') next = from - step;
    else if (event.key === 'ArrowRight') next = from + step;
    else if (event.key === 'Home') next = SIDE_MIN;
    // The widest: the header's second rule where the window allows it.
    else if (event.key === 'End') next = SIDE_MAX;
    else return;
    event.preventDefault();
    next = Math.min(sideMax(root), Math.max(SIDE_MIN, next));
    if (next !== from) onWidth(keep(next, root), true);
  };

  return (
    <div
      className="ws2-side-grip"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整会话栏宽度"
      aria-controls="ws2-side"
      aria-valuemin={SIDE_MIN}
      aria-valuemax={Math.round(root ? sideMax(root) : SIDE_MAX)}
      aria-valuenow={Math.round(shown)}
      aria-valuetext={collapsed ? '已收起' : undefined}
      tabIndex={0}
      inert={inert}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerLost}
      onLostPointerCapture={onPointerLost}
      onDoubleClick={reset}
      onKeyDown={onKeyDown}
    />
  );
}

/** The session list's fold and unfold (#467), one short move whichever way it starts (the header, Ctrl+\, a drag
 * past the line): 'open' while the column widens over the list, 'fold' while it closes over the still-open list,
 * 'rail' while the rail fades in where the list was. workstation.css times each phase (--ws-side-in, --ws-side-out);
 * the phase's own fade ending moves it on. */
export type SideMotion = 'open' | 'fold' | 'rail' | null;

function useSideMotion(collapsed: boolean, reduced: boolean): [SideMotion, (animationName: string) => void] {
  const [motion, setMotion] = useState<SideMotion>(null);
  const [was, setWas] = useState(collapsed);
  if (was !== collapsed) {
    setWas(collapsed);
    // Reduced motion (§2.3) has no fold to watch in a wide window: the column is at the rail at once and the rail fades
    // in. The drawer still fades away.
    setMotion(!collapsed ? 'open' : reduced && window.innerWidth >= 1240 ? 'rail' : 'fold');
  }
  // Only the phase's own fade moves it on, so a fade cut short by a change of mind cannot end the next phase early.
  const step = useCallback((name: string) => {
    setMotion((m) => (m === 'fold' ? (name.endsWith('out') ? 'rail' : m) : name.endsWith('in') ? null : m));
  }, []);
  // A fade that never reports its end (a hidden window) still lets the list settle.
  useEffect(() => {
    if (!motion) return undefined;
    const timer = window.setTimeout(() => setMotion((m) => (m === 'fold' ? 'rail' : null)), EXIT_FALLBACK_MS);
    return () => window.clearTimeout(timer);
  }, [motion]);
  return [motion, step];
}

const CASCADE = /^ws2-(side-in|node-in|spine)$/;

/** The session column. It keeps the fold and unfold to itself, so each phase re-renders only the list, and the list
 * fades as one piece: its rows' own cascade, made for the room's arrival, is skipped then, so the list lands with the
 * column instead of assembling after it. `list` renders the session list, open or as the rail. */
export function SideColumn({ collapsed, reduced, inert, list }: {
  collapsed: boolean;
  reduced: boolean;
  inert?: boolean;
  list: (rail: boolean) => ReactNode;
}) {
  const [motion, step] = useSideMotion(collapsed, reduced);
  const pane = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (motion !== 'open' && motion !== 'rail') return;
    for (const animation of pane.current?.getAnimations?.({ subtree: true }) ?? []) {
      if (CASCADE.test((animation as CSSAnimation).animationName ?? '')) animation.finish();
    }
  }, [motion]);
  return (
    <nav
      className="ws2-side"
      id="ws2-side"
      data-surface="rail"
      aria-label="会话"
      inert={inert}
      data-side-motion={motion ?? undefined}
      // Under reduced motion the drawer comes and goes in the 120 ms fade.
      data-reduced-fade={motion === 'open' ? 'in' : motion === 'fold' ? 'out' : undefined}
    >
      <div
        ref={pane}
        className="ws2-side-pane"
        inert={motion === 'fold' || undefined}
        data-reduced-fade={motion === 'fold' ? 'out' : motion ? 'in' : undefined}
        onAnimationEnd={(e) => { if (e.target === e.currentTarget) step(e.animationName); }}
      >
        {/* While it folds the open list stays in the closing column; the rail replaces it once the column is down. */}
        {list(collapsed && motion !== 'fold')}
      </div>
    </nav>
  );
}
