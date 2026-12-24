import { createContext, useContext, useRef, useState, type RefObject } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import type { Message } from '../hooks/useAmadeusWS';
import { ConfirmDialog } from './ConfirmDialog';
import { Stamp } from './Stamp';
import { BACKUP_RESIDUE_NOTE } from './erasureCopy';
import { useOverlayRoot } from './Tip';
import { keepImeEscape } from './menus';

export type TruncateMode = 'rollback' | 'edit';
export interface TruncateTarget {
  mode: TruncateMode;
  message: Message;
  fromMessageId: number;
  expectedLastMessageId: number;
  deletedTurns: number;
  deletedAttachments?: number;
  /** The edited line's own attachments that go out with it again. */
  keptAttachments?: string[];
}

type WithFiles = { attachments?: ReadonlyArray<{ id?: string; available?: boolean }> };

const heldFiles = (line: WithFiles) => (
  line.attachments?.filter((item) => item.available !== false).map((item) => item.id ?? '') ?? []
);
export interface ReplayStatus {
  conversationId?: string;
  messageId?: string;
  /** A kept line, playing from the shelf rather than from a conversation. */
  keptId?: string;
  phase: 'loading' | 'playing';
  source?: 'original' | 'synthesized';
}

/** Resolve the backend truncation point and preview turn count for one message action. */
export function resolveTruncateTarget(messages: readonly Message[], targetId: string, mode: TruncateMode): TruncateTarget | null {
  const index = messages.findIndex((msg) => msg.id === targetId);
  if (index < 0) return null;
  const target = messages[index];
  if (target.systemError || target.streaming || !target.dbId) return null;
  const expectedLastMessageId = messages.reduce(
    (max, msg) => (!msg.systemError && typeof msg.dbId === 'number' && msg.dbId > max ? msg.dbId : max),
    0,
  );
  if (!expectedLastMessageId) return null;
  const cutIndex = mode === 'edit'
    ? (target.role === 'user' && target.dbId ? index : -1)
    : messages.findIndex((msg, i) => i > index && !msg.systemError && msg.role === 'user' && !!msg.dbId);
  const fromMessageId = cutIndex >= 0 ? messages[cutIndex].dbId : undefined;
  if (!fromMessageId) return null;
  const cutSlice = messages.slice(cutIndex);
  const deletedTurns = cutSlice
    .filter((msg) => !msg.systemError && msg.role === 'user' && Boolean(msg.dbId || msg.turnId))
    .length;
  const keptAttachments = mode === 'edit' ? heldFiles(target) : [];
  const deletedAttachments = cutSlice.reduce(
    (sum, msg) => (!msg.systemError && Boolean(msg.dbId || msg.turnId) ? sum + heldFiles(msg).length : sum),
    -keptAttachments.length,
  );
  return deletedTurns > 0
    ? { mode, message: target, fromMessageId, expectedLastMessageId, deletedTurns, deletedAttachments, keptAttachments }
    : null;
}

/** Recompute the truncation point, last id, and deleted turn count directly from persisted history rows. */
export function resolveTruncateFromHistory(
  rows: ReadonlyArray<{ id?: number; role: string } & WithFiles>,
  target: TruncateTarget,
): TruncateTarget | null {
  const targetDbId = target.message.dbId;
  if (!targetDbId) return null;
  const persisted = rows
    .filter((row): row is { id: number; role: string } & WithFiles => typeof row.id === 'number' && row.id > 0)
    .sort((a, b) => a.id - b.id);
  if (!persisted.length) return null;
  const targetRow = persisted.find((row) => row.id === targetDbId);
  if (!targetRow) return null;
  const fromRow = target.mode === 'edit'
    ? (targetRow.role === 'user' ? targetRow : undefined)
    : persisted.find((row) => row.id > targetRow.id && row.role === 'user');
  if (!fromRow) return null;
  const expectedLastMessageId = persisted[persisted.length - 1].id;
  const affectedRows = persisted.filter((row) => row.id >= fromRow.id);
  const deletedTurns = affectedRows.filter((row) => row.role === 'user').length;
  const held = target.mode === 'edit' ? heldFiles(fromRow) : [];
  const keptAttachments = held.filter((id) => target.keptAttachments?.includes(id) ?? true);
  const deletedAttachments = affectedRows.reduce((sum, row) => sum + heldFiles(row).length, -keptAttachments.length);
  return deletedTurns > 0
    ? {
        mode: target.mode,
        message: target.message,
        fromMessageId: fromRow.id,
        expectedLastMessageId,
        deletedTurns,
        deletedAttachments,
        keptAttachments,
      }
    : null;
}

export function formatTruncateError(code: string | null | undefined, hasQueuedTurn = false): string {
  if (code === 'conversation_busy') return hasQueuedTurn
    ? '这段对话有消息在排队，请先撤回排队的消息再试。'
    : '她正在回复这一轮，请先停掉当前回复后再试。';
  if (code === 'conversation_changed') return '对话内容刚刚有更新，请刷新画面确认后再试。';
  if (code === 'attachment_unavailable') return '有附件读不出来，对话没有动。再按一次会重新核对还能带上哪些。';
  if (code === 'invalid_truncate_point') return '这条消息不能作为回退起点，请刷新对话后再试。';
  return '回退对话没有成功，请稍后再试。';
}

export function formatReplayError(code: string | null | undefined): { text: string; kind: 'info' | 'error' } {
  if (code === 'no_reference') return { text: '还没有参考录音，读不出声。到「声音」里导入。', kind: 'error' };
  if (code === 'tts_unavailable') return { text: '语音服务没连上，暂时无法重播。到「声音」里看看缺什么。', kind: 'error' };
  if (code === 'replay_unplayable') return { text: '这条回复没有可朗读的语音内容。', kind: 'info' };
  if (code === 'message_erased' || code === 'message_not_found') return { text: '这条消息已被删除，无法重播。', kind: 'error' };
  if (code === 'saved_voice_missing') return { text: '这句语音的文件不见了，放不出来。', kind: 'error' };
  return { text: '重播没有成功，请稍后再试。', kind: 'error' };
}

export async function copyText(text: string): Promise<boolean> {
  if (!text) return false;
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return true; } catch {}
  }
  if (typeof document === 'undefined') return false;
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.cssText = 'position:fixed;opacity:0';
  document.body.appendChild(area);
  area.select();
  try { return document.execCommand('copy'); } catch { return false; } finally { document.body.removeChild(area); }
}

/** The conversation on screen. Only an open menu reads it, so a line that has settled is not drawn again for every word she adds. */
export const TranscriptMessages = createContext<readonly Message[]>([]);

interface MessageMenuProps {
  message: Message; replay: ReplayStatus | null; disabled?: boolean;
  onRegenerate?: (message: Message) => void;
  onReplay?: (message: Message) => void; onStopReplay?: () => void;
  onCopy: (text: string, label: string) => void; onTruncateRequest: (target: TruncateTarget) => void;
}

function EllipsisIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="1" />
      <circle cx="19" cy="12" r="1" />
      <circle cx="5" cy="12" r="1" />
    </svg>
  );
}

function MountedMessageDropdown({
  message, open, onOpenChange, onTruncateRequest, triggerRef, ...actions
}: MessageMenuProps & {
  open: boolean;
  onOpenChange: (next: boolean) => void;
  triggerRef: RefObject<HTMLButtonElement | null>;
}) {
  const container = useOverlayRoot();
  const openingDialogRef = useRef(false);

  return (
    <DropdownMenu.Root open={open} onOpenChange={onOpenChange}>
      <DropdownMenu.Trigger asChild>
        <span aria-hidden="true" style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }} />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal container={container}>
        <DropdownMenu.Content
          className="ws2-menu ws2-msg-menu-pop" data-ws2-overlay="" side="bottom"
          align={message.role === 'assistant' ? 'end' : 'start'} sideOffset={4} onEscapeKeyDown={keepImeEscape}
          onPointerDownOutside={(event) => {
            if (triggerRef.current?.contains(event.target as Node)) event.preventDefault();
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            if (openingDialogRef.current) { openingDialogRef.current = false; return; }
            triggerRef.current?.focus({ preventScroll: true });
          }}
        >
          <MessageMenuItems
            message={message}
            {...actions}
            onTruncateRequest={(target) => {
              openingDialogRef.current = true;
              onTruncateRequest(target);
            }}
          />
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export function MessageMenu({ message, disabled = false, onTruncateRequest, ...actions }: MessageMenuProps) {
  const [mounted, setMounted] = useState(false);
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  if (message.systemError || message.streaming) return null;

  const toggleMenu = () => {
    if (disabled) return;
    setMounted(true);
    setOpen((prev) => !prev);
  };

  return (
    <div className={`ws2-msg-menu${open ? ' is-open' : ''}`}>
      <button
        ref={triggerRef}
        type="button"
        className="ws2-msg-more"
        aria-label="消息操作"
        aria-haspopup="menu"
        aria-expanded={open}
        data-state={open ? 'open' : 'closed'}
        data-testid={`message-menu-trigger-${message.id}`}
        disabled={disabled}
        onClick={toggleMenu}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowDown') {
            event.preventDefault();
            if (!disabled) {
              setMounted(true);
              setOpen(true);
            }
          }
        }}
      >
        <EllipsisIcon />
      </button>
      {mounted && (
        <MountedMessageDropdown
          message={message}
          disabled={disabled}
          open={open}
          onOpenChange={setOpen}
          onTruncateRequest={onTruncateRequest}
          triggerRef={triggerRef}
          {...actions}
        />
      )}
    </div>
  );
}

function MessageMenuItems({
  message, replay, onRegenerate, onReplay, onStopReplay, onCopy, onTruncateRequest,
}: MessageMenuProps) {
  const messages = useContext(TranscriptMessages);
  const isAssistant = message.role === 'assistant';
  const [previous, last] = messages.filter(row => !row.systemError).slice(-2);
  const canRegenerate = last?.id === message.id && previous?.role === 'user';
  const isThisReplaying = replay?.messageId === message.id;
  const unpersistedTitle = !message.dbId ? '这条消息尚未写入记录，暂不可操作' : undefined;
  const rollbackTarget = resolveTruncateTarget(messages, message.id, 'rollback');
  const editTarget = isAssistant ? null : resolveTruncateTarget(messages, message.id, 'edit');
  const jaText = (message.segments?.length ? message.segments.map((s) => s.ja).join('') : message.content).trim();
  const zhText = (message.segments?.length ? message.segments.map((s) => s.zh).join('') : message.translation || '').trim();
  const openTruncate = (target: TruncateTarget | null) => {
    if (target) onTruncateRequest(target);
  };

  return (
    isAssistant ? (
      <>
        <DropdownMenu.Item className="ws2-menu-item" disabled={!message.dbId && !isThisReplaying}
          title={!message.dbId && !isThisReplaying ? unpersistedTitle : undefined}
          onSelect={() => { if (isThisReplaying) onStopReplay?.(); else onReplay?.(message); }}>
          {isThisReplaying ? (replay?.phase === 'loading' ? '取消重播' : '停止重播') : '重播'}
        </DropdownMenu.Item>
        {onRegenerate && message.dbId && canRegenerate && (
          <DropdownMenu.Item className="ws2-menu-item" onSelect={() => onRegenerate(message)}
            title={BACKUP_RESIDUE_NOTE}>重新生成</DropdownMenu.Item>
        )}
        <DropdownMenu.Item className="ws2-menu-item" disabled={!jaText} onSelect={() => onCopy(jaText, '已复制日文')}>复制日文</DropdownMenu.Item>
        <DropdownMenu.Item className="ws2-menu-item" disabled={!zhText} onSelect={() => onCopy(zhText, '已复制中文')}>复制中文</DropdownMenu.Item>
        <DropdownMenu.Separator className="ws2-menu-sep" />
        <DropdownMenu.Item className="ws2-menu-item danger" disabled={!rollbackTarget}
          title={!rollbackTarget ? unpersistedTitle : undefined}
          onSelect={() => openTruncate(rollbackTarget)}>回到这里…</DropdownMenu.Item>
      </>
    ) : (
      <>
        <DropdownMenu.Item className="ws2-menu-item" disabled={!message.content.trim()} onSelect={() => onCopy(message.content, '已复制')}>复制</DropdownMenu.Item>
        <DropdownMenu.Separator className="ws2-menu-sep" />
        <DropdownMenu.Item className="ws2-menu-item" disabled={!editTarget}
          title={unpersistedTitle}
          onSelect={() => openTruncate(editTarget)}>改这句重发…</DropdownMenu.Item>
        <DropdownMenu.Item className="ws2-menu-item danger" disabled={!rollbackTarget}
          title={!rollbackTarget ? unpersistedTitle : undefined}
          onSelect={() => openTruncate(rollbackTarget)}>回到这里…</DropdownMenu.Item>
      </>
    )
  );
}

export function TruncateConfirmDialog({
  target, busy, error, leaving = false, onExited, onConfirm, onCancel,
}: {
  target: TruncateTarget; busy: boolean; error: string | null;
  leaving?: boolean; onExited?: () => void;
  onConfirm: () => void; onCancel: () => void;
}) {
  const isEdit = target.mode === 'edit';
  const { deletedAttachments = 0, keptAttachments = [] } = target;

  return (
    <ConfirmDialog
      title={isEdit ? '修改这句并重新发送？' : '回到这一轮？'}
      confirmLabel={isEdit ? '截断并重发' : '确认回到这里'}
      danger focusCancel
      stamp={<Stamp sub={`${target.deletedTurns} 轮`}>不可撤回</Stamp>}
      leaving={leaving}
      onExited={onExited}
      busy={busy} error={error}
      onConfirm={() => { if (!busy) onConfirm(); }}
      onCancel={onCancel}
    >
      <p>
        {isEdit
          ? `将删除从这句起的 ${target.deletedTurns} 轮对话，再用修改后的内容重新发送。`
          : `将删除之后的 ${target.deletedTurns} 轮对话，只保留到这一轮为止。`}
      </p>
      <p>她会忘掉只在这 {target.deletedTurns} 轮里说过的事，相关的手记与摘要也会同步清除。</p>
      {keptAttachments.length > 0 && <p>这句带的 {keptAttachments.length} 个附件会跟着一起重发。</p>}
      {deletedAttachments > 0 && (
        <p>
          这 {target.deletedTurns} 轮中的 {deletedAttachments} 个附件文件会被永久删除（备份不含附件文件，无法从备份恢复）。
        </p>
      )}
      <p className="ws2-dialog-hint">你置顶、手动确认或手动修改过的记忆会保留。此操作无法撤销。</p>
      <p className="ws2-dialog-hint">{BACKUP_RESIDUE_NOTE}</p>
    </ConfirmDialog>
  );
}
