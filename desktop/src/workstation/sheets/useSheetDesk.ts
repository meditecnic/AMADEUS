import { useCallback, useEffect, useRef, useState } from 'react';
import type { Sheet } from '../stage2/types';

/*
 * Which sheet lies on the desk, and the keys around it: Esc puts it back (unless you are stopping her reply from the
 * composer), F6 / Shift+F6 step between the log, the desk and the composer. Closing returns focus to the 铺到右侧 key
 * of the sheet that was on the desk.
 */

const WIDE = '(min-width: 1240px)';
const OPEN_LAYER = '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .ws2-picker.open';

function useWide() {
  const [wide, setWide] = useState(() => typeof window === 'undefined' || !window.matchMedia || window.matchMedia(WIDE).matches);
  useEffect(() => {
    if (!window.matchMedia) return undefined;
    const query = window.matchMedia(WIDE);
    const change = () => setWide(query.matches);
    change();
    query.addEventListener?.('change', change);
    return () => query.removeEventListener?.('change', change);
  }, []);
  return wide;
}

export function useSheetDesk({ sheets, regions, replyStoppable, blocked }: {
  sheets: Sheet[];
  /** The places F6 steps between, in order. */
  regions: () => Array<HTMLElement | null>;
  /** Esc in the composer stops her reply first. */
  replyStoppable: boolean;
  /** Another page is over the conversation: no keys here. */
  blocked: boolean;
}) {
  const [deskId, setDeskId] = useState<string | null>(null);
  const canPin = useWide();
  const sheet = deskId ? sheets.find((row) => row.id === deskId) ?? null : null;
  const shown = useRef<string | null>(null);
  shown.current = deskId;
  const regionsRef = useRef(regions);
  regionsRef.current = regions;

  const close = useCallback((returnFocus = true) => {
    setDeskId(null);
    if (!returnFocus) return;
    const id = shown.current;
    window.requestAnimationFrame(() => {
      const key = id ? document.querySelector<HTMLElement>(`[data-sheet-pin="${CSS.escape(id)}"]`) : null;
      key?.focus({ preventScroll: false });
    });
  }, []);

  const pin = useCallback((next: Sheet, from?: HTMLElement | null) => {
    if (deskId === next.id && from) {
      close();
      return;
    }
    setDeskId(next.id);
  }, [deskId, close]);

  // The sheet left the conversation (another conversation, a rollback), or the window narrowed: the stage comes back.
  useEffect(() => {
    if (deskId && (!sheet || !canPin)) setDeskId(null);
  }, [deskId, sheet, canPin]);

  useEffect(() => {
    if (blocked) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (document.querySelector(OPEN_LAYER)) return;
      if (event.key === 'Escape' && deskId) {
        const inDesk = Boolean((event.target as HTMLElement | null)?.closest?.('[data-desk]'));
        if (!inDesk && replyStoppable) return;
        event.preventDefault();
        close(inDesk);
        return;
      }
      if (event.key === 'F6') {
        const stops = regionsRef.current().filter((el): el is HTMLElement => Boolean(el && el.isConnected));
        if (!stops.length) return;
        event.preventDefault();
        const active = document.activeElement;
        // The desk counts as one place from its strip to its page numbers, though F6 lands in its body.
        const at = stops.findIndex((el) => (el.closest<HTMLElement>('[data-desk]') ?? el).contains(active));
        const step = event.shiftKey ? -1 : 1;
        const next = stops[at < 0 ? 0 : (at + step + stops.length) % stops.length];
        // A region that is not itself a stop (the log) holds focus only while you are in it.
        if (!next.hasAttribute('tabindex')) {
          next.setAttribute('tabindex', '-1');
          next.addEventListener('blur', () => next.removeAttribute('tabindex'), { once: true });
        }
        next.focus({ preventScroll: true });
      }
    };
    // Capture: ahead of the composer's own Esc (stop the reply), which yields to a prevented event.
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [blocked, deskId, replyStoppable, close]);

  return { sheet, canPin, pin, close, select: (next: Sheet) => setDeskId(next.id) };
}
