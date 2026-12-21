import { useLayoutEffect, type RefObject } from 'react';
import { tabbableElements } from './focusHandoff';

const activeTraps: HTMLElement[] = [];

export function useFocusTrap(containerRef: RefObject<HTMLElement | null>, active = true): void {
  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!active || !container) return;
    activeTraps.push(container);
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.key !== 'Tab'
        || event.defaultPrevented
        || event.altKey
        || event.ctrlKey
        || event.metaKey
        || event.isComposing
        || event.keyCode === 229
      ) {
        return;
      }
      if (activeTraps[activeTraps.length - 1] !== container) return;
      const tabbables = tabbableElements(container);
      if (tabbables.length === 0) {
        event.preventDefault();
        container.focus({ preventScroll: true });
        return;
      }
      const first = tabbables[0];
      const last = tabbables[tabbables.length - 1];
      const current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      if (!current || !container.contains(current) || current === container) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
        return;
      }
      if (
        event.shiftKey
        && (current === first || Boolean(first.compareDocumentPosition(current) & Node.DOCUMENT_POSITION_PRECEDING))
      ) {
        event.preventDefault();
        last.focus({ preventScroll: true });
      } else if (
        !event.shiftKey
        && (current === last || Boolean(last.compareDocumentPosition(current) & Node.DOCUMENT_POSITION_FOLLOWING))
      ) {
        event.preventDefault();
        first.focus({ preventScroll: true });
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
      const index = activeTraps.lastIndexOf(container);
      if (index !== -1) activeTraps.splice(index, 1);
    };
  }, [containerRef, active]);
}
