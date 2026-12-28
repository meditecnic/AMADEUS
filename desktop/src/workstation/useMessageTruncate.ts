import { useCallback, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { ConversationSummary } from '../components/HistorySidebar';
import type { HistoryMessageRow, UseAmadeusWSReturn } from '../hooks/useAmadeusWS';
import type { AttachmentRecord } from './composer/attachmentApi';
import { storedItem, toSentAttachment, type TrayItem } from './composer/tray';
import {
  formatTruncateError,
  resolveTruncateFromHistory,
  type TruncateTarget,
} from './MessageMenu';

// Keep in sync with backend chat_ws.MAX_USER_MESSAGE_LENGTH.
export const MAX_USER_MESSAGE_LENGTH = 8000;

export function isUserMessageTooLong(content: string): boolean {
  return Array.from(content.trim()).length > MAX_USER_MESSAGE_LENGTH;
}

export interface UseMessageTruncateParams {
  sessionId: string;
  relocating: boolean;
  sessionState: 'unknown' | 'ready' | 'rejected' | undefined;
  providerGone: boolean;
  turnActive: boolean;
  isSynthesizing: boolean;
  activeConversationRunning: boolean;
  queuedTurnsCount: number;
  latestWorldlineRef: MutableRefObject<'steins_gate' | 'beta'>;
  activeConversationIdRef: MutableRefObject<string | null>;
  conversationEpochRef: MutableRefObject<number>;
  conversations: ConversationSummary[];
  conversationBusy: boolean;
  conversationReconnectEpoch: number | null;
  messageIdRefreshRef: MutableRefObject<{ convId: string; epoch: number; promise: Promise<HistoryMessageRow[] | null> } | null>;
  messageHistoryReadRef: MutableRefObject<number>;
  fetchMessageIds: (conversationId: string, reconcileHistory?: boolean) => Promise<HistoryMessageRow[] | null>;
  selectConversation: (conversation: ConversationSummary, force?: boolean) => Promise<boolean>;
  scheduleConversationRefresh: () => void;
  flagIfRelocating: (response: Response) => Promise<void>;
  pushMessageNotice: (notice: { text: string; kind: 'info' | 'error' }) => void;
  stopAllPlayback: () => void;
  isPlaying: boolean;
  stopVoice: () => void;
  hydrateMessageIds?: UseAmadeusWSReturn['hydrateMessageIds'];
  applyTruncate?: UseAmadeusWSReturn['applyTruncate'];
  canSendChat?: UseAmadeusWSReturn['canSendChat'];
  sendChat: UseAmadeusWSReturn['sendChat'];
  /** Puts a sent line on the composer to be changed, on a page of its own beside the conversation's unsent draft. */
  openEdit: (page: string, target: TruncateTarget) => void;
  /** Takes it off again. `sent`: its files went out, so the server keeps them. */
  closeEdit: (page: string, messageId: number, sent: boolean) => void;
  restoreDraft: (page: string, text: string, items: readonly TrayItem[], notice: string) => void;
  canRead: (attachments: readonly AttachmentRecord[]) => boolean;
  /** The changed line went out. */
  onEditSent: () => void;
}

/** A sent line as changed on the composer. */
export interface LineEdit {
  text: string;
  /** What is on the tray: the line's own files (`sent`) and those added since. */
  items: readonly TrayItem[];
  voicePreviewId: string | null;
}

export interface MessageTruncateController {
  target: TruncateTarget | null;
  busy: boolean;
  error: string | null;
  /** The line of the open conversation that is on the composer to be changed. */
  editing: TruncateTarget | null;
  /** Going back to a turn asks first; changing a line of yours puts it on the composer. */
  request: (target: TruncateTarget) => void;
  confirm: () => Promise<void>;
  cancel: () => void;
  /** Sends the changed line. Only its own turn goes: at once. Later turns go with it: asks first. */
  submitEdit: (edit: LineEdit) => Promise<void>;
  cancelEdit: () => void;
  /** The conversation is gone, and so is what was being changed in it. */
  forgetPage: (page: string) => void;
}

export function useMessageTruncate({
  sessionId,
  relocating,
  sessionState,
  providerGone,
  turnActive,
  isSynthesizing,
  activeConversationRunning,
  queuedTurnsCount,
  latestWorldlineRef,
  activeConversationIdRef,
  conversationEpochRef,
  conversations,
  conversationBusy,
  conversationReconnectEpoch,
  messageIdRefreshRef,
  messageHistoryReadRef,
  fetchMessageIds,
  selectConversation,
  scheduleConversationRefresh,
  flagIfRelocating,
  pushMessageNotice,
  stopAllPlayback,
  isPlaying,
  stopVoice,
  hydrateMessageIds,
  applyTruncate,
  canSendChat,
  sendChat,
  openEdit,
  closeEdit,
  restoreDraft,
  canRead,
  onEditSent,
}: UseMessageTruncateParams): MessageTruncateController {
  const [target, setTarget] = useState<TruncateTarget | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [edits, setEdits] = useState<Readonly<Record<string, TruncateTarget>>>({});
  const askedEditRef = useRef<LineEdit | null>(null);
  const pageKey = () => `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
  const editing = edits[pageKey()] ?? null;

  const endEdit = (page: string, sent: boolean) => {
    const ending = edits[page];
    if (!ending?.message.dbId) return;
    closeEdit(page, ending.message.dbId, sent);
    setEdits(({ [page]: _, ...rest }) => rest);
  };

  const request = (nextTarget: TruncateTarget) => {
    setError(null);
    if (nextTarget.mode === 'rollback') {
      setTarget(nextTarget);
      return;
    }
    const page = pageKey();
    endEdit(page, false);
    openEdit(page, nextTarget);
    setEdits((current) => ({ ...current, [page]: nextTarget }));
  };

  const cancel = useCallback(() => {
    if (busy) return;
    askedEditRef.current = null;
    setTarget(null);
    setError(null);
  }, [busy]);

  /** Runs one step against the open conversation; its failure is said in the dialog when one is open. */
  const run = async (currentTarget: TruncateTarget, edit: LineEdit | null, asked: boolean) => {
    const convId = activeConversationIdRef.current;
    if (!convId || busy || relocating) return;
    const fail = (text: string) => {
      if (asked) setError(text);
      else pushMessageNotice({ text, kind: 'error' });
    };
    if (edit && isUserMessageTooLong(edit.text)) {
      fail(`消息太长了，请分几次发（上限 ${MAX_USER_MESSAGE_LENGTH} 字）。`);
      return;
    }
    const page = pageKey();
    const entryEpoch = conversationEpochRef.current;
    const wl = latestWorldlineRef.current;
    const activeReplyBusy = (
      turnActive
      || isSynthesizing
      || activeConversationRunning
      || queuedTurnsCount > 0
    );
    if (activeReplyBusy) {
      fail(formatTruncateError('conversation_busy', queuedTurnsCount > 0));
      return;
    }
    const added = edit?.items.filter((item) => !item.sent) ?? [];
    const closeAndReloadStale = () => {
      setTarget(null);
      if (edit) {
        endEdit(page, true);
        restoreDraft(page, edit.text, added, '对话内容刚刚有更新，改好的话已留在输入框里，请重新选择消息后再确认。');
      } else {
        pushMessageNotice({ text: '对话内容刚刚有更新，请重新选择消息后再确认。', kind: 'info' });
      }
      const currentConv = conversations.find((row) => row.id === convId);
      if (currentConv) void selectConversation(currentConv, true);
    };
    setBusy(true);
    setError(null);
    try {
      let hasInflightRefresh: boolean;
      let rows: HistoryMessageRow[] | null;
      let readId: number;
      do {
        const inflight = messageIdRefreshRef.current;
        hasInflightRefresh = Boolean(inflight && inflight.convId === convId && inflight.epoch === entryEpoch);
        const reading = hasInflightRefresh ? inflight!.promise : fetchMessageIds(convId, true);
        readId = messageHistoryReadRef.current;
        rows = await reading;
        // No rows because a newer read took its place, as when the reply just stopped has been stored: that one counts.
      } while (!rows && readId !== messageHistoryReadRef.current);
      if (
        activeConversationIdRef.current !== convId
        || conversationEpochRef.current !== entryEpoch
        || latestWorldlineRef.current !== wl
      ) return;
      if (!rows) {
        fail('回退对话时连接失败，请稍后再试。');
        return;
      }
      const verified = resolveTruncateFromHistory(rows, currentTarget);
      if (!verified) {
        closeAndReloadStale();
        return;
      }
      if (edit && !asked && verified.deletedTurns > 1) {
        askedEditRef.current = edit;
        setTarget(verified);
        return;
      }
      if (asked && (
        verified.deletedTurns !== currentTarget.deletedTurns
        || verified.fromMessageId !== currentTarget.fromMessageId
        || (verified.deletedAttachments ?? 0) !== (currentTarget.deletedAttachments ?? 0)
        || String(verified.keptAttachments ?? []) !== String(currentTarget.keptAttachments ?? [])
      )) {
        if (hasInflightRefresh) hydrateMessageIds?.(rows, true);
        setTarget(verified);
        setError(formatTruncateError('conversation_changed'));
        return;
      }
      const kept = verified.keptAttachments ?? [];
      stopAllPlayback();
      if (isPlaying) stopVoice();

      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(convId)}/truncate?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(wl)}`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            from_message_id: verified.fromMessageId,
            expected_last_message_id: verified.expectedLastMessageId,
            ...(kept.length ? { keep_attachments: kept } : {}),
          }),
        },
      );
      if (!response.ok) {
        await flagIfRelocating(response);
        const body = await response.json().catch(() => null);
        const code = body?.detail?.code as string | undefined;
        if (code === 'conversation_changed') closeAndReloadStale();
        else fail(formatTruncateError(code, queuedTurnsCount > 0));
        return;
      }
      const copies: AttachmentRecord[] = kept.length
        ? (await response.json().catch(() => null))?.attachments ?? []
        : [];
      askedEditRef.current = null;
      messageHistoryReadRef.current += 1;
      applyTruncate?.(verified.fromMessageId);
      setTarget(null);
      setError(null);
      scheduleConversationRefresh();
      const lineOnComposer = edits[page]?.message.dbId;
      if (lineOnComposer && lineOnComposer >= verified.fromMessageId) endEdit(page, Boolean(edit));

      if (edit) {
        const allHere = copies.length === kept.length;
        const items = [...copies.map(storedItem), ...added];
        const restoreEditDraft = () => restoreDraft(
          page,
          edit.text,
          items,
          allHere
            ? '已回到这句之前，但消息未能发出，改好的话已留在输入框里。'
            : '已回到这句之前，但附件没有带过来。改好的话已留在输入框里，请重新添加附件再发。',
        );
        const attachments = items.map(toSentAttachment);
        const attachmentIds = attachments.flatMap((item) => (item.id ? [item.id] : []));
        const readyToSend = (
          !conversationBusy
          && conversationReconnectEpoch === null
          && sessionState !== 'rejected'
          && sessionState !== 'unknown'
          && !providerGone
          && !relocating
          && allHere
          && canRead(copies)
          && (!canSendChat || canSendChat(edit.text, attachmentIds))
        );
        const options = {
          ...(attachments.length ? { attachmentIds, attachments } : {}),
          ...(edit.voicePreviewId ? { voicePreviewId: edit.voicePreviewId } : {}),
        };
        try {
          if (readyToSend && sendChat(edit.text, undefined, restoreEditDraft, ...(Object.keys(options).length ? [options] : []))) {
            onEditSent();
            return;
          }
        } catch {
        }
        restoreEditDraft();
      }
    } catch {
      fail('回退对话时连接失败，请稍后再试。');
    } finally {
      setBusy(false);
    }
  };

  return {
    target,
    busy,
    error,
    editing,
    request,
    confirm: async () => { if (target) await run(target, askedEditRef.current, true); },
    cancel,
    submitEdit: async (edit) => {
      if (!editing) return;
      const keptAttachments = edit.items.flatMap((item) => (item.sent && item.attachmentId ? [item.attachmentId] : []));
      await run({ ...editing, keptAttachments }, edit, false);
    },
    cancelEdit: () => endEdit(pageKey(), false),
    forgetPage: (page) => endEdit(page, false),
  };
}
