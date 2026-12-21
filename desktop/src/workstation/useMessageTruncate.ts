import { useCallback, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { ConversationSummary } from '../components/HistorySidebar';
import type { HistoryMessageRow, UseAmadeusWSReturn } from '../hooks/useAmadeusWS';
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
  preserveEditDraft: (editedText: string, noticeText?: string) => void;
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
    if (editedText && isUserMessageTooLong(editedText)) {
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
      if (currentTarget.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
      setError(formatTruncateError('conversation_busy', queuedTurnsCount > 0));
      return;
    }
    const closeAndReloadStale = () => {
      failedEditDraftRef.current = null;
      setTarget(null);
      if (currentTarget.mode === 'edit' && editedText) {
        preserveEditDraft(editedText);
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
        if (currentTarget.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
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
      ) {
        if (hasInflightRefresh) hydrateMessageIds?.(rows, true);
        if (currentTarget.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
        setTarget(verified);
        setError(formatTruncateError('conversation_changed'));
        return;
      }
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
          if (currentTarget.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
          setError(formatTruncateError(code, queuedTurnsCount > 0));
        }
        return;
      }
      failedEditDraftRef.current = null;
      messageHistoryReadRef.current += 1;
      applyTruncate?.(verified.fromMessageId);
      setTarget(null);
      setError(null);
      scheduleConversationRefresh();

      if (currentTarget.mode === 'edit' && editedText) {
        const restoreEditDraft = () => preserveEditDraft(
          editedText,
          '已回到这句之前，但消息未能发出，改好的话已留在输入框里。',
        );
        const readyToSend = (
          !conversationBusy
          && conversationReconnectEpoch === null
          && sessionState !== 'rejected'
          && sessionState !== 'unknown'
          && !providerGone
          && !relocating
          && (!canSendChat || canSendChat(editedText))
        );
        try {
          if (readyToSend && sendChat(editedText, undefined, () => {
            if (activeConversationIdRef.current === convId) restoreEditDraft();
          })) {
            scrollTranscriptToLatest();
            lockComposerHandoff();
            return;
          }
        } catch {
        }
        restoreEditDraft();
      }
    } catch {
      if (currentTarget.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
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
