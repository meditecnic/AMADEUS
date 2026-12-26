import { useRef } from 'react';

/** First candidate that can really take focus: still in the document, enabled, not inert and rendered. */
export function focusableTarget(candidates: ReadonlyArray<HTMLElement | null | undefined>): HTMLElement | null {
  for (const node of candidates) {
    if (!node || !node.isConnected || node === document.body) continue;
    if (node.matches(':disabled') || node.closest('[inert]')) continue;
    if (typeof node.checkVisibility === 'function' && !node.checkVisibility()) continue;
    return node;
  }
  return null;
}

const TABBABLE_SELECTOR = [
  'a[href]',
  'area[href]',
  'button',
  'input:not([type="hidden"])',
  'select',
  'textarea',
  'iframe',
  'audio[controls]',
  'video[controls]',
  '[contenteditable]:not([contenteditable="false"])',
  '[tabindex]',
].join(', ');

export function tabbableElements(container: HTMLElement): HTMLElement[] {
  const candidates = Array.from(container.querySelectorAll<HTMLElement>(TABBABLE_SELECTOR));
  const result: HTMLElement[] = [];
  for (const el of candidates) {
    if (!el.isConnected || el.tabIndex < 0) continue;
    if (el.matches(':disabled') || el.closest('[inert], [hidden]')) continue;
    if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) continue;
    if (
      el instanceof HTMLInputElement
      && el.type === 'radio'
      && !el.checked
      && el.name
      && container.querySelector(`input[type="radio"][name="${CSS.escape(el.name)}"]:checked`)
    ) {
      continue;
    }
    result.push(el);
  }
  return result;
}

/** Where focus goes after a session dialog closes: that row's menu button while the row survives (cancel,
 *  failure, rename), otherwise the place the user lands — the composer of a blank draft, or the current
 *  session in the list — then the list's other surviving controls. */
export function sessionDialogFallback(root: HTMLElement | null, conversationId: string, landedOnDraft: boolean): HTMLElement[] {
  if (!root) return [];
  const pick = (selector: string) => root.querySelector<HTMLElement>(selector);
  const row = Array.from(root.querySelectorAll<HTMLElement>('.conversation-item')).find(node => node.dataset.conversationId === conversationId);
  const composer = pick('textarea.chat-input-field');
  const current = pick('.conversation-item.active .conversation-select');
  const fresh = pick('.history-new-btn');
  // The composer can be disabled for a moment while a blank draft reconnects; the list's own controls and the
  // always-present sidebar toggle keep the keyboard on a real control meanwhile.
  const order = landedOnDraft ? [composer, fresh] : [current, fresh, composer];
  order.push(pick('.conversation-search'), pick('.ws2-top .ws2-icon-btn'));
  return [row?.querySelector<HTMLElement>('.conversation-more'), ...order].filter((node): node is HTMLElement => Boolean(node));
}

/** A key on the composer's bar that opens a panel. Pressed with the pointer while a line was being written, closing
 *  the panel gives the caret back to that line, or the next word typed would go nowhere (or reopen the panel); opened
 *  from the keys, focus goes back to the key, where the keyboard was. */
export function useWritingReturn() {
  const from = useRef<HTMLTextAreaElement | null>(null);
  const ref = useRef({
    /** On the key's pointerdown, before focus moves. */
    mark: () => {
      const active = document.activeElement;
      from.current = active instanceof HTMLTextAreaElement ? active : null;
    },
    /** Opened from the keys: back to the key. */
    clear: () => { from.current = null; },
    /** Whether closing goes back to a line being written. */
    writing: () => Boolean(focusableTarget([from.current])),
    /** Focus the line if the panel came from it, else `fallback`; true when something took focus. */
    back: (fallback?: HTMLElement | null) => {
      const target = focusableTarget([from.current, fallback]);
      from.current = null;
      target?.focus({ preventScroll: true });
      return Boolean(target);
    },
  });
  return ref.current;
}
