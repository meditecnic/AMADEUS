import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { animate } from 'motion/react';
import { useScrollPinning } from '../hooks/useScrollPinning';
import type { Message, WSStatus } from '../hooks/useAmadeusWS';
import { cutBeforeAWord, hasReply } from '../hooks/amadeusWS/transcript';
import type { MemoryOpenRequest } from '../memory-space/ChatMarks';
import { ACT_WORDS, actOf, knownAct } from './ActGlyph';
import { sentenceArrivals, useArrivalMemory } from './arrivalMemory';
import { SelectionCopyMenu } from './menus';
import type { KeepState } from './keptVoices';
import { accessWords } from './providerCatalog';
import { TranscriptMessages, copyText, type ReplayStatus, type TruncateTarget } from './MessageMenu';
import { wsTransition } from './motionTokens';
import { NoReplyLine, type EndingActions } from './ReplyEndNote';
import type { Sheet, TextSheet, TurnExtras } from './stage2/types';
import { EmptyNote, ErrorLine, KurisuLine, QueuedTurnNotice, UserLine } from './WorkstationTranscript';

const NO_SHEETS: Sheet[] = [];

/** The same function for as long as the pane lives, always doing what the latest one does: lines take it without being drawn again. */
function useSteady<Args extends unknown[]>(action: (...args: Args) => void): (...args: Args) => void {
  const latest = useRef(action);
  useLayoutEffect(() => { latest.current = action; });
  return useCallback((...args: Args) => latest.current(...args), []);
}

/** Q14: map known tool ids to Title Case labels; never render raw unknown tool names. */
function activityOperationLabel(activeTool: string | null | undefined): string | null {
  const act = knownAct(activeTool);
  return act ? ACT_WORDS[act].zh : null;
}

export function filterVisibleMessages(
  presentationMessages: readonly Message[],
  {
    needsApiKey,
    activeProviderId,
    credentialConfigured,
    sessionState,
  }: {
    needsApiKey: boolean;
    activeProviderId: string;
    credentialConfigured: boolean;
    sessionState: 'unknown' | 'ready' | 'rejected' | undefined;
  },
): Message[] {
  const shown = presentationMessages.filter((message) => !cutBeforeAWord(message));
  return needsApiKey
    ? shown.filter((message) => !message.systemError || message.conversationEntryError || !/(API\s*Key|未认证|缺失\s*API)/i.test(message.content))
    : shown.filter((message) => {
      if (!message.systemError || message.conversationEntryError) return true;
      const missing = /缺失\s*(\S+)\s*API\s*Key/i.exec(message.content);
      if (missing) return missing[1] === activeProviderId && (!credentialConfigured || sessionState === 'rejected');
      if (/未认证.*请打开设置.*API\s*Key/i.test(message.content)) {
        return !credentialConfigured || sessionState === 'rejected';
      }
      return true;
    });
}

export interface TranscriptPaneHandle {
  viewportElement: () => HTMLDivElement | null;
  scrollToLatest: (options?: { smooth?: boolean }) => void;
  cancelPendingScroll: () => void;
  jumpToSheet: (sheetId: string) => void;
  /** Brings a stored line to the middle, by its id in the store. */
  jumpToMessage: (dbId: number) => void;
  setSendOrigin: (origin: { x: number; y: number } | null) => void;
  setSentNow: (sentNow: { content: string; extras: TurnExtras } | null) => void;
  markLocalSend: (id: string) => void;
  remapLocalSendScope: (nextScope: string) => void;
  clearLocalSend: () => void;
}

export interface TranscriptPaneProps {
  worldline: 'steins_gate' | 'beta';
  sessionId: string;
  activeConversationId: string | null;
  presentationScope: string;
  presentationMessages: readonly Message[];
  visibleMessages: readonly Message[];
  messages: readonly Message[];
  pinnedSheetId: string | undefined;
  canPinSheet: boolean;
  onPinSheet: (sheet: TextSheet, from: HTMLElement) => void;
  status: WSStatus;
  sessionState: 'unknown' | 'ready' | 'rejected' | undefined;
  isThinking: boolean;
  isSynthesizing: boolean;
  activeTool: string | null | undefined;
  activeQuery: string | null | undefined;
  activeNotice: string | null | undefined;
  reducedMotion: boolean;
  paused: boolean;
  relocating: boolean;
  userHudLabel: string;
  lastAssistantId: string | undefined;
  replayStatus: ReplayStatus | null;
  isPlaying: boolean;
  speakingId: number | null;
  speakingSource?: import('./useWorkstationPlayback').SpeakingSource | null;
  onRegenerate?: (message: Message) => void;
  /** Asks her to go on from where a reply broke off; absent while nothing can be sent. */
  onContinue?: () => void;
  keepOf: (message: Message) => KeepState;
  voiceOn: boolean;
  onKeep: (message: Message) => void;
  onReplay: (message: Message) => void;
  onStopReplay: () => void;
  onStopVoice: () => void;
  onTruncateRequest: (target: TruncateTarget) => void;
  /** The line of yours that is on the composer to be changed. */
  editingId: number | null;
  onOpenMemory: (request: MemoryOpenRequest) => void;
  pushMessageNotice: (notice: { text: string; kind: 'info' | 'error' }) => void;
  queuedTurns: readonly string[];
  lineLeaving: boolean;
  queuedTexts: Readonly<Record<string, string>> | undefined;
  onWithdrawTurn: (taskId: string, text: string | undefined) => void;
  regenerating?: boolean;
  showRunningNotice: boolean;
  showSetupStatus: boolean;
  sessionUsable: boolean;
  sessionConnecting: boolean;
  reconnecting: boolean;
  linkLost: boolean;
  reconnectStopped: boolean;
  reconnectStopMessage: string | null;
  retryCount: string;
  retryMax: number;
  needsApiKey: boolean;
  activeProviderId: string;
  activeProviderLabel: string;
  onOpenConnections: (target: 'key' | 'list') => void;
  onReconnect: () => void;
}

export const TranscriptPane = forwardRef<TranscriptPaneHandle, TranscriptPaneProps>(function TranscriptPane(
  {
    worldline,
    sessionId,
    activeConversationId,
    presentationScope,
    presentationMessages,
    visibleMessages,
    messages,
    pinnedSheetId,
    canPinSheet,
    onPinSheet,
    status,
    sessionState,
    isThinking,
    isSynthesizing,
    activeTool,
    activeQuery,
    activeNotice,
    reducedMotion,
    paused,
    relocating,
    userHudLabel,
    lastAssistantId,
    replayStatus,
    isPlaying,
    speakingId,
    speakingSource,
    keepOf,
    voiceOn,
    onKeep,
    onRegenerate,
    onContinue,
    onReplay,
    onStopReplay,
    onStopVoice,
    onTruncateRequest,
    editingId,
    onOpenMemory,
    pushMessageNotice,
    queuedTurns,
    lineLeaving,
    queuedTexts,
    onWithdrawTurn,
    regenerating,
    showRunningNotice,
    showSetupStatus,
    sessionUsable,
    sessionConnecting,
    reconnecting,
    linkLost,
    reconnectStopped,
    reconnectStopMessage,
    retryCount,
    retryMax,
    needsApiKey,
    activeProviderId,
    activeProviderLabel,
    onOpenConnections,
    onReconnect,
  },
  ref,
) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const messagesRef = useRef(messages);
  useLayoutEffect(() => { messagesRef.current = messages; });
  const scopeRef = useRef(presentationScope);
  scopeRef.current = presentationScope;

  const [localSend, setLocalSend] = useState<{ id: string; scope: string } | null>(null);
  const sendOriginRef = useRef<{ x: number; y: number } | null>(null);
  const sentNowRef = useRef<{ content: string; extras: TurnExtras } | null>(null);

  const transcriptScroll = useScrollPinning({
    viewportRef,
    scope: presentationScope,
    content: presentationMessages,
    messageCount: visibleMessages.length,
    activity: `${isThinking}:${isSynthesizing}`,
    reducedMotion,
    paused,
  });
  const { showJumpToLatest, scrollToLatest, cancelPending, onUserIntent } = transcriptScroll;

  const arrival = useArrivalMemory(presentationScope);

  const localSendId = localSend?.id;
  useLayoutEffect(() => {
    const origin = sendOriginRef.current;
    if (!origin || !localSendId) return;
    sendOriginRef.current = null;
    if (reducedMotion) return;
    const text = viewportRef.current
      ?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(localSendId)}"] .ws2-user-text`);
    if (!text) return;
    const range = document.createRange();
    range.selectNodeContents(text);
    const box = range.getClientRects()[0] ?? text.getBoundingClientRect();
    const dx = origin.x - box.left;
    const dy = origin.y - box.top;
    if (Math.abs(dx) + Math.abs(dy) < 2) return;
    const rise = animate(text, { x: [dx, 0], y: [dy, 0], opacity: [0.35, 1] }, wsTransition(worldline, 'panel'));
    return () => rise.complete();
  }, [localSendId, worldline, reducedMotion]);

  useEffect(() => {
    if (status !== 'READY' || sessionState === 'rejected'
      || (!isThinking && !isSynthesizing && !messages.some((message) => message.streaming))) {
      setLocalSend(null);
    }
  }, [status, sessionState, messages, isThinking, isSynthesizing]);

  useLayoutEffect(() => {
    setLocalSend((current) => (current?.scope === presentationScope ? current : null));
  }, [presentationScope]);

  const jumpToSheet = useCallback((sheetId: string) => {
    const slip = document.querySelector<HTMLElement>(`.ws2-transcript [data-sheet-id="${CSS.escape(sheetId)}"]`);
    if (!slip) return;
    cancelPending();
    onUserIntent();
    slip.scrollIntoView({ block: 'center', behavior: reducedMotion ? 'auto' : 'smooth' });
    slip.querySelector<HTMLElement>('h3')?.focus({ preventScroll: true });
  }, [cancelPending, onUserIntent, reducedMotion]);

  const jumpToMessage = useCallback((dbId: number) => {
    const message = messagesRef.current.find((item) => item.dbId === dbId);
    const line = message && viewportRef.current?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(message.id)}"]`);
    if (!line) return;
    cancelPending();
    onUserIntent();
    line.scrollIntoView({ block: 'center' });
  }, [cancelPending, onUserIntent]);

  useImperativeHandle(ref, () => ({
    viewportElement: () => viewportRef.current,
    scrollToLatest,
    cancelPendingScroll: cancelPending,
    jumpToSheet,
    jumpToMessage,
    setSendOrigin: (origin) => { sendOriginRef.current = origin; },
    setSentNow: (sentNow) => { sentNowRef.current = sentNow; },
    markLocalSend: (id) => setLocalSend({ id, scope: scopeRef.current }),
    remapLocalSendScope: (nextScope) => {
      setLocalSend((current) => (current?.scope === scopeRef.current ? { ...current, scope: nextScope } : current));
    },
    clearLocalSend: () => setLocalSend(null),
  }), [cancelPending, jumpToMessage, jumpToSheet, scrollToLatest]);

  const handleJumpToLatest = useCallback(() => {
    scrollToLatest({ smooth: true });
  }, [scrollToLatest]);

  const tailMessage = visibleMessages[visibleMessages.length - 1];
  const tailSignature = tailMessage ? `${visibleMessages.length}:${tailMessage.id}:${tailMessage.content.length}` : '';
  const [freshBelow, setFreshBelow] = useState(false);
  const seenTail = useRef({ scope: presentationScope, tail: tailSignature });
  useEffect(() => {
    if (!showJumpToLatest || seenTail.current.scope !== presentationScope) {
      seenTail.current = { scope: presentationScope, tail: tailSignature };
      setFreshBelow(false);
    } else if (tailSignature !== seenTail.current.tail) {
      setFreshBelow(true);
    }
  }, [showJumpToLatest, presentationScope, tailSignature]);

  const handleCopyMessage = useCallback((text: string, label: string) => {
    void copyText(text).then((ok) => {
      pushMessageNotice(ok ? { text: label, kind: 'info' } : { text: '复制失败，请手动选中复制。', kind: 'error' });
    });
  }, [pushMessageNotice]);

  const steady = {
    regenerate: useSteady((message: Message) => onRegenerate?.(message)),
    goOn: useSteady(() => onContinue?.()),
    openConnections: useSteady(onOpenConnections),
    keep: useSteady(onKeep),
    replay: useSteady(onReplay),
    stopReplay: useSteady(onStopReplay),
    stopVoice: useSteady(onStopVoice),
    truncate: useSteady(onTruncateRequest),
    openMemory: useSteady(onOpenMemory),
    pin: useSteady(onPinSheet),
  };
  const copyLine = useSteady(handleCopyMessage);
  const canContinue = Boolean(onContinue);
  const canRetry = Boolean(onRegenerate);
  const endingActions = useMemo<EndingActions>(() => ({
    ...(canContinue ? { onContinue: steady.goOn } : {}),
    ...(canRetry ? { onRetry: steady.regenerate } : {}),
    onOpenConnections: steady.openConnections,
  }), [canContinue, canRetry, steady.goOn, steady.regenerate, steady.openConnections]);
  const thumbnailScope = useMemo(
    () => (activeConversationId ? { conversationId: activeConversationId, sessionId, worldline } : undefined),
    [activeConversationId, sessionId, worldline],
  );

  const lastUserLineId = visibleMessages.reduce<string | null>(
    (found, msg) => (msg.role === 'user' && !msg.systemError ? msg.id : found),
    null,
  );
  const lastLineId = [...visibleMessages].reverse().find((msg) => !msg.systemError)?.id;
  const extrasOf = (msg: Message): TurnExtras | undefined => {
    if (msg.attachments?.length) return { attachments: msg.attachments };
    const now = sentNowRef.current;
    return now && msg.id === lastUserLineId && msg.content === now.content ? now.extras : undefined;
  };

  const operationLabel = activityOperationLabel(activeTool) ?? (isThinking ? '思考中' : null);
  const activityBusy = Boolean(operationLabel || activeNotice);

  const emptyStateKind = showSetupStatus ? 'setup' : sessionConnecting || reconnecting ? 'connecting' : status.toLowerCase();
  const speakingLine = speakingSource
    ? messages.find((m) => m.role === 'assistant' && m.turnId === speakingSource.turnId
      && speakingSource.conversationId === activeConversationId)
    : messages.find((m) => m.id === lastAssistantId);
  const waysOut = !sessionUsable && !sessionConnecting && !reconnecting && !showSetupStatus
    ? { onReconnect, onOpenConnections: steady.openConnections } : undefined;
  const emptyStateMessage = reconnectStopMessage
    ? `> ${reconnectStopMessage}`
    : showSetupStatus
      ? `> 「${activeProviderLabel}」${accessWords(activeProviderId).missing}，${accessWords(activeProviderId).act}后即可连接。`
      : sessionState === 'rejected'
        ? '> 会话未被接受，请检查连接与模型。'
        : reconnecting
          ? `> 连接中断，正在自动重连（${retryCount}）。`
          : linkLost
            ? `> 自动重连 ${retryMax} 次都没有接通，请重新打开 AMADEUS。`
            : sessionConnecting
              ? '> 正在建立与 Amadeus 核心的连接，请稍候...'
              : status === 'CLOSED'
                ? '> 会话连接已关闭，系统将尝试重新连接。'
                : status === 'ERROR'
                  ? '> 暂时无法连接，请重新打开 AMADEUS。'
                  : '> Amadeus 系统连接已建立。等待用户输入...';

  return (
    <div className="ws2-transcript-wrap">
      <SelectionCopyMenu>
        <div
          ref={viewportRef}
          className="terminal-chat-viewport ws2-transcript"
          data-testid="transcript-viewport"
          onScroll={transcriptScroll.onScroll}
          onWheel={transcriptScroll.onUserIntent}
          onTouchStart={transcriptScroll.onUserIntent}
          onPointerDown={transcriptScroll.onUserIntent}
          onKeyDown={transcriptScroll.onKeyDown}
        >
          {visibleMessages.length === 0 && queuedTurns.length === 0 ? (
            <EmptyNote
              worldline={worldline}
              kind={emptyStateKind}
              setupPending={showSetupStatus}
              usable={sessionUsable}
              connecting={sessionConnecting || reconnecting}
              needsApiKey={needsApiKey}
              access={accessWords(activeProviderId).act}
              message={emptyStateMessage}
              canReconnect={reconnectStopped || linkLost}
              onOpenConnections={onOpenConnections}
              onReconnect={onReconnect}
            />
          ) : (
            <TranscriptMessages.Provider value={visibleMessages}>
              <div className="ws2-lines">
                {(() => {
                  let kurisuIndex = 0;
                  return visibleMessages.map((msg) => (
                    msg.systemError ? (
                      <ErrorLine key={msg.id} message={msg} waysOut={msg === visibleMessages[visibleMessages.length - 1] ? waysOut : undefined} />
                    ) : msg.ending && !hasReply(msg) ? (
                      <NoReplyLine
                        key={msg.id}
                        message={msg}
                        ending={msg.ending}
                        actions={msg.id === lastLineId ? endingActions : undefined}
                      />
                    ) : msg.role === 'user' ? (
                      <UserLine
                        key={msg.id}
                        message={msg}
                        replay={replayStatus}
                        disabled={relocating}
                        speaker={userHudLabel}
                        editing={editingId !== null && msg.dbId === editingId}
                        extras={extrasOf(msg)}
                        thumbnailScope={thumbnailScope}
                        onCopy={copyLine}
                        onTruncateRequest={steady.truncate}
                        onOpenMemory={steady.openMemory}
                      />
                    ) : (
                      <KurisuLine
                        key={msg.id}
                        lineNumber={String(++kurisuIndex).padStart(2, '0')}
                        message={msg}
                        replay={replayStatus}
                        disabled={relocating}
                        worldline={worldline}
                        arriving={arrival.arriving(`m:${msg.id}`, Boolean(msg.streaming))}
                        sentences={sentenceArrivals(arrival, msg.id, msg.segments, Boolean(msg.streaming))}
                        speakingId={isPlaying && replayStatus?.phase !== 'playing' && msg.id === speakingLine?.id && msg.segments?.length ? speakingId : null}
                        speakingJa={isPlaying && msg.id === speakingLine?.id && !msg.segments?.length ? speakingSource?.ja : undefined}
                        sheets={msg.sheets ?? NO_SHEETS}
                        pinnedSheetId={pinnedSheetId}
                        canPin={canPinSheet}
                        act={msg.streaming && isThinking && operationLabel ? actOf(activeTool, isThinking) ?? 'thinking' : null}
                        actDetail={msg.streaming ? activeQuery : null}
                        activityBusy={Boolean(msg.streaming && activityBusy)}
                        canStopVoice={(msg.id === lastAssistantId && !showRunningNotice && isSynthesizing)
                          || (msg.id === speakingLine?.id && isPlaying && !replayStatus)}
                        endingActions={msg.ending && msg.id === lastLineId ? endingActions : undefined}
                        onPin={steady.pin}
                        onRegenerate={onRegenerate ? steady.regenerate : undefined}
                        keep={keepOf(msg)}
                        voiceOn={voiceOn}
                        onKeep={steady.keep}
                        onReplay={steady.replay}
                        onStopReplay={steady.stopReplay}
                        onStopVoice={steady.stopVoice}
                        onCopy={copyLine}
                        onTruncateRequest={steady.truncate}
                        onOpenMemory={steady.openMemory}
                      />
                    )
                  ));
                })()}
              </div>
            </TranscriptMessages.Provider>
          )}
          {queuedTurns.map((taskId) => {
            const text = queuedTexts?.[taskId];
            return (
              <QueuedTurnNotice
                key={taskId}
                taskId={taskId}
                text={text}
                onWithdraw={() => onWithdrawTurn(taskId, text)}
              />
            );
          })}
          {lineLeaving && (
            <div className="ws2-replay-bar ws2-turn-notice"><span role="status">正在发送…</span></div>
          )}
          {(regenerating || showRunningNotice) && (
            <div className="ws2-replay-bar ws2-turn-notice">
              <span role="status">{regenerating ? '正在重新生成…' : '她还在回复。'}</span>
            </div>
          )}
        </div>
      </SelectionCopyMenu>
      {showJumpToLatest && (
        <button
          type="button"
          className={`ws2-to-latest${freshBelow ? ' is-fresh' : ''}`}
          data-testid="jump-to-latest"
          aria-label="跳到最新"
          aria-description={freshBelow ? '下面有新消息' : undefined}
          onClick={handleJumpToLatest}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              handleJumpToLatest();
            }
          }}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path className="lozenge" d="M12 1.5 22.5 12 12 22.5 1.5 12Z" />
            <path className="arrow" d="M12 7.2v8.6M8.6 12.6 12 16l3.4-3.4" />
          </svg>
        </button>
      )}
    </div>
  );
});
