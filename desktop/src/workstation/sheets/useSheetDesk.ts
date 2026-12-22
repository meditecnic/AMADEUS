import { useCallback, useEffect, useRef, useState } from 'react';
import type { TextSheet } from '../stage2/types';

/*
 * Which sheet is out in its window, and the keys around it: Esc puts it away (unless you are stopping her reply from
 * the composer), F6 / Shift+F6 step between the log, the window and the composer. Putting it away lets it fly back
 * into its slip first (SheetDesk), then returns focus to that slip's 弹出 key.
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
  sheets: TextSheet[];
  /** The places F6 steps between, in order. */
  regions: () => Array<HTMLElement | null>;
  /** Esc in the composer stops her reply first. */
  replyStoppable: boolean;
  /** Another page is over the conversation: no keys here. */
  blocked: boolean;
}) {
  const [deskId, setDeskId] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);
  const closeTimer = useRef<number | undefined>(undefined);
  const canPin = useWide();
  const sheet = deskId ? sheets.find((row) => row.id === deskId) ?? null : null;
  const shown = useRef<string | null>(null);
  shown.current = deskId;
  const regionsRef = useRef(regions);
  regionsRef.current = regions;

  const close = useCallback((returnFocus = true) => {
    const id = shown.current;
    if (!id) return;
    const done = () => {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = undefined;
      setClosing(false);
      setDeskId(null);
      if (!returnFocus) return;
      window.requestAnimationFrame(() => {
        const key = document.querySelector<HTMLElement>(`[data-sheet-pin="${CSS.escape(id)}"]`);
        key?.focus({ preventScroll: false });
      });
    };
    const still = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (still || closeTimer.current !== undefined) { done(); return; }
    setClosing(true);
    closeTimer.current = window.setTimeout(done, 170);
  }, []);
  useEffect(() => () => window.clearTimeout(closeTimer.current), []);

  const pin = useCallback((next: TextSheet, from?: HTMLElement | null) => {
    if (deskId === next.id && from) {
      close();
      return;
    }
    window.clearTimeout(closeTimer.current);
    closeTimer.current = undefined;
    setClosing(false);
    setDeskId(next.id);
  }, [deskId, close]);

  // The sheet left the conversation (another conversation, a rollback), or the window narrowed: it goes at once.
  // Narrowed while you were in it, you are put on its slip's title in the log, where it now opens in place (its 弹出 key
  // is gone at this width), rather than nowhere.
  useEffect(() => {
    if (!deskId || (sheet && canPin)) return;
    const id = deskId;
    const wasIn = Boolean(document.activeElement?.closest?.('[data-desk]'));
    window.clearTimeout(closeTimer.current);
    closeTimer.current = undefined;
    setClosing(false);
    setDeskId(null);
    if (!wasIn || !sheet) return;
    window.requestAnimationFrame(() => {
      // Unless you have moved on meanwhile: the window may not have gone yet, or the focus already fell to the page.
      const at = document.activeElement;
      if (at && at !== document.body && !at.closest('[data-desk]')) return;
      const slip = document.querySelector<HTMLElement>(`.ws2-transcript [data-sheet-id="${CSS.escape(id)}"]`);
      slip?.querySelector<HTMLElement>('h3')?.focus({ preventScroll: false });
    });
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
        // The window counts as one place from its head to its page numbers, though F6 lands in its body.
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

  return { sheet, closing, canPin, pin, close, select: (next: TextSheet) => setDeskId(next.id) };
}
