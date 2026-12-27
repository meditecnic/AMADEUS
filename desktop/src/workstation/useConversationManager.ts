import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react';
import { conversationTitle } from '../conversationTitle';
import { apiFetch } from '../apiBase';
import type { ConversationSummary } from '../components/HistorySidebar';
import { normalizeIdentityMode, type IdentityMode } from '../components/SettingsModal';
import type {
  HistoryMessageRow,
  Message,
  PendingConversationTarget,
  WSStatus,
} from '../hooks/useAmadeusWS';
import { parseLeadingEmotion, stripHistoryEmotionTags } from './emotion';
import { createErrorText } from './errorCopy';
import { conversationNo, conversationNumbers, inListOrder } from './numbering';
import { readStoredThinking } from './thinkingStorage';
import { useUnreadReplies } from './unreadReplies';

type Worldline = 'steins_gate' | 'beta';

function displayConversation(row: ConversationSummary): ConversationSummary {
  return { ...row, title: conversationTitle(row.title, row.title_source) };
}

function useConversationSearch(
  sessionId: string, worldline: Worldline, query: string, conversations: ConversationSummary[], clearing: boolean,
) {
  const [result, setResult] = useState<{
    key: string; rows: ConversationSummary[]; failed?: boolean;
  }>();
  const key = query && new URLSearchParams({ session_id: sessionId, worldline, query }).toString();
  useEffect(() => {
    setResult((prev) => (!key || clearing || prev?.key !== key ? undefined : prev));
    if (!key || clearing) return;
    const controller = new AbortController();
    const { signal } = controller;
    const search = async () => {
      try {
        const response = await apiFetch(`/api/conversations?${key}`, { signal });
        if (!response.ok) throw new Error('Search failed');
        const rows = (await response.json() as ConversationSummary[]).map(displayConversation);
        if (!signal.aborted) setResult({ key, rows });
      } catch {
        if (!signal.aborted) setResult({ key, rows: [], failed: true });
      }
    };
    const timer = window.setTimeout(() => { void search(); }, 180);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [key, conversations, clearing]);
  if (!key) return undefined;
  if (clearing || result?.key !== key) return { rows: [], status: '正在搜索…' };
  return { rows: result.rows, status: result.failed ? '搜索失败，请稍后再试。' : undefined };
}

class HistoryPending extends Error {}

/** The server lists this many conversations at most. */
const LIST_LIMIT = 200;

async function readHistory(url: string, isCurrent: () => boolean, onPending?: () => void) {
  const delays = [150, 300, 600, 1200, 2400, 4800];
  for (let attempt = 0; isCurrent(); attempt++) {
    const response = await apiFetch(url);
    if (response.status !== 409) return response;
    const body = await response.clone().json().catch(() => null);
    if (body?.detail?.code !== 'conversation_erasure_pending') return response;
    if (!isCurrent()) return null;
    if (attempt === delays.length) throw new HistoryPending();
    if (attempt === 0) onPending?.();
    await new Promise(resolve => setTimeout(resolve, delays[attempt]));
  }
  return null;
}

export type ConversationEntry = PendingConversationTarget & {
  conversation: ConversationSummary;
  switchDispatched: boolean;
};

export type ConversationCreateResult =
  | { status: 'failed' }
  | {
      status: 'created';
      conversation: ConversationSummary;
      requestEpoch: number;
      entered: Promise<boolean>;
    };

export type ConversationEntryOptions = { onCreated?: (conversationId: string) => void };

export interface ConversationManagerBridge {
  status: WSStatus;
  sessionState: 'unknown' | 'ready' | 'rejected' | undefined;
  turnActive: boolean;
  isSynthesizing: boolean;
  hasStreamingMessages: boolean;
  draftProviderId: string;
  model: string;
  defaultIdentityMode: IdentityMode;
  presentationScope: string;
  presentationScopeRef: MutableRefObject<string | null>;
  switchConversation: (
    conversationId: string,
    history: Message[],
    requestEpoch?: number,
    reasoningEffort?: string | null,
  ) => boolean;
  cancelTurn: () => void;
  resetToDraft?: () => void;
  openBlankPage?: () => boolean;
  hydrateMessageIds?: (rows: ReadonlyArray<HistoryMessageRow>, reconcile?: boolean) => void;
  invalidatePendingRuntime: () => void;
  speakingConversationId?: string;
  stopAllPlayback: () => void;
  cancelPendingScroll: () => void;
  clearLocalSend: () => void;
  onDraftConversationDeleted: (deletedScope: string, wasActive: boolean) => void;
}

export interface ConversationManagerController {
  conversations: ConversationSummary[];
  conversationsRef: MutableRefObject<ConversationSummary[]>;
  activeConversationId: string | null;
  activeConversationIdRef: MutableRefObject<string | null>;
  activeConversation: ConversationSummary | undefined;
  activeConversationNo: number | undefined;
  numberOf: (id: string) => string | undefined;
  searchResults: ReturnType<typeof useConversationSearch>;
  conversationSearch: string;
  setConversationSearch: (query: string) => void;
  conversationBusy: boolean;
  setConversationBusy: (busy: boolean) => void;
  conversationListFailed: boolean;
  conversationListWorldline: Worldline | null;
  deletedRefreshWorldline: string | null;
  setDeletedRefreshWorldline: (wl: string | null) => void;
  conversationCreateError: string | null;
  setConversationCreateError: (error: string | null) => void;
  conversationOpenError: string | null;
  setConversationOpenError: (error: string | null) => void;
  pendingConversation: ConversationEntry | null;
  pendingConversationRef: MutableRefObject<ConversationEntry | null>;
  conversationEpochRef: MutableRefObject<number>;
  conversationReconnectEpoch: number | null;
  setConversationReconnectEpoch: (epoch: number | null) => void;
  draftReconnectScope: string | null;
  setDraftReconnectScope: (scope: string | null) => void;
  messageHistoryReadRef: MutableRefObject<number>;
  messageIdRefreshRef: MutableRefObject<{ convId: string; epoch: number; promise: Promise<HistoryMessageRow[] | null> } | null>;
  forgetTarget: ConversationSummary | null;
  setForgetTarget: (target: ConversationSummary | null) => void;
  forgetError: string | null;
  setForgetError: (error: string | null) => void;
  deleteTarget: ConversationSummary | null;
  setDeleteTarget: (target: ConversationSummary | null) => void;
  deleteBusy: boolean;
  deleteForgetLongTerm: boolean;
  setDeleteForgetLongTerm: (value: boolean) => void;
  deleteError: string | null;
  setDeleteError: (error: string | null) => void;
  loadConversations: () => Promise<ConversationSummary[]>;
  scheduleConversationRefresh: () => void;
  abandonConversationEntry: (reconnectToSource?: boolean) => number;
  /** The blank page of this worldline, without a conversation until its first line. True when it was open already. */
  openBlankPage: () => boolean;
  /** Something was begun on the blank page: the conversation left last time is not opened over it any more. */
  stayOnBlankPage: () => void;
  unread: ReadonlySet<string>;
  markUnread: (conversationId: string) => void;
  acceptConversationEntry: (details: {
    conversationId?: string | null;
    worldline?: Worldline;
    requestEpoch?: number;
  }) => boolean;
  markActiveConversation: (conversationId: string | null) => void;
  selectConversationRow: (conversationId: string) => void;
  clearSelectedConversations: () => void;
  clearConversationsForShift: () => void;
  updateConversationRuntime: (conversationId: string, providerId: string, model: string) => void;
  fetchMessageIds: (conversationId: string, reconcile?: boolean) => Promise<HistoryMessageRow[] | null>;
  refreshMessageIds: (conversationId: string, reconcile?: boolean) => void;
  selectConversation: (conversation: ConversationSummary, force?: boolean) => Promise<boolean>;
  openConversationById: (conversationId: string) => Promise<boolean>;
  createConversation: (identityMode?: IdentityMode, options?: ConversationEntryOptions) => Promise<ConversationCreateResult>;
  renameConversation: (conversation: ConversationSummary, title: string) => Promise<void>;
  toggleConversationPin: (conversation: ConversationSummary) => void;
  requestDeleteConversation: (conversation: ConversationSummary) => void;
  confirmDeleteConversation: () => Promise<void>;
  forgetConversation: (forgetLongTerm: boolean) => Promise<void>;
  initialSynced: boolean;
}

export function useConversationManager({
  locked,
  relocating,
  worldline,
  sessionId,
  workstationMountedRef,
  latestWorldlineRef,
  flagIfRelocating,
  pushMessageNotice,
  bridgeRef,
}: {
  locked: boolean;
  relocating: boolean;
  worldline: Worldline;
  sessionId: string;
  workstationMountedRef: MutableRefObject<boolean>;
  latestWorldlineRef: MutableRefObject<Worldline>;
  flagIfRelocating: (response: Response) => Promise<void>;
  pushMessageNotice: (notice: { text: string; kind: 'info' | 'error' }) => void;
  bridgeRef: MutableRefObject<ConversationManagerBridge>;
}): ConversationManagerController {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const [conversationListFailed, setConversationListFailed] = useState(false);
  const [conversationListWorldline, setConversationListWorldline] = useState<Worldline | null>(null);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const activeConversationIdRef = useRef<string | null>(null);
  activeConversationIdRef.current = activeConversationId;

  const [conversationSearch, setConversationSearch] = useState('');
  const [conversationBusy, setConversationBusy] = useState(false);
  const [forgetTarget, setForgetTarget] = useState<ConversationSummary | null>(null);
  const [forgetError, setForgetError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ConversationSummary | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const searchResults = useConversationSearch(
    sessionId, worldline, conversationSearch.trim(), conversations, deleteBusy || (!!forgetTarget && conversationBusy),
  );
  const [deleteForgetLongTerm, setDeleteForgetLongTerm] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deletedRefreshWorldline, setDeletedRefreshWorldline] = useState<string | null>(null);
  const [conversationCreateError, setConversationCreateError] = useState<string | null>(null);
  const [conversationOpenError, setConversationOpenError] = useState<string | null>(null);
  const [initialSynced, setInitialSynced] = useState(false);

  const conversationRequestRef = useRef(0);
  /** The conversation left last time has been opened again, once per run. */
  const returnedRef = useRef(false);
  const openRef = useRef<((conversation: ConversationSummary) => Promise<boolean>) | null>(null);
  const backgroundEntryEpochRef = useRef<number | null>(null);
  const [pendingConversation, setPendingConversation] = useState<ConversationEntry | null>(null);
  const pendingConversationRef = useRef<ConversationEntry | null>(null);
  const conversationEpochRef = useRef(0);
  const pendingEntryRef = useRef<{ epoch: number; resolve: (entered: boolean) => void } | null>(null);
  const [conversationReconnectEpoch, setConversationReconnectEpoch] = useState<number | null>(null);
  const [draftReconnectScope, setDraftReconnectScope] = useState<string | null>(null);
  const pinOpsRef = useRef<Map<string, { chain: Promise<void>; committed: boolean; seq: number }>>(new Map());
  const conversationRefreshTimersRef = useRef<Set<number>>(new Set());
  const messageHistoryReadRef = useRef(0);
  const messageIdRefreshRef = useRef<{ convId: string; epoch: number; promise: Promise<HistoryMessageRow[] | null> } | null>(null);

  const abandonConversationEntry = useCallback((reconnectToSource = true) => {
    const hadTarget = pendingConversationRef.current !== null;
    const epoch = ++conversationEpochRef.current;
    backgroundEntryEpochRef.current = null;
    pendingEntryRef.current?.resolve(false);
    pendingEntryRef.current = null;
    pendingConversationRef.current = null;
    setPendingConversation(null);
    setConversationReconnectEpoch(null);
    setConversationBusy(false);
    if (hadTarget && reconnectToSource) setConversationReconnectEpoch(epoch);
    return epoch;
  }, []);

  /** The server follows onto the blank page; where it cannot be told, a new connection starts there. */
  const settleOnBlankPage = useCallback(() => {
    if (bridgeRef.current.openBlankPage?.() === false) setDraftReconnectScope(`${sessionId}:${worldline}:draft`);
  }, [bridgeRef, sessionId, worldline]);

  const returning = () => backgroundEntryEpochRef.current !== null && backgroundEntryEpochRef.current === conversationEpochRef.current;

  const stayOnBlankPage = useCallback(() => {
    returnedRef.current = true;
    if (!returning()) return;
    const dispatched = pendingConversationRef.current?.switchDispatched;
    abandonConversationEntry(false);
    if (dispatched) settleOnBlankPage();
  }, [abandonConversationEntry, settleOnBlankPage]);

  // What is open has been seen. While another one is being opened the page still shows this one.
  const { unread, mark: markUnread, clear: clearUnread } = useUnreadReplies();
  useEffect(() => {
    if (activeConversationId && !pendingConversation && unread.has(activeConversationId)) clearUnread(activeConversationId);
  }, [activeConversationId, clearUnread, pendingConversation, unread]);

  useEffect(() => () => {
    conversationEpochRef.current += 1;
    pendingEntryRef.current?.resolve(false);
    conversationRefreshTimersRef.current.forEach((id) => window.clearTimeout(id));
    conversationRefreshTimersRef.current.clear();
  }, []);

  const loadConversations = useCallback(async () => {
    const requestId = ++conversationRequestRef.current;
    const requestedWorldline = worldline;
    setConversationListFailed(false);
    try {
      const response = await apiFetch(
        `/api/conversations?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(requestedWorldline)}`,
      );
      if (!response.ok) throw new Error(`conversation query failed: ${response.status}`);
      const rows = (await response.json() as ConversationSummary[]).map(displayConversation);
      if (
        !workstationMountedRef.current
        || requestId !== conversationRequestRef.current
        || requestedWorldline !== latestWorldlineRef.current
      ) return [];
      // A full list leaves out older conversations; the one on screen may be one of them.
      setConversations((current) => {
        const open = rows.length >= LIST_LIMIT && !rows.some((row) => row.id === activeConversationIdRef.current)
          ? current.find((row) => row.id === activeConversationIdRef.current) : undefined;
        return open ? [open, ...rows] : rows;
      });
      setConversationListWorldline(requestedWorldline);
      setConversationListFailed(false);
      setDeletedRefreshWorldline(null);
      return rows;
    } catch (error) {
      if (
        workstationMountedRef.current
        && requestId === conversationRequestRef.current
        && requestedWorldline === latestWorldlineRef.current
      ) {
        setConversationListFailed(true);
      }
      throw error;
    }
  }, [latestWorldlineRef, sessionId, workstationMountedRef, worldline]);

  const scheduleConversationRefresh = useCallback(() => {
    if (!workstationMountedRef.current) return;
    const id = window.setTimeout(() => {
      conversationRefreshTimersRef.current.delete(id);
      if (!workstationMountedRef.current) return;
      void loadConversations().catch(() => undefined);
    }, 250);
    conversationRefreshTimersRef.current.add(id);
  }, [loadConversations, workstationMountedRef]);

  useEffect(() => {
    if (locked) {
      setInitialSynced(false);
      return undefined;
    }
    let cancelled = false;
    if (pendingConversationRef.current?.worldline !== worldline
      && pendingConversationRef.current !== null) abandonConversationEntry(false);
    setActiveConversationId(null);
    setConversationOpenError(null);
    void loadConversations()
      .then((rows) => {
        if (cancelled || returnedRef.current) return;
        returnedRef.current = true;
        const left = rows.find((row) => row.is_selected);
        if (left && !pendingConversationRef.current && !activeConversationIdRef.current) void openRef.current?.(left);
      })
      .catch((error) => {
        console.warn('Conversation synchronization failed:', error);
      })
      .finally(() => {
        if (!cancelled && workstationMountedRef.current) setInitialSynced(true);
      });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [locked, loadConversations]);

  const activeConversation = conversations.find((row) => row.id === activeConversationId);
  const conversationNos = useMemo(() => conversationNumbers(conversations), [conversations]);
  const activeConversationNo = activeConversation ? conversationNos.get(activeConversation.id) : undefined;
  const numberOf = useCallback((id: string) => {
    const n = conversationNos.get(id);
    return n ? conversationNo(n) : undefined;
  }, [conversationNos]);

  const markActiveConversation = useCallback((conversationId: string | null) => {
    activeConversationIdRef.current = conversationId;
    setActiveConversationId(conversationId);
  }, []);

  const selectConversationRow = useCallback((conversationId: string) => {
    activeConversationIdRef.current = conversationId;
    setActiveConversationId(conversationId);
    setConversations((current) => current.map((row) => ({
      ...row,
      is_selected: row.id === conversationId,
    })));
  }, []);

  const clearSelectedConversations = useCallback(() => {
    activeConversationIdRef.current = null;
    setActiveConversationId(null);
    setConversations((current) => current.map((row) => ({ ...row, is_selected: false })));
  }, []);

  const clearConversationsForShift = useCallback(() => {
    backgroundEntryEpochRef.current = null;
    activeConversationIdRef.current = null;
    setActiveConversationId(null);
    setConversations([]);
    setConversationListWorldline(null);
    setConversationBusy(false);
  }, []);

  const openBlankPage = () => {
    returnedRef.current = true;
    if (relocating || (conversationBusy && !pendingConversationRef.current)) return false;
    if (activeConversationIdRef.current === null && !pendingConversationRef.current && !returning()) return true;
    abandonConversationEntry(false);
    setConversationOpenError(null);
    setConversationCreateError(null);
    clearSelectedConversations();
    bridgeRef.current.invalidatePendingRuntime();
    bridgeRef.current.cancelPendingScroll();
    settleOnBlankPage();
    return false;
  };

  const updateConversationRuntime = useCallback((conversationId: string, providerId: string, model: string) => {
    conversationRequestRef.current += 1;
    setConversations((current) => current.map((row) => (
      row.id === conversationId ? { ...row, provider_id: providerId, model_id: model } : row
    )));
  }, []);

  const acceptConversationEntry = useCallback(({
    conversationId,
    worldline: confirmedWorldline,
    requestEpoch,
  }: {
    conversationId?: string | null;
    worldline?: Worldline;
    requestEpoch?: number;
  }) => {
    const target = pendingConversationRef.current;
    if (!target) return requestEpoch === undefined;
    if (
      target.requestEpoch !== requestEpoch
      || conversationEpochRef.current !== requestEpoch
      || target.conversationId !== conversationId
      || target.worldline !== latestWorldlineRef.current
      || (confirmedWorldline !== undefined && target.worldline !== confirmedWorldline)
    ) return false;
    bridgeRef.current.invalidatePendingRuntime();
    activeConversationIdRef.current = target.conversationId;
    setActiveConversationId(target.conversationId);
    setConversations((current) => {
      const rows = current.some((row) => row.id === target.conversationId)
        ? current
        : [{ ...target.conversation, match_snippet: undefined }, ...current];
      return rows.map((row) => ({ ...row, is_selected: row.id === target.conversationId }));
    });
    pendingConversationRef.current = null;
    backgroundEntryEpochRef.current = null;
    setPendingConversation(null);
    setConversationReconnectEpoch(null);
    setConversationBusy(false);
    pendingEntryRef.current?.resolve(true);
    pendingEntryRef.current = null;
    return true;
  }, [bridgeRef, latestWorldlineRef]);

  const beginConversationEntry = (busy = true) => {
    const target = pendingConversationRef.current;
    const epoch = abandonConversationEntry(false);
    if (!busy) backgroundEntryEpochRef.current = epoch;
    const { status, sessionState } = bridgeRef.current;
    if (target && (target.switchDispatched || status !== 'READY' || sessionState === 'unknown' || sessionState === 'rejected')) {
      setConversationReconnectEpoch(epoch);
    }
    setConversationOpenError(null);
    if (busy) setConversationBusy(true);
    return epoch;
  };

  const enterConversation = (
    conversation: ConversationSummary,
    history: Message[],
    requestEpoch: number,
  ) => {
    if (requestEpoch !== conversationEpochRef.current || worldline !== latestWorldlineRef.current) {
      return Promise.resolve(false);
    }
    const bridge = bridgeRef.current;
    const target: ConversationEntry = {
      conversation,
      conversationId: conversation.id,
      worldline,
      requestEpoch,
      history,
      providerId: conversation.provider_id || bridge.draftProviderId,
      model: conversation.model_id || bridge.model,
      switchDispatched: false,
    };
    const entered = new Promise<boolean>((resolve) => { pendingEntryRef.current = { epoch: requestEpoch, resolve }; });
    pendingConversationRef.current = target;
    setPendingConversation(target);
    target.switchDispatched = bridge.switchConversation(
      conversation.id,
      history,
      requestEpoch,
      readStoredThinking(target.providerId, target.model),
    );
    if (!target.switchDispatched) setConversationReconnectEpoch(requestEpoch);
    return entered;
  };

  const fetchMessageIds = useCallback((conversationId: string, reconcile = false): Promise<HistoryMessageRow[] | null> => {
    if (activeConversationIdRef.current !== conversationId) return Promise.resolve(null);
    const readId = ++messageHistoryReadRef.current;
    const entryEpoch = conversationEpochRef.current;
    const wl = latestWorldlineRef.current;
    const isCurrent = () => workstationMountedRef.current && readId === messageHistoryReadRef.current
      && entryEpoch === conversationEpochRef.current && activeConversationIdRef.current === conversationId
      && latestWorldlineRef.current === wl;
    const promise = readHistory(
      `/api/conversations/${encodeURIComponent(conversationId)}/messages?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(wl)}`,
      isCurrent,
    )
      .then((res) => (res?.ok ? res.json() : null))
      .then((rows) => {
        if (Array.isArray(rows) && isCurrent()) {
          if (reconcile) bridgeRef.current.hydrateMessageIds?.(rows, true);
          else bridgeRef.current.hydrateMessageIds?.(rows);
          return rows as HistoryMessageRow[];
        }
        return null;
      })
      .catch(() => null)
      .then((rows) => {
        if (messageIdRefreshRef.current?.promise === promise) messageIdRefreshRef.current = null;
        return rows;
      });
    messageIdRefreshRef.current = { convId: conversationId, epoch: entryEpoch, promise };
    return promise;
  }, [bridgeRef, latestWorldlineRef, sessionId, workstationMountedRef]);

  const refreshMessageIds = useCallback((conversationId: string, reconcile = false) => {
    void fetchMessageIds(conversationId, reconcile);
  }, [fetchMessageIds]);

  const selectConversation = async (conversation: ConversationSummary, force = false, background = false) => {
    if (relocating) return false;
    if (!force && conversation.id === pendingConversationRef.current?.conversationId) return false;
    if (!force && conversation.id === activeConversationId) {
      if (pendingConversationRef.current) abandonConversationEntry();
      return false;
    }
    if (conversationBusy && !pendingConversationRef.current) return false;
    const epoch = beginConversationEntry(!background);
    let failedStatus: number | null = null;
    try {
      const isCurrent = () => workstationMountedRef.current && epoch === conversationEpochRef.current
        && worldline === latestWorldlineRef.current;
      const response = await readHistory(
        `/api/conversations/${encodeURIComponent(conversation.id)}/messages?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
        isCurrent,
        () => setConversationOpenError('conversation_erasure_pending'),
      );
      if (!response || !isCurrent()) return false;
      setConversationOpenError(null);
      if (!response.ok) {
        failedStatus = response.status;
        await flagIfRelocating(response);
        throw new Error(`history query failed: ${response.status}`);
      }
      const rows = await response.json() as HistoryMessageRow[];
      const history: Message[] = rows
        .filter((row) => row.role === 'user' || row.role === 'assistant')
        .map((row, index) => {
          const parsedEmotion = row.role === 'assistant' ? parseLeadingEmotion(row.content) : undefined;
          return {
            id: `history_${conversation.id}_${index}`,
            ...(typeof row.id === 'number' && row.id > 0 ? { dbId: row.id } : {}),
            role: row.role as 'user' | 'assistant',
            content: row.role === 'assistant' ? stripHistoryEmotionTags(row.content) : row.content,
            ...(row.turn_id ? { turnId: row.turn_id } : {}),
            translation: row.role === 'assistant' ? row.translation || '' : undefined,
            ...(parsedEmotion ? { emotion: parsedEmotion } : {}),
            ...(row.memory_failure ? { memoryFailure: row.memory_failure } : {}),
            ...(row.attachments?.length ? { attachments: row.attachments } : {}),
            ...(row.role === 'assistant' && row.sheets?.length ? { sheets: row.sheets } : {}),
            ...(row.ending ? { ending: row.ending } : {}),
            streaming: false,
          };
        });
      return await enterConversation(conversation, history, epoch);
    } catch (error) {
      console.warn('Conversation switch failed:', error);
      if (epoch === conversationEpochRef.current) {
        if (backgroundEntryEpochRef.current === epoch) backgroundEntryEpochRef.current = null;
        if (worldline === latestWorldlineRef.current) {
          setConversationOpenError(error instanceof HistoryPending ? 'history_pending_timeout'
            : failedStatus === null ? 'network' : `HTTP ${failedStatus}`);
        }
        setConversationBusy(false);
      }
      return false;
    }
  };

  openRef.current = (conversation) => selectConversation(conversation, false, true);

  /** Opens a conversation of this worldline by its id, also one the list, which stops at 200, does not hold.
   *  True once it is on screen. A conversation chosen while this one is still looked up wins. */
  const openConversationById = async (conversationId: string) => {
    if (relocating) return false;
    if (conversationId === activeConversationId && !pendingConversationRef.current) return true;
    const listed = conversations.find((row) => row.id === conversationId);
    if (listed) return selectConversation(listed);
    if (conversationBusy && !pendingConversationRef.current) return false;
    const epoch = conversationEpochRef.current;
    const isCurrent = () => workstationMountedRef.current && epoch === conversationEpochRef.current && worldline === latestWorldlineRef.current;
    let failure = 'network';
    try {
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(conversationId)}?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
      );
      if (response.ok) {
        const row = displayConversation(await response.json() as ConversationSummary);
        return isCurrent() ? await selectConversation(row) : false;
      }
      failure = `HTTP ${response.status}`;
      await flagIfRelocating(response);
    } catch (error) {
      console.warn('Conversation lookup failed:', error);
    }
    if (isCurrent()) setConversationOpenError(failure);
    return false;
  };

  const createConversation = async (
    identityMode: IdentityMode = bridgeRef.current.defaultIdentityMode,
    options: ConversationEntryOptions = {},
  ): Promise<ConversationCreateResult> => {
    if (relocating) return { status: 'failed' };
    if (conversationBusy && !pendingConversationRef.current) return { status: 'failed' };
    const epoch = beginConversationEntry();
    setConversationCreateError(null);
    let failure: string | undefined;
    try {
      const bridge = bridgeRef.current;
      const active = conversations.find((row) => row.id === activeConversationId);
      const mode = normalizeIdentityMode(identityMode);
      const response = await apiFetch('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          worldline,
          provider_id: active?.provider_id || bridge.draftProviderId,
          model_id: active?.model_id || bridge.model,
          identity_mode: mode,
        }),
      });
      if (!response.ok) {
        await flagIfRelocating(response);
        const body = await response.json().catch(() => null);
        const code = body?.detail?.code;
        console.warn(`Conversation creation failed: HTTP ${response.status}${code ? ` ${code}` : ''}`);
        failure = createErrorText(code);
        throw new Error(failure);
      }
      const created = displayConversation(await response.json() as ConversationSummary);
      options.onCreated?.(created.id);
      const entered = enterConversation(created, [], epoch);
      scheduleConversationRefresh();
      return { status: 'created', conversation: created, requestEpoch: epoch, entered };
    } catch (error) {
      console.warn('Conversation creation failed:', error);
      if (epoch === conversationEpochRef.current) {
        setConversationCreateError(failure ?? createErrorText());
        setConversationBusy(false);
      }
      return { status: 'failed' };
    }
  };

  const patchConversation = async (conversation: ConversationSummary, patch: Record<string, unknown>) => {
    if (relocating) throw new Error('data_relocating');
    const response = await apiFetch(
      `/api/conversations/${encodeURIComponent(conversation.id)}?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      },
    );
    if (!response.ok) {
      await flagIfRelocating(response);
      throw new Error(`conversation update failed: ${response.status}`);
    }
    const updated = await response.json() as ConversationSummary;
    if (latestWorldlineRef.current === worldline) conversationRequestRef.current += 1;
    return updated;
  };

  const renameConversation = async (conversation: ConversationSummary, title: string) => {
    if (relocating) return;
    const updated = await patchConversation(conversation, { title });
    if (!workstationMountedRef.current || latestWorldlineRef.current !== worldline) return;
    setConversations((current) => current.map((row) => (
      row.id === updated.id ? { ...row, title: updated.title, title_source: updated.title_source } : row
    )));
  };

  const toggleConversationPin = (conversation: ConversationSummary) => {
    if (relocating) return;
    const id = conversation.id;
    const targetWorldline = worldline;
    const currentRow = conversationsRef.current.find((row) => row.id === id) ?? conversation;
    const nextPinned = !Boolean(currentRow.is_pinned);
    let entry = pinOpsRef.current.get(id);
    if (!entry) {
      entry = { chain: Promise.resolve(), committed: Boolean(currentRow.is_pinned), seq: 0 };
      pinOpsRef.current.set(id, entry);
    }
    const seq = ++entry.seq;
    const currentEntry = entry;
    const show = (pinned: boolean) => setConversations((current) => inListOrder(current.map((row) => (
      row.id === id ? { ...row, is_pinned: pinned } : row
    ))));

    show(nextPinned);

    const run = currentEntry.chain.then(async () => {
      if (!workstationMountedRef.current || latestWorldlineRef.current !== targetWorldline) return;
      try {
        const updated = await patchConversation(conversation, { is_pinned: nextPinned });
        currentEntry.committed = Boolean(updated.is_pinned);
        if (
          workstationMountedRef.current
          && latestWorldlineRef.current === targetWorldline
          && currentEntry.seq === seq
        ) {
          show(currentEntry.committed);
        }
      } catch (error) {
        console.warn('Conversation pin update failed:', error);
        if (!workstationMountedRef.current || latestWorldlineRef.current !== targetWorldline) return;
        if (currentEntry.seq === seq) {
          show(currentEntry.committed);
          pushMessageNotice({
            text: nextPinned
              ? `置顶「${conversation.title}」失败，已恢复原状态，请稍后重试。`
              : `取消置顶「${conversation.title}」失败，已恢复原状态，请稍后重试。`,
            kind: 'error',
          });
        }
      }
    }).finally(() => {
      if (pinOpsRef.current.get(id) === currentEntry && currentEntry.seq === seq) {
        pinOpsRef.current.delete(id);
      }
    });
    currentEntry.chain = run;
  };

  const requestDeleteConversation = (conversation: ConversationSummary) => {
    if (relocating) return;
    setDeleteError(null);
    setDeleteForgetLongTerm(false);
    setDeleteTarget(conversation);
  };

  const confirmDeleteConversation = async () => {
    const conversation = deleteTarget;
    if (!conversation || deleteBusy || relocating) return;
    setDeleteBusy(true);
    setDeleteError(null);
    const wasActive = conversation.id === activeConversationId;
    const bridge = bridgeRef.current;
    const startScope = bridge.presentationScope;
    const cancelTurnAtClick = bridge.turnActive || bridge.isSynthesizing || bridge.hasStreamingMessages;
    try {
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(conversation.id)}?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}${deleteForgetLongTerm ? '&forget_long_term=true' : ''}`,
        { method: 'DELETE' },
      );
      let erasurePending = false;
      if (!response.ok) {
        await flagIfRelocating(response);
        const body = response.status === 409 ? await response.json().catch(() => null) : null;
        erasurePending = body?.detail?.code === 'conversation_erasure_pending';
        if (response.status !== 404 && !erasurePending) {
          throw new Error(`conversation delete failed: ${response.status}`);
        }
      }
      if (bridge.presentationScopeRef.current !== startScope) return;
      if (erasurePending) pushMessageNotice({ text: '正在删除，稍后完成。', kind: 'info' });
      const deletedScope = `${worldline}:${conversation.id}`;
      clearUnread(conversation.id);
      bridge.onDraftConversationDeleted(deletedScope, wasActive);
      conversationRequestRef.current += 1;
      setConversations((current) => current.filter((row) => row.id !== conversation.id));
      setDeleteTarget(null);
      if (pendingConversationRef.current?.conversationId === conversation.id) abandonConversationEntry();
      if (bridgeRef.current.speakingConversationId === conversation.id) bridgeRef.current.stopAllPlayback();
      if (wasActive) {
        abandonConversationEntry(false);
        const live = bridgeRef.current;
        if (cancelTurnAtClick) live.cancelTurn();
        live.cancelPendingScroll();
        live.clearLocalSend();
        setActiveConversationId(null);
        live.resetToDraft?.();
        setDraftReconnectScope(`${sessionId}:${worldline}:draft`);
      }
      const refresh = loadConversations();
      const refreshRequest = conversationRequestRef.current;
      await refresh.catch((error) => {
        console.warn('Conversation deleted; list refresh failed:', error);
        if (latestWorldlineRef.current === worldline && refreshRequest === conversationRequestRef.current) {
          setDeletedRefreshWorldline(worldline);
        }
      });
    } catch (error) {
      console.warn('Conversation deletion failed:', error);
      setDeleteError('删除失败，会话仍然保留。请稍后重试。');
    } finally {
      setDeleteBusy(false);
    }
  };

  const forgetConversation = async (forgetLongTerm: boolean) => {
    if (!forgetTarget || conversationBusy || relocating) return;
    setConversationBusy(true);
    setForgetError(null);
    let waitingForSwitchAck = false;
    try {
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(forgetTarget.id)}/forget?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ forget_long_term: forgetLongTerm }),
        },
      );
      if (!response.ok) {
        await flagIfRelocating(response);
        throw new Error(`conversation forget failed: ${response.status}`);
      }
      clearUnread(forgetTarget.id);
      if (bridgeRef.current.speakingConversationId === forgetTarget.id) bridgeRef.current.stopAllPlayback();
      if (forgetTarget.id === activeConversationId) {
        const bridge = bridgeRef.current;
        waitingForSwitchAck = bridge.switchConversation(
          forgetTarget.id,
          [],
          undefined,
          readStoredThinking(forgetTarget.provider_id || bridge.draftProviderId, forgetTarget.model_id || bridge.model),
        );
      }
      setForgetTarget(null);
      await loadConversations();
    } catch (error) {
      console.warn('Conversation forget failed:', error);
      setForgetError('清空失败，聊天记录仍然保留。请稍后重试。');
    } finally {
      if (!waitingForSwitchAck) setConversationBusy(false);
    }
  };

  return {
    conversations,
    conversationsRef,
    activeConversationId,
    activeConversationIdRef,
    activeConversation,
    activeConversationNo,
    numberOf,
    conversationSearch,
    searchResults,
    setConversationSearch,
    conversationBusy,
    setConversationBusy,
    conversationListFailed,
    conversationListWorldline,
    deletedRefreshWorldline,
    setDeletedRefreshWorldline,
    conversationCreateError,
    setConversationCreateError,
    conversationOpenError,
    setConversationOpenError,
    pendingConversation,
    pendingConversationRef,
    conversationEpochRef,
    conversationReconnectEpoch,
    setConversationReconnectEpoch,
    draftReconnectScope,
    setDraftReconnectScope,
    messageHistoryReadRef,
    messageIdRefreshRef,
    forgetTarget,
    setForgetTarget,
    forgetError,
    setForgetError,
    deleteTarget,
    setDeleteTarget,
    deleteBusy,
    deleteForgetLongTerm,
    setDeleteForgetLongTerm,
    deleteError,
    setDeleteError,
    loadConversations,
    scheduleConversationRefresh,
    abandonConversationEntry,
    openBlankPage,
    stayOnBlankPage,
    unread,
    markUnread,
    acceptConversationEntry,
    markActiveConversation,
    selectConversationRow,
    clearSelectedConversations,
    clearConversationsForShift,
    updateConversationRuntime,
    fetchMessageIds,
    refreshMessageIds,
    selectConversation,
    openConversationById,
    createConversation,
    renameConversation,
    toggleConversationPin,
    requestDeleteConversation,
    confirmDeleteConversation,
    forgetConversation,
    initialSynced,
  };
}

export function useConversationReconnects({
  conv,
  presentationScope,
  worldline,
  status,
  reconnect,
}: {
  conv: Pick<
    ConversationManagerController,
    | 'draftReconnectScope'
    | 'setDraftReconnectScope'
    | 'conversationReconnectEpoch'
    | 'setConversationReconnectEpoch'
    | 'conversationEpochRef'
    | 'pendingConversation'
  >;
  presentationScope: string;
  worldline: Worldline;
  status: WSStatus;
  reconnect: () => void;
}) {
  const {
    draftReconnectScope,
    setDraftReconnectScope,
    conversationReconnectEpoch,
    setConversationReconnectEpoch,
    conversationEpochRef,
    pendingConversation,
  } = conv;

  useEffect(() => {
    if (!draftReconnectScope) return;
    if (draftReconnectScope === presentationScope) reconnect();
    setDraftReconnectScope(null);
  }, [draftReconnectScope, presentationScope, reconnect, setDraftReconnectScope]);

  useEffect(() => {
    if (conversationReconnectEpoch === null) return;
    if (
      conversationReconnectEpoch === conversationEpochRef.current
      && (!pendingConversation || pendingConversation.worldline === worldline)
      && status !== 'CONNECTING'
    ) {
      reconnect();
    }
    setConversationReconnectEpoch(null);
  }, [
    conversationEpochRef,
    conversationReconnectEpoch,
    pendingConversation,
    reconnect,
    setConversationReconnectEpoch,
    status,
    worldline,
  ]);
}
