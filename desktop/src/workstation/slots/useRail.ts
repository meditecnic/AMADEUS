import { useCallback, useEffect, useRef, useState } from 'react';

import { SIDE_WIDTH_KEY, loadSideWidth } from '../SideGrip';

/** Whether the conversation list is folded into the rail, how wide it is open, and who moves it. */
export function useRail() {
  const [collapsed, setCollapsed] = useState(() => {
    // Narrow windows open with the rail so the floating list never covers the conversation on arrival.
    if (typeof window !== 'undefined' && window.innerWidth < 1240) return true;
    try {
      const stored = localStorage.getItem('amadeus_pc_history_collapsed');
      if (stored !== null) return stored === 'true';
    } catch {}
    return false;
  });
  // Below the breakpoint the open list is a drawer over the reading column, also when the window narrows with it open
  // (#469): a press outside it (or the header) folds it away.
  useEffect(() => {
    if (collapsed) return;
    const onDown = (event: PointerEvent) => {
      if (window.innerWidth >= 1240) return;
      if ((event.target as Element | null)?.closest?.('.ws2-side, .ws2-top, .ws2-dialog-scrim, [data-ws2-overlay]')) return;
      setCollapsed(true);
    };
    document.addEventListener('pointerdown', onDown);
    return () => document.removeEventListener('pointerdown', onDown);
  }, [collapsed]);

  // Persist history collapsed state
  useEffect(() => {
    try { localStorage.setItem('amadeus_pc_history_collapsed', String(collapsed)); } catch {}
  }, [collapsed]);
  // The open list's own width, remembered on this machine; folding into the rail leaves it as it was.
  const [width, setWidth] = useState(loadSideWidth);
  const [resizing, setResizing] = useState(false);
  // A width the grip settles on (double-click, release, keys) eases there; cleared when the column's move ends.
  const [easing, setEasing] = useState(false);
  const settleWidth = useCallback((next: number, ease: boolean) => {
    setWidth(next);
    if (ease) setEasing(true);
    try { localStorage.setItem(SIDE_WIDTH_KEY, String(next)); } catch {}
  }, []);
  const toggleRef = useRef<HTMLButtonElement>(null);
  return { collapsed, setCollapsed, width, settleWidth, resizing, setResizing, easing, setEasing, toggleRef };
}

export type Rail = ReturnType<typeof useRail>;
