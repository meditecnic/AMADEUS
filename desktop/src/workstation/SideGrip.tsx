import { useEffect, useRef, type KeyboardEvent, type PointerEvent } from 'react';

/* The session list's width (v0.1.1 audit #6): dragged on its right rule, remembered on this machine. Below 1240px the
 * list is the fixed 256px drawer and the grip is hidden (workstation.css). */
export const SIDE_DEFAULT = 256;
export const SIDE_MIN = 200;
export const SIDE_MAX = 420;
export const SIDE_RAIL = 60;
/** An open list dragged left of this previews the rail and folds into it on release. */
export const SIDE_FOLD = 140;
/** A drag from the rail that passes this pulls the list straight out at its remembered width. */
export const SIDE_PULL = 160;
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

/** The widest the list may open in this window. The stage keeps its width and the reading column 480px; widths up to
 * the default always fit, so the default frame never changes. The CSS on .ws2 bounds a remembered width the same way
 * while the window is narrower, and gives it back when the window widens again. */
export function sideMax(root: HTMLElement): number {
  const stage = root.querySelector('.ws2-stage')?.getBoundingClientRect().width ?? 0;
  return Math.min(SIDE_MAX, Math.max(SIDE_DEFAULT, Math.floor(window.innerWidth - stage - TALK_MIN)));
}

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

type Drag = { id: number; x: number; from: number; max: number; live: number | null; fold: boolean };

export function SideGrip({ root, width, collapsed, inert, onWidth, onCollapsed, onResizing }: Props) {
  const drag = useRef<Drag | null>(null);
  // Measured when used: the window may have narrowed since the last render, and a bound width is not a new choice.
  const shownNow = () => (root ? Math.min(width, sideMax(root)) : width);
  const shown = shownNow();
  const setLive = (px: number) => root?.style.setProperty('--ws-side-w', `${px}px`);
  const ours = (event: PointerEvent<HTMLDivElement>) => (drag.current?.id === event.pointerId ? drag.current : null);

  /** Leaves the drag without settling anything: the preview goes and the column is back at the width it had. */
  const cancel = () => {
    if (!drag.current) return;
    drag.current = null;
    setLive(width);
    onResizing(false);
  };
  // The list folding or opening from elsewhere (Ctrl+\, the header, a narrowed window) or the page being covered ends a
  // drag. The grip's own fold and pull-out clear the drag before they change anything, so they never land here.
  useEffect(cancel, [collapsed, inert]); // eslint-disable-line react-hooks/exhaustive-deps

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !root || drag.current) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    const from = collapsed ? SIDE_RAIL : shownNow();
    drag.current = { id: event.pointerId, x: event.clientX, from, max: sideMax(root), live: null, fold: false };
    onResizing(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const d = ours(event);
    if (!d) return;
    // Below the breakpoint the grip is hidden and the list is a drawer: a drag still held there is spent.
    if (window.innerWidth < 1240) return cancel();
    const raw = d.from + event.clientX - d.x;
    if (collapsed) {
      if (raw <= SIDE_PULL) return;
      // Out of the rail: the list opens at the width it was last given and the drag is spent.
      drag.current = null;
      onResizing(false);
      onCollapsed(false);
      return;
    }
    // Written straight to the column so its edge follows the pointer 1:1 without re-rendering the workstation.
    d.fold = raw < SIDE_FOLD;
    d.live = d.fold ? SIDE_RAIL : Math.min(d.max, Math.round(raw));
    setLive(d.live);
  };
  // Only letting go settles a width; a lost capture or a cancelled pointer leaves things as they were.
  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    const d = ours(event);
    if (!d) return;
    drag.current = null;
    onResizing(false);
    // Let go between the fold line and the minimum, the edge springs back to the minimum.
    const next = d.live === null || d.fold ? d.from : Math.max(SIDE_MIN, d.live);
    // Folding, or ending where it started, keeps the remembered width.
    setLive(next === d.from ? width : next);
    if (d.fold) onCollapsed(true);
    else if (next !== d.from) onWidth(next, next !== d.live);
  };
  const onPointerLost = (event: PointerEvent<HTMLDivElement>) => { if (ours(event)) cancel(); };
  // Keys and double-clicks wait for a drag to end: the drag owns the column until then.
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!root || drag.current) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      onWidth(SIDE_DEFAULT, collapsed || shownNow() !== SIDE_DEFAULT);
      if (collapsed) onCollapsed(false);
      return;
    }
    if (collapsed) return;
    const from = shownNow();
    const step = event.shiftKey ? 48 : 16;
    let next: number;
    if (event.key === 'ArrowLeft') next = from - step;
    else if (event.key === 'ArrowRight') next = from + step;
    else if (event.key === 'Home') next = SIDE_MIN;
    else if (event.key === 'End') next = SIDE_MAX;
    else return;
    event.preventDefault();
    next = Math.min(sideMax(root), Math.max(SIDE_MIN, next));
    if (next !== from) onWidth(next, true);
  };

  return (
    <div
      className="ws2-side-grip"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整会话栏宽度"
      aria-controls="ws2-side"
      aria-valuemin={SIDE_MIN}
      aria-valuemax={root ? sideMax(root) : SIDE_MAX}
      aria-valuenow={shown}
      aria-valuetext={collapsed ? '已收起' : undefined}
      tabIndex={0}
      inert={inert}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerLost}
      onLostPointerCapture={onPointerLost}
      onDoubleClick={() => {
        if (drag.current) return;
        onWidth(SIDE_DEFAULT, collapsed || shownNow() !== SIDE_DEFAULT);
        if (collapsed) onCollapsed(false);
      }}
      onKeyDown={onKeyDown}
    />
  );
}
