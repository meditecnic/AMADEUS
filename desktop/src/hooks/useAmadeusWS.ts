import { apiFetch, wsUrl, wsProtocols } from '../apiBase';
import { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import type { Sheet } from '../workstation/stage2/types';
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
import { SEND_REJECTION_CODES, createRequestId, getOrCreateAmadeusSessionId, runtimeFields } from './amadeusWS/session';
import {
  settleMessage,
  settleStreaming,
  truncatedFrom,
  withAbortNotice,
  withDrawnSheets,
  withHistoryIds,
  withLastTranslation,
  withReplyStarted,
  withSegment,
  withTurnTranslation,
  withHandover,
} from './amadeusWS/transcript';
import type {
  PendingConversationTarget,
  UseAmadeusWSParams,
  WSStatus,
  Message,
  HistoryMessageRow,
  ConversationTurnState,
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

export function useAmadeusWS(params: UseAmadeusWSParams): UseAmadeusWSReturn {
  const [status, setStatus] = useState<WSStatus>('CLOSED');
  /** An open socket is not a usable session: 'unknown' after open, 'ready' only on the server's session.ready
   *  (sent after auth + lease), 'rejected' when an error frame arrives before that. */
  const [sessionState, setSessionState] = useState<'unknown' | 'ready' | 'rejected'>('unknown');
  const sessionStateRef = useRef<'unknown' | 'ready' | 'rejected'>('unknown');
  const setSessionReady = (ready: boolean) => {
    sessionStateRef.current = ready ? 'ready' : 'unknown';
    setSessionState(sessionStateRef.current);
  };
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

  const lastSentenceIdRef = useRef<number>(-1);
  const pendingSendRef = useRef<{
    id: string;
    content: string;
    onAccepted?: () => void;
    onRejected?: () => void;
    cancelled?: true;
  } | null>(null);
  const activeTurnIdRef = useRef<string>('');
  const tasksRef = useRef(new Map<string, {
    conversationId: string; worldline: string; bubbleId: string; queued: boolean; started: boolean;
    content: string; onRejected?: () => void; withdrawn?: true;
  }>());
  const replacements = useRef(new Map<string, { turnId?: string }>());
  const [regenerating, setRegenerating] = useState<string[]>([]);
  const finishReplacement = (cid: string, id?: string) => {
    const pending = replacements.current.get(cid);
    if (!pending || (id && pending.turnId && id !== pending.turnId) || (id && tasksRef.current.has(id))) return false;
    replacements.current.delete(cid);
    setRegenerating([...replacements.current.keys()]);
    return true;
  };
  const watchedTaskRef = useRef('');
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
    worldline: 'steins_gate' | 'beta';
    /** Pre-switch transcript for one pending switch; discarded on ACK, restored on correlated error. */
    transcriptSnapshot: Message[];
    emotionSnapshot: AmadeusEmotion;
    conversationSnapshot: string | null;
  } | null>(null);
  const pendingRuntimeRequestsRef = useRef(new Map<string, (result: SetRuntimeResult) => void>());
  const queuedRuntimeRequestsRef = useRef<Array<{
    patch: SetRuntimeRequest;
    resolve: (result: SetRuntimeResult) => void;
  }>>([]);
  const recoverRuntimeRef = useRef<((patch: SetRuntimeRequest, resolve: (result: SetRuntimeResult) => void) => void) | null>(null);
  const sendRuntimeFrame = useCallback((
    ws: WebSocket,
    patch: SetRuntimeRequest,
    resolve: (result: SetRuntimeResult) => void,
  ) => {
    const requestId = createRequestId('runtime');
    const frame = { type: 'session.set_runtime', request_id: requestId, ...runtimeFields(patch) };
    pendingRuntimeRequestsRef.current.set(requestId, resolve);
    try {
      ws.send(JSON.stringify(frame));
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
    paramsRef.current = params;
    const nextKey = `${params.providerId || ''}|${params.model}|${params.conversationId || ''}`;
    if (nextKey !== configContextKeyRef.current) {
      configContextKeyRef.current = nextKey;
      invalidatePendingConfigApplied();
    }
  }, [params, invalidatePendingConfigApplied]);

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
  /** Legacy v1 per-send degradation flag (text_chunk has no turn identity). */
  const audioDegradedNotifiedRef = useRef(false);
  /** B1 v2: dedup bound to the server-accepted {turn_id, generation}, never to sendChat. */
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
        wsRef.current.send(JSON.stringify({ type: 'ping' }));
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
    voiceStoppedRef.current = false;
    audioDegradedNotifiedRef.current = false;
    audioDegradedV2Ref.current = null;
    pendingSendRef.current = null;
    tasksRef.current.clear();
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
    rejectPendingRuntimeRequests('connection_closed');
    if (!preserveUnsentRuntime) rejectQueuedRuntimeRequests('socket_not_ready');
    setActiveTool(null);
    setActiveNotice(null);
    if (!pendingWorldline) setMessages(settleStreaming);
  }, [rejectPendingRuntimeRequests, rejectQueuedRuntimeRequests]);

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
        const authFrame = {
          type: 'auth',
          ...(conversationId
            ? { conversation_id: conversationId, conversation_mode: 'history' as const }
            : { conversation_mode: 'draft' as const }),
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
          protocol_version: 2,
        };
        ws.send(JSON.stringify(authFrame));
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
          pendingRuntimeRequestsRef.current.set(requestId, resolve);
          setSessionReady(false);
          try {
            ws.send(JSON.stringify({ ...authFrame, runtime_update: { ...runtimeFields(patch), request_id: requestId } }));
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
      const endTask = (turnId: string) => {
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

      ws.onmessage = (event) => {
        if (wsRef.current !== ws) return;
        try {
          const msg = JSON.parse(event.data);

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
                setEmotion(msg.emotion as AmadeusEmotion);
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
                ...('reasoning_effort' in msg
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
              messagesRef.current = pending.history;
              setMessages(pending.history);
              setEmotion(resolveConversationEmotion(msg.emotion, pending.history));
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
              ...('reasoning_effort' in msg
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
            const pending = pendingSendRef.current;
            if (!pending || typeof msg.task_id !== 'string' || typeof msg.conversation_id !== 'string') break;
            pendingSendRef.current = null;
            const queued = msg.queued === true;
            tasksRef.current.set(msg.task_id, {
              conversationId: msg.conversation_id, worldline: msg.worldline, bubbleId: pending.id, queued, started: false,
              content: pending.content, onRejected: pending.onRejected,
            });
            clearWatchdog();
            const draftFirstSend = !activeConversationIdRef.current && !pendingConversationSwitchRef.current
              && !pendingWorldlineSwitchRef.current;
            if (draftFirstSend) {
              activeConversationIdRef.current = msg.conversation_id;
              paramsRef.current.onTurnStarted?.(msg.conversation_id);
            }
            if (queued) {
              const previous = conversationTurnsRef.current[msg.conversation_id];
              const current = { ...conversationTurnsRef.current, [msg.conversation_id]: {
                running: previous?.running ?? false,
                queued: [...(previous?.queued ?? []), msg.task_id],
                queuedTexts: { ...previous?.queuedTexts, [msg.task_id]: pending.content },
              } };
              conversationTurnsRef.current = current;
              setConversationTurns(current);
              setIsThinking(false);
              setMessages((prev) => prev.filter((message) => message.id !== pending.id));
              if (pending.cancelled) {
                ws.send(JSON.stringify({ type: 'turn.withdraw', task_id: msg.task_id }));
              } else {
                pending.onAccepted?.();
              }
              break;
            }
            if (pending.cancelled) {
              setIsThinking(false);
              pending.onRejected?.();
              break;
            }
            activeTurnIdRef.current = msg.task_id;
            activeTurnNeedsHistory = false;
            activeAssistantMessageId = `assist_${msg.task_id}`;
            lookupMisses = [];
            lastSentenceIdRef.current = -1;
            voiceStoppedRef.current = false;
            audioDegradedNotifiedRef.current = false;
            watchedTaskRef.current = msg.task_id;
            startWatchdog();
            setIsThinking(true);
            setIsTurnActive(true);
            setMessages((prev) => withReplyStarted(prev, pending.id, msg.task_id, activeAssistantMessageId));
            pending.onAccepted?.();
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
            if (msg.conversation_id === activeConversationIdRef.current
              && !pendingConversationSwitchRef.current && !pendingWorldlineSwitchRef.current) {
              setIsTurnActive(msg.running === true);
            }
            break;
          }

          case 'turn.started': {
            if (pendingWorldlineSwitchRef.current) break;
            if (paramsRef.current.pendingConversation
              && confirmedConversationEpochRef.current !== paramsRef.current.pendingConversation.requestEpoch) break;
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
            lastSentenceIdRef.current = -1;
            voiceStoppedRef.current = false;
            audioDegradedNotifiedRef.current = false;
            // Authoritative new round: bind v2 dedup identity to the accepted turn.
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
              setEmotion(msg.emotion as UseAmadeusWSReturn['emotion']);
            }
            setMessages((prev) => withSegment(prev, activeAssistantMessageId, msg));
            break;
          }

          case 'segment.audio':
            if (
              msg.turn_id === activeTurnIdRef.current &&
              msg.generation === activeGenerationRef.current &&
              !voiceStoppedRef.current &&
              paramsRef.current.onAudioChunk && msg.data
            ) {
              paramsRef.current.onAudioChunk(msg.segment_id, msg.data);
            }
            break;

          case 'segment.audio_error': {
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
            if (
              msg.turn_id !== activeTurnIdRef.current ||
              msg.generation !== activeGenerationRef.current
            ) break;
            setMessages((prev) => withTurnTranslation(prev, activeAssistantMessageId, msg.content || ''));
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

          case 'memory.recorded': {
            // Arrives seconds after turn.completed, so only the conversation is checked here;
            // a turn id that is no longer on screen finds no line and is dropped.
            const parsed = parseMemoryRecorded(msg);
            if (!parsed || parsed.conversationId !== activeConversationIdRef.current) break;
            setMessages((prev) => attachRecorded(prev, parsed.turnId, parsed.changes));
            break;
          }

          case 'turn.completed': {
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
              setMessages((prev) => withHandover(settleMessage(prev, activeAssistantMessageId), activeAssistantMessageId, sheets, missed));
            }
            paramsRef.current.onTurnCompleted?.(activeTurnNeedsHistory);
            break;
          }

          case 'turn.history_saved':
            if (typeof msg.turn_id === 'string' && typeof msg.conversation_id === 'string') {
              const replaced = finishReplacement(msg.conversation_id, msg.turn_id);
              endTask(msg.turn_id);
              if (msg.conversation_id === activeConversationIdRef.current) {
                setMessages((prev) => prev.map((message) =>
                  message.role === 'assistant' && message.turnId === msg.turn_id && message.streaming
                    ? { ...message, streaming: false } : message
                ));
                if (replaced) paramsRef.current.onTurnHistorySaved?.(msg.conversation_id, true);
                else paramsRef.current.onTurnHistorySaved?.(msg.conversation_id);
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
            finishReplacement(msg.conversation_id, msg.turn_id);
            const task = endTask(msg.turn_id);
            const failed = task !== undefined && msg.reason === 'failed';
            if (failed && !task.withdrawn) {
              if (task.onRejected) task.onRejected();
              else paramsRef.current.onUnsent?.({
                worldline: task.worldline, conversationId: task.conversationId, content: task.content,
              });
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
            if ('reasoning_effort' in msg) {
              const value = msg.reasoning_effort;
              paramsRef.current.onConfigApplied?.({
                reasoningEffort:
                  value === null || typeof value === 'string' ? value : undefined,
              });
            }
            break;
          }

          case 'status':
            if (msg.reason === 'vision_degraded') {
              paramsRef.current.onVisionDegraded?.();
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

          case 'text_chunk':
            pendingSendRef.current?.onAccepted?.();
            pendingSendRef.current = null;
            startWatchdog();
            setIsThinking(false);
            setActiveTool(null);
            setActiveNotice(null);
            if (
              msg.emotion &&
              ALLOWED_EMOTIONS.has(msg.emotion) &&
              typeof msg.sentence_id === 'number' &&
              msg.sentence_id !== lastSentenceIdRef.current
            ) {
              lastSentenceIdRef.current = msg.sentence_id;
              setEmotion(msg.emotion as UseAmadeusWSReturn['emotion']);
            }
            if (msg.audio_degraded && paramsRef.current.onAudioDegraded) {
              if (!audioDegradedNotifiedRef.current) {
                audioDegradedNotifiedRef.current = true;
                paramsRef.current.onAudioDegraded(msg.degraded_reason || 'unknown');
              }
            }
            setMessages((prev) => {
              const lastMsg = prev[prev.length - 1];
              if (lastMsg && lastMsg.role === 'assistant' && lastMsg.id === activeAssistantMessageId) {
                const updatedContent = lastMsg.content.includes(msg.content)
                  ? lastMsg.content
                  : lastMsg.content + msg.content;
                const updatedEmotion = msg.emotion && ALLOWED_EMOTIONS.has(msg.emotion)
                  ? (msg.emotion as Message['emotion'])
                  : lastMsg.emotion;
                return [
                  ...prev.slice(0, -1),
                  { ...lastMsg, content: updatedContent, emotion: updatedEmotion }
                ];
              } else {
                activeAssistantMessageId = `assist_${Date.now()}`;
                const initialEmotion = msg.emotion && ALLOWED_EMOTIONS.has(msg.emotion)
                  ? (msg.emotion as Message['emotion'])
                  : 'neutral';
                return [
                  ...prev,
                  { id: activeAssistantMessageId, role: 'assistant', content: msg.content, emotion: initialEmotion }
                ];
              }
            });
            break;

          case 'audio_chunk':
            if (paramsRef.current.onAudioChunk && msg.data) {
              paramsRef.current.onAudioChunk(msg.sentence_id, msg.data);
            }
            break;

          case 'translation':
            // Translation arrives at the end of the streaming lifecycle, clear watchdog
            clearWatchdog();
            setIsThinking(false);
            setIsTurnActive(false);
            setIsSynthesizing(false);
            setActiveTool(null);
            setActiveNotice(null);
            setMessages((prev) => withLastTranslation(prev, msg.content));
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
              const rejectedSend = pendingSendRef.current;
              pendingSendRef.current = null;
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
              if (code !== 'conversation_not_found') setMessages(prev => [...prev, {
                id: `err_${Date.now()}`, role: 'assistant',
                content: `SYSTEM ERROR: ${msg.message}`, systemError: true, conversationEntryError: true,
              }]);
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
            setMessages((prev) => [
              ...prev,
              {
                id: `err_${Date.now()}`,
                role: 'assistant',
                content: `SYSTEM ERROR: ${msg.message}`,
                systemError: true,
              }
            ]);
            break;
          }

          default:
            break;
        }
      } catch (err) {
        console.error('Failed to parse WebSocket message payload:', err);
      }
    };

    ws.onclose = (event) => {
      if (wsRef.current !== ws) return;
      setSessionReady(false);
      clearConversationTurns();
      const droppedSend = pendingSendRef.current;
      pendingSendRef.current = null;
      droppedSend?.onRejected?.();
      tasksRef.current.clear();
      watchedTaskRef.current = '';
      const turnWasActive = Boolean(activeTurnIdRef.current);
      stopHeartbeat();
      clearWatchdog();
      clearConversationSwitchTimeout();
      wsRef.current = null;
      recoverRuntimeRef.current = null;
      activeTurnIdRef.current = '';
      activeGenerationRef.current = -1;
      const isTerminalClose = event?.code === 4401 || event?.code === 4403 || event?.code === 4409;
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
  }, [disconnect, rejectPendingRuntimeRequests, rejectQueuedRuntimeRequests, sendRuntimeFrame]);

  /** A deliberate reconnect (user action or a conversation change) starts a fresh set of attempts. */
  const reconnect = useCallback(() => {
    if (!canConnectRef.current) return;
    reconnectCountRef.current = 0;
    connect();
  }, [connect]);

  /** Side-effect-free send gate shared with sendChat, so callers can decide before stopping voice. */
  const canSendChat = useCallback((content: string, attachmentIds?: readonly string[]) => {
    const pending = paramsRef.current.pendingConversation;
    if ((pending && confirmedConversationEpochRef.current !== pending.requestEpoch)
      || pendingConversationSwitchRef.current || pendingWorldlineSwitchRef.current
      || sessionStateRef.current !== 'ready') return false;
    const turn = conversationTurnsRef.current[activeConversationIdRef.current ?? ''];
    const hasAttachments = Boolean(attachmentIds && attachmentIds.length > 0);
    if (turn?.running || turn?.queued.length || pendingSendRef.current
      || pendingRuntimeRequestsRef.current.size > 0
      || (!content.trim() && !hasAttachments)
      || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return false;
    return true;
  }, []);

  const sendChat = useCallback((
    content: string,
    onAccepted?: () => void,
    onRejected?: () => void,
    options?: { attachmentIds?: readonly string[]; attachments?: Message['attachments']; voicePreviewId?: string | null },
  ) => {
    const ws = wsRef.current;
    const attachmentIds = options?.attachmentIds?.filter(Boolean) ?? [];
    if (!canSendChat(content, attachmentIds) || !ws) return false;

    const text = content.trim();
    const conversationId = activeConversationIdRef.current;
    ws.send(JSON.stringify({
      type: 'chat.send',
      content: text,
      ...(conversationId ? { conversation_id: conversationId } : {}),
      ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
      ...(options?.voicePreviewId ? { voice_preview_id: options.voicePreviewId } : {}),
    }));
    const id = createRequestId('user');
    pendingSendRef.current = { id, content: text, onAccepted, onRejected };
    setMessages((prev) => [
      ...prev,
      { id, role: 'user', content: text, ...(options?.attachments?.length ? { attachments: options.attachments } : {}) },
    ]);
    setIsThinking(true);
    startWatchdog();
    audioDegradedNotifiedRef.current = false;
    paramsRef.current.onLocalSend?.(id);
    return true;
  }, [canSendChat]);

  const stopVoice = useCallback(() => {
    voiceStoppedRef.current = true;
    setIsSynthesizing(false);
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(JSON.stringify({ type: 'voice.stop' }));
  }, []);

  const cancelTurn = useCallback(() => {
    if (pendingSendRef.current) pendingSendRef.current.cancelled = true;
    // Clear the watchdog before dropping identity: the server turn.cancelled
    // ACK can no longer match (and therefore clear) it afterwards.
    clearWatchdog();
    const cancelledTurnId = activeTurnIdRef.current;
    activeTurnIdRef.current = '';
    activeGenerationRef.current = -1;
    setIsThinking(false);
    setIsTurnActive(false);
    setIsSynthesizing(false);
    voiceStoppedRef.current = true;
    // Keep partial content, but end streaming immediately so the bubble
    // never stays live when the ACK is ignored.
    if (cancelledTurnId) {
      setMessages((prev) => prev.map((message) =>
        message.role === 'assistant' && message.turnId === cancelledTurnId ? { ...message, streaming: false } : message
      ));
    }
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(JSON.stringify({ type: 'turn.cancel' }));
  }, []);

  const updateConfig = useCallback((patch: Partial<Omit<UseAmadeusWSParams, 'onAudioChunk'>>) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    
    // Map CamelCase to snake_case for Python backend API Contract
    const mappedPatch: Record<string, any> = {};
    if (patch.systemPrompt !== undefined) mappedPatch.system_prompt = patch.systemPrompt;
    if (patch.worldline !== undefined) mappedPatch.worldline = patch.worldline;
    if (patch.enableTts !== undefined) mappedPatch.enable_tts = patch.enableTts;
    if (patch.sovitsUrl !== undefined) mappedPatch.sovits_url = patch.sovitsUrl;
    if (patch.reasoningEffort !== undefined) mappedPatch.reasoning_effort = patch.reasoningEffort;
    if (patch.identityMode !== undefined) {
      mappedPatch.default_identity_mode = patch.identityMode;
    }
    if (patch.selfName !== undefined) mappedPatch.self_name = patch.selfName;
    if (patch.model !== undefined) mappedPatch.model = patch.model;

    if (patch.reasoningEffort !== undefined || patch.model !== undefined) {
      const epoch = ++configAppliedEpochRef.current;
      pendingConfigAppliedRef.current = {
        epoch,
        providerId: paramsRef.current.providerId,
        model: patch.model ?? paramsRef.current.model,
        conversationId: paramsRef.current.conversationId ?? null,
      };
    }

    // Send config_update frame
    const configUpdateFrame = {
      type: 'config_update',
      ...mappedPatch
    };
    wsRef.current.send(JSON.stringify(configUpdateFrame));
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

  const sendDebugTts = useCallback((emotion: string, text: string) => {
    if (!text.trim() || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(JSON.stringify({ type: 'tts_debug', emotion, content: text.trim() }));
  }, []);

  const withdrawTurn = useCallback((taskId: string) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return false;
    wsRef.current.send(JSON.stringify({ type: 'turn.withdraw', task_id: taskId }));
    const task = tasksRef.current.get(taskId);
    if (task) task.withdrawn = true;
    return true;
  }, []);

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
      ws.send(JSON.stringify({
        type: 'conversation.switch',
        request_id: requestId,
        conversation_id: conversationId,
        ...(reasoningEffort !== undefined ? { reasoning_effort: reasoningEffort } : {}),
      }));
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
  }, [connect]);

  const switchWorldline = useCallback((
    worldline: 'steins_gate' | 'beta',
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
    voiceStoppedRef.current = true;
    clearConversationSwitchTimeout();
    pendingConversationSwitchRef.current = null;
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
    wsRef.current.send(JSON.stringify({
      type: 'worldline.switch',
      request_id: requestId,
      target_worldline: worldline,
      conversation_mode: 'draft',
      reasoning_effort: reasoningEffort ?? null,
    }));
    return true;
  }, []);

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
    messages,
    isThinking,
    isTurnActive,
    isSynthesizing,
    activeTool,
    activeQuery,
    activeNotice,
    emotion,
    conversationTurns,
    regenerate,
    regenerating: regenerating.includes(params.conversationId ?? ''),
    withdrawTurn,
    sendChat,
    stopVoice,
    cancelTurn,
    sendDebugTts,
    updateConfig,
    setRuntime,
    reconnect,
    retry,
    reconnectStopReason,
    resetToDraft,
    clearConversationEntryErrors,
    hydrateMessageIds,
    applyTruncate,
    canSendChat,
    switchConversation,
    switchWorldline,
    wsRef
  };
}
