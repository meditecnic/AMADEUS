import type { MemoryChange, MemoryRefs } from '../../memory-space/chatMarkers';
import type {
  ChatConversationTurnState,
  ChatSessionRuntimeUpdated,
  Emotion,
  IdentityMode,
  MemoryFailure,
  ReplyEnding,
  Worldline,
} from '../../protocol.generated';
import type { AttachmentRecord } from '../../workstation/composer/attachmentApi';
import type { SentAttachment, Sheet } from '../../workstation/stage2/types';

/** Client-only selection intent. requestEpoch is never sent over the wire. */
export interface PendingConversationTarget {
  conversationId: string;
  worldline: Worldline;
  requestEpoch: number;
  history: Message[];
  providerId: string;
  model: string;
}

export interface VoiceProgress {
  /** Sentences she has got through, and the same with the one she is just saying if she says it to its end. */
  through: number;
  finishing: number;
  /** Something of it is still to be heard. */
  left: boolean;
}

export type LeftOut = 'vision_degraded' | 'history_trimmed';

export interface UseAmadeusWSParams {
  /** false keeps the socket closed (a workstation drawn ahead under the login terminal); default true. */
  enabled?: boolean;
  sessionId?: string;
  conversationId?: string | null;
  pendingConversation?: PendingConversationTarget | null;
  systemPrompt: string;
  worldline: Worldline;
  enableTts: boolean;
  sovitsUrl: string;
  providerId?: string;
  model: string;
  reasoningEffort: string | null;
  /** Settings default for draft materialize / new conversation (never inferred). */
  identityMode?: IdentityMode;
  /** Slice B: app-level self-mode call name (empty = unset); resent on every auth. */
  selfName?: string;
  onAudioChunk?: (sentenceId: number, base64Data: string, source?: { conversationId: string; turnId: string; ja?: string }) => void;
  onAudioDegraded?: (reason: string) => void;
  /** How far her voice has got with this reply; null when nothing of it is spoken aloud. */
  voiceOf?: (turnId: string) => VoiceProgress | null;
  /** She is heard at this moment, whatever it is she says. */
  voiceBusy?: () => boolean;
  /** Her sentences appear at the speed they are read or heard, not as the network brings them. */
  paced?: boolean;
  /** The line on screen was taken or refused. */
  onSendSettled?: (accepted: boolean) => void;
  onSessionReady?: (details: {
    conversationMode?: 'draft' | 'history';
    conversationId?: string | null;
    worldline?: Worldline;
    generation?: number;
    requestEpoch?: number;
    runtime?: SessionRuntime;
  }) => boolean | void;
  onConversationSwitched?: (details: {
    conversationId: string;
    worldline?: Worldline;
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
    worldline: Worldline;
    requestId?: string;
    generation?: number;
    providerId?: string;
    model?: string;
    reasoningEffort?: string | null;
  }) => void;
  onWorldlineSwitchError?: (details: {
    worldline: Worldline;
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
  /** Working sheets whose untold moves go along with the line being sent now. */
  goingAlong?: () => Showed[];
  /** Something of the conversation did not go to the model this time. */
  onLeftOut?: (what: LeftOut) => void;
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

export interface Sentence {
  id: number;
  ja: string;
  zh: string;
  translationError?: string;
  /** Its Chinese is on the way, or never comes because the person stopped her. */
  subtitle?: 'coming' | 'never';
  /** Its Chinese came after the sentence, also when the reply was over by then. */
  late?: boolean;
}

export interface Message {
  id: string;
  /** Persistent history DB primary key. */
  dbId?: number;
  role: 'user' | 'assistant';
  content: string;
  translation?: string;
  translationScope?: 'turn';
  emotion?: Emotion;
  turnId?: string;
  segments?: Sentence[];
  streaming?: boolean;
  systemError?: boolean;
  /** Local failed-entry notice: keep it visible after rolling back to another provider. */
  conversationEntryError?: boolean;
  /** memory.referenced for this assistant turn. In memory only: history reloads do not bring it back. */
  memoryRefs?: MemoryRefs;
  /** memory.recorded from this user line, merged by record id. In memory only. */
  memoryRecorded?: MemoryChange[];
  memoryFailure?: MemoryFailure;
  /** Files or images attached to this user line. */
  attachments?: SentAttachment[];
  /** What she handed over with this reply (turn.completed, or the saved history): the sources of a lookup, … */
  sheets?: Sheet[];
  /** Working sheets that went along with this line of yours, and what she learned of them by it. */
  showed?: Showed[];
  /** Lookups this reply asked for that could not run, by what you could do about it (status `reason`). */
  lookupMissed?: LookupMiss[];
  /** Why this reply is not whole, or, without any words, why there is none. */
  ending?: ReplyEnding;
}

export interface LeavingLine {
  id: string;
  worldline: 'steins_gate' | 'beta';
  conversationId: string;
  content: string;
  attachments: SentAttachment[];
}

export interface LineElsewhere extends LeavingLine {
  attachmentIds: readonly string[];
  voicePreviewId: string | null;
  /** The conversation did not take it. `away`: nothing on screen has said so. */
  onRejected: (away: boolean) => void;
}

export interface Showed { estimate_id: string; moves: number[] }

export interface LookupMiss {
  tool: string;
  reason: string;
}

export interface HistoryMessageRow {
  id?: number;
  role: string;
  turn_id?: string | null;
  memory_failure?: MemoryFailure;
  content: string;
  translation?: string | null;
  sheets?: Sheet[];
  showed?: Showed[];
  attachments?: AttachmentRecord[];
  ending?: ReplyEnding;
}

export interface ConversationTurnState extends Pick<ChatConversationTurnState, 'running' | 'queued'> {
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
  worldline?: Worldline;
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
      effective: ChatSessionRuntimeUpdated['effective'];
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
  pendingSpeech?: { conversationId: string; turnId: string } | null;
  activeTool: string | null;
  /** What the lookup under way sends out: the search words, or the address of the page. */
  activeQuery: string | null;
  activeNotice: string | null;
  emotion: Emotion;
  conversationTurns: Readonly<Record<string, ConversationTurnState>>;
  regenerate?: (messageId: number) => Promise<void>;
  regenerating?: boolean;
  /** Takes a queued line back; what it held goes back where it was written. */
  withdrawTurn: (taskId: string, text?: string) => boolean;
  sendChat: (
    content: string,
    onAccepted?: () => void,
    onRejected?: () => void,
    options?: {
      attachmentIds?: readonly string[]; attachments?: SentAttachment[]; voicePreviewId?: string | null;
      /** The line `showLine` already shows. */
      lineId?: string;
      /** Shows her the working sheets; the line may then be empty. */
      showSheets?: boolean;
    },
  ) => boolean;
  /** Shows a line in its conversation before it can go out, while its files are still on the way. */
  showLine?: (line: Omit<LeavingLine, 'id'>) => string;
  hideLine?: (lineId: string) => void;
  /** The open conversation has such a line. */
  lineLeaving?: boolean;
  /** Sends a shown line to its conversation, on screen or not, once there is a connection to send it over. */
  sendElsewhere?: (line: LineElsewhere) => void;
  /** Same gate sendChat uses, without side effects. Optional so existing test doubles keep compiling. */
  canSendChat?: (content: string, attachmentIds?: readonly string[]) => boolean;
  stopVoice: () => void;
  cancelTurn: () => void;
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
  /** Her voice has begun this sentence. */
  voiceReached: (turnId: string, sentenceId: number) => void;
  switchWorldline: (
    worldline: Worldline,
    requestId?: string,
    reasoningEffort?: string | null,
  ) => boolean;
  wsRef: React.MutableRefObject<WebSocket | null>;
}
