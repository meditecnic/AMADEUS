import { useCallback, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';

/*
 * Where the sheet window floats, and how it moves. It opens over the conversation, top-aligned under the header and
 * short of her latest lines and the composer; it never covers the stage (her figure) unless you drag it there on
 * purpose. Dragging by its head snaps its edges to the columns (the conversation's, the session list's) and to the
 * composer; the stage's edge holds it back for a short pull before it lets go. It resizes from its lower-right corner,
 * and 放大 lays it over the two left columns. Where you leave it is kept for next time (this device only).
 */

export interface Rect { x: number; y: number; w: number; h: number | null }

interface Layout {
  width: number;
  height: number;
  /** Bottom of the header strip. */
  head: number;
  /** Right edge of the session list (0 when it is a rail). */
  side: number;
  /** The conversation column. */
  talkLeft: number;
  /** Left edge of the stage, where her figure stands. */
  stage: number;
  /** Top of the composer. */
  composer: number;
}

const GAP = 12;
const SNAP = 14;
/** How far past the stage's edge you have to pull before the window crosses onto the stage. */
const WALL = 64;
/** Room kept above the composer for her latest lines while the window is at its own height. */
const KEEP = 120;
const MIN_W = 380;
const MIN_H = 220;
const STORE = 'amadeus_pc_sheet_window';

function readLayout(root: HTMLElement): Layout {
  const r = root.getBoundingClientRect();
  const at = (selector: string) => root.querySelector<HTMLElement>(selector)?.getBoundingClientRect() ?? null;
  const head = at(':scope > .ws2-top');
  const side = at(':scope > .ws2-side');
  const talk = at(':scope > .ws2-talk');
  const stage = at(':scope > .ws2-stage');
  const composer = at(':scope > .ws2-talk .ws2-composer');
  return {
    width: r.width,
    height: r.height,
    head: (head ? head.bottom : r.top + 60) - r.top,
    side: side ? side.right - r.left : 0,
    talkLeft: (talk ? talk.left : r.left) - r.left,
    stage: (stage && stage.width > 0 ? stage.left : r.right) - r.left,
    composer: (composer ? composer.top : r.bottom) - r.top,
  };
}

function fallback(L: Layout): Rect {
  const x = L.talkLeft + 16;
  return { x, y: L.head + GAP, w: Math.max(MIN_W, L.stage - GAP - x), h: null };
}

function maximal(L: Layout): Rect {
  const y = L.head + GAP;
  return { x: GAP, y, w: Math.max(MIN_W, L.stage - 2 * GAP), h: Math.max(MIN_H, L.composer - GAP - y) };
}

function clamp(rect: Rect, L: Layout): Rect {
  const w = Math.min(Math.max(MIN_W, rect.w), Math.max(MIN_W, L.width - 16));
  const h = rect.h === null ? null : Math.min(Math.max(MIN_H, rect.h), Math.max(MIN_H, L.height - L.head - 16));
  const x = Math.min(Math.max(8, rect.x), Math.max(8, L.width - w - 8));
  const y = Math.min(Math.max(L.head + 8, rect.y), Math.max(L.head + 8, L.height - 48));
  return { x, y, w, h };
}

function load(): { rect: Rect; max: boolean } | null {
  try {
    const raw = JSON.parse(window.localStorage.getItem(STORE) ?? 'null');
    if (!raw || typeof raw !== 'object') return null;
    const n = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
    const x = n(raw.x); const y = n(raw.y); const w = n(raw.w);
    if (x === null || y === null || w === null) return null;
    return { rect: { x, y, w, h: n(raw.h) }, max: raw.max === true };
  } catch {
    return null;
  }
}

function save(rect: Rect, max: boolean) {
  try { window.localStorage.setItem(STORE, JSON.stringify({ ...rect, max })); } catch { /* private window: forget it */ }
}

const near = (a: number, b: number) => Math.abs(a - b) < SNAP;

export function useSheetWindow(ref: React.RefObject<HTMLElement | null>, keep = KEEP) {
  const [rect, setRect] = useState<Rect | null>(null);
  const [max, setMax] = useState(false);
  const [moving, setMoving] = useState<'drag' | 'resize' | null>(null);
  const layout = useRef<Layout | null>(null);
  const state = useRef({ rect, max });
  state.current = { rect, max };

  const measure = useCallback(() => {
    const root = ref.current?.closest<HTMLElement>('.ws2');
    if (!root) return null;
    layout.current = readLayout(root);
    return layout.current;
  }, [ref]);

  // First placement: where you left it last time, else over the conversation; refit whenever the window resizes.
  useLayoutEffect(() => {
    const L = measure();
    if (!L) return undefined;
    const kept = load();
    setMax(kept?.max ?? false);
    setRect(clamp(kept?.rect ?? fallback(L), L));
    const refit = () => {
      const next = measure();
      if (!next) return;
      setRect((now) => (now ? clamp(now, next) : now));
    };
    window.addEventListener('resize', refit);
    return () => window.removeEventListener('resize', refit);
  }, [measure]);

  // At its own height the window is never taller than it is where it opens, short of her latest lines and the
  // composer; moved lower, it keeps that height (and may overlap the composer, as you put it there).
  const tall = layout.current ? layout.current.composer - layout.current.head - 2 * GAP : 0;
  const limit = layout.current ? Math.max(MIN_H, tall - Math.max(KEEP, Math.min(keep, tall * .28))) : undefined;

  const shown: Rect | null = rect && max && layout.current ? maximal(layout.current) : rect;

  const toggleMax = useCallback(() => {
    measure();
    setMax((on) => {
      const next = !on;
      if (state.current.rect) save(state.current.rect, next);
      return next;
    });
  }, [measure]);

  const begin = (kind: 'drag' | 'resize', event: ReactPointerEvent<HTMLElement>) => {
    if (event.button !== 0 || !state.current.rect) return;
    if (kind === 'drag' && (state.current.max || (event.target as HTMLElement).closest('button, a, input, [role="button"]'))) return;
    const L = measure();
    const el = ref.current;
    if (!L || !el) return;
    event.preventDefault();
    const handle = event.currentTarget;
    handle.setPointerCapture(event.pointerId);
    const start = { px: event.clientX, py: event.clientY, ...state.current.rect, h0: el.offsetHeight };
    const wall = L.stage - GAP;
    const startedPast = start.x + start.w > wall + 1;
    setMoving(kind);
    let last = state.current.rect;

    const move = (e: PointerEvent) => {
      const dx = e.clientX - start.px;
      const dy = e.clientY - start.py;
      let next: Rect;
      if (kind === 'drag') {
        let x = start.x + dx;
        let y = start.y + dy;
        for (const line of [GAP, L.side + GAP, L.talkLeft + 16]) if (near(x, line)) x = line;
        const right = x + start.w;
        if (!startedPast && right > wall && right < wall + WALL) x = wall - start.w;
        else if (near(right, wall)) x = wall - start.w;
        if (near(y, L.head + GAP)) y = L.head + GAP;
        if (near(y + start.h0, L.composer - GAP)) y = L.composer - GAP - start.h0;
        next = { ...start, x, y, h: start.h };
      } else {
        let w = start.w + dx;
        let h = start.h0 + dy;
        const right = start.x + w;
        if (!startedPast && right > wall && right < wall + WALL) w = wall - start.x;
        else if (near(right, wall)) w = wall - start.x;
        if (near(start.y + h, L.composer - GAP)) h = L.composer - GAP - start.y;
        next = { x: start.x, y: start.y, w, h };
      }
      last = clamp(next, L);
      setRect(last);
    };
    const end = () => {
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', end);
      handle.removeEventListener('pointercancel', end);
      setMoving(null);
      if (last) save(last, false);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
  };

  return {
    rect: shown,
    max,
    moving,
    /** At its own height, how tall it may grow. */
    limit,
    toggleMax,
    dragHandle: {
      onPointerDown: (event: ReactPointerEvent<HTMLElement>) => begin('drag', event),
      // Double-click the head (not one of its keys) for 放大 / 还原.
      onDoubleClick: (event: React.MouseEvent<HTMLElement>) => {
        if (!(event.target as HTMLElement).closest('button, a, input, [role="button"]')) toggleMax();
      },
    },
    resizeHandle: { onPointerDown: (event: ReactPointerEvent<HTMLElement>) => begin('resize', event) },
  };
}
