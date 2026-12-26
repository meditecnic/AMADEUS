import React, { memo, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import * as ContextMenu from '@radix-ui/react-context-menu';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Ellipsis, X } from 'lucide-react';
import { motion } from 'motion/react';
import { Tip, useOverlayRoot } from '../workstation/Tip';
import { SessionMenuItems, TextFieldMenu, keepImeEscape } from '../workstation/menus';
import { Lens, NewNode, PencilRing } from '../workstation/TitleStrip';
import { conversationNo, conversationNumbers } from '../workstation/numbering';
import { VoiceNode } from '../workstation/VoiceNode';
import { IDENTITY_NAME } from '../workstation/copy';
import type { ConversationTurnState } from '../hooks/useAmadeusWS';
import {
  type IdentityMode,
  normalizeIdentityMode,
} from './SettingsModal';

export interface ConversationSummary {
  id: string;
  title: string;
  match_snippet?: string;
  title_source: 'auto' | 'manual';
  is_default: boolean;
  is_pinned: boolean;
  is_selected?: boolean;
  provider_id?: string | null;
  model_id?: string | null;
  /** Q20-A / Q21: set at create; immutable for the conversation lifetime. */
  identity_mode?: IdentityMode;
  last_active_at: string;
  /** Set by the server at create; numbers the list (workstation/numbering.ts). */
  created_at?: string;
}

type RowProps = {
  conversation: ConversationSummary;
  index: number;
  /** its number on the worldline (numbering.ts) */
  no: number;
  /** a whole reply is waiting here unseen (unreadReplies.ts) */
  isNew: boolean;
  activity: string;
  /** who you are in it, as it is written on the row */
  who: string;
  /** she is speaking here while another conversation is open */
  speaking: boolean;
  active: boolean;
  editing: boolean;
  actions: RowActions;
  onSelect: (conversation: ConversationSummary, byPointer?: boolean) => void;
  onRename: (conversation: ConversationSummary, title: string) => Promise<void> | void;
  onRenameDone: (refocus: boolean) => void;
};

const sameRow = (a: ConversationSummary, b: ConversationSummary) => a === b || (
  a.id === b.id && a.title === b.title && a.title_source === b.title_source && a.is_default === b.is_default
  && a.match_snippet === b.match_snippet
  && a.is_pinned === b.is_pinned && a.identity_mode === b.identity_mode && a.last_active_at === b.last_active_at
  && a.model_id === b.model_id && a.provider_id === b.provider_id
);

interface HistorySidebarProps {
  isCollapsed: boolean;
  onToggle: () => void;
  conversations: ConversationSummary[];
  /** The number a new conversation would get, written beside the button when you point at it. */
  nextNo?: number;
  conversationTurns?: Readonly<Record<string, ConversationTurnState>>;
  /** The conversation she is speaking in, when it is not the open one. */
  speakingId?: string;
  activeId: string | null;
  /** The page is blank: no conversation is open or being opened, and the button that leads there says so. */
  blankPage?: boolean;
  /** The conversations with a reply that has not been seen. */
  unread?: ReadonlySet<string>;
  searchQuery: string;
  searchResults?: { rows: ConversationSummary[]; status?: string };
  onSearchChange: (query: string) => void;
  /** At the click itself, before `onSelect` starts the work of opening it. */
  onPick?: (conversation: ConversationSummary, byPointer: boolean) => void;
  onSelect: (conversation: ConversationSummary) => void;
  onNew: () => void;
  /** Inline rename commits here; a rejection keeps the row in edit with an error. */
  onRename: (conversation: ConversationSummary, title: string) => Promise<void> | void;
  onTogglePin: (conversation: ConversationSummary) => void;
  onDelete: (conversation: ConversationSummary) => void;
  onForget: (conversation: ConversationSummary) => void;
  busy?: boolean;
  loadFailed?: boolean;
  refreshFailed?: boolean;
  onRetry?: () => void;
  /** The name chosen for speaking as oneself, or ''. */
  selfName?: string;
}

/** Today → 21:04, this year → 9/26, older → 2025/9/26. */
function shortWhen(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  if (d.toDateString() === now.toDateString()) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return d.getFullYear() === now.getFullYear() ? `${d.getMonth() + 1}/${d.getDate()}` : `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
}

/** Who you are in it (fixed when the conversation is opened), named as the composer names it. */
function modeBadgeLabel(mode: IdentityMode | undefined, selfName: string): string {
  return normalizeIdentityMode(mode) === 'self' ? selfName.trim() || IDENTITY_NAME.self : IDENTITY_NAME.okabe;
}

/** Seconds a row takes to move to another place in the list. */
const PIN_TRAVEL = 0.32;

const NOTHING_UNREAD: ReadonlySet<string> = new Set();

/** The rail shows this many conversations as nodes; the rest are counted under them. */
const RAIL_NODES = 8;

function activityLabel(turn: ConversationTurnState | undefined, speaking: boolean) {
  if (speaking) return '说话中';
  if (turn?.running && turn.queued.length) return '回复中 · 排队';
  if (turn?.running) return '回复中';
  return turn?.queued.length ? '排队' : '';
}

type RowActions = {
  /** Remember the row; editing starts once the menu has closed (see `flushRename`). */
  requestRename: (c: ConversationSummary) => void;
  /** On menu close: true when a rename was waiting and the row is now editing (focus belongs to its field). */
  flushRename: () => boolean;
  onTogglePin: (c: ConversationSummary) => void;
  onDelete: (c: ConversationSummary) => void;
  onForget: (c: ConversationSummary) => void;
};

/** The "…" button: pin, rename, then the two erasing actions below a divider (Radix DropdownMenu). */
function ConversationMenu({ conversation, actions }: {
  conversation: ConversationSummary;
  actions: RowActions;
}) {
  const container = useOverlayRoot();
  const triggerRef = useRef<HTMLButtonElement>(null);
  return (
    <div className="conversation-actions">
      <DropdownMenu.Root>
        <DropdownMenu.Trigger asChild>
          <button ref={triggerRef} type="button" className="conversation-more" aria-label={`会话操作 ${conversation.title}`}>
            <Ellipsis size={14} strokeWidth={2} aria-hidden="true" />
          </button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal container={container}>
          <DropdownMenu.Content
            className="ws2-menu conversation-menu"
            data-ws2-overlay=""
            side="right"
            align="start"
            alignOffset={-3}
            sideOffset={2}
            onEscapeKeyDown={keepImeEscape}
            onCloseAutoFocus={(event) => {
              // Back to "…" without scrolling the list — unless the row went into rename, whose field has focus.
              event.preventDefault();
              if (!actions.flushRename()) triggerRef.current?.focus({ preventScroll: true });
            }}
          >
            <SessionMenuItems
              M={DropdownMenu}
              conversation={conversation}
              onTogglePin={actions.onTogglePin}
              onRename={actions.requestRename}
              onForget={actions.onForget}
              onDelete={actions.onDelete}
            />
            {/* Tied to its row like a tag: a leader from the slip back to "…", so the row's title stays in view. Radix
                measures it with ResizeObserver; where there is none (an old engine, jsdom) the slip goes without. */}
            {typeof ResizeObserver === 'function' && (
              <DropdownMenu.Arrow asChild width={4} height={12}>
                <svg className="ws2-menu-leader" viewBox="0 0 4 12" aria-hidden="true"><path d="M2 0V10.5" /><circle cx="2" cy="10.5" r="1.5" /></svg>
              </DropdownMenu.Arrow>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </div>
  );
}

/** Right-click on a row opens the same list at the pointer, at once and without animation. While it is open the
 *  row keeps its hover look (data-state=open) and the rest of the list ignores the pointer (modal). */
function RowContextMenu({ conversation, actions, children }: {
  conversation: ConversationSummary;
  actions: RowActions;
  children: React.ReactElement;
}) {
  const container = useOverlayRoot();
  return (
    <ContextMenu.Root>
      <ContextMenu.Trigger asChild>{children}</ContextMenu.Trigger>
      <ContextMenu.Portal container={container}>
        <ContextMenu.Content
          className="ws2-menu conversation-menu is-pointer"
          data-ws2-overlay=""
          onEscapeKeyDown={keepImeEscape}
          onCloseAutoFocus={(event) => { if (actions.flushRename()) event.preventDefault(); }}
        >
          <SessionMenuItems
            M={ContextMenu}
            conversation={conversation}
            onTogglePin={actions.onTogglePin}
            onRename={actions.requestRename}
            onForget={actions.onForget}
            onDelete={actions.onDelete}
          />
        </ContextMenu.Content>
      </ContextMenu.Portal>
    </ContextMenu.Root>
  );
}

/** Rename in place: only Enter saves. Esc or clicking elsewhere restores the old title. A failed save keeps the
 *  field open with the error. `onDone(true)` hands focus back to the row; after a click elsewhere it stays there. */
function RenameField({ conversation, onCommit, onDone }: {
  conversation: ConversationSummary;
  onCommit: (title: string) => Promise<void> | void;
  onDone: (refocus: boolean) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  const errorId = useId();
  const [value, setValue] = useState(conversation.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const settled = useRef(false);
  useLayoutEffect(() => {
    ref.current?.focus({ preventScroll: true });
    ref.current?.select();
  }, []);
  const commit = async () => {
    if (busy || settled.current) return;
    const title = value.trim();
    if (!title || title === conversation.title) { settled.current = true; onDone(true); return; }
    setBusy(true);
    setError(null);
    try {
      await onCommit(title);
      settled.current = true;
      onDone(true);
    } catch {
      setBusy(false);
      setError('重命名失败，请重试。');
    }
  };
  return (
    <div className="conversation-select is-editing">
      <TextFieldMenu fieldRef={ref}>
        <input
          ref={ref}
          className="conversation-rename"
          aria-label="会话标题"
          value={value}
          maxLength={80}
          readOnly={busy}
          spellCheck={false}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? errorId : undefined}
          onChange={(event) => { setValue(event.target.value); setError(null); }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) {
              if (event.key === 'Enter' || event.key === 'Escape') event.stopPropagation();
              return;
            }
            if (event.key === 'Enter') { event.preventDefault(); void commit(); }
            else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); settled.current = true; onDone(true); }
          }}
          onBlur={(event) => {
            // Its own text menu takes focus for a moment, and switching windows comes back here: neither is leaving.
            if ((event.relatedTarget as Element | null)?.closest?.('[data-ws2-overlay]') || !document.hasFocus()) return;
            // A save already on its way finishes; otherwise clicking elsewhere restores the old title.
            if (busy || settled.current) return;
            settled.current = true;
            onDone(false);
          }}
        />
      </TextFieldMenu>
      {error
        ? <span id={errorId} className="conversation-rename-error" role="alert">{error}</span>
        : <span className="conversation-keys" aria-hidden="true"><kbd>Enter</kbd>保存<kbd>Esc</kbd>取消</span>}
    </div>
  );
}

/** One row. Memoised on its own data, so the many renders of a conversation switch leave the list alone. */
const ConversationRow = memo(function ConversationRow({
  conversation, index, no, isNew, activity, who, speaking, active, editing, actions, onSelect, onRename, onRenameDone,
}: RowProps) {
  // Pinning carries the whole row to its new place, over the ones it passes.
  const wasPinned = useRef(conversation.is_pinned);
  const [travelling, setTravelling] = useState(false);
  useLayoutEffect(() => {
    if (wasPinned.current === conversation.is_pinned) return;
    wasPinned.current = conversation.is_pinned;
    setTravelling(true);
    const timer = window.setTimeout(() => setTravelling(false), PIN_TRAVEL * 1000);
    return () => window.clearTimeout(timer);
  }, [conversation.is_pinned]);
  return (
    <RowContextMenu conversation={conversation} actions={actions}>
      <motion.article
        layout="position"
        transition={{ layout: { duration: PIN_TRAVEL, ease: [0.3, 0.9, 0.3, 1] } }}
        data-conversation-id={conversation.id}
        data-reduced-fade={travelling ? 'in' : undefined}
        style={{ '--i': index } as React.CSSProperties}
        className={`conversation-item${active ? ' active' : ''}${conversation.is_pinned ? ' pinned' : ''}${editing ? ' editing' : ''}${travelling ? ' travelling' : ''}${speaking ? ' speaking' : ''}`}
      >
        {speaking && <VoiceNode />}
        {/* The selection plate travels between rows instead of repainting in place (see the sidebar's travel effect). */}
        {active && <span className="conversation-active-plate" aria-hidden="true" />}
        {editing ? (
          <RenameField
            conversation={conversation}
            onCommit={(title) => onRename(conversation, title)}
            onDone={onRenameDone}
          />
        ) : (
          <Tip label={conversation.title} side="right" align="start" truncated=".conversation-title">
            <button
              type="button"
              className="conversation-select"
              onClick={(event) => onSelect(conversation, event.detail > 0)}
            >
              {/* the slot's head, as the original's save screen sets it: its number, a dot leader, who you are, when */}
              <span className="conversation-slot">
                <span className="conversation-no">
                  {conversationNo(no)}
                  {active && <PencilRing seed={conversation.id} rx={22} ry={9} />}
                </span>
                <span className="conversation-leader" aria-hidden="true" />
                <span
                  className={`identity-mode-badge mode-${normalizeIdentityMode(conversation.identity_mode)}`}
                  data-testid={`identity-badge-${conversation.id}`}
                >
                  {who}
                </span>
                <span className="conversation-sep" aria-hidden="true">·</span>
                <time dateTime={conversation.last_active_at}>{shortWhen(conversation.last_active_at)}</time>
              </span>
              <span className="conversation-line">
                <span className="conversation-title">
                  {conversation.is_pinned && <span className="conversation-pin" aria-label="已置顶">◆ </span>}
                  {conversation.title}
                </span>
                {isNew && <span className="conversation-new" title="有新回复">NEW</span>}
                {activity && <span className="conversation-activity">{activity}</span>}
              </span>
              {conversation.match_snippet && <span className="conversation-snippet">{conversation.match_snippet}</span>}
            </button>
          </Tip>
        )}
        {!editing && <ConversationMenu conversation={conversation} actions={actions} />}
      </motion.article>
    </RowContextMenu>
  );
}, (a, b) => a.index === b.index && a.no === b.no && a.isNew === b.isNew && a.activity === b.activity && a.who === b.who && a.speaking === b.speaking
  && a.active === b.active && a.editing === b.editing
  && a.actions === b.actions && a.onSelect === b.onSelect && a.onRename === b.onRename && a.onRenameDone === b.onRenameDone
  && sameRow(a.conversation, b.conversation));

export const HistorySidebar: React.FC<HistorySidebarProps> = ({
  isCollapsed,
  onToggle,
  conversations,
  nextNo,
  conversationTurns,
  speakingId,
  activeId,
  blankPage = false,
  unread = NOTHING_UNREAD,
  searchQuery,
  searchResults,
  onSearchChange,
  onPick,
  onSelect,
  onNew,
  onRename,
  onTogglePin,
  onDelete,
  onForget,
  busy = false,
  loadFailed = false,
  refreshFailed = false,
  onRetry,
  selfName = '',
}) => {
  const visible = useMemo(() => searchResults?.rows ?? conversations.filter((conversation) =>
    conversation.title.toLocaleLowerCase().includes(searchQuery.trim().toLocaleLowerCase())
  ), [conversations, searchQuery, searchResults]);
  const numbers = useMemo(() => conversationNumbers(conversations), [conversations]);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const renameAfterClose = useRef<ConversationSummary | null>(null);
  const lastEdited = useRef<string | null>(null);
  const refocusAfterEdit = useRef(false);
  // The row a click asked for. The plate goes there at once; the transcript follows when the switch lands.
  const [pendingId, setPendingId] = useState<string | null>(null);
  const shownActiveId = pendingId ?? activeId;
  const isNew = ({ id }: ConversationSummary) => unread.has(id) && id !== shownActiveId && !conversationTurns?.[id]?.running;
  const onBlankPage = blankPage && !pendingId;
  const latest = useRef({ onSelect, onPick, onRename, onTogglePin, onDelete, onForget, busy, activeId });
  latest.current = { onSelect, onPick, onRename, onTogglePin, onDelete, onForget, busy, activeId };
  // Stable across renders, so memoised rows stay put while the workstation works through a switch.
  const actions = useMemo<RowActions>(() => ({
    // A menu asked for rename: start editing only after it has closed, so its focus return cannot steal the field.
    requestRename: (c) => { renameAfterClose.current = c; },
    flushRename: () => {
      const target = renameAfterClose.current;
      if (!target) return false;
      renameAfterClose.current = null;
      setEditingId(target.id);
      return true;
    },
    onTogglePin: (c) => latest.current.onTogglePin(c),
    onDelete: (c) => latest.current.onDelete(c),
    onForget: (c) => latest.current.onForget(c),
  }), []);
  // A click lets the plate start moving in the next frame; the switch, whose first workstation render is the heavy
  // one, is asked for right after that frame has painted.
  const queuedSelect = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const select = useCallback((conversation: ConversationSummary, byPointer = false) => {
    const { busy: switching, activeId: current, onSelect: request } = latest.current;
    if (switching || queuedSelect.current) return;
    if (conversation.id === current) { request(conversation); return; }
    setPendingId(conversation.id);
    latest.current.onPick?.(conversation, byPointer);
    queuedSelect.current = true;
    requestAnimationFrame(() => {
      window.setTimeout(() => {
        queuedSelect.current = false;
        if (mounted.current) latest.current.onSelect(conversation);
      }, 0);
    });
  }, []);
  const rename = useCallback((conversation: ConversationSummary, title: string) => latest.current.onRename(conversation, title), []);
  const renameDone = useCallback((refocus: boolean) => { refocusAfterEdit.current = refocus; setEditingId(null); }, []);
  // React moves a row by taking it out and putting it back, which would play the rows' entrance and redraw the pencil
  // ring every time the order changes.
  const order = visible.map((conversation) => conversation.id).join('\n');
  const orderWas = useRef(order);
  useLayoutEffect(() => {
    const known = new Set(orderWas.current.split('\n'));
    orderWas.current = order;
    listRef.current?.querySelectorAll<HTMLElement>('[data-conversation-id]').forEach((row) => {
      if (!known.has(row.dataset.conversationId ?? '')) return;
      row.getAnimations?.({ subtree: true }).forEach((animation) => {
        if ('animationName' in animation && animation.effect?.getComputedTiming().iterations !== Infinity) animation.finish();
      });
    });
  }, [order]);
  // The plate travels from the row it was on as a compositor animation, so the switch's renders cannot stall it.
  const plateWasOn = useRef(shownActiveId);
  useLayoutEffect(() => {
    const from = plateWasOn.current;
    plateWasOn.current = shownActiveId;
    const list = listRef.current;
    if (!list || !from || !shownActiveId || from === shownActiveId) return;
    const rows = Array.from(list.querySelectorAll<HTMLElement>('[data-conversation-id]'));
    const fromRow = rows.find((row) => row.dataset.conversationId === from);
    const toRow = rows.find((row) => row.dataset.conversationId === shownActiveId);
    const plate = toRow?.querySelector<HTMLElement>(':scope > .conversation-active-plate');
    if (!fromRow || !toRow || !plate || typeof plate.animate !== 'function') return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const dy = fromRow.offsetTop - toRow.offsetTop;
    if (!dy) return;
    const beta = list.closest('[data-wl]')?.getAttribute('data-wl') === 'beta';
    plate.animate(
      [{ transform: `translateY(${dy}px)` }, { transform: 'translateY(0)' }],
      { duration: beta ? 260 : 200, easing: beta ? 'cubic-bezier(.5, 0, .15, 1.12)' : 'cubic-bezier(.2, 0, 0, 1)' },
    );
  }, [shownActiveId]);
  // The switch landed (activeId moved) or ended without moving (busy dropped): the plate follows the truth again.
  const wasBusy = useRef(busy);
  // While a newer request is in flight (busy), the workstation may first fall back to the source conversation to
  // retire the unconfirmed one. That is not a landing, so the click's plate stays; the busy edge below ends it.
  useEffect(() => {
    if (latest.current.busy) return;
    setPendingId(null);
  }, [activeId]);
  useEffect(() => {
    if (wasBusy.current && !busy) setPendingId(null);
    wasBusy.current = busy;
  }, [busy]);
  useEffect(() => {
    if (editingId) { lastEdited.current = editingId; return; }
    const id = lastEdited.current;
    lastEdited.current = null;
    const refocus = refocusAfterEdit.current;
    refocusAfterEdit.current = false;
    // Enter / Esc return focus to the row; a click elsewhere keeps it where it went.
    if (!id || !refocus) return;
    const row = listRef.current?.querySelector<HTMLElement>(`[data-conversation-id="${CSS.escape(id)}"] .conversation-select`);
    const focused = document.activeElement;
    if (row && (!focused || focused === document.body)) row.focus({ preventScroll: true });
  }, [editingId]);

  return (
    <aside className={`grid-history ${isCollapsed ? 'collapsed' : ''}`}>
      <div className="history-sidebar-header">
        {!isCollapsed && <span className="history-sidebar-title">CONVERSATIONS</span>}
        <button
          type="button"
          className="history-sidebar-toggle"
          onClick={onToggle}
          aria-label={isCollapsed ? '展开会话列表' : '收起会话列表'}
        >
          {isCollapsed ? '▶' : '◀'}
        </button>
      </div>

      {isCollapsed ? (
        <div className="history-sidebar-icons">
          <Tip label="新建会话" side="right">
            <button type="button" className="history-sidebar-icon add" onClick={onNew} aria-label="新建会话" aria-current={onBlankPage ? 'page' : undefined} disabled={busy}>
              <NewNode />
            </button>
          </Tip>
          {visible.slice(0, RAIL_NODES).map((conversation, index) => {
            const speaking = conversation.id === speakingId;
            const activity = activityLabel(conversationTurns?.[conversation.id], speaking);
            const label = [conversation.title, activity, isNew(conversation) && '有新回复'].filter(Boolean).join(' · ');
            return (
              <Tip key={conversation.id} label={`${conversationNo(numbers.get(conversation.id) ?? 0)}　${label}`} side="right">
                <button
                  type="button"
                  style={{ '--i': index } as React.CSSProperties}
                  className={`history-sidebar-icon${conversation.id === shownActiveId ? ' active' : ''}${conversation.is_pinned ? ' pinned' : ''}${isNew(conversation) ? ' is-new' : ''}${speaking ? ' speaking' : ''}`}
                  aria-label={label}
                  onClick={(event) => select(conversation, event.detail > 0)}
                >
                  {conversation.id === shownActiveId && <PencilRing seed={conversation.id} rx={8.5} ry={8} />}
                  {speaking ? <VoiceNode /> : activity && (
                    <span className="conversation-rail-activity" data-running={conversationTurns?.[conversation.id]?.running} />
                  )}
                </button>
              </Tip>
            );
          })}
          {visible.length > RAIL_NODES && (
            <Tip label="展开会话列表" side="right">
              <button type="button" className="history-rail-more" onClick={onToggle} aria-label={`还有 ${visible.length - RAIL_NODES} 个会话，展开会话列表`}>
                +{visible.length - RAIL_NODES}
              </button>
            </Tip>
          )}
        </div>
      ) : (
        <>
          <div className={`conversation-search-wrap${searchQuery ? ' has-query' : ''}`}>
            <Lens />
            <TextFieldMenu fieldRef={searchRef}>
              <input
                ref={searchRef}
                className="conversation-search"
                value={searchQuery}
                onChange={(event) => onSearchChange(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key !== 'Escape' || !searchQuery || event.nativeEvent.isComposing || event.keyCode === 229) return;
                  event.preventDefault();
                  event.stopPropagation();
                  onSearchChange('');
                }}
                placeholder="搜索会话"
                aria-label="搜索会话"
                spellCheck={false}
              />
            </TextFieldMenu>
            {searchQuery && (
              <button
                type="button"
                className="conversation-search-clear"
                aria-label="清除搜索"
                onClick={() => { onSearchChange(''); searchRef.current?.focus({ preventScroll: true }); }}
              >
                <X size={13} strokeWidth={1.75} aria-hidden="true" />
              </button>
            )}
          </div>
          {/* a new conversation is a new node at the head of the spine */}
          <button type="button" className="history-new-btn" onClick={onNew} aria-current={onBlankPage ? 'page' : undefined} disabled={busy}>
            <NewNode />
            <span className="history-new-btn-text">新建会话</span>
            {nextNo && <span className="history-new-no" aria-hidden="true"><i className="conversation-leader" />{conversationNo(nextNo)}</span>}
          </button>
          <motion.div className="history-session-list" ref={listRef} layoutScroll>
            {refreshFailed && (
              <div className="list-refresh-error" role="status">
                <span>刷新失败</span>
                <button type="button" className="history-retry" onClick={onRetry} disabled={busy}>重试</button>
              </div>
            )}
            {/* An empty slot on the spine, as the original's save screen shows one: a hollow node and what is missing. */}
            {loadFailed ? (
              <div className="history-empty-tip is-failed" role="status">
                <span className="history-empty-head">会话列表加载失败</span>
                <button type="button" className="history-retry" onClick={onRetry} disabled={busy}>重试</button>
              </div>
            ) : visible.length === 0 ? (
              <div className={`history-empty-tip${searchQuery.trim() ? ' is-search' : ''}`}>
                <span className="history-empty-head">{searchResults?.status ?? (searchQuery.trim() ? '没有匹配的会话' : '暂无历史会话')}</span>
              </div>
            ) : visible.map((conversation, index) => (
                <ConversationRow
                  key={conversation.id}
                  conversation={conversation}
                  index={index}
                  no={numbers.get(conversation.id) ?? 0}
                  isNew={isNew(conversation)}
                  activity={activityLabel(conversationTurns?.[conversation.id], conversation.id === speakingId)}
                  who={modeBadgeLabel(conversation.identity_mode, selfName)}
                  speaking={conversation.id === speakingId}
                  active={conversation.id === shownActiveId}
                  editing={conversation.id === editingId}
                  actions={actions}
                  onSelect={select}
                  onRename={rename}
                  onRenameDone={renameDone}
                />
            ))}
          </motion.div>
        </>
      )}
    </aside>
  );
};
