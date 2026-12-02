import { useRef, type KeyboardEvent, type PointerEvent } from 'react';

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
  /** A settled width from the grip (release, double-click, keys); the column eases to it. */
  onWidth: (width: number) => void;
  onCollapsed: (collapsed: boolean) => void;
  onResizing: (resizing: boolean) => void;
};

export function SideGrip({ root, width, collapsed, inert, onWidth, onCollapsed, onResizing }: Props) {
  const drag = useRef<{ x: number; from: number; max: number; live: number | null; fold: boolean } | null>(null);
  const shown = root ? Math.min(width, sideMax(root)) : width;
  const setLive = (px: number) => root?.style.setProperty('--ws-side-w', `${px}px`);

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !root) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, from: collapsed ? SIDE_RAIL : shown, max: sideMax(root), live: null, fold: false };
    onResizing(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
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
  const onPointerEnd = () => {
    const d = drag.current;
    if (!d) return;
    drag.current = null;
    onResizing(false);
    if (d.fold) {
      // Folding keeps the remembered width for the next time the list opens.
      setLive(width);
      onCollapsed(true);
    } else if (d.live !== null) {
      // Let go between the fold line and the minimum, the edge springs back to the minimum.
      setLive(Math.max(SIDE_MIN, d.live));
      onWidth(Math.max(SIDE_MIN, d.live));
    }
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!root) return;
    const step = event.shiftKey ? 48 : 16;
    let next: number;
    if (event.key === 'Enter') next = SIDE_DEFAULT;
    else if (collapsed) return;
    else if (event.key === 'ArrowLeft') next = shown - step;
    else if (event.key === 'ArrowRight') next = shown + step;
    else if (event.key === 'Home') next = SIDE_MIN;
    else if (event.key === 'End') next = SIDE_MAX;
    else return;
    event.preventDefault();
    onWidth(Math.min(sideMax(root), Math.max(SIDE_MIN, next)));
    if (collapsed) onCollapsed(false);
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
      onPointerUp={onPointerEnd}
      onPointerCancel={onPointerEnd}
      onDoubleClick={() => { onWidth(SIDE_DEFAULT); if (collapsed) onCollapsed(false); }}
      onKeyDown={onKeyDown}
    />
  );
}
