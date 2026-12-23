import { useCallback, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { ConversationSummary } from '../components/HistorySidebar';
import type { HistoryMessageRow, UseAmadeusWSReturn } from '../hooks/useAmadeusWS';
import type { AttachmentRecord } from './composer/attachmentApi';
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
  scrollTranscriptToLatest: () => void;
  preserveEditDraft: (editedText: string, noticeText?: string, attachments?: readonly AttachmentRecord[]) => void;
  canRead: (attachments: readonly AttachmentRecord[]) => boolean;
  lockComposerHandoff: () => void;
}

export interface MessageTruncateController {
  target: TruncateTarget | null;
  busy: boolean;
  error: string | null;
  request: (target: TruncateTarget) => void;
  confirm: (editedText?: string) => Promise<void>;
  cancel: () => void;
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
  scrollTranscriptToLatest,
  preserveEditDraft,
  canRead,
  lockComposerHandoff,
}: UseMessageTruncateParams): MessageTruncateController {
  const [target, setTarget] = useState<TruncateTarget | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const failedEditDraftRef = useRef<string | null>(null);

  const request = useCallback((nextTarget: TruncateTarget) => {
    setError(null);
    setTarget(nextTarget);
  }, []);

  const cancel = useCallback(() => {
    if (busy) return;
    const failedEdit = failedEditDraftRef.current;
    failedEditDraftRef.current = null;
    setTarget(null);
    setError(null);
    if (failedEdit) preserveEditDraft(failedEdit);
  }, [busy, preserveEditDraft]);

  const confirm = async (editedText?: string) => {
    const currentTarget = target;
    const convId = activeConversationIdRef.current;
    if (!currentTarget || !convId || busy || relocating) return;
    const edited = currentTarget.mode === 'edit' ? editedText ?? '' : null;
    if (edited && isUserMessageTooLong(edited)) {
      setError(`消息太长了，请分几次发（上限 ${MAX_USER_MESSAGE_LENGTH} 字）。`);
      return;
    }
    const entryEpoch = conversationEpochRef.current;
    const wl = latestWorldlineRef.current;
    const activeReplyBusy = (
      turnActive
      || isSynthesizing
      || activeConversationRunning
      || queuedTurnsCount > 0
    );
    if (activeReplyBusy) {
      if (edited !== null) failedEditDraftRef.current = edited;
      setError(formatTruncateError('conversation_busy', queuedTurnsCount > 0));
      return;
    }
    const closeAndReloadStale = () => {
      failedEditDraftRef.current = null;
      setTarget(null);
      if (edited !== null) {
        preserveEditDraft(edited);
        pushMessageNotice({ text: '对话内容刚刚有更新，改好的话已留在输入框里，请重新选择消息后再确认。', kind: 'info' });
      } else {
        pushMessageNotice({ text: '对话内容刚刚有更新，请重新选择消息后再确认。', kind: 'info' });
      }
      const currentConv = conversations.find((row) => row.id === convId);
      if (currentConv) void selectConversation(currentConv, true);
    };
    setBusy(true);
    setError(null);
    try {
      const inflight = messageIdRefreshRef.current;
      const hasInflightRefresh = Boolean(inflight && inflight.convId === convId && inflight.epoch === entryEpoch);
      const rows = hasInflightRefresh ? await inflight!.promise : await fetchMessageIds(convId, true);
      if (
        activeConversationIdRef.current !== convId
        || conversationEpochRef.current !== entryEpoch
        || latestWorldlineRef.current !== wl
      ) return;
      if (!rows) {
        if (edited !== null) failedEditDraftRef.current = edited;
        setError('回退对话时连接失败，请稍后再试。');
        return;
      }
      const verified = resolveTruncateFromHistory(rows, currentTarget);
      if (!verified) {
        closeAndReloadStale();
        return;
      }
      if (
        verified.deletedTurns !== currentTarget.deletedTurns
        || verified.fromMessageId !== currentTarget.fromMessageId
        || (verified.deletedAttachments ?? 0) !== (currentTarget.deletedAttachments ?? 0)
        || String(verified.keptAttachments ?? []) !== String(currentTarget.keptAttachments ?? [])
      ) {
        if (hasInflightRefresh) hydrateMessageIds?.(rows, true);
        if (edited !== null) failedEditDraftRef.current = edited;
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
        if (code === 'conversation_changed') {
          closeAndReloadStale();
        } else {
          if (edited !== null) failedEditDraftRef.current = edited;
          setError(formatTruncateError(code, queuedTurnsCount > 0));
        }
        return;
      }
      const attachments: AttachmentRecord[] = kept.length
        ? (await response.json().catch(() => null))?.attachments ?? []
        : [];
      failedEditDraftRef.current = null;
      messageHistoryReadRef.current += 1;
      applyTruncate?.(verified.fromMessageId);
      setTarget(null);
      setError(null);
      scheduleConversationRefresh();

      if (edited !== null) {
        const allHere = attachments.length === kept.length;
        const restoreEditDraft = () => preserveEditDraft(
          edited,
          allHere
            ? '已回到这句之前，但消息未能发出，改好的话已留在输入框里。'
            : '已回到这句之前，但附件没有带过来。改好的话已留在输入框里，请重新添加附件再发。',
          attachments,
        );
        const attachmentIds = attachments.map((item) => item.id);
        const readyToSend = (
          !conversationBusy
          && conversationReconnectEpoch === null
          && sessionState !== 'rejected'
          && sessionState !== 'unknown'
          && !providerGone
          && !relocating
          && allHere
          && canRead(attachments)
          && (!canSendChat || canSendChat(edited, attachmentIds))
        );
        try {
          if (readyToSend && sendChat(edited, undefined, () => {
            if (activeConversationIdRef.current === convId) restoreEditDraft();
          }, ...(attachments.length ? [{ attachmentIds, attachments }] : []))) {
            scrollTranscriptToLatest();
            lockComposerHandoff();
            return;
          }
        } catch {
        }
        restoreEditDraft();
      }
    } catch {
      if (edited !== null) failedEditDraftRef.current = edited;
      setError('回退对话时连接失败，请稍后再试。');
    } finally {
      setBusy(false);
    }
  };

  return {
    target,
    busy,
    error,
    request,
    confirm,
    cancel,
  };
}
