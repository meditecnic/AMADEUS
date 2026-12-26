import { flushSync } from 'react-dom';

function scrollIntoMenuBody(el: HTMLElement) {
  el.focus({ preventScroll: true });
  const body = el.closest<HTMLElement>('.ws2-sys-body');
  if (body) body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 2;
}

export function focusConnectionsTarget(target: 'key' | 'list') {
  const selector = target === 'key'
    ? '[data-testid="credential-input"]'
    : '.ws2-cx-row:not(.is-active) .main';
  let tries = 0;
  const attempt = () => {
    const el = document.querySelector<HTMLElement>(selector);
    if (el) scrollIntoMenuBody(el);
    else if (++tries < 20) window.setTimeout(attempt, 100);
  };
  window.setTimeout(attempt, 100);
}

export function focusConnectionRow(providerId: string, focus: 'key' | 'row') {
  const byId = (selector: string) => Array.from(document.querySelectorAll<HTMLElement>(selector))
    .find((el) => el.dataset.providerId === providerId);
  let tries = 0;
  const attempt = () => {
    const row = byId('.ws2-cx-row');
    const main = row?.querySelector<HTMLButtonElement>('.main');
    const entry = row ? undefined : byId('.ws2-cx-entry');
    if (entry instanceof HTMLButtonElement) {
      entry.click();
      return;
    }
    if (!row || !main) {
      if (++tries < 20) window.setTimeout(attempt, 100);
      return;
    }
    if (main.getAttribute('aria-expanded') !== 'true') flushSync(() => main.click());
    const keyAction = Array.from(row.querySelectorAll<HTMLButtonElement>('.detail button'))
      .find((button) => ['填写', '更换', '登录', '重新登录'].includes(button.textContent ?? ''));
    scrollIntoMenuBody(focus === 'key' && keyAction ? keyAction : main);
  };
  window.setTimeout(attempt, 100);
}
