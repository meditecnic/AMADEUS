import type { MemoryChange, MemoryRefs } from '../../memory-space/chatMarkers';
import type { AttachmentRecord } from '../../workstation/composer/attachmentApi';
import type { SentAttachment, Sheet } from '../../workstation/stage2/types';

/** Client-only selection intent. requestEpoch is never sent over the wire. */
export interface PendingConversationTarget {
  conversationId: string;
  worldline: 'steins_gate' | 'beta';
  requestEpoch: number;
  history: Message[];
  providerId: string;
  model: string;
}

export interface UseAmadeusWSParams {
  /** false keeps the socket closed (a workstation drawn ahead under the login terminal); default true. */
  enabled?: boolean;
  sessionId?: string;
  conversationId?: string | null;
  pendingConversation?: PendingConversationTarget | null;
  systemPrompt: string;
  worldline: 'steins_gate' | 'beta';
  enableTts: boolean;
  sovitsUrl: string;
  providerId?: string;
  model: string;
  reasoningEffort: string | null;
  /** Settings default for draft materialize / new conversation (never inferred). */
  identityMode?: 'okabe' | 'self';
  /** Slice B: app-level self-mode call name (empty = unset); resent on every auth. */
  selfName?: string;
  onAudioChunk?: (sentenceId: number, base64Data: string) => void;
  onAudioDegraded?: (reason: string) => void;
  onSessionReady?: (details: {
    conversationMode?: 'draft' | 'history';
    conversationId?: string | null;
    worldline?: 'steins_gate' | 'beta';
    generation?: number;
    requestEpoch?: number;
    runtime?: SessionRuntime;
  }) => boolean | void;
  onConversationSwitched?: (details: {
    conversationId: string;
    worldline?: 'steins_gate' | 'beta';
    generation?: number;
    requestEpoch?: number;
    reasoningEffort?: string | null;
    runtime?: SessionRuntime;
  }) => boolean | void;
  onConversationSwitchError?: (details: {
    conversationId: string;
    code: string;
    message?: string;
    requestEpoch?: number;
    /** Client-only origin: a live switch failure and an auth rejection need different recovery. */
    phase?: 'switch' | 'auth';
  }) => boolean | void;
  onWorldlineSwitched?: (details: {
    worldline: 'steins_gate' | 'beta';
    requestId?: string;
    generation?: number;
    providerId?: string;
    model?: string;
    reasoningEffort?: string | null;
  }) => void;
  onWorldlineSwitchError?: (details: {
    worldline: 'steins_gate' | 'beta';
    requestId?: string;
    code: string;
    message?: string;
  }) => void;
  onTurnStarted?: (conversationId?: string | null) => void;
  onTurnCompleted?: (reconcileHistory?: boolean) => void;
  onTurnHistorySaved?: (conversationId: string, reconcile?: boolean) => void;
  onBackgroundHistorySaved?: (conversationId: string) => void;
  onUnsent?: (unsent: { worldline: string; conversationId: string; content: string }) => void;
  /** Decorative cue after this client actually writes chat.send, never on history/ACK. */
  onLocalSend?: (messageId: string) => void;
  /** Non-vision model degraded historical images to text placeholders for this turn. */
  onVisionDegraded?: () => void;
  /** Backend-normalized config after config_update (e.g. reasoning_effort aliases). */
  onConfigApplied?: (details: {
    reasoningEffort?: string | null;
  }) => void;
  /** Optional live runtime getter read in ws.onopen when no pendingConversation target overrides it. */
  getAuthRuntime?: () => {
    providerId: string;
    model: string;
    reasoningEffort: string | null;
  };
}

export type WSStatus = 'CONNECTING' | 'READY' | 'ERROR' | 'CLOSED';

export interface Message {
  id: string;
  /** Persistent history DB primary key. */
  dbId?: number;
  role: 'user' | 'assistant';
  content: string;
  translation?: string;
  translationScope?: 'turn';
  emotion?: 'neutral' | 'tsundere' | 'embarrassed' | 'intellectual' | 'happy' | 'surprised' | 'annoyed' | 'disappointed' | 'sad';
  turnId?: string;
  segments?: Array<{ id: number; ja: string; zh: string; translationError?: string }>;
  streaming?: boolean;
  systemError?: boolean;
  /** Local failed-entry notice: keep it visible after rolling back to another provider. */
  conversationEntryError?: boolean;
  /** memory.referenced for this assistant turn. In memory only: history reloads do not bring it back. */
  memoryRefs?: MemoryRefs;
  /** memory.recorded from this user line, merged by record id. In memory only. */
  memoryRecorded?: MemoryChange[];
  /** Files or images attached to this user line. */
  attachments?: SentAttachment[];
  /** What she handed over with this reply (turn.completed, or the saved history): the sources of a lookup, … */
  sheets?: Sheet[];
  /** Lookups this reply asked for that could not run, by what you could do about it (status `reason`). */
  lookupMissed?: LookupMiss[];
}

export interface LookupMiss {
  tool: string;
  reason: string;
}

export interface HistoryMessageRow {
  id?: number;
  role: string;
  turn_id?: string | null;
  content: string;
  translation?: string | null;
  sheets?: Sheet[];
  attachments?: AttachmentRecord[];
}

export interface ConversationTurnState {
  running: boolean;
  queued: string[];
  queuedTexts?: Record<string, string>;
}

export type ReconnectStopReason = 'forbidden' | 'unauthorized' | 'replaced';
export interface ReconnectState {
  attempt: number;
  max: number;
  exhausted: boolean;
}

export interface SessionRuntime {
  providerId: string;
  model: string;
  reasoningEffort: string | null;
}

export interface SetRuntimeRequest {
  readOnly?: true;
  worldline?: 'steins_gate' | 'beta';
  conversationId?: string | null;
  providerId?: string;
  model?: string;
  reasoningEffort?: string | null;
}

export type SetRuntimeResult =
  | {
      ok: true;
      requestId: string;
      providerId: string;
      model: string;
      reasoningEffort: string | null;
      effective: 'immediate' | 'next_turn';
    }
  | {
      ok: false;
      requestId: string;
      code: string;
      message?: string;
    };

export interface UseAmadeusWSReturn {
  status: WSStatus;
  /** Optional so existing test doubles keep compiling; undefined is treated as usable. */
  sessionState?: 'unknown' | 'ready' | 'rejected';
  messages: Message[];
  isThinking: boolean;
  /** A reply turn is running from turn.started until it completes, is cancelled, errors or the link drops.
   *  Unlike isThinking it stays true while sentences stream in. Optional so existing test doubles keep compiling. */
  isTurnActive?: boolean;
  isSynthesizing: boolean;
  activeTool: string | null;
  /** What the lookup under way sends out: the search words, or the address of the page. */
  activeQuery: string | null;
  activeNotice: string | null;
  emotion: 'neutral' | 'tsundere' | 'embarrassed' | 'intellectual' | 'happy' | 'surprised' | 'annoyed' | 'disappointed' | 'sad';
  conversationTurns: Readonly<Record<string, ConversationTurnState>>;
  regenerate?: (messageId: number) => Promise<void>;
  regenerating?: boolean;
  withdrawTurn: (taskId: string) => boolean;
  sendChat: (
    content: string,
    onAccepted?: () => void,
    onRejected?: () => void,
    options?: { attachmentIds?: readonly string[]; attachments?: SentAttachment[]; voicePreviewId?: string | null },
  ) => boolean;
  /** Same gate sendChat uses, without side effects. Optional so existing test doubles keep compiling. */
  canSendChat?: (content: string, attachmentIds?: readonly string[]) => boolean;
  stopVoice: () => void;
  cancelTurn: () => void;
  sendDebugTts: (emotion: string, text: string) => void;
  updateConfig: (patch: Partial<Omit<UseAmadeusWSParams, 'onAudioChunk'>>) => void;
  /** C1 in-place runtime switch (provider/model/reasoning_effort) without socket reconnect. */
  setRuntime?: (patch: SetRuntimeRequest) => Promise<SetRuntimeResult>;
  reconnect: () => void;
  /** Automatic reconnection after an unexpected close: attempt n of max while it is still trying,
   *  exhausted once every attempt has failed (only reconnect() starts over). null while connected or idle.
   *  Optional so existing test doubles keep compiling. */
  retry?: ReconnectState | null;
  /** Server refusal or connection replacement stops automatic retry until a deliberate reconnect. */
  reconnectStopReason?: ReconnectStopReason | null;
  /** Optional so existing test doubles keep compiling. */
  resetToDraft?: () => void;
  /** Remove failed-entry notices (conversationEntryError) once a runtime change reconnects the source conversation. */
  clearConversationEntryErrors?: () => void;
  /** Attach backend numeric message IDs onto matching in-memory transcript rows without disrupting segments/marks. */
  hydrateMessageIds?: (rows: ReadonlyArray<HistoryMessageRow>, reconcile?: boolean) => void;
  /** Drop messages from the truncated point onward and restore emotion from the last retained assistant line. */
  applyTruncate?: (fromDbId: number) => void;
  switchConversation: (
    conversationId: string,
    history: Message[],
    requestEpoch?: number,
    reasoningEffort?: string | null,
  ) => boolean;
  switchWorldline: (
    worldline: 'steins_gate' | 'beta',
    requestId?: string,
    reasoningEffort?: string | null,
  ) => boolean;
  wsRef: React.MutableRefObject<WebSocket | null>;
}
