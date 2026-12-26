import { useId, useLayoutEffect, useMemo, useRef, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import type { ProviderMetadata } from '../../components/ProviderControls';
import type { ChatCheckState } from '../ConnectionCheck';
import { focusableTarget } from '../focusHandoff';
import { useFocusTrap } from '../useFocusTrap';

export interface ConnectionConfirmRequest {
  kind: 'remove' | 'clear' | 'sign_out';
  row: ProviderMetadata;
  active: boolean;
  run: (moveTo?: ModelChoice) => Promise<boolean>;
}

export interface ModelChoice { providerId: string; modelId: string; label: string }

export interface ConnectionActions {
  providers: ProviderMetadata[];
  activeProviderId: string;
  activeModelId: string;
  locked: boolean;
  relocating?: boolean;
  onRelocating?: () => void;
  checkFor: (providerId: string, modelId: string) => ChatCheckState | undefined;
  onCheck: (providerId: string, modelId: string) => Promise<ChatCheckState | null>;
  onUse: (providerId: string, modelId?: string) => void;
  onAdmit: (
    providerId: string,
    modelId: string,
    version: string | null | undefined,
    admission?: 'admitted' | 'manual',
  ) => Promise<void>;
  onReload: (refreshCapabilities?: boolean) => Promise<unknown>;
  onConfigChanged: (providerId: string) => void;
  /** How many conversations, on both worldlines, use this connection. */
  countConversations?: (providerId: string) => Promise<number>;
  moveConversations?: (fromProviderId: string, to: ModelChoice) => Promise<void>;
}

export const isCustomProvider = (row: ProviderMetadata) =>
  row.source === 'user_config' || row.id === 'custom' || row.id.startsWith('custom:');

export function isProviderConnected(row: ProviderMetadata, activeId: string): boolean {
  if (row.id === activeId) return true;
  if (row.enabled === false) return false;
  if (row.id === 'custom') return Boolean(row.configured);
  if (isCustomProvider(row)) return true;
  return !row.credential_required || Boolean(row.configured);
}

export function normalizeCustomBaseUrl(raw: string): string {
  let normalized = raw.trim().replace(/\/+$/, '');
  while (/\/chat\/completions$/i.test(normalized)) {
    normalized = normalized.replace(/\/chat\/completions$/i, '').replace(/\/+$/, '');
  }
  return normalized;
}

export const hostOf = (url: string) => {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
};

export function OnSheet({ anchor, children }: { anchor: RefObject<HTMLElement | null>; children: ReactNode }) {
  const root = anchor.current?.closest<HTMLElement>('.ws2');
  return root ? createPortal(children, root) : <>{children}</>;
}

export function ConnectionSheet({
  anchor,
  title,
  sub,
  mark,
  wide,
  leaving = false,
  onExited,
  onClose,
  children,
}: {
  anchor: RefObject<HTMLElement | null>;
  title: string;
  sub?: string;
  mark?: ReactNode;
  wide?: boolean;
  leaving?: boolean;
  onExited?: () => void;
  onClose?: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const handedBack = useRef(false);
  const latest = useRef({ onClose, leaving });
  latest.current = { onClose, leaving };
  const opener = useMemo(() => (document.activeElement instanceof HTMLElement ? document.activeElement : null), []);

  const handBack = () => {
    if (handedBack.current) return;
    handedBack.current = true;
    const active = document.activeElement;
    const focusStillInsideOrBody = !active || active === document.body || ref.current?.contains(active);
    if (
      focusStillInsideOrBody
      && opener?.isConnected
      && !ref.current?.contains(opener)
      && !opener.closest('[hidden], [inert]')
    ) {
      opener.focus({ preventScroll: true });
    }
  };

  useLayoutEffect(() => {
    handedBack.current = false;
    const first = ref.current?.querySelector<HTMLElement>('[data-autofocus]')
      ?? focusableTarget([ref.current?.querySelector<HTMLElement>('input, select, button')]);
    (first ?? ref.current)?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229 || latest.current.leaving) return;
      if (document.querySelector('[data-salieri-portal="true"][data-presence="open"], .salieri-select-root[data-open="true"]')) return;
      event.preventDefault();
      event.stopPropagation();
      latest.current.onClose?.();
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      handBack();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opener]);

  useLayoutEffect(() => { if (leaving) handBack(); });
  useFocusTrap(ref, !leaving);

  return (
    <OnSheet anchor={anchor}>
      <div
        className={`ws2-dialog-scrim${leaving ? ' leaving' : ''}`}
        data-presence={leaving ? 'leaving' : 'open'}
        data-reduced-fade={leaving ? 'out' : 'in'}
        inert={leaving}
        aria-hidden={leaving || undefined}
        onMouseDown={(e) => { if (e.target === e.currentTarget && !leaving) latest.current.onClose?.(); }}
        onAnimationEnd={(e) => {
          if (!leaving) return;
          if (
            e.animationName === 'ws2-dialog-out'
            || (e.target === e.currentTarget && e.animationName === 'amadeus-fade-out')
          ) {
            onExited?.();
          }
        }}
      >
        <div
          className={`ws2-dialog ws2-sheet${wide ? ' is-wide' : ''}`}
          ref={ref}
          tabIndex={-1}
          role={leaving ? undefined : 'dialog'}
          aria-modal={leaving ? undefined : 'true'}
          aria-labelledby={leaving ? undefined : titleId}
        >
          <header className="ws2-sheet-head">
            {mark}
            <span className="txt"><h3 id={leaving ? undefined : titleId}>{title}</h3>{sub ? <small>{sub}</small> : null}</span>
            {onClose ? <button type="button" className="ws2-sheet-x" aria-label="关闭" onClick={() => { if (!leaving) onClose(); }}>×</button> : null}
          </header>
          <div className="ws2-sheet-body">{children}</div>
        </div>
      </div>
    </OnSheet>
  );
}
