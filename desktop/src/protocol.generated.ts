// 由脚本生成，别手改。Generated from contracts/protocol.v1.json by scripts/gen-protocol-types.mjs.
// To update, run `npm run gen:protocol` in desktop/.

export type Worldline = 'steins_gate' | 'beta';

export type IdentityMode = 'okabe' | 'self';

export type ConversationMode = 'draft' | 'history';

export type Emotion = 'neutral' | 'tsundere' | 'embarrassed' | 'intellectual' | 'happy' | 'surprised' | 'annoyed' | 'disappointed' | 'sad';

export type StatusDsk = 'idle' | 'thinking' | 'speaking';

export type StatusState = 'thinking' | 'speaking' | 'done' | 'cancelled' | 'voice_stopped';

export type StatusTts = 'idle' | 'synthesizing';

export type AudioErrorCode = 'empty_text' | 'action_only' | 'too_short' | 'invalid_language' | 'text_too_long' | 'user_disabled' | 'voice_stopped' | 'timeout' | 'rate_limited' | 'service_unavailable' | 'synthesis_failed' | 'no_reference' | 'transient_error' | 'service_error';

export type TranslationErrorCode = 'translation_empty' | 'translation_timeout' | 'translation_unavailable';

export type RuntimeErrorCode = 'unauthenticated' | 'invalid_request' | 'runtime_scope_mismatch' | 'provider_busy' | 'unknown_provider' | 'model_unavailable' | 'missing_credential' | 'runtime_update_failed';

export interface RuntimeUpdatePayload {
  request_id: string;
  provider_id?: string;
  model?: string;
  reasoning_effort?: string | null;
  worldline?: Worldline;
  conversation_id?: string | null;
  read_only?: boolean;
}

export interface MemoryReferencedItem {
  kind: 'fact' | 'experience';
  id: string;
  via: 'supplement' | 'episodic' | 'recall';
  label: string;
  created_at: string | null;
}

export interface MemoryRecordedChange {
  kind: 'fact' | 'experience';
  id: string;
  change: 'create' | 'refine' | 'supersede';
  label: string;
  created_at: string | null;
}

export interface WsStatusFrame {
  type: 'status';
  dsk: StatusDsk;
  state: StatusState;
  tts?: StatusTts;
  notice?: string;
  tool?: string;
  /** What a web lookup sends out: the search words, or the address of the page. */
  query?: string;
  reason?: string;
}

export interface WsErrorFrame {
  type: 'error';
  message: string;
  code?: string;
  recoverable?: boolean;
}

export interface MemoryFailure {
  job_id: string;
  identity_mode: IdentityMode;
  retryable: boolean;
}

/** Why a reply is not whole, or why there is none. A reply that finished has no ending. The client says it in words and offers what to do next; she never does. */
export interface ReplyEnding {
  /** stopped: turn.cancel. cut_in: the person sent their next line before she was through; the client says nothing about it. interrupted: the app was closed, lost its connection or changed settings mid-reply. length: the model reached its output limit. cut: the provider's stream broke off. timeout, unreachable, provider_down: no answer in time, no connection, a 5xx. no_key, key_rejected, balance, rate_limited, too_long, refused, no_images, model_missing: what the provider turned down. provider_error: a refusal nobody here recognises; detail has its words. attachment: a file could not be sent; detail says why. empty: the provider answered with nothing. failed: a fault in the app. sign_in_again: the ChatGPT sign-in is over. plan_limit: the usage limit of the ChatGPT plan, or the one set for this app there, is reached. plan_refused: ChatGPT does not let this account use its plan here. */
  reason: 'stopped' | 'cut_in' | 'interrupted' | 'length' | 'cut' | 'timeout' | 'unreachable' | 'no_key' | 'key_rejected' | 'balance' | 'rate_limited' | 'too_long' | 'refused' | 'no_images' | 'model_missing' | 'provider_down' | 'provider_error' | 'attachment' | 'empty' | 'failed' | 'sign_in_again' | 'plan_limit' | 'plan_refused';
  /** The provider's own words, shortened, without keys or URL parameters. */
  detail?: string;
}

/** How far a reply had got for the person when they broke into it. Only the client knows what it had let out, so it says; the rest was never said and does not come back. */
export interface ReplyCut {
  /** The reply they broke into, still running or already completed. */
  turn_id: string;
  /** Sentences on the screen, from the first on. Absent: every sentence sent as segment.ready. */
  said?: number;
  /** Sentences her voice had got through, the one she is just finishing included. Absent: she had no voice. */
  heard?: number;
}

export interface SourceItem {
  title: string;
  site: string;
  url: string;
  date?: string;
  excerpt: string;
}

export interface SheetSources {
  id: string;
  no: number;
  title: string;
  kind: 'sources';
  query: string;
  via?: string;
  untrusted: true;
  items: SourceItem[];
}

/** A page she wrote, in Markdown; or, with original, the user's own words copied exactly, shown as they are and never parsed. drawing marks one still being written (turn.sheets only). */
export interface SheetText {
  id: string;
  no: number;
  title: string;
  kind: 'text';
  text: string;
  original: boolean;
  drawing?: true;
}

/** What a reply did to a working sheet: which of the sheet's moves came with it. The sheet itself is in GET /api/conversations/{conversation_id}/estimates. */
export interface SheetEstimate {
  id: string;
  no: number;
  title: string;
  kind: 'estimate';
  estimate_id: string;
  moves: number[];
}

export type Sheet = SheetText | SheetSources | SheetEstimate;

export interface ChatAuth {
  type: 'auth';
  worldline?: Worldline;
  protocol?: 1 | 2 | '1' | '2' | 'v2';
  conversation_mode?: ConversationMode;
  conversation_id?: string | null;
  default_identity_mode?: IdentityMode;
  identity_mode?: IdentityMode;
  self_name?: string;
  client?: string;
  provider_id?: string;
  model?: string | null;
  sovits_url?: string;
  system_prompt?: string;
  temperature?: number;
  enable_tts?: boolean;
  reasoning_effort?: string | null;
  runtime_update?: RuntimeUpdatePayload;
}

export interface ChatPing {
  type: 'ping';
}

export interface ChatSend {
  type: 'chat.send';
  content: string;
  conversation_id?: string;
  worldline?: Worldline;
  attachment_ids?: string[];
  voice_preview_id?: string;
  cut?: ReplyCut;
  /** The person shows her what they did to a working sheet, without a word if content is empty. Their moves go along with any message that is not told to leave them out; this only allows the empty one. */
  show_sheets?: boolean;
  /** The client's own id for this line, up to 80 letters, digits and hyphens; it becomes the turn's id. Sent again with the same id after a lost connection, a line that is already in the conversation is accepted with `repeated` and not said twice. */
  send_id?: string;
}

export interface ChatTurnCancel {
  type: 'turn.cancel';
  cut?: ReplyCut;
}

export interface ChatTurnWithdraw {
  type: 'turn.withdraw';
  task_id: string;
}

export interface ChatVoiceStop {
  type: 'voice.stop';
}

export interface ChatConversationSwitch {
  type: 'conversation.switch';
  conversation_id: string;
  request_id?: string;
  reasoning_effort?: string | null;
}

export interface ChatWorldlineSwitch {
  type: 'worldline.switch';
  target_worldline: Worldline;
  request_id?: string;
  conversation_mode?: ConversationMode;
  reasoning_effort?: string | null;
}

export interface ChatSessionSetRuntime {
  type: 'session.set_runtime';
  request_id: string;
  provider_id?: string;
  model?: string;
  reasoning_effort?: string | null;
  worldline?: Worldline;
  conversation_id?: string | null;
  read_only?: boolean;
}

export interface ChatConfigUpdate {
  type: 'config_update';
  api_key?: string;
  sovits_url?: string;
  default_identity_mode?: IdentityMode;
  identity_mode?: IdentityMode;
  self_name?: string;
  system_prompt?: string;
  worldline?: Worldline;
  temperature?: number;
  enable_tts?: boolean;
  model?: string;
  reasoning_effort?: string | null;
}

/** /ws/chat, client to server. */
export type ChatClientMessage =
  | ChatAuth
  | ChatPing
  | ChatSend
  | ChatTurnCancel
  | ChatTurnWithdraw
  | ChatVoiceStop
  | ChatConversationSwitch
  | ChatWorldlineSwitch
  | ChatSessionSetRuntime
  | ChatConfigUpdate;

export interface ChatSessionReady {
  type: 'session.ready';
  provider_id: string;
  model: string;
  reasoning_effort: string | null;
  conversation_mode: ConversationMode;
  conversation_id: string | null;
  worldline: Worldline;
  generation: number;
  emotion: Emotion;
}

export interface ChatSessionRuntimeUpdated {
  type: 'session.runtime_updated';
  request_id: string;
  provider_id: string;
  model: string;
  reasoning_effort: string | null;
  effective: 'immediate' | 'next_turn';
}

export interface ChatSessionRuntimeError {
  type: 'session.runtime_error';
  request_id: string;
  code: RuntimeErrorCode;
  message: string;
}

export interface ChatConversationSwitched {
  type: 'conversation.switched';
  request_id: string;
  conversation_id: string;
  worldline: Worldline;
  generation: number;
  emotion: Emotion;
  reasoning_effort: string | null;
}

export interface ChatConversationSwitchError {
  type: 'conversation.switch_error';
  request_id: string;
  code: 'conversation_not_found' | 'conversation_switch_failed';
  message: string;
}

export interface ChatWorldlineSwitched {
  type: 'worldline.switched';
  request_id: string;
  worldline: Worldline;
  conversation_mode: ConversationMode;
  conversation_id: string | null;
  generation: number;
  emotion: Emotion;
  provider_id: string;
  model: string;
  reasoning_effort: string | null;
}

export interface ChatWorldlineSwitchError {
  type: 'worldline.switch_error';
  request_id: string;
  code: 'unauthenticated' | 'invalid_worldline' | 'worldline_switch_failed';
  message: string;
}

export interface ChatTurnAccepted {
  type: 'turn.accepted';
  task_id: string;
  queued: boolean;
  conversation_id: string;
  worldline: Worldline;
  /** This send_id had arrived before. No turn starts. */
  repeated?: true;
}

export interface ChatConversationTurnState {
  type: 'conversation.turn_state';
  conversation_id: string;
  worldline: Worldline;
  running: boolean;
  queued: string[];
}

export interface ChatTurnStarted {
  type: 'turn.started';
  conversation_id: string;
  turn_id: string;
  generation: number;
}

export interface ChatSegmentReady {
  type: 'segment.ready';
  conversation_id: string;
  turn_id: string;
  generation: number;
  segment_id: number;
  ja: string;
  emotion: Emotion;
}

/** The subtitle of a sentence sent as segment.ready. Nothing waits for it: it can come after later sentences, after the sentence's audio and after turn.completed. One comes for every sentence, with an empty zh and translation_error when there is none, but none after the person stopped the reply. */
export interface ChatSegmentTranslated {
  type: 'segment.translated';
  conversation_id: string;
  turn_id: string;
  generation: number;
  segment_id: number;
  zh: string;
  translation_error?: TranslationErrorCode;
}

export interface ChatSegmentAudio {
  type: 'segment.audio';
  ja?: string;
  conversation_id: string;
  turn_id: string;
  generation: number;
  segment_id: number;
  data: string;
  emotion: Emotion;
}

export interface ChatSegmentAudioError {
  type: 'segment.audio_error';
  conversation_id: string;
  turn_id: string;
  generation: number;
  segment_id: number;
  reason: AudioErrorCode;
  emotion: Emotion;
}

export interface ChatTurnHeartbeat {
  type: 'turn.heartbeat';
  conversation_id: string;
  turn_id: string;
  generation: number;
}

export interface ChatTurnTranslationRepaired {
  type: 'turn.translation_repaired';
  conversation_id: string;
  turn_id: string;
  generation: number;
  content: string;
}

export interface ChatTurnCompleted {
  type: 'turn.completed';
  conversation_id: string;
  turn_id: string;
  generation: number;
  segment_count: number;
  ending?: ReplyEnding;
  sheets?: Sheet[];
}

export interface ChatTurnCancelled {
  type: 'turn.cancelled';
  conversation_id: string | null;
  turn_id: string;
  generation: number;
  ending?: ReplyEnding;
  /** Why an accepted chat task ended unsent: stopped (turn.cancel or another stop), withdrawn (turn.withdraw), erased (its conversation was deleted, truncated or forgotten; its text must not be offered again), failed (it failed before its message was stored, whether or not turn.started was sent; the client may offer its text again). */
  reason?: 'stopped' | 'withdrawn' | 'erased' | 'failed';
}

export interface ChatTurnHistorySaved {
  type: 'turn.history_saved';
  conversation_id: string;
  turn_id: string;
  generation: number;
  ending?: ReplyEnding;
}

/** Every sheet the running reply has drawn so far, sent again as they grow. Each frame replaces the one before; turn.completed carries the final list. */
export interface ChatTurnSheets {
  type: 'turn.sheets';
  conversation_id: string;
  turn_id: string;
  generation: number;
  sheets: (SheetText | SheetEstimate)[];
}

export interface ChatMemoryReferenced {
  type: 'memory.referenced';
  conversation_id: string;
  turn_id: string;
  generation: number;
  items: MemoryReferencedItem[];
}

export interface ChatMemoryFailed {
  type: 'memory.failed';
  conversation_id: string;
  source_message_id: number;
  turn_id: string;
  failure: MemoryFailure;
}

export interface ChatMemoryRecorded {
  type: 'memory.recorded';
  conversation_id: string;
  turn_id: string;
  source_message_id: number;
  changes: MemoryRecordedChange[];
}

export interface ChatConfigApplied {
  type: 'config_applied';
  reasoning_effort: string | null;
}

export type ChatStatus = WsStatusFrame;

export type ChatError = WsErrorFrame;

/** /ws/chat, server to client. */
export type ChatServerMessage =
  | ChatSessionReady
  | ChatSessionRuntimeUpdated
  | ChatSessionRuntimeError
  | ChatConversationSwitched
  | ChatConversationSwitchError
  | ChatWorldlineSwitched
  | ChatWorldlineSwitchError
  | ChatTurnAccepted
  | ChatConversationTurnState
  | ChatTurnStarted
  | ChatSegmentReady
  | ChatSegmentTranslated
  | ChatSegmentAudio
  | ChatSegmentAudioError
  | ChatTurnHeartbeat
  | ChatTurnTranslationRepaired
  | ChatTurnCompleted
  | ChatTurnCancelled
  | ChatTurnHistorySaved
  | ChatTurnSheets
  | ChatMemoryReferenced
  | ChatMemoryFailed
  | ChatMemoryRecorded
  | ChatConfigApplied
  | ChatStatus
  | ChatError;

export interface VoiceAuth {
  type: 'auth';
}

export interface VoiceStart {
  type: 'voice.start';
  sample_rate?: 8000 | 16000 | 22050 | 24000 | 44100 | 48000;
  channels?: 1 | 2;
}

export interface VoiceCommit {
  type: 'voice.commit';
}

export interface VoiceCancel {
  type: 'voice.cancel';
}

export interface VoicePing {
  type: 'ping';
}

/** /ws/voice, client to server. */
export type VoiceClientMessage =
  | VoiceAuth
  | VoiceStart
  | VoiceCommit
  | VoiceCancel
  | VoicePing;

export interface VoiceReady {
  type: 'voice.ready';
  worldline: Worldline;
  vad_silence_ms: number;
}

export interface VoiceError {
  type: 'voice.error';
  message: string;
  code?: 'data_unavailable' | 'data_relocating' | 'invalid_worldline' | 'unauthorized' | 'invalid_frame' | 'invalid_audio_format' | 'stt_unavailable';
  stage?: 'stt';
  degraded?: boolean;
}

export interface VoiceDiscarded {
  type: 'voice.discarded';
  reason: 'too_short';
}

export interface VoiceCancelled {
  type: 'voice.cancelled';
}

export interface VoiceSttStatus {
  type: 'stt.status';
  state: 'transcribing';
  reason: 'vad_silence' | 'max_duration' | 'manual_commit';
}

export interface VoiceSttPartial {
  type: 'stt.partial';
  content: string;
}

export interface VoiceSttFinal {
  type: 'stt.final';
  content: string;
  emotion: string;
  confidence: number;
  preview_id?: string;
}

export interface VoicePong {
  type: 'pong';
}

/** /ws/voice, server to client. */
export type VoiceServerMessage =
  | VoiceReady
  | VoiceError
  | VoiceDiscarded
  | VoiceCancelled
  | VoiceSttStatus
  | VoiceSttPartial
  | VoiceSttFinal
  | VoicePong;
