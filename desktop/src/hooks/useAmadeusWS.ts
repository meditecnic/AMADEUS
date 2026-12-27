import { SpeechCoordinator } from './amadeusWS/speechCoordinator';
import { followSpeech, spokenPrefix, type SpeechWindow } from './amadeusWS/speechGate';
import { apiFetch, wsUrl, wsProtocols } from '../apiBase';
import { useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo } from 'react';
import type { Sheet } from '../workstation/stage2/types';
import type {
  ChatAuth,
  ChatClientMessage,
  ChatConfigUpdate,
  ChatServerMessage,
  ReplyCut,
  ChatSessionSetRuntime,
  Worldline,
} from '../protocol.generated';
import {
  attachRecorded,
  attachReferences,
  parseMemoryRecorded,
  parseMemoryReferenced,
  type MemoryRefs,
} from '../memory-space/chatMarkers';
import {
  ALLOWED_EMOTIONS,
  resolveConversationEmotion,
  type AmadeusEmotion,
} from '../workstation/emotion';
import { failedRetryText } from '../workstation/errorCopy';
import { SEND_REJECTION_CODES, createRequestId, getOrCreateAmadeusSessionId, runtimeFields } from './amadeusWS/session';
import {
  hasReply,
  settleMessage,
  settleStreaming,
  truncatedFrom,
  withCutIn,
  withAbortNotice,
  withDrawnSheets,
  withEnding,
  withError,
  withFailedRetry,
  withHistoryIds,
  withReplyStarted,
  withSegment,
  withSubtitle,
  withTurnTranslation,
  withoutSubtitles,
  withHandover,
} from './amadeusWS/transcript';
import type {
  PendingConversationTarget,
  UseAmadeusWSParams,
  WSStatus,
  Message,
  HistoryMessageRow,
  ConversationTurnState,
  LeavingLine,
  LineElsewhere,
  LookupMiss,
  ReconnectStopReason,
  ReconnectState,
  SessionRuntime,
  SetRuntimeRequest,
  SetRuntimeResult,
  UseAmadeusWSReturn,
} from './amadeusWS/types';

export { getOrCreateAmadeusSessionId };
export type {
  LeftOut,
  PendingConversationTarget,
  UseAmadeusWSParams,
  WSStatus,
  Message,
  HistoryMessageRow,
  ConversationTurnState,
  ReconnectStopReason,
  ReconnectState,
  SessionRuntime,
  SetRuntimeRequest,
  SetRuntimeResult,
  UseAmadeusWSReturn,
} from './amadeusWS/types';

export const RECONNECT_ATTEMPTS = 5;
export const CONVERSATION_SWITCH_TIMEOUT_MS = 15_000;
// A rejected auth can leave a healthy transport open; short-lived sockets must still consume retries.
const REJECTED_SESSION_STABLE_MS = 30_000;

const userLine = ({ id, content, attachments }: LeavingLine): Message => ({
  id, role: 'user', content, ...(attachments.length ? { attachments } : {}),
});
const sendFrame = (ws: WebSocket, frame: ChatClientMessage) => ws.send(JSON.stringify(frame));

export function useAmadeusWS(params: UseAmadeusWSParams): UseAmadeusWSReturn {
  const [status, setStatus] = useState<WSStatus>('CLOSED');
  /** An open socket is not a usable session: 'unknown' after open, 'ready' only on the server's session.ready
   *  (sent after auth + lease), 'rejected' when an error frame arrives before that. */
  const [sessionState, setSessionState] = useState<'unknown' | 'ready' | 'rejected'>('unknown');
  const sessionStateRef = useRef<'unknown' | 'ready' | 'rejected'>('unknown');
  const setSessionReady = (ready: boolean) => {
    sessionStateRef.current = ready ? 'ready' : 'unknown';
    setSessionState(sessionStateRef.current);
    sendWaiting();
  };
  // Lines that wait for a connection, and, in the order they went out, the sends the server has not settled yet.
  // pendingSendRef holds the one on screen as well. Without a conversation yet, it cannot be sent again.
  const [leavingLines, setLeavingLines] = useState<LeavingLine[]>([]);
  const hideLine = useCallback((lineId: string) => {
    setLeavingLines((current) => current.filter((line) => line.id !== lineId));
  }, []);
  const waitingLinesRef = useRef<LineElsewhere[]>([]);
  const unsettledRef = useRef<Array<{ line: LineElsewhere | null; onScreen: boolean }>>([]);
  const sendWaiting = useCallback(() => {
    const ws = wsRef.current;
    if (sessionStateRef.current !== 'ready' || ws?.readyState !== WebSocket.OPEN) return;
    for (const line of waitingLinesRef.current.splice(0)) {
      sendFrame(ws, {
        type: 'chat.send', content: line.content, conversation_id: line.conversationId, worldline: line.worldline,
        attachment_ids: line.attachmentIds.length ? [...line.attachmentIds] : undefined,
        voice_preview_id: line.voicePreviewId || undefined, send_id: line.id,
      });
      unsettledRef.current.push({ line, onScreen: false });
    }
  }, []);
  /** The connection is gone before the server answered: these go out again, under the same id, on the next one. */
  const keepUnsettled = useCallback(() => {
    const cancelled = pendingSendRef.current?.cancelled ? pendingSendRef.current.id : null;
    const sends = unsettledRef.current.splice(0).filter(({ line }) => line && line.id !== cancelled);
    waitingLinesRef.current.unshift(...sends.map(({ line }) => line!));
    const back = sends.filter(({ onScreen }) => onScreen).map(({ line }) => line!);
    if (back.length) {
      setMessages((prev) => prev.filter((message) => !back.some((line) => line.id === message.id)));
      setLeavingLines((current) => [...back, ...current]);
    }
    if (back.some((line) => line.id === pendingSendRef.current?.id)) pendingSendRef.current = null;
  }, []);
  const giveBackUnsettled = useCallback(() => {
    for (const { line, onScreen } of unsettledRef.current.splice(0)) {
      if (!line || onScreen) continue;
      hideLine(line.id);
      line.onRejected(true);
    }
  }, [hideLine]);
  const sendElsewhere = useCallback((line: LineElsewhere) => {
    waitingLinesRef.current.push(line);
    sendWaiting();
  }, [sendWaiting]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [isThinking, setIsThinking] = useState(false);
  const [isTurnActive, setIsTurnActive] = useState(false);
  const [isSynthesizing, setIsSynthesizing] = useState(false);
  const [activeTool, showTool] = useState<string | null>(null);
  const [activeQuery, setActiveQuery] = useState<string | null>(null);
  const setActiveTool = useCallback((tool: string | null, query: string | null = null) => {
    showTool(tool);
    setActiveQuery(query);
  }, []);
  const [activeNotice, setActiveNotice] = useState<string | null>(null);
  const [emotion, setEmotion] = useState<AmadeusEmotion>('neutral');
  const emotionRef = useRef<AmadeusEmotion>('neutral');
  emotionRef.current = emotion;
  const messagesRef = useRef<Message[]>([]);
  messagesRef.current = messages;

  const pendingSendRef = useRef<{
    id: string;
    content: string;
    onAccepted?: () => void;
    onRejected?: () => void;
    cancelled?: true;
  } | null>(null);
  const speech = useRef<SpeechCoordinator | null>(null);
  /** The reply she is speaking, as its frames bring it, whatever conversation is on screen. */
  const speechSnapshot = useRef<Message | undefined>(undefined);
  const [speechWindow, setSpeechWindow] = useState<SpeechWindow | null>(null);
  const speechRef = useRef<{ turn_id: string; generation: number; conversation_id: string } | null>(null);
  const [pendingSpeech, setPendingSpeech] = useState<{ conversationId: string; turnId: string } | null>(null);
  const clearSpeech = useCallback(() => {
    speechRef.current = null;
    setPendingSpeech(null);
  }, []);
  const closeSpeech = useCallback((reason: string) => {
    const turn = speech.current;
    const snapshot = speechSnapshot.current;
    const cut = turn?.boundary(false);
    if (turn && cut && (reason === 'connection_closed' || reason === 'scope_changed')) {
      setMessages((previous) => previous.map((message) =>
        message.role === 'assistant' && message.turnId === turn.scope.turnId
          ? spokenPrefix(message, cut.said, snapshot) : message));
    }
    turn?.stop(reason);
    speech.current = null;
    clearSpeech();
  }, [clearSpeech]);
  const activeTurnIdRef = useRef<string>('');
  const tasksRef = useRef(new Map<string, {
    conversationId: string; worldline: string; bubbleId: string; queued: boolean; started: boolean;
    content: string; onRejected?: () => void; withdrawn?: true; locallyCancelled?: true; restored?: true;
  }>());
  const replacements = useRef(new Map<string, { turnId?: string }>());
  const [regenerating, setRegenerating] = useState<string[]>([]);
  const restoreUnsentTask = useCallback((task: {
    worldline: string; conversationId: string; content: string; onRejected?: () => void; restored?: true;
  }) => {
    if (task.restored) return;
    task.restored = true;
    if (task.onRejected) task.onRejected();
    else paramsRef.current.onUnsent?.({
      worldline: task.worldline, conversationId: task.conversationId, content: task.content,
    });
  }, []);
  const finishReplacement = (cid: string, id?: string) => {
    const pending = replacements.current.get(cid);
    if (!pending || (id && pending.turnId && id !== pending.turnId) || (id && tasksRef.current.has(id))) return false;
    replacements.current.delete(cid);
    setRegenerating([...replacements.current.keys()]);
    return true;
  };
  const watchedTaskRef = useRef('');
  /** A line that breaks into her reply is out and not settled: what arrives meanwhile waits, because whether it was
   *  still said depends on the answer. */
  const breakingInRef = useRef<{ lineId: string; turnId: string; said?: number; frames: ChatServerMessage[] } | null>(null);
  const cutTurnsRef = useRef(new Set<string>());
  const activeGenerationRef = useRef<number>(-1);
  const activeConversationIdRef = useRef<string | null>(params.conversationId || null);
  const [conversationTurns, setConversationTurns] = useState<Record<string, ConversationTurnState>>({});
  const conversationTurnsRef = useRef(conversationTurns);
  const dirtyHistoryRef = useRef(new Set<string>());

  const clearConversationTurns = () => {
    replacements.current.clear();
    setRegenerating([]);
    conversationTurnsRef.current = {};
    setConversationTurns({});
    dirtyHistoryRef.current.clear();
  };
  const pendingConversationSwitchRef = useRef<{
    requestId: string;
    conversationId: string;
    history: Message[];
    requestEpoch?: number;
  } | null>(null);
  const confirmedConversationEpochRef = useRef<number | null>(null);
  const pendingWorldlineSwitchRef = useRef<{
    requestId: string;
    worldline: Worldline;
    /** Pre-switch transcript for one pending switch; discarded on ACK, restored on correlated error. */
    transcriptSnapshot: Message[];
    emotionSnapshot: AmadeusEmotion;
    conversationSnapshot: string | null;
  } | null>(null);
  /** A blank page is asked for and not confirmed yet: what still arrives belongs to the conversation just left. */
  const pendingBlankRef = useRef<{ requestId: string; worldline: Worldline } | null>(null);
  const [blankPending, setBlankPending] = useState(false);
  const blankTimerRef = useRef<number | null>(null);
  const settleBlank = useCallback(() => {
    if (blankTimerRef.current) window.clearTimeout(blankTimerRef.current);
    blankTimerRef.current = null;
    pendingBlankRef.current = null;
    setBlankPending(false);
  }, []);
  /** The page is on its way somewhere: the frames of a reply no longer say anything about what is on screen. */
  const leaving = () => Boolean(pendingConversationSwitchRef.current || pendingWorldlineSwitchRef.current || pendingBlankRef.current);
  const pendingRuntimeRequestsRef = useRef(new Map<string, (result: SetRuntimeResult) => void>());
  const queuedRuntimeRequestsRef = useRef<Array<{
    patch: SetRuntimeRequest;
    resolve: (result: SetRuntimeResult) => void;
  }>>([]);
  const recoverRuntimeRef = useRef<((patch: SetRuntimeRequest, resolve: (result: SetRuntimeResult) => void) => void) | null>(null);
  /** The choice such a recovery is asking for, until it is answered. */
  const recoveringRef = useRef<{ requestId: string; patch: SetRuntimeRequest } | null>(null);
  const sendRuntimeFrame = useCallback((
    ws: WebSocket,
    patch: SetRuntimeRequest,
    resolve: (result: SetRuntimeResult) => void,
  ) => {
    const requestId = createRequestId('runtime');
    const frame: ChatSessionSetRuntime = { type: 'session.set_runtime', request_id: requestId, ...runtimeFields(patch) };
    pendingRuntimeRequestsRef.current.set(requestId, resolve);
    try {
      sendFrame(ws, frame);
    } catch {
      pendingRuntimeRequestsRef.current.delete(requestId);
      resolve({ ok: false, requestId, code: 'connection_closed' });
    }
  }, []);
  const rejectPendingRuntimeRequests = useCallback((code: string) => {
    if (pendingRuntimeRequestsRef.current.size === 0) return;
    const pending = Array.from(pendingRuntimeRequestsRef.current.entries());
    pendingRuntimeRequestsRef.current.clear();
    for (const [requestId, resolve] of pending) {
      resolve({ ok: false, requestId, code });
    }
  }, []);
  /** A session turned down (no key, say) may be turned down for what was used before: a choice waiting for it is tried first. */
  const retryWithQueuedRuntime = useCallback(() => {
    const last = queuedRuntimeRequestsRef.current[queuedRuntimeRequestsRef.current.length - 1];
    if (!last?.patch.providerId || !recoverRuntimeRef.current) return;
    queuedRuntimeRequestsRef.current.pop();
    recoverRuntimeRef.current(last.patch, last.resolve);
  }, []);
  const rejectQueuedRuntimeRequests = useCallback((code: string) => {
    if (queuedRuntimeRequestsRef.current.length === 0) return;
    const queued = queuedRuntimeRequestsRef.current.splice(0);
    for (const item of queued) {
      item.resolve({ ok: false, requestId: '', code });
    }
  }, []);
  /** Discard late config_applied after provider/conversation/model switch. */
  const configAppliedEpochRef = useRef(0);
  const pendingConfigAppliedRef = useRef<{
    epoch: number;
    providerId?: string;
    model: string;
    conversationId?: string | null;
  } | null>(null);
  const configContextKeyRef = useRef(
    `${params.providerId || ''}|${params.model}|${params.conversationId || ''}`,
  );

  const invalidatePendingConfigApplied = useCallback(() => {
    configAppliedEpochRef.current += 1;
    pendingConfigAppliedRef.current = null;
  }, []);

  const wsRef = useRef<WebSocket | null>(null);
  const paramsRef = useRef<UseAmadeusWSParams>(params);
  
  // Sync before paint so a late WS config_applied cannot observe stale
  // paramsRef/pending in the post-commit, pre-useEffect window.
  useLayoutEffect(() => {
    const previous = paramsRef.current;
    paramsRef.current = params;
    // On a blank page the identity says who the next first line is from: a reply left talking elsewhere goes on.
    const here = speech.current?.scope.conversationId === (params.conversationId ?? 'draft');
    if (previous.worldline !== params.worldline || (here && previous.conversationId === params.conversationId
      && previous.speechIdentity !== params.speechIdentity)) {
      if (speech.current) cutTurnsRef.current.add(speech.current.scope.turnId);
      closeSpeech('scope_changed');
    } else if (!params.enableTts || params.voiceAudible === false) {
      speech.current?.textOnly('disabled');
    }
    const nextKey = `${params.providerId || ''}|${params.model}|${params.conversationId || ''}`;
    if (nextKey !== configContextKeyRef.current) {
      configContextKeyRef.current = nextKey;
      invalidatePendingConfigApplied();
    }
  }, [params, invalidatePendingConfigApplied, closeSpeech]);

  const heartbeatTimerRef = useRef<number | null>(null);
  const watchdogTimerRef = useRef<number | null>(null);
  const conversationSwitchTimerRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectCountRef = useRef(0);
  const hasConnectedRef = useRef(false);
  // True only while mounted and enabled; blocks late work such as credential
  // migration from opening an orphan WebSocket after logout or teardown.
  const canConnectRef = useRef(false);
  const [retry, setRetry] = useState<ReconnectState | null>(null);
  const [reconnectStopReason, setReconnectStopReason] = useState<ReconnectStopReason | null>(null);
  const voiceStoppedRef = useRef(false);
  /** Dedup bound to the server-accepted {turn_id, generation}, never to sendChat. */
  const audioDegradedV2Ref = useRef<{ turnId: string; generation: number; notified: boolean } | null>(null);

  // Stop heartbeat
  const stopHeartbeat = () => {
    if (heartbeatTimerRef.current) {
      window.clearInterval(heartbeatTimerRef.current);
      heartbeatTimerRef.current = null;
    }
  };

  // Start heartbeat (ping every 30s)
  const startHeartbeat = () => {
    stopHeartbeat();
    heartbeatTimerRef.current = window.setInterval(() => {
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        sendFrame(wsRef.current, { type: 'ping' });
      }
    }, 30000);
  };

  // Clear watchdog
  const clearWatchdog = () => {
    if (watchdogTimerRef.current) {
      window.clearTimeout(watchdogTimerRef.current);
      watchdogTimerRef.current = null;
    }
  };

  const clearConversationSwitchTimeout = () => {
    if (conversationSwitchTimerRef.current) {
      window.clearTimeout(conversationSwitchTimerRef.current);
      conversationSwitchTimerRef.current = null;
    }
  };

  const startConversationSwitchTimeout = (onTimeout: () => void) => {
    clearConversationSwitchTimeout();
    conversationSwitchTimerRef.current = window.setTimeout(() => {
      conversationSwitchTimerRef.current = null;
      onTimeout();
    }, CONVERSATION_SWITCH_TIMEOUT_MS);
  };

  const surfaceAbortedTurn = () => {
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    setMessages(withAbortNotice);
  };

  // Start 30s watchdog timer
  const startWatchdog = () => {
    clearWatchdog();
    watchdogTimerRef.current = window.setTimeout(() => {
      console.warn('Watchdog timed out (30s). Closing socket due to silence.');
      surfaceAbortedTurn();
      setStatus('ERROR');
      if (wsRef.current) {
        wsRef.current.close();
      }
    }, 30000);
  };

  const disconnect = useCallback((preserveUnsentRuntime = false) => {
    recoverRuntimeRef.current = null;
    stopHeartbeat();
    clearWatchdog();
    clearConversationSwitchTimeout();
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (wsRef.current) {
      wsRef.current.onclose = null;
      wsRef.current.onerror = null;
      wsRef.current.onmessage = null;
      wsRef.current.close();
      wsRef.current = null;
    }
    setStatus('CLOSED');
    setRetry(null);
    setReconnectStopReason(null);
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    closeSpeech('connection_closed');
    voiceStoppedRef.current = false;
    audioDegradedV2Ref.current = null;
    keepUnsettled();
    pendingSendRef.current = null;
    tasksRef.current.clear();
    breakingInRef.current = null;
    cutTurnsRef.current.clear();
    watchedTaskRef.current = '';
    activeTurnIdRef.current = '';
    activeGenerationRef.current = -1;
    activeConversationIdRef.current = null;
    clearConversationTurns();
    if (pendingConversationSwitchRef.current) {
      paramsRef.current.onConversationSwitchError?.({
        conversationId: pendingConversationSwitchRef.current.conversationId,
        code: 'connection_closed',
        requestEpoch: pendingConversationSwitchRef.current.requestEpoch,
      });
    }
    pendingConversationSwitchRef.current = null;
    settleBlank();
    const pendingWorldline = pendingWorldlineSwitchRef.current;
    pendingWorldlineSwitchRef.current = null;
    if (pendingWorldline) {
      const restored = settleStreaming(pendingWorldline.transcriptSnapshot);
      messagesRef.current = restored;
      setMessages(restored);
      setEmotion(pendingWorldline.emotionSnapshot);
      paramsRef.current.onWorldlineSwitchError?.({
        worldline: pendingWorldline.worldline,
        requestId: pendingWorldline.requestId,
        code: 'connection_closed',
      });
    }
    const recovering = recoveringRef.current;
    recoveringRef.current = null;
    const unanswered = recovering && pendingRuntimeRequestsRef.current.get(recovering.requestId);
    if (preserveUnsentRuntime && recovering && unanswered) {
      pendingRuntimeRequestsRef.current.delete(recovering.requestId);
      queuedRuntimeRequestsRef.current.push({ patch: recovering.patch, resolve: unanswered });
    }
    rejectPendingRuntimeRequests('connection_closed');
    if (!preserveUnsentRuntime) rejectQueuedRuntimeRequests('socket_not_ready');
    setActiveTool(null);
    setActiveNotice(null);
    if (!pendingWorldline) setMessages(settleStreaming);
  }, [closeSpeech, rejectPendingRuntimeRequests, rejectQueuedRuntimeRequests, settleBlank]);

  const connect = useCallback(() => {
    if (!canConnectRef.current) return;
    disconnect(true);
    if (reconnectCountRef.current > 0) {
      setRetry({ attempt: reconnectCountRef.current, max: RECONNECT_ATTEMPTS, exhausted: false });
    }
    const openSocket = () => {
      setStatus('CONNECTING');
      let errored = false;
      let rejectedAt: number | null = null;

      const sessionId = paramsRef.current.sessionId || getOrCreateAmadeusSessionId();

      const ws = new WebSocket(wsUrl(`/ws/chat?session_id=${sessionId}`), wsProtocols());
      wsRef.current = ws;
      // Bind confirmations to this socket's auth, even when the same ID is selected again.
      let authTarget: PendingConversationTarget | null = null;

      let recoveryRequestId: string | null = null;
      let hasRuntimeSnapshots = false;
      ws.onopen = () => {
        if (wsRef.current !== ws) return;
        setSessionReady(false);
        setStatus('READY');

        // Send auth frame immediately as first frame
        authTarget = paramsRef.current.pendingConversation?.worldline === paramsRef.current.worldline
          ? paramsRef.current.pendingConversation : null;
        const conversationId = authTarget?.conversationId || paramsRef.current.conversationId || null;
        const liveRuntime = !authTarget ? paramsRef.current.getAuthRuntime?.() : undefined;
        const providerId = authTarget?.providerId || liveRuntime?.providerId || paramsRef.current.providerId || 'deepseek';
        const model = authTarget?.model || liveRuntime?.model || paramsRef.current.model;
        let storedReasoningEffort: string | null = null;
        if (providerId && model) {
          try {
            storedReasoningEffort = localStorage.getItem(`amadeus_pc_reasoning_effort_${providerId}_${model}`) || null;
          } catch {}
        }
        const sameModel = !authTarget || (
          authTarget.providerId === (paramsRef.current.providerId || 'deepseek')
          && authTarget.model === paramsRef.current.model
        );
        const reasoningEffort = liveRuntime
          ? liveRuntime.reasoningEffort
          : (sameModel ? (paramsRef.current.reasoningEffort ?? storedReasoningEffort) : storedReasoningEffort);
        const authFrame: ChatAuth = {
          type: 'auth',
          conversation_id: conversationId ?? undefined,
          conversation_mode: conversationId ? 'history' : 'draft',
          sovits_url: paramsRef.current.sovitsUrl,
          provider_id: providerId,
          model,
          system_prompt: paramsRef.current.systemPrompt,
          enable_tts: paramsRef.current.enableTts,
          worldline: paramsRef.current.worldline,
          reasoning_effort: reasoningEffort,
          default_identity_mode: paramsRef.current.identityMode || 'okabe',
          self_name: paramsRef.current.selfName ?? '',
          client: 'desktop',
        };
        sendFrame(ws, authFrame);
        if (authTarget) {
          const target = authTarget;
          startConversationSwitchTimeout(() => {
            if (wsRef.current !== ws || authTarget !== target || sessionStateRef.current === 'ready') return;
            const accepted = paramsRef.current.onConversationSwitchError?.({
              conversationId: target.conversationId,
              code: 'conversation_switch_timeout',
              requestEpoch: target.requestEpoch,
              phase: 'switch',
            });
            if (accepted === false) return;
            authTarget = null;
            realignAfterThisFrame();
          });
        }
        recoverRuntimeRef.current = (patch, resolve) => {
          const requestId = createRequestId('runtime');
          recoveryRequestId = requestId;
          recoveringRef.current = { requestId, patch };
          pendingRuntimeRequestsRef.current.set(requestId, resolve);
          setSessionReady(false);
          try {
            sendFrame(ws, { ...authFrame, runtime_update: { ...runtimeFields(patch), request_id: requestId } });
          } catch {
            pendingRuntimeRequestsRef.current.delete(requestId);
            recoveryRequestId = null;
            sessionStateRef.current = 'rejected';
            setSessionState('rejected');
            resolve({ ok: false, requestId, code: 'connection_closed' });
          }
        };
        startHeartbeat();
      };

      let activeAssistantMessageId = '';
      let activeTurnNeedsHistory = false;
      let lookupMisses: LookupMiss[] = [];
      const realignAfterThisFrame = () => {
        setSessionReady(false);
        window.setTimeout(() => {
          if (wsRef.current !== ws || !canConnectRef.current) return;
          reconnectCountRef.current = 0;
          connect();
        }, 0);
      };
      const noteQueued = (conversationId: string, taskId: string, text: string) => {
        const previous = conversationTurnsRef.current[conversationId];
        const current = { ...conversationTurnsRef.current, [conversationId]: {
          running: previous?.running ?? false,
          queued: [...(previous?.queued ?? []), taskId],
          queuedTexts: { ...previous?.queuedTexts, [taskId]: text },
        } };
        conversationTurnsRef.current = current;
        setConversationTurns(current);
      };
      const endTask = (turnId: string) => {
        if (speechRef.current?.turn_id === turnId) clearSpeech();
        const task = tasksRef.current.get(turnId);
        tasksRef.current.delete(turnId);
        if (watchedTaskRef.current === turnId) {
          watchedTaskRef.current = '';
          clearWatchdog();
        }
        return task;
      };
      const settleScreenTurn = (turnId: string) => {
        if (activeTurnIdRef.current === turnId) activeTurnIdRef.current = '';
        setIsThinking(false);
        setIsTurnActive(false);
        setIsSynthesizing(false);
        setActiveTool(null);
        setActiveNotice(null);
        setMessages((prev) => settleMessage(prev, `assist_${turnId}`));
      };

      /** What has come of a reply asked for on this screen, until its stored row is there. */
      const unstoredReply = () => {
        const reply = speechSnapshot.current;
        return reply?.turnId && reply.turnId === speech.current?.scope.turnId && hasReply(reply)
          && tasksRef.current.get(reply.turnId)?.conversationId === activeConversationIdRef.current ? reply : undefined;
      };
      const withUnstored = (messages: Message[], reply: Message | undefined) => (
        !reply || messages.some((message) => message.role === 'assistant' && message.turnId === reply.turnId)
          ? messages : [...messages, reply]
      );
      const updateReply = (change: (messages: Message[]) => Message[]) => {
        if (speechSnapshot.current) [speechSnapshot.current] = change([speechSnapshot.current]);
        const reply = unstoredReply();
        setMessages((prev) => withUnstored(change(prev), reply));
      };

      const receive = (msg: ChatServerMessage) => {
          switch (msg.type) {
            case 'session.ready': {
              const pending = paramsRef.current.pendingConversation;
              if (pending && (
                !authTarget || authTarget.requestEpoch !== pending.requestEpoch
                || authTarget.conversationId !== pending.conversationId
                || authTarget.worldline !== pending.worldline
                || msg.conversation_mode !== 'history'
                || msg.conversation_id !== pending.conversationId
                || msg.worldline !== pending.worldline
              )) break;
              if (authTarget && !pending) break;
              const runtime: SessionRuntime | undefined =
                typeof msg.provider_id === 'string' && typeof msg.model === 'string'
                  ? { providerId: msg.provider_id, model: msg.model, reasoningEffort: msg.reasoning_effort ?? null }
                  : undefined;
              // The owner can reject a ready arriving between a new user action and its commit.
              const accepted = paramsRef.current.onSessionReady?.({
                conversationMode: msg.conversation_mode,
                conversationId: msg.conversation_id || null,
                worldline: msg.worldline,
                generation: msg.generation,
                requestEpoch: authTarget?.requestEpoch,
                runtime,
              });
              if (accepted === false) break;
              hasRuntimeSnapshots = Boolean(runtime);
              if (pending) {
                clearConversationSwitchTimeout();
                confirmedConversationEpochRef.current = pending.requestEpoch;
                pendingConversationSwitchRef.current = null;
                messagesRef.current = pending.history;
                setMessages(pending.history);
                setEmotion(resolveConversationEmotion(msg.emotion, pending.history));
              } else if (msg.conversation_mode === 'draft') {
                setEmotion('neutral');
              } else if (typeof msg.emotion === 'string' && ALLOWED_EMOTIONS.has(msg.emotion)) {
                setEmotion(msg.emotion);
              }
              rejectedAt = null;
              reconnectCountRef.current = 0;
              setRetry(null);
              setSessionReady(true);
              setStatus('READY');
              if (recoveryRequestId !== null) {
                pendingRuntimeRequestsRef.current.get(recoveryRequestId)?.(runtime
                  ? { ok: true, requestId: recoveryRequestId, ...runtime, effective: 'immediate' }
                  : { ok: false, requestId: recoveryRequestId, code: 'unauthenticated' });
                pendingRuntimeRequestsRef.current.delete(recoveryRequestId);
                recoveryRequestId = null;
              }
              if (msg.conversation_mode === 'draft') {
                activeConversationIdRef.current = null;
              } else if (msg.conversation_id) {
                activeConversationIdRef.current = msg.conversation_id;
              }
              const readyConvId = msg.conversation_mode === 'draft' ? null : (msg.conversation_id || null);
              if (hasConnectedRef.current && !pending && readyConvId) {
                paramsRef.current.onBackgroundHistorySaved?.(readyConvId);
              }
              hasConnectedRef.current = true;
              for (const { patch, resolve } of queuedRuntimeRequestsRef.current.splice(0)) {
                if (
                  (patch.worldline !== undefined && msg.worldline !== undefined && patch.worldline !== msg.worldline)
                  || (patch.conversationId !== undefined && patch.conversationId !== readyConvId)
                ) {
                  resolve({ ok: false, requestId: '', code: 'runtime_scope_mismatch' });
                } else {
                  sendRuntimeFrame(ws, patch, resolve);
                }
              }
              break;
            }

          case 'conversation.switched': {
            const pending = pendingConversationSwitchRef.current;
            if (
              !pending ||
              msg.request_id !== pending.requestId ||
              msg.conversation_id !== pending.conversationId
            ) break;
            if (pending.requestEpoch !== undefined) {
              const intent = paramsRef.current.pendingConversation;
              // An immediate ACK can precede the target's React commit. The owner ref
              // validates that window; a newer committed epoch must never reach it.
              if (intent && (intent.requestEpoch > pending.requestEpoch
                || (intent.requestEpoch === pending.requestEpoch
                  && (intent.conversationId !== pending.conversationId
                    || intent.worldline !== paramsRef.current.worldline)))) break;
              if (msg.worldline && msg.worldline !== paramsRef.current.worldline) break;
            }
            const confirm = (runtime?: SessionRuntime) => {
              if (wsRef.current !== ws || pendingConversationSwitchRef.current !== pending) return;
              // Ask the owner before mutating anything, including the pending request.
              const accepted = paramsRef.current.onConversationSwitched?.({
                conversationId: pending.conversationId,
                worldline: msg.worldline,
                generation: msg.generation,
                ...(runtime ? { runtime } : {}),
                ...(pending.requestEpoch === undefined ? {} : { requestEpoch: pending.requestEpoch }),
                ...(msg.reasoning_effort !== undefined
                  ? {
                      reasoningEffort:
                        msg.reasoning_effort === null || typeof msg.reasoning_effort === 'string'
                          ? msg.reasoning_effort
                          : null,
                    }
                  : {}),
              });
              if (accepted === false) return;
              clearConversationSwitchTimeout();
              pendingConversationSwitchRef.current = null;
              pendingSendRef.current = null;
              if (pending.requestEpoch !== undefined) confirmedConversationEpochRef.current = pending.requestEpoch;
              activeConversationIdRef.current = pending.conversationId;
              if (typeof msg.generation === 'number') {
                activeGenerationRef.current = msg.generation;
              }
              const shown = withUnstored(pending.history, unstoredReply());
              messagesRef.current = shown;
              setMessages(shown);
              setEmotion(resolveConversationEmotion(msg.emotion, shown));
              setSessionReady(true);
              setIsTurnActive(Boolean(conversationTurnsRef.current[pending.conversationId]?.running));
              if (dirtyHistoryRef.current.delete(pending.conversationId)) {
                paramsRef.current.onBackgroundHistorySaved?.(pending.conversationId);
              }
            };
            if (hasRuntimeSnapshots) {
              // The list row can predate a lost ACK on another conversation. Read
              // the just-selected runtime before releasing the conversation entry.
              sendRuntimeFrame(ws, {
                worldline: msg.worldline ?? paramsRef.current.worldline,
                conversationId: pending.conversationId,
                readOnly: true,
              }, (result) => {
                if (result.ok) {
                  confirm(result);
                } else if (wsRef.current === ws && pendingConversationSwitchRef.current === pending) {
                  const accepted = paramsRef.current.onConversationSwitchError?.({
                    conversationId: pending.conversationId,
                    code: result.code || 'runtime_update_failed',
                    message: result.message,
                    requestEpoch: pending.requestEpoch,
                    ...(pending.requestEpoch === undefined ? {} : { phase: 'switch' as const }),
                  });
                  if (accepted === false) return;
                  clearConversationSwitchTimeout();
                  pendingConversationSwitchRef.current = null;
                  realignAfterThisFrame();
                }
              });
            } else {
              confirm();
            }
            break;
          }

          case 'conversation.switch_error': {
            const pending = pendingConversationSwitchRef.current;
            if (!pending || msg.request_id !== pending.requestId) break;
            const accepted = paramsRef.current.onConversationSwitchError?.({
              conversationId: pending.conversationId,
              code: msg.code || 'switch_failed',
              message: msg.message,
              requestEpoch: pending.requestEpoch,
              ...(pending.requestEpoch === undefined ? {} : { phase: 'switch' as const }),
            });
            if (accepted === false) break;
            clearConversationSwitchTimeout();
            pendingConversationSwitchRef.current = null;
            if (activeConversationIdRef.current) {
              setSessionReady(true);
            } else {
              realignAfterThisFrame();
            }
            break;
          }

          case 'worldline.switched': {
            const blank = pendingBlankRef.current;
            if (blank && msg.request_id === blank.requestId) {
              settleBlank();
              pendingSendRef.current = null;
              if (typeof msg.provider_id === 'string' && typeof msg.model === 'string') {
                paramsRef.current.onBlankPageOpened?.({
                  worldline: blank.worldline,
                  runtime: { providerId: msg.provider_id, model: msg.model, reasoningEffort: msg.reasoning_effort ?? null },
                });
              }
              break;
            }
            const pending = pendingWorldlineSwitchRef.current;
            if (!pending || msg.request_id !== pending.requestId) break;
            if (msg.worldline !== pending.worldline) break;
            // Discard snapshot: successful switch keeps the target draft empty.
            pendingWorldlineSwitchRef.current = null;
            pendingSendRef.current = null;
            activeConversationIdRef.current = null;
            activeTurnIdRef.current = '';
            activeGenerationRef.current = -1;
            setMessages([]);
            setEmotion(resolveConversationEmotion(msg.emotion));
            paramsRef.current.onWorldlineSwitched?.({
              worldline: pending.worldline,
              requestId: pending.requestId,
              generation: msg.generation,
              ...(typeof msg.provider_id === 'string' && msg.provider_id ? { providerId: msg.provider_id } : {}),
              ...(typeof msg.model === 'string' && msg.model ? { model: msg.model } : {}),
              ...(msg.reasoning_effort !== undefined
                ? {
                    reasoningEffort:
                      msg.reasoning_effort === null || typeof msg.reasoning_effort === 'string'
                        ? msg.reasoning_effort
                        : null,
                  }
                : {}),
            });
            break;
          }

          case 'session.runtime_updated': {
            const requestId = typeof msg.request_id === 'string' ? msg.request_id : '';
            const entry = pendingRuntimeRequestsRef.current.get(requestId);
            if (!entry) break;
            pendingRuntimeRequestsRef.current.delete(requestId);
            entry({
              ok: true,
              requestId,
              providerId: typeof msg.provider_id === 'string' ? msg.provider_id : '',
              model: typeof msg.model === 'string' ? msg.model : '',
              reasoningEffort:
                msg.reasoning_effort === null || typeof msg.reasoning_effort === 'string'
                  ? msg.reasoning_effort
                  : null,
              effective: msg.effective === 'next_turn' ? 'next_turn' : 'immediate',
            });
            break;
          }

          case 'session.runtime_error': {
            const requestId = typeof msg.request_id === 'string' ? msg.request_id : '';
            const entry = pendingRuntimeRequestsRef.current.get(requestId);
            if (!entry) break;
            pendingRuntimeRequestsRef.current.delete(requestId);
            entry({
              ok: false,
              requestId,
              code: typeof msg.code === 'string' ? msg.code : 'runtime_update_failed',
              message: typeof msg.message === 'string' ? msg.message : undefined,
            });
            break;
          }

          case 'worldline.switch_error': {
            if (pendingBlankRef.current && msg.request_id === pendingBlankRef.current.requestId) {
              // The page is blank already and the server is not on it: a new connection starts there.
              settleBlank();
              realignAfterThisFrame();
              break;
            }
            const pending = pendingWorldlineSwitchRef.current;
            if (!pending || msg.request_id !== pending.requestId) break;
            pendingWorldlineSwitchRef.current = null;
            setMessages(pending.transcriptSnapshot);
            setEmotion(pending.emotionSnapshot);
            activeConversationIdRef.current = pending.conversationSnapshot;
            if (!pending.conversationSnapshot) realignAfterThisFrame();
            paramsRef.current.onWorldlineSwitchError?.({
              worldline: pending.worldline,
              requestId: pending.requestId,
              code: msg.code || 'switch_failed',
              message: msg.message,
            });
            break;
          }

          case 'turn.accepted': {
            const settled = unsettledRef.current.shift();
            if (!msg.repeated && settled?.onScreen) closeSpeech('finished');
            if (settled?.onScreen) paramsRef.current.onSendSettled?.(true);
            const elsewhere = settled?.onScreen === false ? settled.line : null;
            if (elsewhere) hideLine(elsewhere.id);
            const onScreen = msg.conversation_id === activeConversationIdRef.current && msg.worldline === paramsRef.current.worldline
              && !leaving();
            if (msg.repeated) {
              if (elsewhere && onScreen) {
                setMessages((prev) => (prev.some((message) => message.role === 'user' && message.turnId === msg.task_id)
                  ? prev : [...prev, { ...userLine(elsewhere), turnId: msg.task_id }]));
              }
              // Its reply may have been stored after this session was read.
              if (onScreen) paramsRef.current.onBackgroundHistorySaved?.(msg.conversation_id);
              else dirtyHistoryRef.current.add(msg.conversation_id);
              break;
            }
            if (elsewhere && !onScreen) {
              tasksRef.current.set(msg.task_id, {
                conversationId: msg.conversation_id, worldline: msg.worldline, bubbleId: '', queued: msg.queued === true,
                started: false, content: elsewhere.content, onRejected: () => elsewhere.onRejected(true),
              });
              if (msg.queued === true) noteQueued(msg.conversation_id, msg.task_id, elsewhere.content);
              break;
            }
            const pending = elsewhere ?? pendingSendRef.current;
            if (!pending || typeof msg.task_id !== 'string' || typeof msg.conversation_id !== 'string') break;
            const pendingSendOnRejected = pendingSendRef.current?.onRejected;
            if (!elsewhere) pendingSendRef.current = null;
            const queued = msg.queued === true;
            tasksRef.current.set(msg.task_id, {
              conversationId: msg.conversation_id, worldline: msg.worldline, bubbleId: pending.id, queued, started: false,
              content: pending.content, onRejected: elsewhere ? () => elsewhere.onRejected(true) : pendingSendOnRejected,
              ...('cancelled' in pending && pending.cancelled ? { locallyCancelled: true as const } : {}),
            });
            clearWatchdog();
            const draftFirstSend = !activeConversationIdRef.current && !leaving();
            if (draftFirstSend) {
              activeConversationIdRef.current = msg.conversation_id;
              paramsRef.current.onTurnStarted?.(msg.conversation_id);
            }
            if (queued) {
              noteQueued(msg.conversation_id, msg.task_id, pending.content);
              setIsThinking(false);
              setMessages((prev) => prev.filter((message) => message.id !== pending.id));
              if ('cancelled' in pending && pending.cancelled) {
                sendFrame(ws, { type: 'turn.withdraw', task_id: msg.task_id });
              } else if ('onAccepted' in pending) {
                pending.onAccepted?.();
              }
              break;
            }
            if ('cancelled' in pending && pending.cancelled) {
              setIsThinking(false);
              const task = tasksRef.current.get(msg.task_id);
              if (task) restoreUnsentTask(task);
              setMessages((prev) => prev.filter((message) => message.id !== pending.id && message.id !== `assist_${msg.task_id}`));
              break;
            }
            if (leaving()) {
              // Sent and left at once: the reply goes on where it was asked for, and the next screen does not wait for it.
              if ('onAccepted' in pending) pending.onAccepted?.();
              break;
            }
            activeTurnIdRef.current = msg.task_id;
            activeTurnNeedsHistory = false;
            activeAssistantMessageId = `assist_${msg.task_id}`;
            lookupMisses = [];
            voiceStoppedRef.current = false;
            watchedTaskRef.current = msg.task_id;
            startWatchdog();
            setIsThinking(true);
            setIsTurnActive(true);
            setMessages((prev) => withReplyStarted(
              elsewhere ? [...prev, userLine(elsewhere)] : prev, pending.id, msg.task_id, activeAssistantMessageId,
            ));
            if ('onAccepted' in pending) pending.onAccepted?.();
            break;
          }

          case 'conversation.turn_state': {
            if (typeof msg.conversation_id !== 'string' || !Array.isArray(msg.queued)) break;
            const current = { ...conversationTurnsRef.current };
            if (msg.running || msg.queued.length > 0) {
              const queuedTexts = current[msg.conversation_id]?.queuedTexts;
              current[msg.conversation_id] = {
                running: msg.running === true,
                queued: msg.queued,
                queuedTexts: Object.fromEntries(Object.entries(queuedTexts ?? {})
                  .filter(([id]) => msg.queued.includes(id))),
              };
            } else {
              delete current[msg.conversation_id];
            }
            conversationTurnsRef.current = current;
            setConversationTurns(current);
            if (msg.conversation_id === activeConversationIdRef.current && !leaving()) {
              setIsTurnActive(msg.running === true);
            }
            break;
          }

          case 'turn.started': {
            if (pendingWorldlineSwitchRef.current || pendingBlankRef.current || cutTurnsRef.current.has(msg.turn_id)) break;
            if (paramsRef.current.pendingConversation
              && confirmedConversationEpochRef.current !== paramsRef.current.pendingConversation.requestEpoch) break;
            if (speech.current?.matches(msg) || pendingConversationSwitchRef.current) break;
            if (msg.conversation_id && activeConversationIdRef.current && msg.conversation_id !== activeConversationIdRef.current
              && tasksRef.current.get(msg.turn_id)?.conversationId !== msg.conversation_id) break;
            const p = paramsRef.current;
            speech.current?.stop('finished');
            [speechSnapshot.current] = withReplyStarted([], undefined, msg.turn_id, `assist_${msg.turn_id}`);
            speech.current = new SpeechCoordinator({
              turnId: msg.turn_id, generation: msg.generation, conversationId: msg.conversation_id || 'draft',
              worldline: p.worldline, identityMode: p.speechIdentity ?? p.identityMode ?? 'okabe',
            }, Boolean(p.enableTts && p.onAudioChunk && p.voiceAudible !== false), setSpeechWindow,
            (event) => {
              if (event.kind === 'turn.stopped') {
                setPendingSpeech((pending) => pending?.turnId === event.turnId ? null : pending);
              }
              paramsRef.current.onSpeechEvent?.(event);
            }, () => paramsRef.current.onStopSpeech?.());
            speechRef.current = msg;
            setPendingSpeech(null);
            const task = tasksRef.current.get(msg.turn_id);
            if (task) task.started = true;
            watchedTaskRef.current = msg.turn_id;
            startWatchdog();
            if (msg.conversation_id) {
              activeConversationIdRef.current = msg.conversation_id;
            }
            const replyShown = activeTurnIdRef.current === msg.turn_id;
            if (!replyShown) activeTurnNeedsHistory = true;
            paramsRef.current.onTurnStarted?.(msg.conversation_id || null);
            activeTurnIdRef.current = msg.turn_id;
            activeGenerationRef.current = msg.generation;
            activeAssistantMessageId = `assist_${msg.turn_id}`;
            lookupMisses = [];
            voiceStoppedRef.current = false;
            // Authoritative new round: bind the dedup identity to the accepted turn.
            audioDegradedV2Ref.current = { turnId: msg.turn_id, generation: msg.generation, notified: false };
            setIsThinking(true);
            setIsTurnActive(true);
            const replacement = replacements.current.get(msg.conversation_id);
            if (!task && replacement && (!replacement.turnId || replacement.turnId === msg.turn_id)) {
              replacement.turnId = msg.turn_id;
            } else if (!replyShown) {
              setMessages((prev) => withReplyStarted(prev, undefined, msg.turn_id, activeAssistantMessageId));
            }
            break;
          }

          case 'segment.ready': {
            if (!speech.current?.matches(msg) || !speech.current.generate(msg.segment_id,
              msg.emotion && ALLOWED_EMOTIONS.has(msg.emotion) ? msg.emotion : undefined)) break;
            updateReply((messages) => withSegment(messages, `assist_${msg.turn_id}`, msg));
            if (
              msg.turn_id !== activeTurnIdRef.current ||
              msg.generation !== activeGenerationRef.current
            ) break;
            startWatchdog();
            setIsThinking(false);
            setIsSynthesizing(Boolean(paramsRef.current.enableTts) && !voiceStoppedRef.current);
            setActiveTool(null);
            setActiveNotice(null);
            if (msg.emotion && ALLOWED_EMOTIONS.has(msg.emotion)) {
              setEmotion(msg.emotion);
            }
            break;
          }

          case 'segment.translated': {
            if (cutTurnsRef.current.has(msg.turn_id)) break;
            const turn = speech.current;
            if (turn?.scope.turnId === msg.turn_id ? !turn.matches(msg) || !turn.translate(msg.segment_id)
              : msg.conversation_id !== activeConversationIdRef.current) break;
            const snapshot = speechSnapshot.current;
            updateReply((messages) => withSubtitle(messages.map((message) =>
              snapshot && snapshot.turnId === msg.turn_id && message.turnId === msg.turn_id
                && message.role === 'assistant' && !message.segments && message.content === snapshot.content
                && message.translation === snapshot.translation
                ? { ...message, segments: snapshot.segments, speechGeneration: snapshot.speechGeneration }
                : message), msg));
            break;
          }

          case 'segment.audio': {
            const turn = speech.current;
            if (!turn?.matches(msg) || !speechRef.current || voiceStoppedRef.current
              || !paramsRef.current.onAudioChunk || !msg.data) break;
            const source = turn.audio(msg.segment_id, msg.ja);
            if (!source) break;
            setPendingSpeech({ conversationId: msg.conversation_id, turnId: msg.turn_id });
            paramsRef.current.onAudioChunk(msg.segment_id, msg.data, source);
            break;
          }

          case 'segment.audio_error': {
            if (!speech.current?.matches(msg)) break;
            speech.current.fail(msg.segment_id, msg.reason);
            if (
              msg.turn_id === activeTurnIdRef.current &&
              msg.generation === activeGenerationRef.current &&
              msg.reason !== 'voice_stopped'
            ) {
              if (msg.reason === 'user_disabled') setIsSynthesizing(false);
              // B1: backend keeps per-segment errors; surface at most one toast
              // per server-accepted turn. The slot is (re)armed only by
              // turn.started, so a busy resend can never re-arm the old turn.
              const slot = audioDegradedV2Ref.current;
              if (
                slot !== null &&
                slot.turnId === msg.turn_id &&
                slot.generation === msg.generation &&
                !slot.notified
              ) {
                slot.notified = true;
                paramsRef.current.onAudioDegraded?.(msg.reason || 'unknown');
              }
            }
            break;
          }

          case 'turn.sheets':
            if (
              msg.turn_id !== activeTurnIdRef.current ||
              msg.generation !== activeGenerationRef.current
            ) break;
            startWatchdog();
            setMessages((prev) => withDrawnSheets(prev, activeAssistantMessageId, msg.sheets));
            break;

          case 'turn.heartbeat':
            // B1 liveness only: proves the turn/connection is alive during
            // legal provider/translation/TTS waits. Never drives content,
            // progress, completion, or success. Stale turns are ignored.
            if (
              msg.turn_id !== activeTurnIdRef.current ||
              msg.generation !== activeGenerationRef.current
            ) break;
            startWatchdog();
            break;

          case 'turn.translation_repaired':
            if (msg.conversation_id !== activeConversationIdRef.current || cutTurnsRef.current.has(msg.turn_id)) break;
            if (speech.current?.scope.turnId === msg.turn_id && !speech.current.matches(msg)) break;
            setMessages((prev) => withTurnTranslation(prev, `assist_${msg.turn_id}`, msg.content || '', msg.generation));
            break;

          case 'memory.referenced': {
            const parsed = parseMemoryReferenced(msg);
            if (
              !parsed
              || parsed.conversationId !== activeConversationIdRef.current
              || parsed.turnId !== activeTurnIdRef.current
              || parsed.generation !== activeGenerationRef.current
            ) break;
            const refs: MemoryRefs = { items: parsed.items, at: Date.now() };
            setMessages((prev) => attachReferences(prev, parsed.turnId, refs));
            break;
          }

          case 'memory.failed': {
            const { failure, source_message_id: source, turn_id: turn } = msg;
            if (msg.conversation_id !== activeConversationIdRef.current || !Number.isSafeInteger(source) || source < 1
              || !turn || !failure?.job_id || typeof failure.retryable !== 'boolean'
              || !['self', 'okabe'].includes(failure.identity_mode)) break;
            setMessages((prev) => prev.map((message) => (
              message.role === 'user' && message.turnId === turn && (message.dbId === undefined || message.dbId === source)
                ? { ...message, memoryFailure: failure } : message
            )));
            break;
          }

          case 'memory.recorded': {
            // Arrives seconds after turn.completed, so only the conversation is checked here;
            // a turn id that is no longer on screen finds no line and is dropped.
            const parsed = parseMemoryRecorded(msg);
            if (!parsed || parsed.conversationId !== activeConversationIdRef.current) break;
            setMessages((prev) => attachRecorded(prev, parsed.turnId, parsed.changes));
            break;
          }

          case 'turn.completed': {
            if (speech.current?.scope.turnId === msg.turn_id) {
              if (!speech.current.matches(msg)) break;
              speech.current.finish();
            }
            const task = endTask(msg.turn_id);
            if (
              msg.turn_id !== activeTurnIdRef.current ||
              msg.generation !== activeGenerationRef.current
            ) {
              if (msg.conversation_id === activeConversationIdRef.current) {
                if (task && !pendingConversationSwitchRef.current && !pendingWorldlineSwitchRef.current
                  && (!activeTurnIdRef.current || activeTurnIdRef.current === msg.turn_id)) {
                  settleScreenTurn(msg.turn_id);
                }
                paramsRef.current.onBackgroundHistorySaved?.(msg.conversation_id);
              }
              break;
            }
            clearWatchdog();
            setIsThinking(false);
            setIsTurnActive(false);
            setIsSynthesizing(false);
            setActiveTool(null);
            setActiveNotice(null);
            {
              const sheets = Array.isArray(msg.sheets) ? msg.sheets : [];
              // A lookup that failed on the way to one that worked is not worth a note.
              const missed = sheets.some((sheet: Sheet) => sheet.kind === 'sources') ? [] : lookupMisses;
              setMessages((prev) => withHandover(
                withEnding(prev, msg.turn_id, msg.ending), activeAssistantMessageId, sheets, missed,
              ));
            }
            paramsRef.current.onTurnCompleted?.(activeTurnNeedsHistory);
            break;
          }

          case 'turn.history_saved':
            if (typeof msg.turn_id === 'string' && typeof msg.conversation_id === 'string') {
              if (speech.current?.scope.turnId === msg.turn_id) {
                if (!speech.current.matches(msg)) break;
                speech.current.finish();
              }
              const replaced = finishReplacement(msg.conversation_id, msg.turn_id);
              endTask(msg.turn_id);
              if (msg.conversation_id === activeConversationIdRef.current) {
                setMessages((prev) => withEnding(prev, msg.turn_id, msg.ending));
                if (replaced) paramsRef.current.onTurnHistorySaved?.(msg.conversation_id, true);
                else paramsRef.current.onTurnHistorySaved?.(msg.conversation_id);
              }
              if (!msg.ending && (msg.conversation_id !== activeConversationIdRef.current || pendingConversationSwitchRef.current)) {
                paramsRef.current.onReplyUnseen?.(msg.conversation_id);
              }
              if (msg.turn_id !== activeTurnIdRef.current || msg.conversation_id !== activeConversationIdRef.current
                || pendingConversationSwitchRef.current) {
                if (msg.conversation_id !== activeConversationIdRef.current || pendingConversationSwitchRef.current) {
                  dirtyHistoryRef.current.add(msg.conversation_id);
                }
                paramsRef.current.onBackgroundHistorySaved?.(msg.conversation_id);
              } else {
                settleScreenTurn(msg.turn_id);
              }
            }
            break;

          case 'turn.cancelled': {
            if (speech.current?.scope.turnId === msg.turn_id) {
              if (msg.conversation_id && !speech.current.matches({ ...msg, conversation_id: msg.conversation_id })) break;
              closeSpeech(msg.reason ?? 'stopped');
            }
            const ending = msg.ending;
            if (msg.conversation_id !== null && finishReplacement(msg.conversation_id, msg.turn_id)
              && ending && msg.conversation_id === activeConversationIdRef.current) {
              setMessages((prev) => withFailedRetry(prev, ending, `SYSTEM ERROR: ${failedRetryText(ending)}`));
            }
            const task = endTask(msg.turn_id);
            const failed = task !== undefined && msg.reason === 'failed';
            const locallyStopped = task !== undefined && task.locallyCancelled === true && !task.started && msg.reason === 'stopped';
            if ((failed && !task.withdrawn) || locallyStopped) {
              restoreUnsentTask(task);
            }
            if (locallyStopped) {
              clearWatchdog();
              if (task.conversationId === activeConversationIdRef.current
                && !pendingConversationSwitchRef.current && !pendingWorldlineSwitchRef.current) {
                setIsThinking(false);
                setIsTurnActive(false);
                setIsSynthesizing(false);
                setActiveTool(null);
                setActiveNotice(null);
                setMessages((prev) => prev.filter((message) =>
                  message.id !== task.bubbleId && message.id !== `assist_${msg.turn_id}`
                ));
              }
              break;
            }
            if (msg.turn_id === activeTurnIdRef.current) {
              clearWatchdog();
              settleScreenTurn(msg.turn_id);
              break;
            }
            if (!task || task.conversationId !== activeConversationIdRef.current
              || pendingConversationSwitchRef.current || pendingWorldlineSwitchRef.current) break;
            if (task.started) {
              paramsRef.current.onBackgroundHistorySaved?.(task.conversationId);
            } else if (msg.reason !== 'withdrawn' && msg.reason !== 'erased') {
              setMessages((prev) => [
                ...prev.filter((message) => message.id !== `assist_${msg.turn_id}`),
                {
                  id: `err_${Date.now()}`, role: 'assistant', systemError: true,
                  content: failed ? 'SYSTEM ERROR: 这条消息没有发出，原文已放回输入框。' : 'SYSTEM ERROR: 这条消息没有发出，可以重新发送。',
                },
              ]);
            }
            break;
          }

          case 'config_applied': {
            // Backend may alias/normalize thinking controls; surface effective values
            // only when this socket still owns the matching provider/model context.
            const pending = pendingConfigAppliedRef.current;
            if (
              !pending
              || pending.epoch !== configAppliedEpochRef.current
              || pending.providerId !== paramsRef.current.providerId
              || pending.model !== paramsRef.current.model
              || (pending.conversationId || null) !== (paramsRef.current.conversationId || null)
            ) {
              break;
            }
            // Consume once: clear before callback so duplicate frames cannot reapply.
            pendingConfigAppliedRef.current = null;
            if (msg.reasoning_effort !== undefined) {
              const value = msg.reasoning_effort;
              paramsRef.current.onConfigApplied?.({
                reasoningEffort:
                  value === null || typeof value === 'string' ? value : undefined,
              });
            }
            break;
          }

          case 'status':
            if (msg.reason === 'vision_degraded' || msg.reason === 'history_trimmed') {
              paramsRef.current.onLeftOut?.(msg.reason);
            } else if (msg.notice) {
              setActiveNotice(msg.notice);
              clearWatchdog();
              watchdogTimerRef.current = window.setTimeout(() => {
                console.warn('Watchdog timed out (60s due to notice). Closing socket due to silence.');
                setStatus('ERROR');
                if (wsRef.current) {
                  wsRef.current.close();
                }
              }, 60000);
            } else {
              setActiveNotice(null);
            }
            if (msg.tool && typeof msg.reason === 'string' && msg.reason) {
              lookupMisses = [...lookupMisses, { tool: msg.tool, reason: msg.reason }];
              setActiveTool(null);
            } else if (msg.tool) {
              setActiveTool(msg.tool, typeof msg.query === 'string' ? msg.query : null);
            } else {
              setActiveTool(null);
            }
            if (msg.dsk === 'thinking') {
              setIsThinking(true);
              setIsTurnActive(true);
            } else if (msg.dsk === 'idle') {
              setIsThinking(false);
            }
            if (msg.tts === 'synthesizing') {
              setIsSynthesizing(Boolean(paramsRef.current.enableTts) && !voiceStoppedRef.current);
            } else if (msg.tts === 'idle') {
              setIsSynthesizing(false);
            }
            break;

          case 'error': {
            if (recoveryRequestId !== null) {
              pendingRuntimeRequestsRef.current.get(recoveryRequestId)?.({
                ok: false, requestId: recoveryRequestId, code: msg.code || 'unauthenticated', message: msg.message,
              });
              pendingRuntimeRequestsRef.current.delete(recoveryRequestId);
              recoveryRequestId = null;
            }
            if (typeof msg.code === 'string' && SEND_REJECTION_CODES.has(msg.code)) {
              const settled = unsettledRef.current.shift();
              if (settled?.line && !settled.onScreen) {
                hideLine(settled.line.id);
                settled.line.onRejected(true);
                break;
              }
              const rejectedSend = pendingSendRef.current;
              pendingSendRef.current = null;
              paramsRef.current.onSendSettled?.(false);
              clearWatchdog();
              setIsThinking(false);
              rejectedSend?.onRejected?.();
              if (msg.code === 'send_conversation_mismatch') {
                if (rejectedSend) {
                  setMessages((prev) => prev.filter((message) => message.id !== rejectedSend.id));
                }
                realignAfterThisFrame();
                break;
              }
              setStatus('READY');
              setMessages((prev) => [
                ...(rejectedSend ? prev.filter((message) => message.id !== rejectedSend.id) : prev),
                {
                  id: `err_${Date.now()}`, role: 'assistant', content: `SYSTEM ERROR: ${msg.message}`, systemError: true,
                },
              ]);
              break;
            }
            if (msg.code === 'turn_scope_mismatch') {
              realignAfterThisFrame();
              break;
            }
            if (authTarget && sessionStateRef.current !== 'ready') {
              const code = msg.code || (msg.message === '请求的会话不存在或不属于当前世界线。'
                ? 'conversation_not_found' : 'switch_failed');
              const accepted = paramsRef.current.onConversationSwitchError?.({
                conversationId: authTarget.conversationId,
                requestEpoch: authTarget.requestEpoch,
                code, message: msg.message, phase: 'auth',
              });
              if (accepted === false) break;
              clearConversationSwitchTimeout();
              rejectedAt = Date.now();
              sessionStateRef.current = 'rejected';
              setSessionState('rejected');
              rejectQueuedRuntimeRequests('unauthenticated');
              setRetry(null);
              setStatus('ERROR');
              if (code !== 'conversation_not_found') setMessages(prev => withError(prev, {
                id: `err_${Date.now()}`, role: 'assistant',
                content: `SYSTEM ERROR: ${msg.message}`, systemError: true, conversationEntryError: true,
              }));
              break;
            }
            if (pendingConversationSwitchRef.current && (
              msg.code === 'unauthenticated'
              || msg.message === '请先完成连接认证。'
              || sessionStateRef.current !== 'ready'
            )) {
              const pending = pendingConversationSwitchRef.current;
              const code = msg.code || 'unauthenticated';
              const accepted = paramsRef.current.onConversationSwitchError?.({
                conversationId: pending.conversationId,
                code,
                message: msg.message,
                requestEpoch: pending.requestEpoch,
                ...(pending.requestEpoch === undefined ? {} : { phase: 'switch' as const }),
              });
              if (accepted !== false) {
                clearConversationSwitchTimeout();
                pendingConversationSwitchRef.current = null;
                realignAfterThisFrame();
              }
              break;
            }
            if (sessionStateRef.current === 'unknown') {
              rejectedAt = Date.now();
              sessionStateRef.current = 'rejected';
              setSessionState('rejected');
              retryWithQueuedRuntime();
              rejectQueuedRuntimeRequests('unauthenticated');
              setRetry(null);
            }
            // Error clears watchdog
            clearWatchdog();
            setIsThinking(false);
            setIsTurnActive(false);
            setIsSynthesizing(false);
            setStatus(msg.recoverable === true ? 'READY' : 'ERROR');
            setActiveTool(null);
            setActiveNotice(null);
            setMessages((prev) => settleMessage(prev, activeAssistantMessageId));
            setMessages((prev) => withError(prev, {
              id: `err_${Date.now()}`,
              role: 'assistant',
              content: `SYSTEM ERROR: ${msg.message}`,
              systemError: true,
            }));
            break;
          }

          default:
            break;
        }
      };

      ws.onmessage = (event) => {
        if (wsRef.current !== ws) return;
        try {
          const msg = JSON.parse(event.data) as ChatServerMessage;
          const breaking = breakingInRef.current;
          if (!breaking) {
            receive(msg);
            return;
          }
          const settles = msg.type === 'turn.accepted'
            || (msg.type === 'error' && SEND_REJECTION_CODES.has(msg.code ?? ''));
          if (!settles) {
            breaking.frames.push(msg);
            return;
          }
          const taken = msg.type === 'turn.accepted' && msg.task_id === breaking.lineId;
          if (taken) {
            cutTurnsRef.current.add(breaking.turnId);
            if (speech.current?.scope.turnId === breaking.turnId) closeSpeech('cut_in');
            const snapshot = speechSnapshot.current;
            setMessages((prev) => withCutIn(prev.map((m) => m.role === 'assistant' && m.turnId === breaking.turnId
              ? spokenPrefix(m, breaking.said ?? Infinity, snapshot) : m), breaking.turnId));
          }
          receive(msg);
          if (pendingSendRef.current?.id === breaking.lineId) return;
          breakingInRef.current = null;
          if (!taken) speech.current?.resume();
          // The state of her last turn is not the state of this one.
          breaking.frames.filter((frame) => !taken || frame.type !== 'status').forEach(receive);
      } catch (err) {
        console.error('Failed to parse WebSocket message payload:', err);
      }
    };

    ws.onclose = (event) => {
      if (wsRef.current !== ws) return;
      closeSpeech('connection_closed');
      setSessionReady(false);
      clearConversationTurns();
      const isTerminalClose = event?.code === 4401 || event?.code === 4403 || event?.code === 4409;
      if (isTerminalClose) giveBackUnsettled();
      else keepUnsettled();
      const droppedSend = pendingSendRef.current;
      pendingSendRef.current = null;
      droppedSend?.onRejected?.();
      if (droppedSend) paramsRef.current.onSendSettled?.(false);
      tasksRef.current.clear();
      breakingInRef.current = null;
      cutTurnsRef.current.clear();
      watchedTaskRef.current = '';
      const turnWasActive = Boolean(activeTurnIdRef.current);
      stopHeartbeat();
      clearWatchdog();
      clearConversationSwitchTimeout();
      wsRef.current = null;
      recoverRuntimeRef.current = null;
      activeTurnIdRef.current = '';
      activeGenerationRef.current = -1;
      const refundedBudget = rejectedAt !== null && Date.now() - rejectedAt >= REJECTED_SESSION_STABLE_MS;
      const willExhaustRetries = !isTerminalClose && !refundedBudget && reconnectCountRef.current >= RECONNECT_ATTEMPTS;
      const closeErrorCode = event?.code === 4401
        ? 'unauthenticated'
        : (isTerminalClose || willExhaustRetries) ? 'conversation_switch_disconnected' : 'connection_closed';
      if (pendingConversationSwitchRef.current) {
        const pending = pendingConversationSwitchRef.current;
        pendingConversationSwitchRef.current = null;
        paramsRef.current.onConversationSwitchError?.({
          conversationId: pending.conversationId,
          code: closeErrorCode,
          requestEpoch: pending.requestEpoch,
          ...((isTerminalClose || willExhaustRetries) && pending.requestEpoch !== undefined
            ? { phase: 'switch' as const }
            : {}),
        });
      } else if (isTerminalClose || willExhaustRetries) {
        const pendingEntry = authTarget ?? (
          paramsRef.current.pendingConversation?.worldline === paramsRef.current.worldline
            ? paramsRef.current.pendingConversation
            : null
        );
        if (pendingEntry) {
          paramsRef.current.onConversationSwitchError?.({
            conversationId: pendingEntry.conversationId,
            code: closeErrorCode,
            requestEpoch: pendingEntry.requestEpoch,
            phase: 'switch',
          });
        }
      }
      rejectPendingRuntimeRequests('connection_closed');
      settleBlank();
      if (pendingWorldlineSwitchRef.current) {
        const pending = pendingWorldlineSwitchRef.current;
        pendingWorldlineSwitchRef.current = null;
        const restored = settleStreaming(pending.transcriptSnapshot);
        messagesRef.current = restored;
        setMessages(restored);
        setEmotion(pending.emotionSnapshot);
        activeConversationIdRef.current = pending.conversationSnapshot;
        paramsRef.current.onWorldlineSwitchError?.({
          worldline: pending.worldline,
          requestId: pending.requestId,
          code: 'connection_closed',
        });
      } else if (turnWasActive) {
        setIsThinking(false);
        setIsTurnActive(false);
        setIsSynthesizing(false);
        setMessages((prev) => withAbortNotice(
          droppedSend ? prev.filter((message) => message.id !== droppedSend.id) : prev,
        ));
      } else {
        setMessages((prev) => settleStreaming(
          droppedSend ? prev.filter((message) => message.id !== droppedSend.id) : prev,
        ));
      }
      setActiveTool(null);
      setActiveNotice(null);
      setIsThinking(false);
      setIsTurnActive(false);
      setIsSynthesizing(false);
      voiceStoppedRef.current = false;

      if (event?.code === 4401 || event?.code === 4403 || event?.code === 4409) {
        reconnectCountRef.current = 0;
        setStatus('CLOSED');
        setRetry(null);
        setReconnectStopReason(event.code === 4401 ? 'unauthorized' : event.code === 4403 ? 'forbidden' : 'replaced');
        return;
      }

      // Refund the budget only after a rejected socket stayed open for a stable interval.
      // Checking on close needs no timer and cannot turn immediate reject/close cycles into endless 1/5 retries.
      if (rejectedAt !== null && Date.now() - rejectedAt >= REJECTED_SESSION_STABLE_MS) {
        reconnectCountRef.current = 0;
      }

      // Attempt automatic reconnection up to RECONNECT_ATTEMPTS times (1, 2, 4, 8, 16 s).
      if (reconnectCountRef.current < RECONNECT_ATTEMPTS) {
        const delay = Math.pow(2, reconnectCountRef.current) * 1000;
        reconnectCountRef.current += 1;
        console.log(`Connection closed. Reconnecting in ${delay / 1000}s... (Attempt ${reconnectCountRef.current}/${RECONNECT_ATTEMPTS})`);
        setStatus('CLOSED');
        setRetry({ attempt: reconnectCountRef.current, max: RECONNECT_ATTEMPTS, exhausted: false });
        reconnectTimerRef.current = window.setTimeout(connect, delay);
      } else {
        // Nothing will retry any more: a socket error stays an error instead of being overwritten by the close.
        setStatus(errored ? 'ERROR' : 'CLOSED');
        setRetry({ attempt: reconnectCountRef.current, max: RECONNECT_ATTEMPTS, exhausted: true });
      }
    };

    ws.onerror = () => {
      if (wsRef.current !== ws) return;
      console.error('WebSocket Error');
      // The close that always follows decides the state: retrying, or ERROR once retries are exhausted.
      errored = true;
    };
    };
    openSocket();
  }, [clearSpeech, closeSpeech, disconnect, rejectPendingRuntimeRequests, rejectQueuedRuntimeRequests, sendRuntimeFrame, settleBlank]);

  /** A deliberate reconnect (user action or a conversation change) starts a fresh set of attempts. */
  const reconnect = useCallback(() => {
    if (!canConnectRef.current) return;
    reconnectCountRef.current = 0;
    connect();
  }, [connect]);

  /** The reply of hers that is running here, if the server would know it by name. */
  const runningTurnId = useCallback(() => {
    if (tasksRef.current.has(activeTurnIdRef.current)) return activeTurnIdRef.current;
    // One that went on while another conversation was open is known by the line that asked for it.
    const here = activeConversationIdRef.current;
    const waiting = conversationTurnsRef.current[here ?? '']?.queued ?? [];
    return [...tasksRef.current].find(([id, task]) => (
      task.conversationId === here && task.worldline === paramsRef.current.worldline && !waiting.includes(id)
    ))?.[0] ?? '';
  }, []);

  /** Where the person breaks into her: the running reply, or one whose voice is not through. */
  const cutHere = useCallback((finishing: boolean): ReplyCut | undefined => {
    const running = runningTurnId();
    const turnId = running || activeTurnIdRef.current;
    const current = speech.current;
    if (current && current.scope.conversationId === activeConversationIdRef.current
      && (!turnId || current.scope.turnId === turnId)) {
      const boundary = current.boundary(finishing);
      if (boundary) return { turn_id: current.scope.turnId, ...boundary };
    }
    const voice = turnId ? paramsRef.current.voiceOf?.(turnId) ?? null : null;
    if (!running && !voice?.left) return undefined;
    const said = messagesRef.current.find((message) => message.role === 'assistant' && message.turnId === turnId)?.segments?.length;
    return {
      turn_id: turnId,
      ...(said === undefined ? {} : { said }),
      ...(voice ? { heard: finishing ? voice.finishing : voice.through } : {}),
    };
  }, [runningTurnId]);

  /** Side-effect-free send gate shared with sendChat, so callers can decide before stopping voice. */
  const canSendChat = useCallback((content: string, attachmentIds?: readonly string[]) => {
    const pending = paramsRef.current.pendingConversation;
    if ((pending && confirmedConversationEpochRef.current !== pending.requestEpoch)
      || leaving()
      || sessionStateRef.current !== 'ready') return false;
    const turn = conversationTurnsRef.current[activeConversationIdRef.current ?? ''];
    const hasAttachments = Boolean(attachmentIds && attachmentIds.length > 0);
    if ((turn?.running && !runningTurnId()) || turn?.queued.length || pendingSendRef.current
      || replacements.current.has(activeConversationIdRef.current ?? '')
      || pendingRuntimeRequestsRef.current.size > 0
      || (!content.trim() && !hasAttachments)
      || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return false;
    return true;
  }, [runningTurnId]);

  const sendChat = useCallback((
    content: string,
    onAccepted?: () => void,
    onRejected?: (away?: boolean) => void,
    options?: {
      attachmentIds?: readonly string[]; attachments?: Message['attachments']; voicePreviewId?: string | null; lineId?: string;
    },
  ) => {
    const ws = wsRef.current;
    const attachmentIds = options?.attachmentIds?.filter(Boolean) ?? [];
    if (!canSendChat(content, attachmentIds) || !ws) return false;

    const text = content.trim();
    const conversationId = activeConversationIdRef.current;
    const id = options?.lineId ?? createRequestId('user');
    const cut = conversationId ? cutHere(true) : undefined;
    sendFrame(ws, {
      type: 'chat.send',
      content: text,
      conversation_id: conversationId || undefined,
      attachment_ids: attachmentIds.length ? attachmentIds : undefined,
      voice_preview_id: options?.voicePreviewId || undefined,
      send_id: conversationId ? id : undefined,
      cut,
    });
    if (cut && speech.current?.scope.turnId === cut.turn_id) speech.current.hold();
    if (cut) breakingInRef.current = { lineId: id, turnId: cut.turn_id, said: cut.said, frames: [] };
    pendingSendRef.current = { id, content: text, onAccepted, onRejected };
    unsettledRef.current.push({
      onScreen: true,
      line: conversationId ? {
        id, worldline: paramsRef.current.worldline, conversationId, content: text, attachments: options?.attachments ?? [],
        attachmentIds, voicePreviewId: options?.voicePreviewId ?? null, onRejected: (away) => onRejected?.(away),
      } : null,
    });
    if (options?.lineId) hideLine(options.lineId);
    setMessages((prev) => [
      ...prev,
      { id, role: 'user', content: text, ...(options?.attachments?.length ? { attachments: options.attachments } : {}) },
    ]);
    setIsThinking(true);
    startWatchdog();
    if (!options?.lineId) paramsRef.current.onLocalSend?.(id);
    return true;
  }, [canSendChat, cutHere, hideLine]);

  const showLine = useCallback((line: Omit<LeavingLine, 'id'>) => {
    const id = createRequestId('user');
    setLeavingLines((current) => [...current, { id, ...line }]);
    paramsRef.current.onLocalSend?.(id);
    return id;
  }, []);
  const leavingHere = useMemo(() => leavingLines.filter((line) => (
    line.conversationId === params.conversationId && line.worldline === params.worldline
  )), [leavingLines, params.conversationId, params.worldline]);
  const shownMessages = useMemo(() => (
    followSpeech(leavingHere.length ? [...messages, ...leavingHere.map(userLine)] : messages,
      speechWindow, params.conversationId ?? speechWindow?.conversationId, speechSnapshot.current)
  ), [messages, leavingHere, speechWindow, params.conversationId]);

  const stopVoice = useCallback(() => {
    speech.current?.textOnly('voice_stopped');
    clearSpeech();
    voiceStoppedRef.current = true;
    setIsSynthesizing(false);
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    sendFrame(wsRef.current, { type: 'voice.stop' });
  }, [clearSpeech]);

  const cancelTurn = useCallback(() => {
    // A line still on its way is taken back with everything else.
    const cut = pendingSendRef.current ? undefined : cutHere(false);
    if (pendingSendRef.current) pendingSendRef.current.cancelled = true;
    // Clear the watchdog before dropping identity: the server turn.cancelled
    // ACK can no longer match (and therefore clear) it afterwards.
    clearWatchdog();
    const cancelledTurnId = activeTurnIdRef.current;
    if (cancelledTurnId) {
      const task = tasksRef.current.get(cancelledTurnId);
      if (task) task.locallyCancelled = true;
    }
    activeTurnIdRef.current = '';
    activeGenerationRef.current = -1;
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    const silenced = cancelledTurnId || cut?.turn_id;
    if (silenced) cutTurnsRef.current.add(silenced);
    closeSpeech('stopped');
    voiceStoppedRef.current = true;
    // Keep partial content, but end streaming immediately so the bubble
    // never stays live when the ACK is ignored.
    const snapshot = speechSnapshot.current;
    if (silenced) {
      setMessages((prev) => prev.map((message) =>
        message.role === 'assistant' && message.turnId === silenced
          ? { ...withoutSubtitles(spokenPrefix(message, cut?.said ?? Infinity, snapshot), 'never'), streaming: false, ...(message.streaming && !hasReply(message) ? { ending: { reason: 'stopped' as const } } : {}) }
          : message
      ));
    }
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    sendFrame(wsRef.current, { type: 'turn.cancel', cut });
  }, [closeSpeech, cutHere]);

  const updateConfig = useCallback((patch: Partial<Omit<UseAmadeusWSParams, 'onAudioChunk'>>) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    
    // Map CamelCase to snake_case for Python backend API Contract
    const frame: ChatConfigUpdate = { type: 'config_update' };
    if (patch.systemPrompt !== undefined) frame.system_prompt = patch.systemPrompt;
    if (patch.worldline !== undefined) frame.worldline = patch.worldline;
    if (patch.enableTts !== undefined) frame.enable_tts = patch.enableTts;
    if (patch.sovitsUrl !== undefined) frame.sovits_url = patch.sovitsUrl;
    if (patch.reasoningEffort !== undefined) frame.reasoning_effort = patch.reasoningEffort;
    if (patch.identityMode !== undefined) {
      frame.default_identity_mode = patch.identityMode;
    }
    if (patch.selfName !== undefined) frame.self_name = patch.selfName;
    if (patch.model !== undefined) frame.model = patch.model;

    if (patch.reasoningEffort !== undefined || patch.model !== undefined) {
      const epoch = ++configAppliedEpochRef.current;
      pendingConfigAppliedRef.current = {
        epoch,
        providerId: paramsRef.current.providerId,
        model: patch.model ?? paramsRef.current.model,
        conversationId: paramsRef.current.conversationId ?? null,
      };
    }

    sendFrame(wsRef.current, frame);
  }, []);

  const setRuntime = useCallback((patch: SetRuntimeRequest): Promise<SetRuntimeResult> => {
    if (!canConnectRef.current) {
      return Promise.resolve({ ok: false, requestId: '', code: 'socket_not_ready' });
    }
    const ws = wsRef.current;
    return new Promise<SetRuntimeResult>((resolve) => {
      if (ws?.readyState === WebSocket.OPEN && sessionStateRef.current === 'ready') {
        sendRuntimeFrame(ws, patch, resolve);
      } else if (ws?.readyState === WebSocket.OPEN && sessionStateRef.current === 'rejected' && recoverRuntimeRef.current) {
        recoverRuntimeRef.current(patch, resolve);
      } else {
        queuedRuntimeRequestsRef.current.push({ patch, resolve });
      }
    });
  }, [sendRuntimeFrame]);

  const withdrawTurn = useCallback((taskId: string, text?: string) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return false;
    sendFrame(wsRef.current, { type: 'turn.withdraw', task_id: taskId });
    const task = tasksRef.current.get(taskId);
    const conversationId = activeConversationIdRef.current;
    if (task) {
      task.withdrawn = true;
      restoreUnsentTask(task);
    } else if (text && conversationId) {
      paramsRef.current.onUnsent?.({ worldline: paramsRef.current.worldline, conversationId, content: text });
    }
    return true;
  }, [restoreUnsentTask]);

  /** Local-only: drop the visible transcript after the selected conversation was deleted.
   *  The caller reconnects without a conversation id so the server opens an empty draft. */
  const resetToDraft = useCallback(() => {
    pendingSendRef.current = null;
    activeConversationIdRef.current = null;
    activeTurnIdRef.current = '';
    setIsTurnActive(false);
    messagesRef.current = [];
    setMessages([]);
    setEmotion('neutral');
  }, []);

  /** Goes to a blank page in this worldline. Nothing is created for it: a conversation begins with its first line. The
   *  replies running elsewhere, and her voice, go on. False when only a new connection can put the server there too. */
  const openBlankPage = useCallback((reasoningEffort?: string | null) => {
    clearWatchdog();
    clearConversationSwitchTimeout();
    pendingConversationSwitchRef.current = null;
    settleBlank();
    if (pendingWorldlineSwitchRef.current) return true;
    // A line sent just before is still answered, and taken up where it was said.
    const sent = pendingSendRef.current;
    resetToDraft();
    activeGenerationRef.current = -1;
    setIsThinking(false);
    setIsSynthesizing(false);
    setActiveTool(null);
    setActiveNotice(null);
    voiceStoppedRef.current = false;
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return true;
    if (sessionStateRef.current !== 'ready') return false;
    const worldline = paramsRef.current.worldline ?? 'steins_gate';
    const requestId = createRequestId('blank-page');
    try {
      sendFrame(ws, {
        type: 'worldline.switch', request_id: requestId, target_worldline: worldline, conversation_mode: 'draft',
        reasoning_effort: reasoningEffort ?? null,
      });
    } catch {
      return false;
    }
    pendingSendRef.current = sent;
    pendingBlankRef.current = { requestId, worldline };
    setBlankPending(true);
    blankTimerRef.current = window.setTimeout(() => {
      if (wsRef.current !== ws || pendingBlankRef.current?.requestId !== requestId || !canConnectRef.current) return;
      reconnectCountRef.current = 0;
      connect();
    }, CONVERSATION_SWITCH_TIMEOUT_MS);
    return true;
  }, [connect, resetToDraft, setActiveTool, settleBlank]);

  /** Drop only the local failed-entry notices; other systemError messages stay. */
  const clearConversationEntryErrors = useCallback(() => {
    const kept = messagesRef.current.filter((message) => !message.conversationEntryError);
    if (kept.length === messagesRef.current.length) return;
    messagesRef.current = kept;
    setMessages((prev) => prev.filter((message) => !message.conversationEntryError));
  }, []);

  const regenerate = useCallback(async (messageId: number) => {
    const cid = activeConversationIdRef.current;
    if (!cid || replacements.current.has(cid) || pendingSendRef.current) return;
    const pending: { turnId?: string } = {};
    replacements.current.set(cid, pending);
    setRegenerating([...replacements.current.keys()]);
    const { sessionId, worldline } = paramsRef.current;
    const query = new URLSearchParams({ session_id: sessionId || getOrCreateAmadeusSessionId(), worldline: worldline || 'steins_gate' });
    try {
      const response = await apiFetch(`/api/conversations/${encodeURIComponent(cid)}/regenerate?${query}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message_id: messageId }),
      });
      const result = await response.json();
      if (!response.ok || !result.turn_id) throw new Error(result.detail?.code);
      pending.turnId = result.turn_id;
    } catch (error) {
      if (replacements.current.get(cid) !== pending) return;
      finishReplacement(cid);
      paramsRef.current.onBackgroundHistorySaved?.(cid);
      if (cid === activeConversationIdRef.current) throw error;
    }
  }, []);

  const hydrateMessageIds = useCallback((rows: ReadonlyArray<HistoryMessageRow>, reconcile = false) => {
    setMessages((prev) => {
      const { next, changed, emotionFrom } = withHistoryIds(prev, rows, reconcile);
      if (emotionFrom) setEmotion(resolveConversationEmotion(undefined, emotionFrom));
      if (changed) messagesRef.current = next;
      return changed ? next : prev;
    });
  }, []);

  /** Remove truncated suffix messages (along with their in-memory marks) and refresh the portrait emotion. */
  const applyTruncate = useCallback((fromDbId: number) => {
    setMessages((prev) => {
      const retained = truncatedFrom(prev, fromDbId);
      messagesRef.current = retained;
      setEmotion(resolveConversationEmotion(undefined, retained));
      return retained;
    });
  }, []);

  const switchConversation = useCallback((
    conversationId: string,
    history: Message[],
    requestEpoch?: number,
    reasoningEffort?: string | null,
  ) => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN || sessionStateRef.current === 'rejected') {
      paramsRef.current.onConversationSwitchError?.({
        conversationId,
        code: 'socket_not_ready',
        requestEpoch,
      });
      return false;
    }
    const requestId = createRequestId('conversation-switch');
    clearWatchdog();
    clearConversationSwitchTimeout();
    activeTurnIdRef.current = '';
    activeGenerationRef.current = -1;
    voiceStoppedRef.current = false;
    pendingWorldlineSwitchRef.current = null;
    settleBlank();
    const pending = {
      requestId,
      conversationId,
      history,
      requestEpoch,
    };
    pendingConversationSwitchRef.current = pending;
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    try {
      sendFrame(ws, {
        type: 'conversation.switch',
        request_id: requestId,
        conversation_id: conversationId,
        reasoning_effort: reasoningEffort,
      });
    } catch {
      if (pendingConversationSwitchRef.current === pending) {
        pendingConversationSwitchRef.current = null;
      }
      paramsRef.current.onConversationSwitchError?.({
        conversationId,
        code: 'connection_closed',
        requestEpoch,
      });
      return false;
    }
    startConversationSwitchTimeout(() => {
      if (wsRef.current !== ws || pendingConversationSwitchRef.current !== pending) return;
      const accepted = paramsRef.current.onConversationSwitchError?.({
        conversationId: pending.conversationId,
        code: 'conversation_switch_timeout',
        requestEpoch: pending.requestEpoch,
        ...(pending.requestEpoch === undefined ? {} : { phase: 'switch' as const }),
      });
      if (accepted === false) return;
      pendingConversationSwitchRef.current = null;
      setSessionReady(false);
      window.setTimeout(() => {
        if (wsRef.current !== ws || !canConnectRef.current) return;
        reconnectCountRef.current = 0;
        connect();
      }, 0);
    });
    return true;
  }, [connect, settleBlank]);

  const switchWorldline = useCallback((
    worldline: Worldline,
    hostRequestId?: string,
    reasoningEffort?: string | null,
  ) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      paramsRef.current.onWorldlineSwitchError?.({
        worldline,
        requestId: hostRequestId,
        code: 'socket_not_ready',
      });
      return false;
    }
    // A rejected auth leaves the socket open with no server session, so a switch frame would never be ACKed.
    // The next auth frame carries the worldline, so the switch can commit locally.
    if (sessionStateRef.current === 'rejected') {
      if (hostRequestId) {
        paramsRef.current.onWorldlineSwitchError?.({ worldline, requestId: hostRequestId, code: 'session_rejected' });
        return false;
      }
      pendingWorldlineSwitchRef.current = null;
      activeConversationIdRef.current = null;
      setIsTurnActive(false);
      setMessages([]);
      messagesRef.current = [];
      setEmotion('neutral');
      paramsRef.current.onWorldlineSwitched?.({ worldline });
      return true;
    }
    const requestId = hostRequestId || createRequestId('worldline-switch');
    const sourceConversation = pendingWorldlineSwitchRef.current
      ? pendingWorldlineSwitchRef.current.conversationSnapshot
      : activeConversationIdRef.current;
    clearWatchdog();
    activeTurnIdRef.current = '';
    activeGenerationRef.current = -1;
    activeConversationIdRef.current = null;
    closeSpeech('worldline_changed');
    voiceStoppedRef.current = true;
    clearConversationSwitchTimeout();
    pendingConversationSwitchRef.current = null;
    settleBlank();
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    const current = messagesRef.current;
    const inheritedEmotion = pendingWorldlineSwitchRef.current?.emotionSnapshot;
    const emotionSnapshot = current.length > 0 ? emotionRef.current : (inheritedEmotion ?? emotionRef.current);
    setEmotion('neutral');
    // Snapshot then clear immediately so the target worldline UI never shows foreign transcript.
    // Capture synchronously (messagesRef) so pending is set before the switch frame is sent.
    // If a prior pending switch left messages empty, inherit its snapshot for the newest request.
    const cloneMessages = (rows: Message[]) => rows.map((message) => ({
      ...message,
      segments: message.segments ? message.segments.map((segment) => ({ ...segment })) : message.segments,
    }));
    const inherited = pendingWorldlineSwitchRef.current?.transcriptSnapshot;
    const transcriptSnapshot = current.length > 0
      ? cloneMessages(current)
      : (inherited ? cloneMessages(inherited) : []);
    pendingWorldlineSwitchRef.current = {
      requestId, worldline, transcriptSnapshot, emotionSnapshot, conversationSnapshot: sourceConversation,
    };
    setMessages([]);
    messagesRef.current = [];
    sendFrame(wsRef.current, {
      type: 'worldline.switch',
      request_id: requestId,
      target_worldline: worldline,
      conversation_mode: 'draft',
      reasoning_effort: reasoningEffort ?? null,
    });
    return true;
  }, [closeSpeech, settleBlank]);

  // Connect on mount (or once enabled), disconnect on unmount. A workstation drawn ahead under the login terminal
  // stays disconnected until the login unlocks it.
  const enabled = params.enabled !== false;
  useEffect(() => {
    if (!enabled) {
      canConnectRef.current = false;
      return undefined;
    }
    canConnectRef.current = true;
    connect();
    return () => {
      canConnectRef.current = false;
      disconnect();
    };
  }, [enabled, connect, disconnect]);

  return {
    status,
    sessionState,
    messages: shownMessages,
    isThinking,
    isTurnActive,
    isSynthesizing,
    pendingSpeech,
    activeTool,
    activeQuery,
    activeNotice,
    emotion: speechWindow?.conversationId === params.conversationId ? speechWindow?.emotion ?? emotion : emotion,
    conversationTurns,
    regenerate,
    regenerating: regenerating.includes(params.conversationId ?? ''),
    withdrawTurn,
    sendChat,
    showLine,
    hideLine,
    sendElsewhere,
    lineLeaving: leavingHere.length > 0,
    stopVoice,
    cancelTurn,
    updateConfig,
    setRuntime,
    reconnect,
    retry,
    reconnectStopReason,
    resetToDraft,
    openBlankPage,
    blankPending,
    clearConversationEntryErrors,
    hydrateMessageIds,
    applyTruncate,
    canSendChat,
    switchConversation,
    switchWorldline,
    wsRef
  };
}
