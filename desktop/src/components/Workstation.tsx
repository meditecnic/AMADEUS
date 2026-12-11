import { apiFetch } from '../apiBase';
import React, { useState, useEffect, useLayoutEffect, useCallback, useMemo, useRef, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import { useExitPresence } from '../design-system/useExitPresence';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { useScrollPinning } from '../hooks/useScrollPinning';
import {
  getOrCreateAmadeusSessionId,
  useAmadeusWS,
  type HistoryMessageRow,
  type Message,
  type PendingConversationTarget,
  type SessionRuntime,
  type SetRuntimeRequest,
  type SetRuntimeResult,
} from '../hooks/useAmadeusWS';
import {
  loadStoredIdentityMode,
  loadStoredSelfName,
  normalizeIdentityMode,
  persistIdentityMode,
  persistSelfName,
  SettingsModal,
  type CredentialStatus,
  type IdentityMode,
  type WebSearchProviderId,
  type WebSearchProviderInfo,
  type WebSearchSettingsSnapshot,
} from './SettingsModal';
import { HistorySidebar, type ConversationSummary } from './HistorySidebar';
import { TtsDebugPanel } from './TtsDebugPanel';
import AvatarViewer from './AvatarViewer';
import * as assetPackMod from '../assetPack';
import { useAudioPlayer, audioPlayer } from '../hooks/useAudioPlayer';
import { audioService } from '../services/AudioService';
import { BilingualMessage } from './BilingualMessage';
import { sentenceArrivals, useArrivalMemory } from '../workstation/arrivalMemory';
import { parseLeadingEmotion, stripHistoryEmotionTags } from '../workstation/emotion';
import { Atmosphere } from '../workstation/Atmosphere';
import { DraftWord } from '../workstation/DraftWord';
import { DIVERGENCE, Nixie, WORLDLINE_NAME, useTunedValue } from '../workstation/Nixie';
import { MENU_SECTIONS, SoundChannel, SystemMenu, type MenuSection } from '../workstation/SystemMenu';
import { WorldlinePanel } from '../workstation/WorldlinePanel';
import { useWorldlineLedger } from '../workstation/worldlineLedger';
import { ConnectionsPanel } from '../workstation/ConnectionsPanel';
import { adoptShelves, shelved, useModelShelf } from '../workstation/modelShelf';
import { WorldlineShift } from '../workstation/WorldlineShift';
import { scheduleShiftPrewarm } from '../workstation/shiftStage';
import { rememberWorkstationFonts } from '../workstation/fontWarmup';
import { ShiftTransaction } from '../workstation/shiftTransaction';
import { ConfirmDialog } from '../workstation/ConfirmDialog';
import { sessionDialogFallback } from '../workstation/focusHandoff';
import { SideColumn, SideGrip, SIDE_WIDTH_KEY, loadSideWidth } from '../workstation/SideGrip';
import { PresenceModal } from '../design-system/PresenceModal';
import { PresenceToast } from '../design-system/PresenceToast';
import { chatCheckMessage, requestChatCheck, type ChatCheckState } from '../workstation/ConnectionCheck';
import { DataPanel, RelocationRestartBanner, type DataRelocationState } from '../workstation/DataPanel';
import { AssetPackGroup } from '../workstation/AssetPackGroup';
import { UsagePanel } from '../workstation/UsagePanel';
import { AboutPanel } from '../workstation/AboutPanel';
import { RestoreNotice, useRestoreFailure } from '../workstation/RestoreNotice';
import { NoticeSlot } from '../workstation/NoticeSlot';
import { createErrorText, openErrorText, runtimeErrorText, sessionErrorText } from '../workstation/errorCopy';
import { checkAfterLogin, updateWaiting, useUpdates } from '../workstation/updates';
import { PresenceIndicator, PRESENCE_LABELS } from '../workstation/PresenceIndicator';
import { ACT_WORDS, ActStatus, actOf, knownAct } from '../workstation/ActGlyph';
import { ErrorText } from '../workstation/logParts';
import { SendKey } from '../workstation/SendKey';
import { Engram, GearDial, OpenSwitch, PencilRing } from '../workstation/TitleStrip';
import { Stamp } from '../workstation/Stamp';
import { conversationNo, conversationNumbers } from '../workstation/numbering';
import { VoiceScope } from '../workstation/VoiceScope';
import { OverlayRootContext, Tip, TipProvider } from '../workstation/Tip';
import { SelectionCopyMenu, TextFieldMenu } from '../workstation/menus';
import {
  MessageMenu,
  TruncateConfirmDialog,
  copyText,
  formatReplayError,
  formatTruncateError,
  resolveTruncateFromHistory,
  type ReplayStatus,
  type TruncateTarget,
} from '../workstation/MessageMenu';
import { hearKeystroke } from '../workstation/voiceEnvelope';
import { Composer, type ComposerPreview } from '../workstation/composer/Composer';
import { SentExtras, onlyAttachments } from '../workstation/composer/SentExtras';
import { keepPreviews } from '../workstation/composer/sentPreviews';
import { attachmentsLine } from '../workstation/composer/tray';
import { useComposerTray } from '../workstation/composer/tray';
import { useStage2 } from '../workstation/stage2/source';
import type { TurnExtras } from '../workstation/stage2/types';
import { SheetSlip } from '../workstation/sheets/SheetSlip';
import { SourcesNote } from '../workstation/sheets/SourcesNote';
import { SheetDesk, SheetIndex } from '../workstation/sheets/SheetDesk';
import { useSheetDesk } from '../workstation/sheets/useSheetDesk';
import { useFreshSheets } from '../workstation/sheets/useFreshSheets';
import '../workstation/sheets/sheets.css';
import { wsTransition } from '../workstation/motionTokens';
import { MotionConfig, animate } from 'motion/react';
import { ForgetConversationModal } from './ForgetConversationModal';
import { BACKUP_RESIDUE_NOTE } from '../workstation/erasureCopy';
import { MemorySpace, type MemoryLink, type MemorySpaceControl } from '../memory-space/MemorySpace';
import { RecordedMarks, ReferencedMarks, type MemoryOpenRequest } from '../memory-space/ChatMarks';
import '../memory-space/MemorySpace.css';
import {
  ProviderControls,
  resolveThinkingValue,
  thinkingOptionLabel,
  type ModelAlert,
  type ModelCatalogEntry,
  type ModelDiscoveryStatus,
  type ProviderMetadata,
} from './ProviderControls';

/**
 * Post-login entrance, driven by the login terminal's timeline:
 * locked (mounted under the login terminal while the password is typed: drawn, but inert, and nothing is read,
 * connected or played until it is unlocked) → hold (unlocked, still, under the drafting sheet) → draft (the pen sweeps the sheet away and the
 * instruments are drawn in behind it) → docked (the title wordmark has landed in the header) → done.
 * 'none' skips it (reduced motion, tests, direct mounts).
 */
export type EntrancePhase = 'none' | 'locked' | 'hold' | 'draft' | 'docked' | 'done';

// Keep in sync with backend chat_ws.MAX_USER_MESSAGE_LENGTH.
const MAX_USER_MESSAGE_LENGTH = 8000;
const isUserMessageTooLong = (content: string) => Array.from(content.trim()).length > MAX_USER_MESSAGE_LENGTH;
/** Plain explanations for worldline switch failure codes; the code itself is never shown. */
const WORLDLINE_ERROR_HINTS: Record<string, string> = {
  socket_not_ready: '和本地服务的连接还没就绪，请等连接恢复后再试。',
  connection_closed: '跃迁途中和本地服务断开了，请等连接恢复后再试。',
  session_rejected: '当前对话还没有连上模型，请先在「连接」里检查后再试。',
};
const AUDIO_INFO_REASONS = new Set(['action_only', 'tts_absent']);
/** What an empty conversation says once the line is up (audit 4.2 #3): SG plainly, β as the line's operator would. */
const EMPTY_INVITE = {
  steins_gate: { head: '要聊点什么？', line: '随时开口就行。' },
  beta: { head: '链路已接通', line: '随时可以开始。' },
} as const;

interface WorkstationProps {
  worldline: 'steins_gate' | 'beta';
  onWorldlineChange: (wl: 'steins_gate' | 'beta') => void;
  onLogout: () => void;
  entrance?: EntrancePhase;
  onEntranceSettled?: () => void;
  /** Mounted under the terminal ('hold') and its first frames are on screen: the terminal may start its sweep. */
  onStageReady?: () => void;
  /** Mounted ahead under the terminal ('locked') and drawn: a login now only has to unlock it. */
  onPrepared?: () => void;
  /** The original's line was typed at the login: the meter rolls its digits like dice before it settles. */
  easterEgg?: boolean;
}

type ConversationEntry = PendingConversationTarget & {
  conversation: ConversationSummary;
  switchDispatched: boolean;
};
type ConversationCreateResult = { status: 'failed' } | {
  status: 'created'; conversation: ConversationSummary; requestEpoch: number; entered: Promise<boolean>;
};

type ConversationEntryOptions = { deferPlaybackStop?: boolean };

/**
 * User message language tag: only when content includes real Japanese kana.
 * Hiragana / Katakana (incl. halfwidth). Han-only CJK (e.g. Chinese) must NOT
 * force lang="ja" — document root is zh-CN.
 */
export function contentHasJapaneseKana(text: string): boolean {
  return /[\u3040-\u309F\u30A0-\u30FF\uFF66-\uFF9D]/.test(text);
}

/** Q14: map known tool ids to Title Case labels; never render raw unknown tool names. */
function activityOperationLabel(activeTool: string | null | undefined): string | null {
  // Known tools are said by their act (ActGlyph.tsx); an unknown one is never said by its raw name.
  const act = knownAct(activeTool);
  return act ? ACT_WORDS[act].zh : null;
}

function readStoredThinking(providerId: string, modelId: string, lastEnabled = false): string | null {
  if (!providerId || !modelId) return null;
  try {
    const key = `amadeus_pc_reasoning_effort_${providerId}_${modelId}`;
    return localStorage.getItem(lastEnabled ? `${key}_last_enabled` : key);
  } catch {
    return null;
  }
}

function writeStoredThinking(providerId: string, modelId: string, value: string | null): void {
  if (!providerId || !modelId) return;
  try {
    const key = `amadeus_pc_reasoning_effort_${providerId}_${modelId}`;
    if (value) {
      localStorage.setItem('amadeus_pc_reasoning_effort', value);
      const lastEnabled = value === 'disabled' || value === 'none' ? localStorage.getItem(key) : value;
      localStorage.setItem(key, value);
      if (lastEnabled && lastEnabled !== 'disabled' && lastEnabled !== 'none') {
        localStorage.setItem(`${key}_last_enabled`, lastEnabled);
      }
    } else {
      localStorage.removeItem('amadeus_pc_reasoning_effort');
      localStorage.removeItem(key);
    }
  } catch {
    // LocalStorage may be blocked; session state still tracks the applied value.
  }
}

function buildProviderFallbackModels(provider: ProviderMetadata | undefined): ModelCatalogEntry[] {
  if (provider?.catalog?.length) return [...provider.catalog];
  if (provider?.default_model_capability) return [provider.default_model_capability];
  return [];
}

// Memory sessions opened in this run of the app. Kept outside the workstation, which is mounted afresh after a re-login.
const memorySeenThisRun = new Set<string>();

/** `session.runtime_error` codes that concern only the request that failed: a newer thinking level still goes out. */
const THINKING_RETRY_CODES = new Set(['runtime_update_failed', 'invalid_request']);

export const Workstation: React.FC<WorkstationProps> = ({
  worldline,
  onWorldlineChange,
  onLogout,
  entrance = 'none',
  onEntranceSettled,
  onStageReady,
  onPrepared,
  easterEgg = false,
}) => {
  const reducedMotion = useReducedMotion();
  // Locked: drawn ahead under the login terminal (U 11-10: the first entrance still stalled while its pictures, layers
  // and the GPU's shaders were made after the password was accepted). Until it is unlocked it reads nothing, opens
  // no connection, plays nothing and takes no focus; every effect below that does is held back by `locked`.
  const locked = entrance === 'locked';
  const entering = locked || entrance === 'hold' || entrance === 'draft' || entrance === 'docked';
  // Gott würfelt nicht: the meter comes in on a thrown reading and, once the sheet is drawn, tunes slowly to the line
  // it is on, with the line pencilled under it for a while.
  const [dice, setDice] = useState<string | null>(() => (easterEgg ? `${Math.floor(Math.random() * 2)}.${String(Math.floor(Math.random() * 1e6)).padStart(6, '0')}` : null));
  const [eggNote, setEggNote] = useState(false);
  useEffect(() => {
    if (!dice || entrance === 'hold') return;
    const id = window.setTimeout(() => { setDice(null); setEggNote(true); }, reducedMotion ? 0 : 650);
    return () => window.clearTimeout(id);
  }, [dice, entrance, reducedMotion]);
  useEffect(() => {
    if (!eggNote) return;
    const id = window.setTimeout(() => setEggNote(false), 7600);
    return () => window.clearTimeout(id);
  }, [eggNote]);
  const [systemPrompt, setSystemPrompt] = useState('');
  const storedTtsChoice = useRef<string | null>(null);
  const [enableTts, setEnableTts] = useState(() => {
    try { storedTtsChoice.current = localStorage.getItem('amadeus_pc_enable_tts'); } catch {}
    return storedTtsChoice.current === 'true';
  });
  const [sovitsUrl, setSovitsUrl] = useState('http://127.0.0.1:9880');
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  // The system page's sections are built the first time it opens (or in idle time once the entrance is over), not
  // with the rest of the workstation: they are not on screen, and the entrance should not wait for them.
  const [menuMounted, setMenuMounted] = useState(false);
  if (isSettingsOpen && !menuMounted) setMenuMounted(true);
  const [isMemoryOpen, setIsMemoryOpen] = useState(false);
  const memoryControlRef = useRef<MemorySpaceControl | null>(null);
  const [memoryLink, setMemoryLink] = useState<MemoryLink | null>(null);
  // Where focus goes back once the transcript and header are live again: the chat mark that opened the memory
  // space, or '' for the header key. null while nothing is waiting.
  const memoryOriginRef = useRef<string | null>(null);
  // Each opening is its own visit; a session seen before in this run gets the short return entrance (v0.1.1 §3.2).
  const [memoryVisit, setMemoryVisit] = useState({ n: 0, revisit: false });
  const openMemory = (origin: string, link: MemoryLink | null) => {
    memoryOriginRef.current = origin;
    setMemoryLink(link);
    const revisit = memorySeenThisRun.has(sessionId);
    memorySeenThisRun.add(sessionId);
    setMemoryVisit((visit) => ({ n: visit.n + 1, revisit }));
    // One page at a time: the system page gives way to the memory page.
    setIsSettingsOpen(false);
    setIsMemoryOpen(true);
  };
  const openMemoryFromMark = (request: MemoryOpenRequest) => {
    if (relocating) return;
    openMemory(request.origin, { select: request.select, mark: request.mark, hintAt: request.hintAt });
  };
  useEffect(() => {
    if (isMemoryOpen || memoryOriginRef.current === null) return;
    const origin = memoryOriginRef.current;
    memoryOriginRef.current = null;
    const mark = origin ? document.querySelector<HTMLElement>(`[data-memory-mark="${CSS.escape(origin)}"]`) : null;
    (mark ?? document.querySelector<HTMLElement>('.ws2 button[aria-label="MEMORY"]'))?.focus({ preventScroll: true });
  }, [isMemoryOpen]);
  // Closing hands the page back at once; the sheet plays its exit on top, inert, and unmounts when it ends.
  const closeMemory = () => setIsMemoryOpen(false);
  const memoryPresence = useExitPresence(isMemoryOpen ? memoryVisit : null, reducedMotion, { keepOnReduced: true });
  const [inputText, setInputText] = useState('');
  const inputTextRef = useRef(inputText);
  inputTextRef.current = inputText;
  const messageTooLong = isUserMessageTooLong(inputText);
  const [apiKey, setApiKey] = useState('');
  const [webSearchApiKey, setWebSearchApiKey] = useState('');
  const [webSearchConfigured, setWebSearchConfigured] = useState(false);
  const [webSearchCredentialStatus, setWebSearchCredentialStatus] = useState<CredentialStatus>('checking');
  const [webSearchActiveProvider, setWebSearchActiveProvider] = useState<WebSearchProviderId>('tavily');
  const [webSearchProviders, setWebSearchProviders] = useState<Partial<Record<WebSearchProviderId, WebSearchProviderInfo>>>({});
  const [webSearchFallbackNote, setWebSearchFallbackNote] = useState(
    '请至少配置一个搜索提供商并设为当前使用。',
  );
  const [credentialChecked, setCredentialChecked] = useState(false);
  const [credentialStatus, setCredentialStatus] = useState<CredentialStatus>('checking');
  const [providers, setProviders] = useState<ProviderMetadata[]>([]);
  const providersRef = useRef(providers);
  providersRef.current = providers;
  const [providerListFailed, setProviderListFailed] = useState(false);
  const [providerListLoaded, setProviderListLoaded] = useState(false);
  const [availableModelsState, setAvailableModelsState] = useState<{
    providerId: string;
    models: ModelCatalogEntry[];
  }>({ providerId: '', models: [] });
  const modelShelf = useModelShelf();
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsDiscoveryStatus, setModelsDiscoveryStatus] = useState<ModelDiscoveryStatus>('idle');
  const providerModelsRequestEpochRef = useRef(0);
  const assetPackRevision = useSyncExternalStore(
    (cb) => assetPackMod.subscribeAssetPack?.(cb) ?? (() => {}),
    () => assetPackMod.getAssetPackRevision?.() ?? 0,
  );
  const packInstalled = (
    assetPackMod.hasAssetPack
      ? assetPackMod.hasAssetPack()
      : Boolean(assetPackMod.packAsset?.('assets/images/kurisu_normal1.png'))
  ) && assetPackRevision >= 0;
  const [assetPackError, setAssetPackError] = useState<string | null>(null);
  const [assetPackInfo, setAssetPackInfo] = useState<{ text: string } | null>(null);
  const [sessionId] = useState(getOrCreateAmadeusSessionId);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const [conversationListFailed, setConversationListFailed] = useState(false);
  const [conversationListWorldline, setConversationListWorldline] = useState<typeof worldline | null>(null);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const activeConversationIdRef = useRef<string | null>(null);
  activeConversationIdRef.current = activeConversationId;
  // B04: keep each conversation's unsent draft isolated (including the blank draft per worldline),
  // publishing the matching draft before paint.
  const draftScopeKey = `${worldline}:${activeConversationId ?? 'draft'}`;
  const draftsByScopeRef = useRef<Map<string, string>>(new Map());
  const draftScopeRef = useRef(draftScopeKey);
  const materializeDraftFromRef = useRef<string | null>(null);
  const deletedDraftScopeRef = useRef<string | null>(null);
  useLayoutEffect(() => {
    const previous = draftScopeRef.current;
    if (previous === draftScopeKey) return;
    draftScopeRef.current = draftScopeKey;
    if (materializeDraftFromRef.current === previous) {
      materializeDraftFromRef.current = null;
      draftsByScopeRef.current.delete(previous);
      const currentText = inputTextRef.current;
      if (currentText) draftsByScopeRef.current.set(draftScopeKey, currentText);
      else draftsByScopeRef.current.delete(draftScopeKey);
      return;
    }
    if (deletedDraftScopeRef.current === previous) {
      deletedDraftScopeRef.current = null;
      draftsByScopeRef.current.delete(previous);
    } else {
      const previousText = inputTextRef.current;
      if (previousText) draftsByScopeRef.current.set(previous, previousText);
      else draftsByScopeRef.current.delete(previous);
    }
    setInputText(draftsByScopeRef.current.get(draftScopeKey) ?? '');
  }, [draftScopeKey]);
  const [replayStatus, setReplayStatus] = useState<ReplayStatus | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const replayRunIdRef = useRef(0);
  const replayPlayingRef = useRef(false);
  const [truncateTarget, setTruncateTarget] = useState<TruncateTarget | null>(null);
  const [truncateBusy, setTruncateBusy] = useState(false);
  const [truncateError, setTruncateError] = useState<string | null>(null);
  const [messageError, setMessageError] = useState<string | null>(null);
  const [messageInfo, setMessageInfo] = useState<{ text: string } | null>(null);
  const pushMessageNotice = useCallback((notice: { text: string; kind: 'info' | 'error' }) => {
    if (notice.kind === 'error') setMessageError(notice.text);
    else setMessageInfo({ text: notice.text });
  }, []);
  const hydrateMessageIdsRef = useRef<((rows: ReadonlyArray<HistoryMessageRow>, reconcile?: boolean) => void) | undefined>(undefined);
  const messageHistoryReadRef = useRef(0);
  const messageIdRefreshRef = useRef<{ convId: string; epoch: number; promise: Promise<HistoryMessageRow[] | null> } | null>(null);
  const failedEditDraftRef = useRef<string | null>(null);
  const presentationScope = `${sessionId}:${worldline}:${activeConversationId ?? 'draft'}`;
  const presentationScopeRef = useRef<string | null>(presentationScope);
  useLayoutEffect(() => {
    presentationScopeRef.current = presentationScope;
    return () => { presentationScopeRef.current = null; };
  }, [presentationScope]);
  const [localSend, setLocalSend] = useState<{ id: string; scope: string } | null>(null);
  const [draftReconnectScope, setDraftReconnectScope] = useState<string | null>(null);
  const [conversationSearch, setConversationSearch] = useState('');
  const [conversationBusy, setConversationBusy] = useState(false);
  const [forgetTarget, setForgetTarget] = useState<ConversationSummary | null>(null);
  const [forgetError, setForgetError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ConversationSummary | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteForgetLongTerm, setDeleteForgetLongTerm] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deletedRefreshWorldline, setDeletedRefreshWorldline] = useState<string | null>(null);
  const transcriptViewportRef = useRef<HTMLDivElement>(null);
  const previousWorldlineRef = useRef(worldline);
  const committedWorldlineRef = useRef(worldline);
  const pendingWorldlineRollbackRef = useRef<'steins_gate' | 'beta' | null>(null);
  const suppressedWorldlineEffectRef = useRef<'steins_gate' | 'beta' | null>(null);
  const latestWorldlineRef = useRef(worldline);
  const conversationRequestRef = useRef(0);
  const [pendingConversation, setPendingConversation] = useState<ConversationEntry | null>(null);
  const pendingConversationRef = useRef<ConversationEntry | null>(null);
  const conversationEpochRef = useRef(0);
  const pendingEntryRef = useRef<{ epoch: number; resolve: (entered: boolean) => void } | null>(null);
  const [conversationReconnectEpoch, setConversationReconnectEpoch] = useState<number | null>(null);
  const entryInterruptedByShiftRef = useRef(false);

  const abandonConversationEntry = useCallback((reconnectToSource = true) => {
    const hadTarget = pendingConversationRef.current !== null;
    const epoch = ++conversationEpochRef.current;
    pendingEntryRef.current?.resolve(false);
    pendingEntryRef.current = null;
    pendingConversationRef.current = null;
    setPendingConversation(null);
    setConversationReconnectEpoch(null);
    setConversationBusy(false);
    if (hadTarget && reconnectToSource) setConversationReconnectEpoch(epoch);
    return epoch;
  }, []);
  useEffect(() => () => {
    conversationEpochRef.current += 1;
    pendingEntryRef.current?.resolve(false);
  }, []);

  const [enableBgm, setEnableBgm] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_enable_bgm') !== 'false'; } catch { return true; }
  });
  const [bgmVolume, setBgmVolume] = useState(() => {
    try { const v = localStorage.getItem('amadeus_pc_bgm_volume'); return v ? parseFloat(v) : 0.15; } catch { return 0.15; }
  });
  const [enableSfx, setEnableSfx] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_enable_sfx') !== 'false'; } catch { return true; }
  });
  const [sfxVolume, setSfxVolume] = useState(() => {
    try { const v = localStorage.getItem('amadeus_pc_sfx_volume'); return v ? parseFloat(v) : 1.0; } catch { return 1.0; }
  });
  const [voiceVolume, setVoiceVolume] = useState(() => {
    try {
      const v = localStorage.getItem('amadeus_pc_voice_volume');
      return v ? Math.max(0, Math.min(1, parseFloat(v))) : 1.0;
    } catch { return 1.0; }
  });
  /** Muting her voice keeps the level for restore and does not touch TTS/autoplay preferences. */
  const [voiceMuted, setVoiceMuted] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_voice_muted') === 'true'; } catch { return false; }
  });
  /** Default for *new* conversations only (Q20-A). Active conversation mode is immutable (Q21). */
  const [defaultIdentityMode, setDefaultIdentityMode] = useState<IdentityMode>(() =>
    loadStoredIdentityMode(),
  );
  /** Slice B: app-level self-mode call name (validated in SettingsModal; empty = unset). */
  const [selfName, setSelfName] = useState<string>(() => loadStoredSelfName());
  const [model, setModel] = useState<string>(() =>
    localStorage.getItem('amadeus_pc_model') || 'deepseek-flash');
  const modelRef = useRef(model);
  modelRef.current = model;
  const [draftProviderId, setDraftProviderId] = useState<string>(() => {
    try { return localStorage.getItem('amadeus_pc_provider') || 'deepseek'; } catch { return 'deepseek'; }
  });
  const draftProviderIdRef = useRef(draftProviderId);
  draftProviderIdRef.current = draftProviderId;
  const [confirmedRuntime, setConfirmedRuntime] = useState<(SessionRuntime & { scope: string }) | null>(null);
  const confirmedRuntimeRef = useRef(confirmedRuntime);
  const runtimeRequestSeqRef = useRef(0);
  // A thinking level picked and not yet confirmed (changeThinking): shown at once, sent once the one before is answered.
  type ThinkingWant = { value: string; providerId: string; model: string };
  const thinkingWantRef = useRef<ThinkingWant | null>(null);
  const thinkingBusyRef = useRef(false);
  const [thinkingWant, setThinkingWant] = useState<ThinkingWant | null>(null);
  // Model and connection switches still waiting for the server: a thinking level is only sent once they are answered.
  const switchesOutRef = useRef(0);
  const switchesSettledRef = useRef<Promise<unknown>>(Promise.resolve());
  const setRuntimeRef = useRef<((patch: SetRuntimeRequest) => Promise<SetRuntimeResult>) | undefined>(undefined);
  const pinOpsRef = useRef<Map<string, { chain: Promise<void>; committed: boolean; seq: number }>>(new Map());
  const [audioError, setAudioError] = useState<string | null>(null);
  const [audioInfo, setAudioInfo] = useState<{ code: string } | null>(null);
  const [conversationCreateError, setConversationCreateError] = useState<string | null>(null);
  /** Why opening a history conversation failed: "HTTP <status>" or "network". */
  const [conversationOpenError, setConversationOpenError] = useState<string | null>(null);
  const [sessionError, setSessionError] = useState<{
    kind: 'session' | 'worldline';
    code: string;
  } | null>(null);
  const [menuSection, setMenuSection] = useState<MenuSection>('worldline');
  const [dataRelocation, setDataRelocation] = useState<DataRelocationState | null>(null);
  // A restore that failed at startup is read once the login has unlocked the data status, and waits out a relocation.
  const restoreFailure = useRestoreFailure(!locked && !dataRelocation);
  const relocating = Boolean(dataRelocation);
  const markDataRelocating = useCallback((path?: string) => {
    setDataRelocation((cur) => {
      if (cur) return path && !cur.path ? { ...cur, path } : cur;
      return {
        ...(path ? { path } : {}),
        restartNote: '数据已迁移至新位置，需要重启 AMADEUS 才能继续使用。',
      };
    });
  }, []);
  const flagIfRelocating = useCallback(async (response: Response) => {
    if (response.status !== 503) return;
    const body = await response.clone().json().catch(() => null);
    if (body?.detail?.code === 'data_relocating') markDataRelocating();
  }, [markDataRelocating]);
  // The quiet update check, once per run; a waiting version is marked on the 系统 key and under 关于.
  const updates = useUpdates();
  const updateMark = updateWaiting(updates);
  useEffect(() => { if (!locked) checkAfterLogin(); }, [locked]);
  const [shiftConfirm, setShiftConfirm] = useState<'steins_gate' | 'beta' | null>(null);
  // The plug at the end of the header is reached for out of curiosity too: it asks before it lets go.
  const [unplugAsk, setUnplugAsk] = useState(false);
  const [nextTurnNotice, setNextTurnNotice] = useState<string | null>(null);
  const wsRootRef = useRef<HTMLDivElement>(null);
  // Tips and menus portal into the root so they carry the worldline palette (state, so portals re-render once it exists).
  const [overlayRoot, setOverlayRoot] = useState<HTMLDivElement | null>(null);
  const setWsRoot = useCallback((el: HTMLDivElement | null) => {
    wsRootRef.current = el;
    setOverlayRoot(el);
  }, []);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const sendKeyPressRef = useRef<{ mode: 'send' | 'stop'; source: 'pointer' | 'mouse' | 'key' } | null>(null);
  /** Where the sent text sat in the composer, so the new line can rise from there into the transcript. */
  const sendOriginRef = useRef<{ x: number; y: number } | null>(null);
  const speakingQueueRef = useRef<number[]>([]);
  const [speakingId, setSpeakingId] = useState<number | null>(null);
  // The header wordmark that arrives with the entrance is already inked; a later worldline change redraws it.
  const inkedLine = useRef<string | null>(entering ? worldline : null);
  useEffect(() => {
    if (inkedLine.current !== worldline) inkedLine.current = null;
  }, [worldline]);
  // Once the login has let go (after the entrance, or at once without one), hand the keyboard to the composer
  // as soon as it can take input. The session settling can disable it for a moment, so the hand-off holds for a
  // short while and gives up as soon as the user puts focus anywhere else.
  /** Keys pressed in the composer: the SG send key's bezel winds on a tooth for each (SendKey). */
  const windRef = useRef(0);
  const composerHandoffUntil = useRef<number | null>(null);
  const handComposerFocus = useCallback(() => {
    if (composerHandoffUntil.current === null) composerHandoffUntil.current = Date.now() + 3000;
    if (Date.now() > composerHandoffUntil.current) return;
    const composer = wsRootRef.current?.querySelector<HTMLTextAreaElement>('textarea.chat-input-field');
    const active = document.activeElement;
    if (active && active !== document.body && active !== composer) { composerHandoffUntil.current = 0; return; }
    if (!composer || composer.disabled || active === composer) return;
    composer.focus({ preventScroll: true });
  }, []);
  const [shift, setShift] = useState<ShiftTransaction | null>(null);
  const shiftRef = useRef<ShiftTransaction | null>(null);
  const shiftSourceMessages = useRef<Message[]>([]);
  useEffect(() => () => { shiftRef.current?.dispose(); shiftRef.current = null; }, []);
  const systemButtonRef = useRef<HTMLButtonElement>(null);
  const sideToggleRef = useRef<HTMLButtonElement>(null);
  const openMenu = useCallback((section?: MenuSection) => {
    if (section) setMenuSection(section);
    setIsSettingsOpen(true);
    // The shift stage warms while the menu is read, never inside the click that starts a shift.
    scheduleShiftPrewarm(0);
  }, []);
  // Held under the terminal, the first layout, paint and picture decoding happen while nothing moves; the frames are
  // flowing again once three in a row come at the display's pace, and only then may the pen sweep.
  const stageReadyRef = useRef(onStageReady);
  stageReadyRef.current = onStageReady;
  const preparedRef = useRef(onPrepared);
  preparedRef.current = onPrepared;
  /** Drawn ahead under the login while locked: unlocking it changes nothing on screen, so the pen need not wait. */
  const drawnAheadRef = useRef(false);
  useEffect(() => {
    if (entrance !== 'hold' && entrance !== 'locked') return undefined;
    let raf = 0;
    if (entrance === 'hold' && drawnAheadRef.current) {
      // One frame for the unlock itself to reach the screen.
      raf = requestAnimationFrame(() => stageReadyRef.current?.());
      return () => cancelAnimationFrame(raf);
    }
    let last = 0;
    let steady = 0;
    const frame = (t: number) => {
      steady = last && t - last < 24 ? steady + 1 : 0;
      last = t;
      if (steady >= 3) {
        if (entrance === 'locked') { drawnAheadRef.current = true; preparedRef.current?.(); } else stageReadyRef.current?.();
        return;
      }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [entrance]);
  useEffect(() => {
    if (entering || menuMounted || typeof window.requestIdleCallback !== 'function') return undefined;
    const id = window.requestIdleCallback(() => setMenuMounted(true), { timeout: 6000 });
    return () => window.cancelIdleCallback(id);
  }, [entering, menuMounted]);
  // ...and once the entrance has settled, in idle time (never on top of it).
  useEffect(() => {
    if (entering) return undefined;
    // Compiling the shift's shaders holds the GPU for a moment; well after the entrance, in idle time.
    const cancelPrewarm = scheduleShiftPrewarm(6000);
    // The faces this screen used are loaded on the login terminal next time.
    const fonts = window.setTimeout(rememberWorkstationFonts, 4000);
    return () => { cancelPrewarm(); window.clearTimeout(fonts); };
  }, [entering]);
  const closeMenu = useCallback(() => setIsSettingsOpen(false), []);
  const worldlineLedger = useWorldlineLedger(sessionId, isSettingsOpen && menuSection === 'worldline' && !relocating);
  /** Lands on the connections page with focus on either the key field or the first usable other connection. */
  const openConnectionsAt = useCallback((target: 'key' | 'list') => {
    openMenu('connections');
    const selector = target === 'key'
      ? '[data-testid="credential-input"]'
      : '.ws2-cx-row:not(.is-active) .main';
    // A conversation's provider switch lands asynchronously, so the key field may appear a moment later.
    let tries = 0;
    const attempt = () => {
      const el = document.querySelector<HTMLElement>(selector);
      if (el) {
        // Scroll only the menu body: scrolling the clipped `.ws2` root would shift the whole page.
        el.focus({ preventScroll: true });
        const body = el.closest<HTMLElement>('.ws2-sys-body');
        if (body) body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 2;
      } else if (++tries < 20) {
        window.setTimeout(attempt, 100);
      }
    };
    window.setTimeout(attempt, 100);
  }, [openMenu]);
  /** Lands on 02 连接 at one connection, found by its provider ID (two connections can share a name): a
   *  connected one unfolds with focus on its key action (「填写」/「更换」) or on the row itself; a built-in service
   *  without its key is listed under 添加, so its entry opens the connect window at the key field. */
  const openConnectionRow = useCallback((providerId: string, focus: 'key' | 'row') => {
    openMenu('connections');
    const byId = (selector: string) => Array.from(document.querySelectorAll<HTMLElement>(selector))
      .find((el) => el.dataset.providerId === providerId);
    let tries = 0;
    const attempt = () => {
      const row = byId('.ws2-cx-row');
      const main = row?.querySelector<HTMLButtonElement>('.main');
      const entry = row ? undefined : byId('.ws2-cx-entry');
      if (entry instanceof HTMLButtonElement) {
        entry.click();
        return;
      }
      if (!row || !main) {
        if (++tries < 20) window.setTimeout(attempt, 100);
        return;
      }
      // The unfolding is committed before focus moves: until then the detail is inert and the browser will not focus in.
      if (main.getAttribute('aria-expanded') !== 'true') flushSync(() => main.click());
      const keyAction = Array.from(row.querySelectorAll<HTMLButtonElement>('.detail button'))
        .find((button) => button.textContent === '填写' || button.textContent === '更换');
      const el = focus === 'key' && keyAction ? keyAction : main;
      el.focus({ preventScroll: true });
      const body = el.closest<HTMLElement>('.ws2-sys-body');
      if (body) body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 2;
    };
    window.setTimeout(attempt, 100);
  }, [openMenu]);
  // Chat verification results are local and keyed by provider + model + config version.
  const [chatChecks, setChatChecks] = useState<Record<string, ChatCheckState>>({});
  const [configVersions, setConfigVersions] = useState<Record<string, number>>({});
  const configVersionsRef = useRef(configVersions);
  configVersionsRef.current = configVersions;
  const checkKey = (providerId: string, modelId: string, version = configVersionsRef.current[providerId] ?? 0) =>
    `${providerId}::${modelId}::${version}`;
  const runChatCheck = useCallback(async (providerId: string, modelId: string, version?: number): Promise<ChatCheckState | null> => {
    if (!providerId || !modelId) return null;
    const key = checkKey(providerId, modelId, version);
    setChatChecks((current) => ({ ...current, [key]: { status: 'checking' } }));
    const result = await requestChatCheck(providerId, modelId);
    setChatChecks((current) => ({ ...current, [key]: result }));
    // Only a result for the configuration that is still current may admit anything.
    return key === checkKey(providerId, modelId) ? result : null;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* Chat-selector admission is stored by the backend (`selector_admission`): a new connection is pending until
   * its first chat-check passes or the user enables it by hand. */
  const pendingProviders = providers.filter((row) => row.selector_admission === 'pending').map((row) => row.id);
  const [modelApplyError, setModelApplyError] = useState<string | null>(null);
  const [pendingConfigReconnect, setPendingConfigReconnect] = useState<{ providerId: string; seq: number } | null>(null);
  /** Address, key or model changes invalidate earlier results for that provider. */
  const bumpConfigVersion = useCallback((providerId: string) => {
    const next = (configVersionsRef.current[providerId] ?? 0) + 1;
    configVersionsRef.current = { ...configVersionsRef.current, [providerId]: next };
    setConfigVersions(configVersionsRef.current);
    return next;
  }, []);
  const [isHistoryCollapsed, setIsHistoryCollapsed] = useState(() => {
    // Narrow windows open with the rail so the floating list never covers the conversation on arrival.
    if (typeof window !== 'undefined' && window.innerWidth < 1240) return true;
    try {
      const stored = localStorage.getItem('amadeus_pc_history_collapsed');
      if (stored !== null) return stored === 'true';
    } catch {}
    return false;
  });
  // Below the breakpoint the open list is a drawer over the reading column, also when the window narrows with it open
  // (#469): a press outside it (or the header) folds it away.
  useEffect(() => {
    if (isHistoryCollapsed) return;
    const onDown = (event: PointerEvent) => {
      if (window.innerWidth >= 1240) return;
      if ((event.target as Element | null)?.closest?.('.ws2-side, .ws2-top, .ws2-dialog-scrim, [data-ws2-overlay]')) return;
      setIsHistoryCollapsed(true);
    };
    document.addEventListener('pointerdown', onDown);
    return () => document.removeEventListener('pointerdown', onDown);
  }, [isHistoryCollapsed]);

  // Persist history collapsed state
  useEffect(() => {
    try { localStorage.setItem('amadeus_pc_history_collapsed', String(isHistoryCollapsed)); } catch {}
  }, [isHistoryCollapsed]);
  // The open list's own width, remembered on this machine; folding into the rail leaves it as it was.
  const [sideWidth, setSideWidth] = useState(loadSideWidth);
  const [sideResizing, setSideResizing] = useState(false);
  // A width the grip settles on (double-click, release, keys) eases there; cleared when the column's move ends.
  const [sideEasing, setSideEasing] = useState(false);
  const settleSideWidth = useCallback((width: number, ease: boolean) => {
    setSideWidth(width);
    if (ease) setSideEasing(true);
    try { localStorage.setItem(SIDE_WIDTH_KEY, String(width)); } catch {}
  }, []);

  const TTS_DEBUG_ENABLED = (() => {
    try { return localStorage.getItem('amadeus_pc_debug_tts') === 'true'; } catch { return false; }
  })();

  // Sync AudioService with state
  useEffect(() => {
    if (locked) return;
    audioService.setEnableBGM(enableBgm);
    audioService.setBGMVolume(bgmVolume);
    audioService.setEnableSFX(enableSfx);
    audioService.setSFXVolume(sfxVolume);
  }, [locked, enableBgm, bgmVolume, enableSfx, sfxVolume]);

  // Start the worldline playlist on mount, switch it when the line changes,
  // and resume it when BGM is enabled again in the settings panel.
  useEffect(() => {
    // The login's own theme plays while this waits under it.
    if (locked) return undefined;
    if (enableBgm) audioService.playBGMForWorldline(worldline, bgmVolume);
    else audioService.stopBGM();
    return () => {
      audioService.stopBGM();
    };
  }, [locked, worldline, enableBgm, assetPackRevision]);

  // B07: info/success toasts live in their own ephemeral slots (4s auto-dismiss); persistent error
  // toasts stay untouched until manually closed and are never overwritten by info notices.
  useEffect(() => {
    if (!audioInfo) return;
    const timer = window.setTimeout(() => setAudioInfo(null), 4000);
    return () => window.clearTimeout(timer);
  }, [audioInfo]);

  useEffect(() => {
    if (!assetPackInfo) return;
    const timer = window.setTimeout(() => setAssetPackInfo(null), 4000);
    return () => window.clearTimeout(timer);
  }, [assetPackInfo]);

  useEffect(() => {
    if (!messageInfo) return;
    const timer = window.setTimeout(() => setMessageInfo(null), 4000);
    return () => window.clearTimeout(timer);
  }, [messageInfo]);

  const stopReplay = useCallback((stopPlayer = true) => {
    replayRunIdRef.current += 1;
    replayAbortRef.current?.abort();
    replayAbortRef.current = null;
    setReplayStatus(null);
    if (stopPlayer && replayPlayingRef.current) audioPlayer.stopAll();
    replayPlayingRef.current = false;
  }, []);

  useEffect(() => () => { stopReplay(); }, [stopReplay]);

  latestWorldlineRef.current = worldline;

  const loadConversations = useCallback(async () => {
    const requestId = ++conversationRequestRef.current;
    const requestedWorldline = worldline;
    setConversationListFailed(false);
    try {
      const response = await apiFetch(
        `/api/conversations?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(requestedWorldline)}`
      );
      if (!response.ok) throw new Error(`conversation query failed: ${response.status}`);
      const rows = await response.json() as ConversationSummary[];
      if (
        !workstationMountedRef.current
        || requestId !== conversationRequestRef.current
        || requestedWorldline !== latestWorldlineRef.current
      ) return [];
      setConversations(rows);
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
  }, [sessionId, worldline]);

  const workstationMountedRef = useRef(true);
  const conversationRefreshTimersRef = useRef<Set<number>>(new Set());
  useEffect(() => {
    workstationMountedRef.current = true;
    const timers = conversationRefreshTimersRef.current;
    return () => {
      workstationMountedRef.current = false;
      timers.forEach((id) => window.clearTimeout(id));
      timers.clear();
    };
  }, []);
  const scheduleConversationRefresh = useCallback(() => {
    if (!workstationMountedRef.current) return;
    const id = window.setTimeout(() => {
      conversationRefreshTimersRef.current.delete(id);
      if (!workstationMountedRef.current) return;
      void loadConversations().catch(() => undefined);
    }, 250);
    conversationRefreshTimersRef.current.add(id);
  }, [loadConversations]);

  const providersRequestEpochRef = useRef(0);
  const loadProviders = useCallback(async (refreshCapabilities = false) => {
    const requestEpoch = ++providersRequestEpochRef.current;
    try {
      const response = await apiFetch('/api/providers');
      if (!response.ok) throw new Error(`provider query failed: ${response.status}`);
      const rows = await response.json() as ProviderMetadata[];
      if (providersRequestEpochRef.current !== requestEpoch) return rows;
      adoptShelves(rows);
      setProviders(rows);
      if (refreshCapabilities) {
        setAvailableModelsState(current => {
          const catalog = rows.find(row => row.id === current.providerId)?.catalog;
          if (!catalog) return current;
          const updated = new Map(catalog.map(row => [row.id, row]));
          return { ...current, models: current.models.map(row => updated.get(row.id) ?? row) };
        });
      }
      setProviderListLoaded(true);
      setProviderListFailed(false);
      return rows;
    } catch (error) {
      if (providersRequestEpochRef.current === requestEpoch) setProviderListFailed(true);
      throw error;
    }
  }, []);

  /** false when the connection changed since `version` was read (409) or the write failed. */
  const writeAdmission = useCallback(async (
    providerId: string,
    admission: 'pending' | 'admitted' | 'manual',
    version: string | null | undefined,
  ): Promise<boolean> => {
    if (!version) return false;
    try {
      const response = await apiFetch(`/api/providers/custom-profiles/${encodeURIComponent(providerId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ selector_admission: admission, expected_configuration_version: version }),
      });
      return response.ok;
    } catch {
      return false;
    } finally {
      await loadProviders().catch(() => undefined);
    }
  }, [loadProviders]);

  // One-time move of the pre-backend admission lists; the keys are dropped only after every write succeeded.
  const admissionMigratedRef = useRef(false);
  useEffect(() => {
    if (admissionMigratedRef.current || providers.length === 0) return;
    admissionMigratedRef.current = true;
    const read = (key: string): string[] => {
      try { const raw = JSON.parse(localStorage.getItem(key) || '[]'); return Array.isArray(raw) ? raw.filter((x) => typeof x === 'string') : []; } catch { return []; }
    };
    const legacy = [
      ...read('amadeus_pc_pending_providers').map((id) => [id, 'pending'] as const),
      ...read('amadeus_pc_manual_providers').map((id) => [id, 'manual'] as const),
    ];
    if (legacy.length === 0) return;
    void (async () => {
      let ok = true;
      for (const [id, admission] of legacy) {
        const row = providers.find((p) => p.id === id);
        if (!row || row.enabled === false || row.selector_admission !== 'admitted') continue;
        if (!(await writeAdmission(id, admission, row.configuration_version))) ok = false;
      }
      if (!ok) return;
      try {
        localStorage.removeItem('amadeus_pc_pending_providers');
        localStorage.removeItem('amadeus_pc_manual_providers');
      } catch {}
    })();
  }, [providers, writeAdmission]);

  useEffect(() => {
    if (
      providers.length === 0
      || providers.some((provider) => provider.id === draftProviderId)
    ) return;
    const fallback = (
      providers.find((provider) => provider.id === 'deepseek')
      || providers[0]
    );
    if (!fallback) return;
    setDraftProviderId(fallback.id);
    setModel(fallback.default_model);
    try {
      localStorage.setItem('amadeus_pc_provider', fallback.id);
      localStorage.setItem('amadeus_pc_model', fallback.default_model);
    } catch {}
  }, [draftProviderId, providers]);

  // No stored model (cleared storage / older bug wrote '') → use the draft connection's default, not the global
  // 'deepseek-flash' placeholder, which a custom connection's server rejects.
  const modelWasStoredRef = useRef(Boolean(localStorage.getItem('amadeus_pc_model')));
  // Older builds stored only the model when opening a conversation, leaving pairs like (Mock, glm-5.2) that the
  // server rejects. Checked once against the first provider list; live discovery may legitimately add models
  // outside the static catalog, so only a model owned by another provider's catalog counts as foreign.
  const storedPairCheckedRef = useRef(false);
  useEffect(() => {
    const provider = providers.find((row) => row.id === draftProviderId);
    let foreignModel = false;
    if (provider && !storedPairCheckedRef.current) {
      storedPairCheckedRef.current = true;
      foreignModel = !provider.catalog?.some((entry) => entry.id === model)
        && providers.some((row) => row.id !== provider.id && row.catalog?.some((entry) => entry.id === model));
    }
    if (modelWasStoredRef.current && model.trim() && !foreignModel) return;
    if (!provider?.default_model) return;
    modelWasStoredRef.current = true;
    if (provider.default_model === model) return;
    setModel(provider.default_model);
    try { localStorage.setItem('amadeus_pc_model', provider.default_model); } catch {}
    window.setTimeout(() => reconnect(), 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, draftProviderId, providers]);

  const activeConversation = conversations.find((row) => row.id === activeConversationId);
  const activeConversationRef = useRef(activeConversation);
  activeConversationRef.current = activeConversation;
  const conversationNos = useMemo(() => conversationNumbers(conversations), [conversations]);
  const activeConversationNo = activeConversation ? conversationNos.get(activeConversation.id) : undefined;
  const numberOf = (id: string) => { const n = conversationNos.get(id); return n ? conversationNo(n) : undefined; };
  const runtimeScope = `${worldline}:${activeConversationId ?? 'draft'}`;
  const liveRuntime = confirmedRuntime?.scope === runtimeScope ? confirmedRuntime : null;
  const activeProviderId = liveRuntime?.providerId || activeConversation?.provider_id || draftProviderId;
  const activeProviderIdRef = useRef(activeProviderId);
  activeProviderIdRef.current = activeProviderId;
  const activeProvider = providers.find((provider) => provider.id === activeProviderId);
  const activeModelId = liveRuntime?.model || activeConversation?.model_id || model;
  const activeModelIdRef = useRef(activeModelId);
  activeModelIdRef.current = activeModelId;
  /** Q21: HUD label follows the active conversation's immutable mode; drafts inherit the
   *  settings default (the mode a materialized draft receives). Unknown/missing → okabe. */
  const activeIdentityMode = normalizeIdentityMode(
    activeConversation ? activeConversation.identity_mode : defaultIdentityMode,
  );
  /** S4-DS speaker contract: OKABE or configured self name only — never USER ID / user. */
  const userHudLabel = activeIdentityMode === 'self'
    ? (selfName.trim() ? selfName.trim() : '——')
    : 'OKABE';
  const credentialConfigured = Boolean(
    activeProvider && (!activeProvider.credential_required || activeProvider.configured)
  );
  const availableModels = useMemo(() => {
    const base = activeProvider?.model_discovery && availableModelsState.providerId === activeProviderId
      ? availableModelsState.models
      : buildProviderFallbackModels(activeProvider);
    if (!activeModelId || base.some((row) => row.id === activeModelId)) return base;
    const fromDiscovery = Boolean(activeProvider?.model_discovery)
      && availableModelsState.providerId === activeProviderId
      && modelsDiscoveryStatus !== 'idle'
      && modelsDiscoveryStatus !== 'credential_missing'
      && modelsDiscoveryStatus !== 'failed';
    const userCustom = activeProviderId === 'custom' || activeProviderId.startsWith('custom:');
    const providerEnabled = activeProvider?.enabled !== false;
    const allowUnverified = !fromDiscovery && userCustom && providerEnabled;
    return [
      ...base,
      {
        id: activeModelId,
        ...(fromDiscovery ? { request_id: activeModelId } : {}),
        display_name: activeModelId,
        lifecycle: allowUnverified ? ('unverified' as const) : ('unavailable' as const),
        // Disabled custom connections must never appear selectable.
        callable: allowUnverified,
        source: 'dynamic' as const,
        thinking_control: null,
      },
    ];
  }, [
    availableModelsState,
    activeProviderId,
    activeProvider,
    activeModelId,
    modelsDiscoveryStatus,
  ]);
  const activeModelCapability = availableModels.find(
    (row) => row.id === activeModelId,
  ) || (
    activeProvider?.default_model_capability?.id === activeModelId
      ? activeProvider.default_model_capability
      : null
  );
  const storedReasoningEffort = readStoredThinking(activeProviderId, activeModelId);
  const reasoningEffort = liveRuntime
    ? liveRuntime.reasoningEffort
    : resolveThinkingValue(activeModelCapability?.thinking_control, storedReasoningEffort, storedReasoningEffort);

  const getAuthRuntime = useCallback(() => {
    const providerId = activeProviderIdRef.current;
    const modelId = activeModelIdRef.current;
    const scope = `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
    const runtime = confirmedRuntimeRef.current;
    const reasoningEffort = runtime?.scope === scope && runtime.model === modelId && runtime.providerId === providerId
      ? runtime.reasoningEffort : readStoredThinking(providerId, modelId);
    return { providerId, model: modelId, reasoningEffort };
  }, []);

  const commitRuntime = (runtime: SessionRuntime, scopeWorldline: typeof worldline, conversationId: string | null) => {
    const { providerId, model, reasoningEffort } = runtime;
    modelWasStoredRef.current = true;
    storedPairCheckedRef.current = true;
    const confirmed = { providerId, model, reasoningEffort, scope: `${scopeWorldline}:${conversationId ?? 'draft'}` };
    confirmedRuntimeRef.current = confirmed;
    setConfirmedRuntime(confirmed);
    draftProviderIdRef.current = providerId;
    modelRef.current = model;
    activeProviderIdRef.current = providerId;
    activeModelIdRef.current = model;
    setDraftProviderId(providerId);
    setModel(model);
    try {
      localStorage.setItem('amadeus_pc_model', model);
      localStorage.setItem('amadeus_pc_provider', providerId);
    } catch {}
    if (conversationId) {
      conversationRequestRef.current += 1;
      setConversations(current => current.map(row => row.id === conversationId
        ? { ...row, provider_id: providerId, model_id: model } : row));
    }
  };

  const acceptConversationEntry = ({ conversationId, worldline: confirmedWorldline, requestEpoch }: {
    conversationId?: string | null; worldline?: 'steins_gate' | 'beta'; requestEpoch?: number;
  }) => {
    const target = pendingConversationRef.current;
    if (!target) return requestEpoch === undefined;
    if (target.requestEpoch !== requestEpoch || conversationEpochRef.current !== requestEpoch
      || target.conversationId !== conversationId || target.worldline !== latestWorldlineRef.current
      || (confirmedWorldline !== undefined && target.worldline !== confirmedWorldline)) return false;
    runtimeRequestSeqRef.current += 1;
    setNextTurnNotice(null);
    activeConversationIdRef.current = target.conversationId;
    setActiveConversationId(target.conversationId);
    setConversations(current => {
      const rows = current.some(row => row.id === target.conversationId)
        ? current : [target.conversation, ...current];
      return rows.map(row => ({ ...row, is_selected: row.id === target.conversationId }));
    });
    pendingConversationRef.current = null;
    setPendingConversation(null);
    setConversationReconnectEpoch(null);
    setConversationBusy(false);
    pendingEntryRef.current?.resolve(true);
    pendingEntryRef.current = null;
    return true;
  };

  // WebSocket hook connection management
  const {
    status,
    sessionState,
    messages,
    isThinking,
    isTurnActive,
    isSynthesizing,
    activeTool,
    activeNotice,
    emotion,
    conversationTurns,
    withdrawTurn,
    sendChat,
    canSendChat,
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
    switchConversation,
    switchWorldline,
  } = useAmadeusWS({
    enabled: !locked,
    sessionId,
    conversationId: activeConversationId,
    pendingConversation,
    systemPrompt,
    worldline,
    identityMode: defaultIdentityMode,
    selfName,
    enableTts,
    sovitsUrl,
    providerId: activeProviderId,
    model: activeModelId,
    reasoningEffort,
    getAuthRuntime,
    onAudioChunk: (sentenceId, base64Data) => {
      // Chunks play in arrival order; the head of this queue is the sentence being heard.
      speakingQueueRef.current.push(sentenceId);
      setSpeakingId(speakingQueueRef.current[0] ?? null);
      audioPlayer.playBase64(base64Data, () => {
        speakingQueueRef.current.shift();
        setSpeakingId(speakingQueueRef.current[0] ?? null);
      });
    },
    onAudioDegraded: (reason: string) => {
      // Read-aloud being off is a known state, not a per-reply event.
      if (reason === 'user_disabled') return;
      if (AUDIO_INFO_REASONS.has(reason)) setAudioInfo({ code: reason });
      else setAudioError(reason);
    },
    onTurnStarted: (conversationId) => {
      stopReplay(false);
      audioPlayer.stopAll();
      if (conversationId) {
        if (!activeConversationIdRef.current) {
          materializeDraftFromRef.current = `${latestWorldlineRef.current}:draft`;
          const runtime = confirmedRuntimeRef.current;
          if (runtime?.scope === materializeDraftFromRef.current) {
            commitRuntime(runtime, latestWorldlineRef.current, conversationId);
          }
        }
        activeConversationIdRef.current = conversationId;
        // Materializing this draft continues the same local send, unlike a history switch.
        setLocalSend(current => current?.scope === presentationScope
          ? { ...current, scope: `${sessionId}:${worldline}:${conversationId}` } : current);
        setActiveConversationId(conversationId);
        setConversations((current) => current.map((row) => ({
          ...row,
          is_selected: row.id === conversationId,
        })));
        scheduleConversationRefresh();
      }
    },
    onSessionReady: ({ conversationId, conversationMode, worldline: readyWorldline, requestEpoch, runtime }) => {
      const target = pendingConversationRef.current;
      if (target && (target.worldline !== readyWorldline || conversationMode !== 'history')) return false;
      if (!acceptConversationEntry({ conversationId, worldline: readyWorldline, requestEpoch })) return false;
      if (target && !runtime) {
        runtime = { providerId: target.providerId, model: target.model,
          reasoningEffort: readStoredThinking(target.providerId, target.model) };
      }
      if (runtime) {
        const wl = readyWorldline ?? latestWorldlineRef.current;
        const id = conversationId === undefined ? activeConversationIdRef.current : conversationId;
        activeConversationIdRef.current = id;
        setActiveConversationId(id);
        commitRuntime(runtime, wl, id);
      }
      return true;
    },
    onConversationSwitched: ({
      conversationId,
      worldline: switchedWorldline,
      requestEpoch,
      reasoningEffort: switchedEffort,
      runtime,
    }) => {
      const target = pendingConversationRef.current;
      if (!acceptConversationEntry({ conversationId, worldline: switchedWorldline, requestEpoch })) return false;
      activeConversationIdRef.current = conversationId;
      setActiveConversationId(conversationId);
      setConversationBusy(false);
      setNextTurnNotice(null);
      const row = conversationsRef.current.find((row) => row.id === conversationId);
      const providerId = target?.providerId || row?.provider_id || draftProviderIdRef.current;
      const model = target?.model || row?.model_id || modelRef.current;
      commitRuntime(runtime ?? {
        providerId, model,
        reasoningEffort: switchedEffort === undefined ? readStoredThinking(providerId, model) : switchedEffort,
      }, switchedWorldline ?? latestWorldlineRef.current, conversationId);
      return true;
    },
    onConversationSwitchError: ({ code, requestEpoch, conversationId, phase }) => {
      const target = pendingConversationRef.current;
      if (target && target.requestEpoch === requestEpoch && target.conversationId === conversationId
        && conversationEpochRef.current === requestEpoch) {
        if (phase === 'switch') {
          // A live switch_error means the server has already restored the source session.
          abandonConversationEntry(false);
        } else if (phase === 'auth') {
          // A rejected target auth cannot be used; reauthenticate the committed source.
          abandonConversationEntry();
        } else if (code === 'socket_not_ready' || code === 'connection_closed') {
          // Disconnect retires a socket, not the user's selection intent.
          setConversationReconnectEpoch(requestEpoch);
        } else {
          abandonConversationEntry();
        }
        if (code === 'conversation_not_found') void loadConversations().catch(() => undefined);
        setSessionError({ kind: 'session', code });
        return true;
      }
      if (requestEpoch !== undefined) return false;
      setConversationBusy(false);
      // Do not use the TTS toast channel for session lifecycle failures.
      setSessionError({ kind: 'session', code });
    },
    onWorldlineSwitched: ({
      worldline: switchedWorldline,
      requestId,
      providerId: switchedProviderId,
      model: switchedModel,
      reasoningEffort: switchedEffort,
    }) => {
      runtimeRequestSeqRef.current += 1;
      const targetProvider = switchedProviderId || draftProviderIdRef.current;
      const targetModel = switchedModel || modelRef.current;
      commitRuntime({
        providerId: targetProvider, model: targetModel,
        reasoningEffort: switchedEffort === undefined ? readStoredThinking(targetProvider, targetModel) : switchedEffort,
      }, switchedWorldline, null);
      const run = shiftRef.current;
      if (!run) {
        setNextTurnNotice(null);
        committedWorldlineRef.current = switchedWorldline;
        pendingWorldlineRollbackRef.current = null;
        setConversationBusy(false);
        activeConversationIdRef.current = null;
        activeProviderIdRef.current = targetProvider;
        activeModelIdRef.current = targetModel;
        setActiveConversationId(null);
        setConversations((current) => current.map((row) => ({
          ...row,
          is_selected: false,
        })));
      }
      const storedTargetEffort = readStoredThinking(targetProvider, targetModel);
      if (storedTargetEffort !== null && switchedEffort !== undefined) {
        const targetProviderRow = providersRef.current.find((row) => row.id === targetProvider);
        const targetCap = targetProviderRow?.catalog?.find((row) => row.id === targetModel)
          ?? (targetProviderRow?.default_model_capability?.id === targetModel
            ? targetProviderRow.default_model_capability
            : null);
        const desiredEffort = targetCap
          ? resolveThinkingValue(targetCap.thinking_control, storedTargetEffort, storedTargetEffort)
          : storedTargetEffort;
        if (desiredEffort !== switchedEffort) {
          void setRuntimeRef.current?.({
            worldline: switchedWorldline,
            conversationId: null,
            reasoningEffort: desiredEffort,
          }).then((res) => {
            if (
              !res?.ok
              || !workstationMountedRef.current
              || pendingConversationRef.current !== null
              || res.providerId !== targetProvider
              || res.model !== targetModel
            ) return;
            const activeShift = shiftRef.current;
            const sameTargetDraft = activeShift
              ? activeShift.to === switchedWorldline
              : (
                  activeConversationIdRef.current === null
                  && latestWorldlineRef.current === switchedWorldline
                  && committedWorldlineRef.current === switchedWorldline
                );
            if (!sameTargetDraft) return;
            commitRuntime(res, switchedWorldline, null);
            writeStoredThinking(res.providerId, res.model, res.reasoningEffort);
          });
        }
      }
      if (run && requestId) run.accept(requestId, switchedWorldline, 'success');
    },
    onWorldlineSwitchError: ({ worldline: targetWorldline, requestId, code }) => {
      const run = shiftRef.current;
      if (run) {
        if (requestId) run.accept(requestId, targetWorldline, 'fail', code);
        return;
      }
      const rollback = pendingWorldlineRollbackRef.current
        || committedWorldlineRef.current;
      pendingWorldlineRollbackRef.current = null;
      if (worldline !== rollback) {
        suppressedWorldlineEffectRef.current = rollback;
        onWorldlineChange(rollback);
      }
      setConversationBusy(false);
      // Keep audioError untouched so a concurrent TTS failure is not overwritten.
      setSessionError({ kind: 'worldline', code });
    },
    onTurnCompleted: (reconcileHistory) => {
      setLocalSend(null);
      const conversationId = activeConversationIdRef.current;
      if (conversationId) refreshMessageIds(conversationId, reconcileHistory);
      scheduleConversationRefresh();
    },
    onTurnHistorySaved: refreshMessageIds,
    onBackgroundHistorySaved: (conversationId) => {
      refreshMessageIds(conversationId, true);
      void loadConversations().catch(() => undefined);
    },
    onLocalSend: (id) => setLocalSend({ id, scope: presentationScope }),
  });
  // isThinking drops at the first sentence; the turn itself (and its lock) lasts until it ends.
  // Test doubles that only report isThinking still lock through it.
  hydrateMessageIdsRef.current = hydrateMessageIds;
  setRuntimeRef.current = setRuntime;
  const turnActive = Boolean(isTurnActive || isThinking);

  // Check the service when read-aloud is enabled without changing the user's saved choice.
  useEffect(() => {
    if (!enableTts || locked || relocating) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await apiFetch('/health/dependencies');
        if (!response.ok) return;
        const body = await response.json() as { dependencies?: { tts?: { ok?: boolean } } };
        if (cancelled || body.dependencies?.tts?.ok !== false) return;
        setAudioError('service_unavailable');
      } catch {
        // Health is advisory; the per-turn TTS error path still applies.
      }
    })();
    return () => { cancelled = true; };
  }, [enableTts, locked, relocating]);

  useEffect(() => {
    if (locked) return;
    if (pendingConversationRef.current?.worldline !== worldline
      && pendingConversationRef.current !== null) abandonConversationEntry(false);
    setActiveConversationId(null);
    setConversationOpenError(null);
    void loadConversations().catch((error) => {
      console.warn('Conversation synchronization failed:', error);
    });
  }, [locked, loadConversations]);

  // Compatibility only: production SettingsModal is embedded and cannot change the parent worldline directly.
  useEffect(() => {
    if (previousWorldlineRef.current === worldline) return;
    if (suppressedWorldlineEffectRef.current === worldline) {
      suppressedWorldlineEffectRef.current = null;
      previousWorldlineRef.current = worldline;
      return;
    }
    const rollbackWorldline = committedWorldlineRef.current;
    previousWorldlineRef.current = worldline;
    pendingWorldlineRollbackRef.current = rollbackWorldline;
    audioPlayer.stopAll();
    setConversationBusy(true);
    setActiveConversationId(null);
    if (!switchWorldline(worldline) && pendingWorldlineRollbackRef.current !== null) {
      pendingWorldlineRollbackRef.current = null;
      suppressedWorldlineEffectRef.current = rollbackWorldline;
      onWorldlineChange(rollbackWorldline);
      setConversationBusy(false);
    }
  }, [onWorldlineChange, switchWorldline, worldline]);

  useEffect(() => {
    if (locked) return undefined;
    let cancelled = false;
    const synchronizeCredential = async () => {
      setCredentialStatus('checking');
      let legacyKey = '';
      try {
        legacyKey = localStorage.getItem('amadeus_pc_api_key') || '';
      } catch {}
      try {
        if (legacyKey.trim()) {
          const response = await apiFetch('/api/providers/deepseek/credentials', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ api_key: legacyKey.trim() }),
          });
          if (!response.ok) throw new Error(`credential migration failed: ${response.status}`);
          try { localStorage.removeItem('amadeus_pc_api_key'); } catch {}
          if (!cancelled) {
            await loadProviders();
            reconnect();
          }
        } else {
          await loadProviders();
        }
      } catch (error) {
        if (!cancelled) setCredentialStatus('error');
        console.warn('Credential synchronization failed:', error);
      } finally {
        if (!cancelled) setCredentialChecked(true);
      }
    };
    void synchronizeCredential();
    return () => { cancelled = true; };
  }, [locked, loadProviders, reconnect]);

  const applyWebSearchSettings = useCallback((settings: WebSearchSettingsSnapshot) => {
    const legacyProvider = (settings as WebSearchSettingsSnapshot & { provider?: WebSearchProviderId }).provider;
    const active = (settings.active_provider || legacyProvider || 'tavily') as WebSearchProviderId;
    const providers = settings.providers || {};
    setWebSearchActiveProvider(active);
    setWebSearchProviders(providers);
    if (settings.fallback_note) setWebSearchFallbackNote(settings.fallback_note);
    const activeConfigured = Boolean(providers[active]?.configured);
    const anyConfigured = Boolean(
      settings.configured
      || activeConfigured
      || Object.values(providers).some((row) => row?.configured),
    );
    setWebSearchConfigured(activeConfigured || anyConfigured);
    setWebSearchCredentialStatus(activeConfigured ? 'configured' : 'not_configured');
  }, []);

  useEffect(() => {
    if (locked) return undefined;
    let cancelled = false;
    const loadWebSearchSettings = async () => {
      setWebSearchCredentialStatus('checking');
      try {
        const response = await apiFetch('/api/search/settings');
        if (!response.ok) throw new Error(`web search settings query failed: ${response.status}`);
        const settings = await response.json() as WebSearchSettingsSnapshot & { provider?: WebSearchProviderId };
        if (!cancelled) applyWebSearchSettings(settings);
      } catch (error) {
        if (!cancelled) setWebSearchCredentialStatus('error');
        console.warn('Web Search credential synchronization failed:', error);
      }
    };
    void loadWebSearchSettings();
    return () => { cancelled = true; };
  }, [locked, applyWebSearchSettings]);

  useEffect(() => {
    if (!credentialChecked || !activeProvider || credentialStatus === 'saving') return;
    setCredentialStatus(
      activeProvider.credential_required && !activeProvider.configured
        ? 'not_configured'
        : 'configured',
    );
  }, [activeProvider, credentialChecked, credentialStatus]);

  const loadProviderModels = useCallback(async (
    providerId: string,
    refresh = false,
  ) => {
    const requestEpoch = ++providerModelsRequestEpochRef.current;
    const provider = providersRef.current.find((row) => row.id === providerId);
    const fallback = buildProviderFallbackModels(provider);
    if (
      !provider?.model_discovery ||
      (provider.credential_required && !provider.configured)
    ) {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setAvailableModelsState({ providerId, models: fallback });
        setModelsLoading(false);
        setModelsDiscoveryStatus(
          provider?.credential_required && !provider.configured
            ? 'credential_missing'
            : 'idle',
        );
      }
      return;
    }
    setModelsLoading(true);
    try {
      const response = await apiFetch(
        `/api/providers/${encodeURIComponent(providerId)}/models?refresh=${refresh ? 'true' : 'false'}`
      );
      if (providerModelsRequestEpochRef.current !== requestEpoch) return;
      if (response.status === 409) {
        setAvailableModelsState({ providerId, models: fallback });
        setModelsDiscoveryStatus('credential_missing');
        return;
      }
      if (!response.ok) throw new Error(`model query failed: ${response.status}`);
      const payload = await response.json() as {
        catalog?: ModelCatalogEntry[];
        discovery_status?: ModelDiscoveryStatus;
        id_only?: boolean;
      };
      if (providerModelsRequestEpochRef.current !== requestEpoch) return;
      const catalog = payload.catalog?.length ? [...payload.catalog] : fallback;
      setAvailableModelsState({ providerId, models: catalog });
      setModelsDiscoveryStatus(
        payload.discovery_status === 'failed_using_cache'
          ? 'failed_using_cache'
          : (payload.id_only ? 'id_only' : (payload.discovery_status || 'live')),
      );
    } catch (error) {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setAvailableModelsState((current) => (
          current.providerId === providerId && current.models.length
            ? current
            : { providerId, models: fallback }
        ));
        setModelsDiscoveryStatus('failed');
        console.warn('Provider model discovery failed:', error);
      }
    } finally {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setModelsLoading(false);
      }
    }
  }, []);

  // Scalar signature avoids refetches on same-provider model switches or unrelated providers array refreshes (C2a #1/#2).
  const providerDiscoverySignature = activeProvider
    ? [
        activeProvider.id,
        activeProvider.model_discovery ? '1' : '0',
        activeProvider.credential_required ? '1' : '0',
        activeProvider.configured ? '1' : '0',
        activeProvider.enabled === false ? '0' : '1',
        activeProvider.configuration_version ?? '',
      ].join('|')
    : `${activeProviderId}|missing`;

  useEffect(() => {
    if (!locked && !relocating) void loadProviderModels(activeProviderId);
  }, [locked, relocating, activeProviderId, providerDiscoverySignature, loadProviderModels]);

  const { isPlaying } = useAudioPlayer();
  // stopAll() drops queued chunks without their onEnded; after a quiet moment the speaking queue is stale.
  useEffect(() => {
    if (isPlaying) return;
    const t = window.setTimeout(() => { speakingQueueRef.current = []; setSpeakingId(null); }, 800);
    return () => window.clearTimeout(t);
  }, [isPlaying]);

  useEffect(() => {
    // setVoiceVolume persists the level, so mute goes through setMuted to keep the level for restore.
    audioPlayer.setVoiceVolume?.(voiceVolume);
    audioPlayer.setMuted?.(voiceMuted);
    try { localStorage.setItem('amadeus_pc_voice_muted', String(voiceMuted)); } catch {}
  }, [voiceVolume, voiceMuted]);

  const handleVoiceVolumeChange = useCallback((value: number) => {
    const next = Math.max(0, Math.min(1, value));
    setVoiceVolume(next);
    try { localStorage.setItem('amadeus_pc_voice_volume', String(next)); } catch {}
  }, []);

  // A missing API key is an onboarding state, not chat history. The socket can
  // emit more than one authentication-related notice while it reconnects;
  // keeping those notices out of the transcript prevents a blank workspace
  // from looking like a failed conversation.
  const needsApiKey = credentialChecked && Boolean(activeProvider) && !credentialConfigured;
  // The composer row says nothing while things work: only a missing key or a failed last test gets a word by the model.
  const activeCheck = chatChecks[checkKey(activeProviderId, activeModelId)];
  const activeProviderName = activeProvider?.display_name || activeProviderId;
  const modelAlert: ModelAlert | null = needsApiKey
    ? {
      label: '填写密钥',
      description: `「${activeProviderName}」还没有密钥，点这里去「系统 → 02 连接」填写。`,
      onClick: () => openConnectionRow(activeProviderId, 'key'),
    }
    : activeCheck?.status === 'failed'
      ? {
        label: '连接异常',
        description: `刚才的连接测试没通过：${chatCheckMessage(activeCheck.code)}点这里去「系统 → 02 连接」查看。`,
        onClick: () => openConnectionRow(activeProviderId, 'row'),
      }
      : null;
  const presentationMessages = shift && !shift.committed ? shiftSourceMessages.current : messages;
  const visibleMessages = needsApiKey
    ? presentationMessages.filter((message) => !message.systemError || message.conversationEntryError || !/(API\s*Key|未认证|缺失\s*API)/i.test(message.content))
    // After switching away or configuring the key, prior missing-key / unauthenticated system notices no longer describe the active session.
    : presentationMessages.filter((message) => {
      if (!message.systemError || message.conversationEntryError) return true;
      const missing = /缺失\s*(\S+)\s*API\s*Key/i.exec(message.content);
      if (missing) return missing[1] === activeProviderId && (!credentialConfigured || sessionState === 'rejected');
      if (/未认证.*请打开设置.*API\s*Key/i.test(message.content)) {
        return !credentialConfigured || sessionState === 'rejected';
      }
      return true;
    });
  // [511] v0.2 Stage 2 preview (workstation/stage2): drafting sheets, attachments and the web switch. Only the dev-mock's
  // side channel feeds it; in a build there is no source, and none of it is drawn.
  const stage2 = useStage2(
    activeConversationId,
    visibleMessages.map((msg) => `${msg.turnId ?? ''}${msg.streaming ? '~' : ''}`).join(','),
  );
  const tray = useComposerTray();
  // [511] What just went with your line, until the dev-mock's turn record says so itself.
  const sentNowRef = useRef<{ content: string; extras: TurnExtras } | null>(null);
  const lastUserLineId = visibleMessages.reduce<string | null>((found, msg) => (msg.role === 'user' && !msg.systemError ? msg.id : found), null);
  const extrasOf = (msg: (typeof visibleMessages)[number]): TurnExtras | undefined => {
    const recorded = msg.turnId ? stage2.turns[msg.turnId] : undefined;
    if (recorded) return recorded;
    const now = sentNowRef.current;
    return now && msg.id === lastUserLineId && msg.content === now.content ? now.extras : undefined;
  };
  const abilities = stage2.abilitiesOf(activeModelId);
  const sheetsOf = (msg: Message) => (msg.role === 'assistant' && !msg.streaming && msg.turnId
    ? stage2.turns[msg.turnId]?.sheets ?? [] : []);
  // What she looked up is a footnote under the reply (SourcesNote), not a sheet for the sheet window.
  const conversationSheets = stage2.enabled ? visibleMessages.flatMap(sheetsOf).filter((sheet) => sheet.kind !== 'sources') : [];
  const freshSheets = useFreshSheets(activeConversationId, conversationSheets.map((sheet) => sheet.id), stage2.loadedFor === activeConversationId);
  const trayItems = stage2.enabled ? tray.items : [];
  const trayBlind = !abilities.vision && trayItems.some((item) => item.kind === 'image');
  const trayHeld = trayBlind || (stage2.enabled && tray.reading);
  const { clear: clearTray } = tray;
  useEffect(() => { clearTray(); }, [activeConversationId, worldline, clearTray]);
  // Drawn ahead under the login it shows what it will show the moment it is unlocked: connecting.
  const sessionConnecting = locked || status === 'CONNECTING' || (status === 'READY' && sessionState === 'unknown');
  // Between automatic attempts the socket is closed but the app is still trying; once they run out only the user can.
  const reconnecting = Boolean(retry && !retry.exhausted);
  const linkLost = Boolean(retry?.exhausted && status !== 'READY');
  const reconnectStopped = Boolean(reconnectStopReason);
  const reconnectStopMessage = reconnectStopReason === 'unauthorized'
    ? '本地服务认证失败，已停止自动重连。'
    : reconnectStopReason === 'forbidden'
      ? '后端拒绝了连接，已停止自动重连。'
      : reconnectStopReason === 'replaced'
        ? '连接已被另一个窗口接管，已停止自动重连。'
        : null;
  const retryCount = retry ? `${retry.attempt}/${retry.max}` : '';
  const sessionUsable = status === 'READY' && sessionState !== 'unknown' && sessionState !== 'rejected';
  const showSetupStatus = needsApiKey && !reconnectStopped && !reconnecting && !linkLost
    && !sessionConnecting;
  const emptyStateKind = showSetupStatus ? 'setup' : sessionConnecting || reconnecting ? 'connecting' : status.toLowerCase();
  const emptyStateMessage = reconnectStopMessage
    ? `> ${reconnectStopMessage}`
    : showSetupStatus
    ? `> 还没有配置 ${activeProvider?.display_name || activeProviderId} 的密钥，填写后即可连接。`
    : sessionState === 'rejected'
      ? '> 会话未被接受，请检查连接与模型。'
      : reconnecting
        ? `> 连接中断，正在自动重连（${retryCount}）。`
      : linkLost
        ? `> 自动重连 ${retry?.max ?? 5} 次都没有接通。请确认后端服务已启动，再重新连接。`
      : sessionConnecting
        ? '> 正在建立与 Amadeus 核心的连接，请稍候...'
        : status === 'CLOSED'
          ? '> 会话连接已关闭，系统将尝试重新连接。'
          : status === 'ERROR'
            ? '> 暂时无法连接，请检查后端服务与密钥。'
            : '> Amadeus 系统连接已建立。等待用户输入...';

  // Q14 single activity surface: known tools override Thinking; unknown tools fall back.
  // Raw activeNotice strings are never used as visible labels.
  const operationLabel = activityOperationLabel(activeTool) ?? (isThinking ? '思考中' : null);
  const activityBusy = Boolean(operationLabel || activeNotice);

  const [glitchState, setGlitchState] = useState<'none' | 'light' | 'heavy'>('none');

  const triggerGlitch = useCallback((intensity: 'light' | 'heavy') => {
    setGlitchState(intensity);
    const duration = intensity === 'heavy' ? 250 : 120;
    window.setTimeout(() => {
      setGlitchState('none');
    }, duration);
  }, []);

  const transcriptScroll = useScrollPinning({
    viewportRef: transcriptViewportRef,
    scope: presentationScope,
    content: presentationMessages,
    messageCount: visibleMessages.length,
    activity: `${isThinking}:${isSynthesizing}`,
    reducedMotion,
    paused: Boolean(shift && !shift.committed),
  });
  const { showJumpToLatest, scrollToLatest: scrollTranscriptToLatest } = transcriptScroll;
  // First-seen live lines/sentences, scoped like the scroll state; history and repairs never replay.
  const arrival = useArrivalMemory(presentationScope);
  // The line just sent rises from where it was typed into its place in the log, so the eye follows it there.
  const localSendId = localSend?.id;
  useLayoutEffect(() => {
    const origin = sendOriginRef.current;
    if (!origin || !localSendId) return;
    const text = transcriptViewportRef.current
      ?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(localSendId)}"] .ws2-user-text`);
    if (!text) return;
    sendOriginRef.current = null;
    // Measure the first line of glyphs, not the block: the user's lines are set flush right.
    const range = document.createRange();
    range.selectNodeContents(text);
    const box = range.getClientRects()[0] ?? text.getBoundingClientRect();
    const dx = origin.x - box.left;
    const dy = origin.y - box.top;
    if (Math.abs(dx) + Math.abs(dy) < 2) return;
    const rise = animate(text, { x: [dx, 0], y: [dy, 0], opacity: [0.35, 1] }, wsTransition(worldline, 'panel'));
    return () => rise.complete();
  }, [localSendId, worldline]);

  useEffect(() => {
    if (status !== 'READY' || sessionState === 'rejected'
      || (!isThinking && !isSynthesizing && !messages.some(message => message.streaming))) setLocalSend(null);
  }, [status, sessionState, messages, isThinking, isSynthesizing]);
  useLayoutEffect(() => {
    setLocalSend(current => current?.scope === presentationScope ? current : null);
  }, [presentationScope]);

  // Reconnect only after the blank draft's hook params have committed.
  useEffect(() => {
    if (!draftReconnectScope) return;
    if (draftReconnectScope === presentationScope) reconnect();
    setDraftReconnectScope(null);
  }, [draftReconnectScope, presentationScope, reconnect]);

  // The hook's layout effect commits the target/runtime params before this reconnect.
  useEffect(() => {
    if (conversationReconnectEpoch === null) return;
    if (conversationReconnectEpoch === conversationEpochRef.current
      && (!pendingConversation || pendingConversation.worldline === worldline)
      && status !== 'CONNECTING') reconnect();
    setConversationReconnectEpoch(null);
  }, [conversationReconnectEpoch, pendingConversation, reconnect, status, worldline]);

  // Any running, streaming or queued work on this connection (including background conversations) must finish
  // before a config-triggered reconnect drops the socket and cancels the connection's turn queue.
  const hasConnectionTurns = turnActive
    || isSynthesizing
    || messages.some((message) => message.streaming)
    || Object.values(conversationTurns ?? {}).some((turn) => turn.running || turn.queued.length > 0);
  useEffect(() => {
    if (!pendingConfigReconnect) return;
    const { providerId } = pendingConfigReconnect;
    if (relocating || providerId !== activeProviderId) {
      setPendingConfigReconnect(null);
      return;
    }
    if (hasConnectionTurns || conversationBusy || Boolean(pendingConversation) || Boolean(shift)) return;
    setPendingConfigReconnect(null);
    void loadProviderModels(providerId, true);
    reconnect();
  }, [
    pendingConfigReconnect,
    activeProviderId,
    hasConnectionTurns,
    conversationBusy,
    pendingConversation,
    shift,
    relocating,
    loadProviderModels,
    reconnect,
  ]);

  const handleJumpToLatest = useCallback(() => {
    scrollTranscriptToLatest({ smooth: true });
  }, [scrollTranscriptToLatest]);

  const prevEmotionRef = useRef(emotion);

  useEffect(() => {
    if (emotion !== prevEmotionRef.current) {
      if (emotion === 'tsundere') {
        triggerGlitch('heavy');
      } else {
        triggerGlitch('light');
      }
      prevEmotionRef.current = emotion;
    }
  }, [emotion, triggerGlitch]);

  // Play error SFX on WebSocket error
  useEffect(() => {
    // Missing credentials are an expected setup state, not a runtime failure.
    if (status === 'ERROR' && credentialConfigured) {
      audioService.playSFX('error', sfxVolume);
    }
  }, [status, credentialConfigured, sfxVolume]);

  const replyRunningRef = useRef(false);
  const queuedTurnsLengthRef = useRef(0);
  const relocatingRef = useRef(relocating);
  relocatingRef.current = relocating;

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const attached = stage2.enabled ? tray.items : [];
    if ((!inputText.trim() && !attached.length) || messageTooLong || submitBlocked || trayHeld) return;
    // Draft materialize (no conversation_id) always stamps okabe on the backend.
    // When the settings default is self, pre-create via API so mode is correct.
    // Okabe default keeps the existing draft path (zero regression for most sessions).
    if (!activeConversationId && normalizeIdentityMode(defaultIdentityMode) === 'self') {
      materializeDraftFromRef.current = `${worldline}:draft`;
      const created = await createConversation('self', { deferPlaybackStop: true });
      if (created.status !== 'created' || !(await created.entered)
        || created.requestEpoch !== conversationEpochRef.current) {
        materializeDraftFromRef.current = null;
        return;
      }
      if (replyRunningRef.current || queuedTurnsLengthRef.current > 0 || relocatingRef.current) return;
    }
    // [511] With only attachments, the line names them (chat.send needs words; the files go by the side channel).
    const textToSend = inputTextRef.current.trim() || attachmentsLine(attached);
    if (!textToSend) return;
    // Only a send that is certain to go out may stop voice or play the cue. voice.stop must
    // still precede chat.send, so the gate is checked first and sendChat runs last.
    if (canSendChat && !canSendChat(textToSend)) return;
    // Turn text still gates send via submitBlocked (turnActive/isSynthesizing/queued). When only leftover
    // voice is playing, stop the existing playback path then start the new Turn.
    if (isPlaying) {
      audioPlayer.stopAll();
      stopVoice();
    }
    audioService.playSFX('send', sfxVolume);
    const composer = composerRef.current;
    if (composer && !reducedMotion) {
      const box = composer.getBoundingClientRect();
      const cs = window.getComputedStyle(composer);
      sendOriginRef.current = {
        x: box.left + (parseFloat(cs.paddingLeft) || 0),
        y: box.top + (parseFloat(cs.paddingTop) || 0) - composer.scrollTop,
      };
    }
    // [511] What goes with the line reaches the dev-mock before the line itself does.
    const going = stage2.enabled ? tray.forSend() : [];
    // With the lookup pool (dev-mock) the backend picks the way through it, or says why there is none; else today's one service.
    const canLook = stage2.pool ? true : webSearchConfigured;
    if (stage2.enabled && !(await stage2.compose({ attachments: going, web: canLook && abilities.web !== 'unsupported' }))) return;
    if (!sendChat(textToSend)) return;
    if (stage2.enabled) {
      // The line shows what went with it at once, before the dev-mock has the turn to say so.
      sentNowRef.current = going.length ? { content: textToSend, extras: { attachments: going, web: false, sheets: [] } } : null;
      keepPreviews(tray.release());
    }
    draftsByScopeRef.current.delete(`${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`);
    scrollTranscriptToLatest();
    setInputText('');
    composerHandoffUntil.current = Number.POSITIVE_INFINITY;
    if (document.activeElement instanceof HTMLElement && document.activeElement !== composerRef.current) {
      document.activeElement.blur();
    }
    composerRef.current?.focus({ preventScroll: true });
  };

  const beginConversationEntry = () => {
    const target = pendingConversationRef.current;
    const epoch = abandonConversationEntry(false);
    // A dispatched switch may already have changed the server session. Retire that
    // socket before replacing the intent, even while the next HTTP request is pending.
    if (target && (target.switchDispatched || status !== 'READY'
      || sessionState === 'unknown' || sessionState === 'rejected')) {
      setConversationReconnectEpoch(epoch);
    }
    setConversationOpenError(null);
    setConversationBusy(true);
    return epoch;
  };

  const enterConversation = (
    conversation: ConversationSummary, history: Message[], requestEpoch: number,
    options: ConversationEntryOptions = {},
  ) => {
    if (requestEpoch !== conversationEpochRef.current || worldline !== latestWorldlineRef.current) return Promise.resolve(false);
    const target: ConversationEntry = {
      conversation, conversationId: conversation.id, worldline, requestEpoch, history,
      providerId: conversation.provider_id || draftProviderId, model: conversation.model_id || model,
      switchDispatched: false,
    };
    const entered = new Promise<boolean>(resolve => { pendingEntryRef.current = { epoch: requestEpoch, resolve }; });
    pendingConversationRef.current = target;
    setPendingConversation(target);
    // Self first-send preparation leaves playback to handleSend, after confirmation and its send gate.
    if (!options.deferPlaybackStop) audioPlayer.stopAll();
    target.switchDispatched = switchConversation(
      conversation.id,
      history,
      requestEpoch,
      readStoredThinking(target.providerId, target.model),
    );
    if (!target.switchDispatched) setConversationReconnectEpoch(requestEpoch);
    return entered;
  };

  function fetchMessageIds(conversationId: string, reconcile = false): Promise<HistoryMessageRow[] | null> {
    if (activeConversationIdRef.current !== conversationId) return Promise.resolve(null);
    const readId = ++messageHistoryReadRef.current;
    const entryEpoch = conversationEpochRef.current;
    const wl = latestWorldlineRef.current;
    const promise = apiFetch(
      `/api/conversations/${encodeURIComponent(conversationId)}/messages?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(wl)}`,
    )
      .then((res) => (res.ok ? res.json() : null))
      .then((rows) => {
        if (Array.isArray(rows) && readId === messageHistoryReadRef.current
          && entryEpoch === conversationEpochRef.current
          && activeConversationIdRef.current === conversationId && latestWorldlineRef.current === wl) {
          if (reconcile) hydrateMessageIdsRef.current?.(rows, true);
          else hydrateMessageIdsRef.current?.(rows);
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
  }

  function refreshMessageIds(conversationId: string, reconcile = false) {
    void fetchMessageIds(conversationId, reconcile);
  }

  const selectConversation = async (conversation: ConversationSummary, force = false) => {
    if (relocating) return false;
    if (!force && conversation.id === pendingConversationRef.current?.conversationId) return false;
    if (!force && conversation.id === activeConversationId) {
      if (pendingConversationRef.current) abandonConversationEntry();
      return false;
    }
    if (conversationBusy && !pendingConversationRef.current) return false;
    const epoch = beginConversationEntry();
    // Stays null for network errors: a thrown fetch has no status code to show.
    let failedStatus: number | null = null;
    try {
      stopReplay(false);
      audioPlayer.stopAll();
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(conversation.id)}/messages?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`
      );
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
            streaming: false,
          };
        });
      return await enterConversation(conversation, history, epoch);
    } catch (error) {
      console.warn('Conversation switch failed:', error);
      if (epoch === conversationEpochRef.current) {
        // A request replaced by a newer click stays silent; only the latest one reports,
        // and not into a worldline the user has already left.
        if (worldline === latestWorldlineRef.current) {
          setConversationOpenError(failedStatus === null ? 'network' : `HTTP ${failedStatus}`);
        }
        setConversationBusy(false);
      }
      return false;
    }
  };

  const createConversation = async (
    identityMode: IdentityMode = defaultIdentityMode,
    options: ConversationEntryOptions = {},
  ): Promise<ConversationCreateResult> => {
    if (relocating) return { status: 'failed' };
    if (conversationBusy && !pendingConversationRef.current) return { status: 'failed' };
    const epoch = beginConversationEntry();
    setConversationCreateError(null);
    // What the toast says when the server answered with a failure; anything else (no answer at all) is the general line.
    let failure: string | undefined;
    try {
      const active = conversations.find((row) => row.id === activeConversationId);
      const mode = normalizeIdentityMode(identityMode);
      const response = await apiFetch('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: sessionId,
          worldline,
          provider_id: active?.provider_id || draftProviderId,
          model_id: active?.model_id || model,
          // Never infer from nickname/session — only settings default or explicit UI.
          identity_mode: mode,
        }),
      });
      if (!response.ok) {
        await flagIfRelocating(response);
        const body = await response.json().catch(() => null);
        const code = body?.detail?.code;
        // The status and code go to the log; the toast says it in words.
        console.warn(`Conversation creation failed: HTTP ${response.status}${code ? ` ${code}` : ''}`);
        failure = createErrorText(code);
        throw new Error(failure);
      }
      const created = await response.json() as ConversationSummary;
      const entered = enterConversation(created, [], epoch, options);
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

  const patchConversation = async (
    conversation: ConversationSummary,
    patch: Record<string, unknown>,
  ) => {
    if (relocating) throw new Error('data_relocating');
    const response = await apiFetch(`/api/conversations/${encodeURIComponent(conversation.id)}?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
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

  /** Applies a runtime change; answers with the server's result, or null when nothing was sent or it no longer applies.
   *  `queued`: a thinking level picked while an earlier one was still out (changeThinking), sent even if it equals the
   *  level this render last saw confirmed, since a newer confirmation may not have rendered yet. */
  /** After a thinking change failed: whether a newer level for the same model is still waiting and the failure was
   *  about that one request (not the connection, the model or the conversation), so the newer level goes out next
   *  instead of the failure being said (Sol on #178). */
  const thinkingGoesOn = (code: string, sent: string | null | undefined) => {
    const want = thinkingWantRef.current;
    return THINKING_RETRY_CODES.has(code) && want !== null && want.value !== sent
      && want.providerId === activeProviderIdRef.current && want.model === activeModelIdRef.current;
  };

  const applyRuntimeChange = async (
    kind: 'provider' | 'model' | 'thinking',
    target: { providerId?: string; model?: string; reasoningEffort?: string | null },
    queued = false,
  ): Promise<SetRuntimeResult | null> => {
    if (relocating || conversationBusy || !setRuntime) return null;
    const originConversationId = activeConversationIdRef.current;
    const originConversationEpoch = conversationEpochRef.current;
    const originWorldline = worldline;
    const originProviderId = activeProviderId;
    const originModelId = activeModelId;
    if (kind === 'provider' && (!target.providerId || target.providerId === originProviderId)) return null;
    if (kind === 'model' && (!target.model || target.model === originModelId)) return null;
    if (kind === 'thinking' && (target.reasoningEffort === undefined || (!queued && target.reasoningEffort === reasoningEffort))) return null;

    const providerName = (id: string) => providersRef.current.find((row) => row.id === id)?.display_name || id;
    const modelName = (providerId: string, modelId: string) => {
      if (providerId === activeProviderIdRef.current) {
        const hit = availableModels.find((row) => row.id === modelId);
        if (hit) return hit.display_name;
      }
      const provider = providersRef.current.find((row) => row.id === providerId);
      return provider?.catalog?.find((row) => row.id === modelId)?.display_name
        || (provider?.default_model_capability?.id === modelId ? provider.default_model_capability.display_name : modelId);
    };
    const fallbackErrorText = () => (
      kind === 'provider'
        ? `没能切换到 ${providerName(target.providerId!)}，这段对话仍在使用 ${providerName(activeProviderIdRef.current)}。`
        : kind === 'model'
          ? `没能切换到 ${modelName(activeProviderIdRef.current, target.model!)}，这段对话仍在使用 ${modelName(activeProviderIdRef.current, activeModelIdRef.current)}。`
          : '没能切换思考档，已保留原配置。'
    );
    const sameScope = () => (
      (originConversationId === null || activeConversationIdRef.current === originConversationId)
      && conversationEpochRef.current === originConversationEpoch
      && latestWorldlineRef.current === originWorldline
      && pendingConversationRef.current === null
      && shiftRef.current === null
    );
    const applyNextTurnNotice = (res: Extract<SetRuntimeResult, { ok: true }>) => {
      if (res.effective === 'next_turn') {
        if (kind === 'model') {
          setNextTurnNotice(`下一轮生效：${modelName(res.providerId, res.model)}（本轮仍用原配置）`);
        } else if (kind === 'thinking') {
          const thinkingOption = activeModelCapability?.thinking_control?.options.find(
            (opt) => opt.value === res.reasoningEffort,
          );
          const thinkingLabel = thinkingOption ? thinkingOptionLabel(thinkingOption) : res.reasoningEffort ?? '默认';
          setNextTurnNotice(`下一轮生效：思考 ${thinkingLabel}（本轮仍用原配置）`);
        } else {
          setNextTurnNotice(`下一轮生效：${providerName(res.providerId)} · ${modelName(res.providerId, res.model)}（本轮仍用原配置）`);
        }
      } else {
        setNextTurnNotice(null);
      }
    };
    const surfaceRuntimeError = (code: string, message?: string) => {
      // Codes are said in words (errorCopy.ts); the backend's own message only stands in for a code without them.
      const currentProvider = providerName(activeProviderIdRef.current);
      const targetProvider = kind === 'provider' ? providerName(target.providerId!) : currentProvider;
      const text = runtimeErrorText(code, {
        kind,
        target: kind === 'model' ? modelName(activeProviderIdRef.current, target.model!) : targetProvider,
        targetProvider,
        currentProvider,
        currentModel: modelName(activeProviderIdRef.current, activeModelIdRef.current),
      }, message);
      if (code === 'runtime_scope_mismatch') return;
      setModelApplyError(text || fallbackErrorText());
      if (code === 'missing_credential') openConnectionsAt('key');
    };
    const reqSeq = ++runtimeRequestSeqRef.current;
    setModelApplyError(null);
    const nextProvider = providersRef.current.find((row) => row.id === target.providerId);
    const expectedModel = target.model ?? nextProvider?.default_model ?? originModelId;
    const result = await setRuntime({
      worldline: originWorldline,
      conversationId: originConversationId,
      providerId: target.providerId ?? originProviderId,
      ...(kind !== 'provider' || target.model ? { model: target.model ?? originModelId } : {}),
      reasoningEffort: target.reasoningEffort !== undefined
        ? target.reasoningEffort : readStoredThinking(target.providerId ?? originProviderId, expectedModel),
    });
    if (!workstationMountedRef.current || !sameScope()) return null;

    if (result.ok) {
      commitRuntime(result, originWorldline, activeConversationIdRef.current);
      if (kind === 'thinking' || target.reasoningEffort !== undefined || readStoredThinking(result.providerId, result.model) !== null) {
        writeStoredThinking(result.providerId, result.model, result.reasoningEffort);
      }
    }
    if (runtimeRequestSeqRef.current !== reqSeq) return result;
    if (result.ok) {
      clearConversationEntryErrors?.();
      setModelApplyError(null);
      applyNextTurnNotice(result);
    } else if (!(kind === 'thinking' && thinkingGoesOn(result.code, target.reasoningEffort))) {
      surfaceRuntimeError(result.code, result.message);
    }
    return result;
  };
  const applyRuntimeChangeRef = useRef(applyRuntimeChange);
  applyRuntimeChangeRef.current = applyRuntimeChange;

  /** A model or connection switch: a thinking level picked for the model in use and not sent yet is void (Sol on
   *  #178), and levels picked while the switch is out wait for its answer (changeThinking). */
  const startSwitch = <T,>(run: Promise<T>): Promise<T> => {
    thinkingWantRef.current = null;
    setThinkingWant(null);
    switchesOutRef.current += 1;
    const settled = run.then(() => undefined, () => undefined).finally(() => { switchesOutRef.current -= 1; });
    switchesSettledRef.current = Promise.all([switchesSettledRef.current, settled]);
    return run;
  };

  const changeProvider = (providerId: string, model?: string) => {
    void startSwitch(applyRuntimeChange('provider', model ? { providerId, model } : { providerId }));
  };

  const changeModel = (modelId: string) => {
    void startSwitch(applyRuntimeChange('model', { model: modelId }));
  };

  // The last thinking level picked wins (Sol on #178): a level picked while an earlier one is still waiting for the
  // server is kept, shown at once, and sent as soon as the earlier one is answered, even when it is the level you
  // started from. Nothing is sent while a model or connection switch is out, and a pick for a model that is no
  // longer in use is dropped, so a late level never takes the conversation back to the model it came from.
  const changeThinking = (value: string) => {
    const want = { value, providerId: activeProviderIdRef.current, model: activeModelIdRef.current };
    thinkingWantRef.current = want;
    setThinkingWant(want);
    if (thinkingBusyRef.current) return;
    thinkingBusyRef.current = true;
    void (async () => {
      try {
        // Whether the last level sent was confirmed: the next one then goes out even if it is the level this render
        // shows as confirmed, as the newer confirmation may not have rendered yet.
        let afterConfirmed = false;
        for (;;) {
          while (switchesOutRef.current > 0) await switchesSettledRef.current;
          const want = thinkingWantRef.current;
          if (!want || want.providerId !== activeProviderIdRef.current || want.model !== activeModelIdRef.current) break;
          const result = await applyRuntimeChangeRef.current('thinking', { reasoningEffort: want.value }, afterConfirmed);
          // Not sent, or nothing newer picked while it was out: done. A failure stops here too, unless it was only
          // about that request and a newer level is waiting.
          if (!result || thinkingWantRef.current?.value === want.value) break;
          if (!result.ok && !thinkingGoesOn(result.code, want.value)) break;
          afterConfirmed = result.ok;
        }
      } finally {
        thinkingBusyRef.current = false;
        thinkingWantRef.current = null;
        if (workstationMountedRef.current) setThinkingWant(null);
      }
    })();
  };

  /** Put a connection into the chat selector and select it for the draft, as creation used to do unconditionally. */
  const admitProvider = async (
    providerId: string,
    modelId: string,
    version: string | null | undefined,
    admission: 'admitted' | 'manual' = 'admitted',
  ) => {
    // `version` is the one the check started from, so a late pass never admits an edited connection.
    if (!(await writeAdmission(providerId, admission, version))) return;
    if (!workstationMountedRef.current) return;
    runtimeRequestSeqRef.current += 1;
    draftProviderIdRef.current = providerId;
    modelRef.current = modelId;
    if (activeConversationIdRef.current === null) {
      activeProviderIdRef.current = providerId;
      activeModelIdRef.current = modelId;
      confirmedRuntimeRef.current = null;
      setConfirmedRuntime(null);
    }
    setDraftProviderId(providerId);
    setModel(modelId);
    try {
      localStorage.setItem('amadeus_pc_provider', providerId);
      localStorage.setItem('amadeus_pc_model', modelId);
    } catch {}
    setPendingConfigReconnect(null);
    reconnect();
  };

  // A next-turn runtime notice belongs to the conversation and worldline it was set in.
  const nextTurnScopeRef = useRef<{ conversation: string | null; worldline: string }>({ conversation: activeConversationId, worldline });
  useEffect(() => {
    const previous = nextTurnScopeRef.current;
    const movedConversation = previous.conversation !== null && previous.conversation !== activeConversationId;
    if (movedConversation || previous.worldline !== worldline) {
      runtimeRequestSeqRef.current += 1;
      setNextTurnNotice(null);
    }
    nextTurnScopeRef.current = { conversation: activeConversationId, worldline };
  }, [activeConversationId, worldline]);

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

    setConversations((current) => current.map((row) => (
      row.id === id ? { ...row, is_pinned: nextPinned } : row
    )));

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
          setConversations((current) => current.map((row) => (
            row.id === id ? { ...row, is_pinned: currentEntry.committed } : row
          )));
        }
      } catch (error) {
        console.warn('Conversation pin update failed:', error);
        if (!workstationMountedRef.current || latestWorldlineRef.current !== targetWorldline) return;
        if (currentEntry.seq === seq) {
          setConversations((current) => current.map((row) => (
            row.id === id ? { ...row, is_pinned: currentEntry.committed } : row
          )));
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

  const deleteConversation = (conversation: ConversationSummary) => {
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
    try {
      const response = await apiFetch(`/api/conversations/${encodeURIComponent(conversation.id)}?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}${deleteForgetLongTerm ? '&forget_long_term=true' : ''}`,
        { method: 'DELETE' },
      );
      if (!response.ok) {
        await flagIfRelocating(response);
        throw new Error(`conversation delete failed: ${response.status}`);
      }
      if (presentationScopeRef.current !== presentationScope) return;
      // Commit the acknowledged deletion before optional list reconciliation.
      const deletedScope = `${worldline}:${conversation.id}`;
      draftsByScopeRef.current.delete(deletedScope);
      if (wasActive) deletedDraftScopeRef.current = deletedScope;
      conversationRequestRef.current += 1;
      setConversations(current => current.filter(row => row.id !== conversation.id));
      setDeleteTarget(null);
      if (pendingConversationRef.current?.conversationId === conversation.id) abandonConversationEntry();
      if (wasActive) {
        // Deletion supersedes entry even before its HTTP history request has staged a target.
        abandonConversationEntry(false);
        // Q51: deleting the open conversation returns to a blank draft; never silently open another one.
        if (turnActive || isSynthesizing || messages.some(message => message.streaming)) cancelTurn();
        audioPlayer.stopAll();
        transcriptScroll.cancelPending();
        setLocalSend(null);
        setActiveConversationId(null);
        resetToDraft?.();
        setDraftReconnectScope(`${sessionId}:${worldline}:draft`);
        // The blank draft reconnects before it takes input; the keyboard follows to the composer once it can.
        composerHandoffUntil.current = Date.now() + 3000;
      }
      const refresh = loadConversations();
      const refreshRequest = conversationRequestRef.current;
      await refresh.catch(error => {
        // loadConversations exposes its real refresh failure in the sidebar.
        console.warn('Conversation deleted; list refresh failed:', error);
        if (latestWorldlineRef.current === worldline && refreshRequest === conversationRequestRef.current) setDeletedRefreshWorldline(worldline);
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
      const response = await apiFetch(`/api/conversations/${encodeURIComponent(forgetTarget.id)}/forget?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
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
      if (forgetTarget.id === activeConversationId) {
        audioPlayer.stopAll();
        waitingForSwitchAck = switchConversation(
          forgetTarget.id,
          [],
          undefined,
          readStoredThinking(forgetTarget.provider_id || draftProviderId, forgetTarget.model_id || model),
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

  const handleStopVoice = () => {
    stopReplay(false);
    audioPlayer.stopAll();
    stopVoice();
  };

  const handleCancelTurn = () => {
    setLocalSend(null);
    transcriptScroll.cancelPending();
    stopReplay(false);
    audioPlayer.stopAll();
    cancelTurn();
  };

  const handleCopyMessage = useCallback((text: string, label: string) => {
    void copyText(text).then((ok) => {
      pushMessageNotice(ok ? { text: label, kind: 'info' } : { text: '复制失败，请手动选中复制。', kind: 'error' });
    });
  }, [pushMessageNotice]);

  const handleReplayMessage = useCallback(async (message: Message) => {
    const convId = activeConversationIdRef.current;
    if (!convId || !message.dbId || relocating) return;
    if (turnActive || isSynthesizing || (!replayPlayingRef.current && (isPlaying || audioPlayer.hasPendingPlayback()))) {
      pushMessageNotice({ text: '她正在回复这一轮，等这轮结束后再重播。', kind: 'info' });
      return;
    }
    stopReplay();
    const runId = replayRunIdRef.current;
    const controller = new AbortController();
    replayAbortRef.current = controller;
    setReplayStatus({ messageId: message.id, phase: 'loading' });
    try {
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(convId)}/messages/${message.dbId}/replay?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
        { method: 'POST', signal: controller.signal },
      );
      if (replayRunIdRef.current !== runId) return;
      if (!response.ok) {
        await flagIfRelocating(response);
        const code = (await response.json().catch(() => null))?.detail?.code as string | undefined;
        setReplayStatus(null);
        pushMessageNotice(formatReplayError(code));
        return;
      }
      const data = await response.json() as { source?: 'original' | 'synthesized'; segments?: string[] };
      if (replayRunIdRef.current !== runId) return;
      const segments = Array.isArray(data.segments) ? data.segments.filter((s): s is string => typeof s === 'string' && s.length > 0) : [];
      if (!segments.length) { setReplayStatus(null); pushMessageNotice({ text: '这条回复没有可播放的语音。', kind: 'info' }); return; }
      if (audioPlayer.hasPendingPlayback()) {
        stopReplay();
        pushMessageNotice({ text: '她正在回复这一轮，等这轮结束后再重播。', kind: 'info' });
        return;
      }
      replayPlayingRef.current = true;
      setReplayStatus({ messageId: message.id, phase: 'playing', source: data.source });
      const finishReplay = () => {
        if (replayRunIdRef.current === runId) {
          replayPlayingRef.current = false;
          setReplayStatus(null);
        }
      };
      segments.forEach((seg, index) => {
        const onSettled = index === segments.length - 1 ? finishReplay : undefined;
        void audioPlayer.playBase64(seg, undefined, onSettled);
      });
    } catch (error) {
      if ((error as { name?: string })?.name === 'AbortError' || replayRunIdRef.current !== runId) return;
      setReplayStatus(null);
      pushMessageNotice({ text: '连不上语音服务，暂时无法重播。', kind: 'error' });
    } finally {
      if (replayAbortRef.current === controller) replayAbortRef.current = null;
    }
  }, [flagIfRelocating, isPlaying, isSynthesizing, pushMessageNotice, relocating, sessionId, stopReplay, turnActive, worldline]);

  const handleSaveSettings = async (newSettings: {
    worldline: 'steins_gate' | 'beta';
    apiKey: string;
    webSearchApiKey: string;
    webSearchProvider: WebSearchProviderId;
    systemPrompt: string;
    enableTts: boolean;
    sovitsUrl: string;
    enableBgm: boolean;
    bgmVolume: number;
    enableSfx: boolean;
    sfxVolume: number;
    identityMode: IdentityMode;
    selfName: string;
    baseUrl: string;
    model: string;
    reasoningEffort: string | null;
  }) => {
    const savedRuntimeScope = presentationScope;
    setCredentialStatus('saving');
    try {
    // 1. Sync React parent state if worldline changed
    if (newSettings.worldline !== worldline) {
      onWorldlineChange(newSettings.worldline);
    }
    
    // 2. Sync local states
    let providerConfigurationChanged = false;
    if (
      activeProvider?.base_url_configurable &&
      newSettings.baseUrl.trim() &&
      (
        newSettings.baseUrl.trim().replace(/\/+$/, '') !== activeProvider.base_url?.replace(/\/+$/, '') ||
        (newSettings.model && newSettings.model !== activeProvider.default_model)
      )
    ) {
      const endpoint = activeProviderId === 'custom'
        ? '/api/providers/custom/configuration'
        : `/api/providers/custom-profiles/${encodeURIComponent(activeProviderId)}`;
      const response = await apiFetch(endpoint, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          base_url: newSettings.baseUrl.trim(),
          // An untouched model field arrives empty; keep the connection's own default.
          default_model: newSettings.model.trim() || activeProvider.default_model,
          display_name: activeProvider.display_name,
        }),
      });
      if (!response.ok) {
        await flagIfRelocating(response);
        setAudioError('provider_config_save_failed');
        setCredentialStatus('error');
        throw new Error('provider_config_save_failed');
      }
      providerConfigurationChanged = true;
      await loadProviders();
    }
    let credentialChanged = false;
    if (newSettings.apiKey.trim()) {
      const response = await apiFetch(`/api/providers/${encodeURIComponent(activeProviderId)}/credentials`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: newSettings.apiKey.trim() }),
      });
      if (!response.ok) {
        await flagIfRelocating(response);
        setAudioError('credential_save_failed');
        setCredentialStatus('error');
        throw new Error('credential_save_failed');
      }
      credentialChanged = true;
      setCredentialChecked(true);
      try { localStorage.removeItem('amadeus_pc_api_key'); } catch {}
    }
    if (newSettings.webSearchApiKey.trim()) {
      const response = await apiFetch('/api/search/credential', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: newSettings.webSearchProvider,
          api_key: newSettings.webSearchApiKey.trim(),
        }),
      });
      if (!response.ok) {
        await flagIfRelocating(response);
        setWebSearchCredentialStatus('error');
        throw new Error('web_search_credential_save_failed');
      }
      const payload = await response.json() as WebSearchSettingsSnapshot & {
        provider?: WebSearchProviderId;
        configured?: boolean;
      };
      applyWebSearchSettings({
        active_provider: (payload.active_provider || newSettings.webSearchProvider) as WebSearchProviderId,
        providers: payload.providers || webSearchProviders,
        configured: payload.configured,
        fallback_note: webSearchFallbackNote,
      });
      setWebSearchActiveProvider(newSettings.webSearchProvider);
    } else if (newSettings.webSearchProvider !== webSearchActiveProvider) {
      setWebSearchActiveProvider(newSettings.webSearchProvider);
    }
    setWebSearchApiKey('');
    setApiKey('');
    setSystemPrompt(newSettings.systemPrompt);
    if (newSettings.enableTts !== enableTts) {
      storedTtsChoice.current = String(newSettings.enableTts);
      try { localStorage.setItem('amadeus_pc_enable_tts', String(newSettings.enableTts)); } catch {}
    }
    setEnableTts(newSettings.enableTts);
    setSovitsUrl(newSettings.sovitsUrl);
    setEnableBgm(newSettings.enableBgm);
    setBgmVolume(newSettings.bgmVolume);
    setEnableSfx(newSettings.enableSfx);
    setSfxVolume(newSettings.sfxVolume);
    const nextIdentityMode = normalizeIdentityMode(newSettings.identityMode);
    setDefaultIdentityMode(nextIdentityMode);
    // Slice B: already validated by SettingsModal (reserved/overlong never arrive here).
    setSelfName(newSettings.selfName);

    if (newSettings.worldline === latestWorldlineRef.current && savedRuntimeScope === presentationScopeRef.current) {
      const changedEffort = newSettings.reasoningEffort !== reasoningEffort;
      if (newSettings.model && newSettings.model !== activeModelId) {
        await startSwitch(applyRuntimeChange('model', { model: newSettings.model, reasoningEffort: newSettings.reasoningEffort }));
      } else if (changedEffort) {
        await applyRuntimeChange('thinking', { reasoningEffort: newSettings.reasoningEffort });
      }
    }

    try {
      localStorage.setItem('amadeus_pc_enable_bgm', String(newSettings.enableBgm));
      localStorage.setItem('amadeus_pc_bgm_volume', String(newSettings.bgmVolume));
      localStorage.setItem('amadeus_pc_enable_sfx', String(newSettings.enableSfx));
      localStorage.setItem('amadeus_pc_sfx_volume', String(newSettings.sfxVolume));
      persistIdentityMode(nextIdentityMode);
      persistSelfName(newSettings.selfName);
      if (newSettings.reasoningEffort) {
        localStorage.setItem('amadeus_pc_reasoning_effort', newSettings.reasoningEffort);
      } else {
        localStorage.removeItem('amadeus_pc_reasoning_effort');
      }
    } catch (e) {
      console.warn('LocalStorage save failed:', e);
    }

    // 3. Send config_update WS frame to backend
    if (credentialChanged || providerConfigurationChanged) {
      await loadProviders();
      reconnect();
    } else {
      const configPatch: Parameters<typeof updateConfig>[0] = {
        enableTts: newSettings.enableTts,
        sovitsUrl: newSettings.sovitsUrl,
        identityMode: nextIdentityMode,
        selfName: newSettings.selfName,
      };
      // An unchanged prompt must not ride along. The server treats a real
      // persona change as a history reset and would drop an in-flight reply.
      if (newSettings.systemPrompt !== systemPrompt) {
        configPatch.systemPrompt = newSettings.systemPrompt;
      }
      if (newSettings.worldline === worldline) {
        configPatch.worldline = newSettings.worldline;
      }
      updateConfig(configPatch);
    }
    setCredentialStatus(newSettings.apiKey.trim() || credentialConfigured ? 'configured' : 'not_configured');
    } catch (error) {
      setCredentialStatus('error');
      throw error;
    }
  };

  const handleSelectWebSearchProvider = async (provider: WebSearchProviderId) => {
    setWebSearchCredentialStatus('saving');
    const response = await apiFetch('/api/search/settings', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active_provider: provider }),
    });
    if (!response.ok) {
      setWebSearchCredentialStatus('error');
      throw new Error('web_search_provider_switch_failed');
    }
    const settings = await response.json() as WebSearchSettingsSnapshot;
    applyWebSearchSettings(settings);
  };

  const handleSaveWebSearchKey = async (provider: WebSearchProviderId, key: string) => {
    const response = await apiFetch('/api/search/credential', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, api_key: key }),
    });
    if (!response.ok) throw new Error('web_search_credential_save_failed');
    const payload = await response.json() as WebSearchSettingsSnapshot & { configured?: boolean };
    applyWebSearchSettings({
      active_provider: (payload.active_provider || provider) as WebSearchProviderId,
      providers: payload.providers || webSearchProviders,
      configured: payload.configured,
      fallback_note: webSearchFallbackNote,
    });
  };

  const handleClearWebSearchCredential = async (provider: WebSearchProviderId) => {
    setWebSearchCredentialStatus('saving');
    const response = await apiFetch(`/api/search/credential?provider=${encodeURIComponent(provider)}`,
      { method: 'DELETE' },
    );
    if (!response.ok) {
      setWebSearchCredentialStatus('error');
      throw new Error('web_search_credential_clear_failed');
    }
    const payload = await response.json() as WebSearchSettingsSnapshot & {
      provider?: WebSearchProviderId;
    };
    setWebSearchApiKey('');
    applyWebSearchSettings({
      active_provider: (payload.active_provider || webSearchActiveProvider) as WebSearchProviderId,
      providers: payload.providers || {},
      fallback_note: webSearchFallbackNote,
    });
  };

  const handleAudioInit = () => {
    audioPlayer.init();
  };

  /** Dispatch once now. Only ACK + final lock may publish the outer worldline. */
  const startShift = (to: 'steins_gate' | 'beta') => {
    if (relocating || shiftRef.current || to === worldline) return;
    entryInterruptedByShiftRef.current = pendingConversationRef.current !== null;
    if (entryInterruptedByShiftRef.current) abandonConversationEntry(false);
    // Leftover voice fades out (well before the commit point of the animation), then stops.
    if (isPlaying) {
      const stopPlayback = () => {
        stopReplay(false);
        audioPlayer.stopAll();
      };
      const fade = audioPlayer.fadeOut?.(400);
      if (fade) void fade.then(stopPlayback);
      else stopPlayback();
    }
    // The menu closes under the overlay once it is covered (WorldlineShift onCovered).
    const run = new ShiftTransaction(`shift-${crypto.randomUUID()}`, worldline, to, () => {
      if (shiftRef.current !== run) return;
      committedWorldlineRef.current = to;
      suppressedWorldlineEffectRef.current = to;
      pendingWorldlineRollbackRef.current = null;
      setActiveConversationId(null);
      // A slow target list fetch must never expose source rows in the new theme.
      setConversations([]);
      setConversationListWorldline(null);
      setConversationBusy(false);
      onWorldlineChange(to);
    });
    shiftSourceMessages.current = messages;
    shiftRef.current = run;
    setSessionError(null);
    setConversationOpenError(null);
    setConversationBusy(true);
    setShift(run);
    run.start((toLine, requestId) => (
      switchWorldline(toLine, requestId, null)
    ));
  };

  const handleReconnect = () => {
    reconnect();
  };

  // The header meter keeps the source reading while the shift covers it, then tunes in view.
  const meter = useTunedValue(dice ?? DIVERGENCE[worldline], { hold: !!shift, duration: eggNote ? 2800 : 1100 });

  const now = new Date();
  const dateLabel = `${now.getMonth() + 1}/${now.getDate()}`;
  const dayLabel = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'][now.getDay()];
  // A socket that the server rejected (bad model/credentials) is not online even though it is open.
  const sessionRejected = sessionState === 'rejected';
  // ONLINE means the server said session.ready; an open-but-unconfirmed socket is still connecting.
  // (undefined = test doubles without the field.)
  const sessionPending = status === 'READY' && sessionState === 'unknown';
  // The shift animation ends on its own clock; until the server confirms the target line we say so.
  const awaitingWorldline = conversationBusy && committedWorldlineRef.current !== worldline;
  const online = status === 'READY' && !needsApiKey && !sessionRejected && !sessionPending && !awaitingWorldline;
  // C11: a working link keeps its one word, ONLINE; every other state is said plainly.
  const connectionLabel = reconnectStopped ? '未连接 · 已停止重连'
    : awaitingWorldline ? '等待世界线确认…'
    : online ? 'ONLINE'
    : reconnecting ? `重连中… ${retryCount}`
    : linkLost ? '未连接 · 重连失败'
    : showSetupStatus ? '未连接 · 待配置'
    : sessionRejected ? '未连接 · 会话被拒绝'
    : status === 'CONNECTING' || sessionPending ? '连接中…' : '未连接';
  const presence = isThinking ? 'thinking' : isPlaying ? 'speaking' : isSynthesizing ? 'voicing' : online ? 'listening' : sessionConnecting || reconnecting ? 'connecting' : 'offline';
  const presenceLabel = PRESENCE_LABELS[presence];
  /** The sheet's own reading of the link: down (nothing is coming back) stamps the sheet and stops its clock. */
  const linkState = online ? 'up'
    : sessionConnecting || reconnecting ? 'connecting'
    : showSetupStatus ? 'setup'
    : awaitingWorldline || sessionPending ? 'connecting'
    : 'down';
  const lastAssistantId = [...visibleMessages].reverse().find((msg) => msg.role === 'assistant' && !msg.systemError)?.id;
  // An old conversation whose connection was removed keeps its history but must be re-pointed by the user.
  const providerGone = Boolean(activeConversation) && providers.length > 0 && (!activeProvider || activeProvider.enabled === false);
  const activeConversationTurns = activeConversationId ? conversationTurns?.[activeConversationId] : undefined;
  const queuedTurns = activeConversationTurns?.queued ?? [];
  const listedTurns = activeConversationId && turnActive
    ? { ...conversationTurns, [activeConversationId]: { running: true, queued: queuedTurns } }
    : conversationTurns;
  const showRunningNotice = activeConversationTurns?.running && !messages.some((message) => message.streaming);
  const replyRunning = turnActive || isSynthesizing || Boolean(activeConversationTurns?.running);
  const typingBlocked = status !== 'READY' || sessionState === 'rejected' || sessionState === 'unknown'
    || conversationBusy || conversationReconnectEpoch !== null || providerGone || relocating;
  const submitBlocked = typingBlocked || replyRunning || queuedTurns.length > 0;
  const stopMode = Boolean(turnActive || isSynthesizing || showRunningNotice);
  const sendKeyDisabled = stopMode ? relocating : (submitBlocked || trayHeld || (!inputText.trim() && !trayItems.length));
  const desk = useSheetDesk({
    sheets: conversationSheets,
    regions: () => [
      transcriptViewportRef.current,
      document.querySelector<HTMLElement>('.ws2 [data-desk-body]'),
      composerRef.current,
    ],
    replyStoppable: stopMode,
    blocked: isSettingsOpen || isMemoryOpen,
  });
  const jumpToSheet = (sheetId: string) => {
    const slip = document.querySelector<HTMLElement>(`.ws2-transcript [data-sheet-id="${CSS.escape(sheetId)}"]`);
    if (!slip) return;
    slip.scrollIntoView({ block: 'center', behavior: reducedMotion ? 'auto' : 'smooth' });
    slip.querySelector<HTMLElement>('h3')?.focus({ preventScroll: true });
  };
  const visionModel = stage2.enabled
    ? availableModels.find((row) => row.callable && row.id !== activeModelId && stage2.abilitiesOf(row.id).vision) ?? null
    : null;
  const composerPreview: ComposerPreview | null = stage2.enabled ? {
    tray,
    abilities,
    modelName: availableModels.find((row) => row.id === activeModelId)?.display_name ?? activeModelId,
    visionModel: visionModel ? { id: visionModel.id, name: visionModel.display_name } : null,
    onSwitchModel: changeModel,
    onRestorePaste: (text) => {
      setInputText((current) => (current.trim() ? `${current.replace(/\s+$/, '')}\n${text}` : text));
      composerRef.current?.focus({ preventScroll: true });
    },
    dropOff: isSettingsOpen || isMemoryOpen,
    onVoiceText: (text) => {
      setInputText((current) => (current.trim() ? `${current.replace(/\s+$/, '')}${text}` : text));
      composerRef.current?.focus({ preventScroll: true });
    },
  } : null;
  replyRunningRef.current = replyRunning;
  queuedTurnsLengthRef.current = queuedTurns.length;
  const handleCancelTurnRef = useRef(handleCancelTurn);
  handleCancelTurnRef.current = handleCancelTurn;

  useEffect(() => {
    if (sendKeyDisabled) sendKeyPressRef.current = null;
  }, [sendKeyDisabled]);

  useEffect(() => {
    if (!replyRunning && nextTurnNotice) setNextTurnNotice(null);
  }, [replyRunning, nextTurnNotice]);

  useEffect(() => {
    if (!entering) handComposerFocus();
  }, [entering, typingBlocked, handComposerFocus]);

  useEffect(() => {
    if (!stopMode) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (
        relocating
        || entering
        || isSettingsOpen
        || isMemoryOpen
        || Boolean(shift)
        || unplugAsk
        || Boolean(shiftConfirm)
        || Boolean(deleteTarget)
        || Boolean(forgetTarget)
        || Boolean(truncateTarget)
      ) return;
      if (document.querySelector(
        '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .ws2-picker.open, .conversation-rename-input',
      )) return;
      event.preventDefault();
      handleCancelTurnRef.current();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    stopMode,
    relocating,
    entering,
    isSettingsOpen,
    isMemoryOpen,
    shift,
    unplugAsk,
    shiftConfirm,
    deleteTarget,
    forgetTarget,
    truncateTarget,
  ]);

  // Ctrl+\ folds and reopens the session list, under the same scope as the composer's Esc: not while composing, while
  // another page, dialog or menu is up, or while the room is entering or relocating.
  useEffect(() => {
    if (locked) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Backslash' || !event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
      if (event.repeat || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (
        relocating
        || entering
        || isSettingsOpen
        || isMemoryOpen
        || Boolean(shift)
        || unplugAsk
        || Boolean(shiftConfirm)
        || Boolean(deleteTarget)
        || Boolean(forgetTarget)
        || Boolean(truncateTarget)
      ) return;
      if (document.querySelector(
        '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .ws2-picker.open, .conversation-rename-input',
      )) return;
      event.preventDefault();
      setIsHistoryCollapsed((v) => !v);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    locked,
    relocating,
    entering,
    isSettingsOpen,
    isMemoryOpen,
    shift,
    unplugAsk,
    shiftConfirm,
    deleteTarget,
    forgetTarget,
    truncateTarget,
  ]);

  const preserveEditDraft = (editedText: string, noticeText?: string) => {
    setInputText((current) => {
      if (!current.trim()) return editedText;
      return current.trim() === editedText.trim() ? current : `${editedText}\n\n${current}`;
    });
    window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 0);
    if (noticeText) pushMessageNotice({ text: noticeText, kind: 'error' });
  };

  const handleConfirmTruncate = async (editedText?: string) => {
    const target = truncateTarget;
    const convId = activeConversationIdRef.current;
    if (!target || !convId || truncateBusy || relocating) return;
    if (editedText && isUserMessageTooLong(editedText)) {
      setTruncateError(`消息太长了，请分几次发（上限 ${MAX_USER_MESSAGE_LENGTH} 字）。`);
      return;
    }
    const entryEpoch = conversationEpochRef.current;
    const wl = latestWorldlineRef.current;
    const activeReplyBusy = (
      turnActive
      || isSynthesizing
      || Boolean(activeConversationTurns?.running)
      || queuedTurns.length > 0
    );
    if (activeReplyBusy) {
      if (target.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
      setTruncateError(formatTruncateError('conversation_busy', queuedTurns.length > 0));
      return;
    }
    const closeAndReloadStale = () => {
      failedEditDraftRef.current = null;
      setTruncateTarget(null);
      if (target.mode === 'edit' && editedText) {
        preserveEditDraft(editedText);
        pushMessageNotice({ text: '对话内容刚刚有更新，改好的话已留在输入框里，请重新选择消息后再确认。', kind: 'info' });
      } else {
        pushMessageNotice({ text: '对话内容刚刚有更新，请重新选择消息后再确认。', kind: 'info' });
      }
      const currentConv = conversations.find((row) => row.id === convId);
      if (currentConv) void selectConversation(currentConv, true);
    };
    setTruncateBusy(true);
    setTruncateError(null);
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
        if (target.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
        setTruncateError('回退对话时连接失败，请稍后再试。');
        return;
      }
      const verified = resolveTruncateFromHistory(rows, target);
      if (!verified) {
        closeAndReloadStale();
        return;
      }
      if (verified.deletedTurns !== target.deletedTurns || verified.fromMessageId !== target.fromMessageId) {
        if (hasInflightRefresh) hydrateMessageIdsRef.current?.(rows, true);
        if (target.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
        setTruncateTarget(verified);
        setTruncateError(formatTruncateError('conversation_changed'));
        return;
      }
      stopReplay(false);
      audioPlayer.stopAll();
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
          if (target.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
          setTruncateError(formatTruncateError(code, queuedTurns.length > 0));
        }
        return;
      }
      failedEditDraftRef.current = null;
      messageHistoryReadRef.current += 1;
      applyTruncate?.(verified.fromMessageId);
      setTruncateTarget(null);
      setTruncateError(null);
      scheduleConversationRefresh();

      if (target.mode === 'edit' && editedText) {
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
            composerHandoffUntil.current = Number.POSITIVE_INFINITY;
            return;
          }
        } catch {
          // A synchronous WebSocket write failure leaves the composer draft available.
        }
        restoreEditDraft();
      }
    } catch {
      if (target.mode === 'edit' && editedText) failedEditDraftRef.current = editedText;
      setTruncateError('回退对话时连接失败，请稍后再试。');
    } finally {
      setTruncateBusy(false);
    }
  };

  return (
    <OverlayRootContext.Provider value={overlayRoot}>
    <TipProvider>
    <div
      ref={setWsRoot}
      className={`ws2${isHistoryCollapsed ? ' rail' : ''}${isSettingsOpen ? ' menu-open' : ''}${isMemoryOpen ? ' memory-space-open' : ''}${memoryPresence.leaving ? ' memory-space-leaving' : ''}`}
      style={{ '--ws-side-w': `${sideWidth}px` } as React.CSSProperties}
      data-resizing={sideResizing || undefined}
      data-side-easing={sideEasing || undefined}
      onTransitionEnd={(e) => { if (e.target === e.currentTarget && e.propertyName === 'grid-template-columns') setSideEasing(false); }}
      // React hands transitioncancel over as a plain event, so the property is read from the native one.
      onTransitionCancel={(e) => { if (e.target === e.currentTarget && (e.nativeEvent as TransitionEvent).propertyName === 'grid-template-columns') setSideEasing(false); }}
      data-wl={worldline === 'beta' ? 'beta' : 'sg'}
      data-link={linkState}
      // Held under the terminal the room is drawn as it will finally look (data-hold), so every picture, filter and
      // shader it needs is ready before the sweep; the entrance's own animations start with the sweep (data-entrance).
      data-entrance={entering && entrance !== 'hold' && !locked ? entrance : undefined}
      data-hold={entrance === 'hold' || locked || undefined}
      inert={entering || undefined}
      aria-hidden={locked || undefined}
      onMouseDown={handleAudioInit}
      // A shipped desktop app has no use for the browser's page menu (Back, Reload, Inspect); text fields and the
      // transcript bring their own menus, and development builds keep the native one for DevTools.
      onContextMenu={(e) => {
        if (!import.meta.env.PROD || e.defaultPrevented) return;
        const target = e.target as HTMLElement | null;
        if (target?.closest('input, textarea, [contenteditable="true"]')) return;
        e.preventDefault();
      }}
      // The root is a clipped 100vw x 100vh frame that the user cannot scroll; any programmatic scroll
      // (focus, scrollIntoView) only pushes the header off-screen, so snap it straight back.
      onScroll={(e) => {
        const root = e.currentTarget;
        if (root.scrollTop || root.scrollLeft) root.scrollTo(0, 0);
      }}
    >
      <Atmosphere worldline={worldline} still={linkState === 'down'} />
      {entering && (
        <>
          <i
            className="ws2-ent-timer"
            aria-hidden="true"
            onAnimationEnd={(e) => { if (e.animationName === 'ws2-ent-timer') onEntranceSettled?.(); }}
          />
        </>
      )}

      {/* The header follows the page under it (U 11-09): on the conversation it carries the session list's toggle and
          the session's title; on the system page, a way back and where you are; the memory page has the whole sheet. */}
      <header className="ws2-top" inert={isMemoryOpen || undefined}>
        {isSettingsOpen ? (
          <Tip label="回到对话（Esc）" side="bottom" align="start">
          <button type="button" className="ws2-icon-btn ws2-back" onClick={() => { closeMenu(); systemButtonRef.current?.focus({ preventScroll: true }); }} aria-label="回到对话">
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M13 8H3.5M7.5 3.8 3.3 8l4.2 4.2" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
          </button>
          </Tip>
        ) : (
        <button
          type="button"
          ref={sideToggleRef}
          className="ws2-icon-btn"
          onClick={() => setIsHistoryCollapsed((v) => !v)}
          aria-label={isHistoryCollapsed ? '展开会话列表' : '收起会话列表'}
          aria-expanded={!isHistoryCollapsed}
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M6 2.5v11" stroke="currentColor" strokeWidth="1.2" /></svg>
        </button>
        )}
        <div className="ws2-wordmark" aria-label="AMADEUS"><DraftWord key={worldline} text="AMADEUS" step={90} className={inkedLine.current === worldline ? 'is-inked' : ''} /></div>
        <span className="ws2-date">
          <span className="d">{dateLabel}</span><span className="dow">({dayLabel})</span>
        </span>
        <span className="ws2-title">
          {isSettingsOpen ? (
            <span className="ws2-crumb" key={menuSection}>
              <span className="root">系统</span>
              <i aria-hidden="true">/</i>
              <span className="no">{String(Math.max(0, MENU_SECTIONS.findIndex((s) => s.key === menuSection)) + 1).padStart(2, '0')}</span>
              <span className="here">{MENU_SECTIONS.find((s) => s.key === menuSection)?.zh}</span>
            </span>
          ) : activeConversation?.title ? (
            <>
              {activeConversationNo ? <span className="no">{conversationNo(activeConversationNo)}</span> : null}
              <span className="t">{activeConversation.title}</span>
              <SheetIndex
                sheets={conversationSheets}
                canPin={desk.canPin}
                onJump={(sheet) => jumpToSheet(sheet.id)}
                onPin={(sheet) => desk.pin(sheet)}
              />
            </>
          ) : null}
        </span>

        <div className="ws2-top-right">
          <Tip label={isMemoryOpen ? '回到对话（Esc）' : '记忆'}>
          <button
            type="button"
            className={`ws2-tool is-memory${isMemoryOpen ? ' is-on' : ''}`}
            aria-label="MEMORY"
            aria-pressed={isMemoryOpen}
            disabled={!isMemoryOpen && relocating}
            onClick={() => {
              if (isMemoryOpen) {
                (memoryControlRef.current?.requestClose ?? closeMemory)();
                return;
              }
              if (relocating) return;
              openMemory('', null);
            }}
          >
            <span className="glyph"><Engram />{isMemoryOpen ? <PencilRing seed="memory" /> : null}</span>
            <span className="word" aria-hidden="true">记忆</span>
          </button>
          </Tip>
          <div className="ws2-booth-mid">
            {eggNote ? <span className="ws2-egg-note" aria-hidden="true">Gott würfelt nicht.</span> : null}
            <Tip
              className="is-meter"
              side="bottom"
              // Clears the ONLINE line under the meter, as the old plate did.
              sideOffset={21}
              label={(
                <>
                  <b>{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</b>
                  <span>{DIVERGENCE[worldline]}%</span>
                  <small>打开世界线面板</small>
                </>
              )}
            >
            <button
              type="button"
              className="ws2-meter"
              aria-label={`世界线 ${WORLDLINE_NAME[worldline]} · ${DIVERGENCE[worldline]}%`}
              aria-expanded={isSettingsOpen && menuSection === 'worldline'}
              onClick={() => { if (isSettingsOpen && menuSection === 'worldline') closeMenu(); else openMenu('worldline'); }}
            >
              <span className="ws2-wl-tag" aria-hidden="true">{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</span>
              <Nixie value={meter.text} state={meter} label={DIVERGENCE[worldline]} size="sm" />
            </button>
            </Tip>
            <div
              className={`ws2-online${online ? ' is-online' : ''}${awaitingWorldline ? ' is-sync' : linkState === 'connecting' ? ' is-pending' : ''}`}
              role="status"
              data-status={showSetupStatus ? 'SETUP' : awaitingWorldline ? 'SYNC' : sessionRejected ? 'REJECTED' : status}
            >
              <span className="ws2-online-dot" aria-hidden="true" />{connectionLabel}
            </div>
          </div>
          <div className="ws2-booth-end">
          <Tip label={isSettingsOpen ? '回到对话（Esc）' : updateMark && 'update' in updates && updates.update ? `系统设置 · 新版本 ${updates.update.version}` : '系统设置'}>
          <button
            type="button"
            ref={systemButtonRef}
            className={`ws2-tool is-system${isSettingsOpen ? ' is-on' : ''}`}
            onClick={() => {
              audioService.playSFX('ui', sfxVolume);
              if (isSettingsOpen) closeMenu(); else openMenu();
            }}
            aria-label={updateMark ? '系统设置（有新版本）' : '系统设置'}
            aria-expanded={isSettingsOpen}
          >
            <span className="glyph"><GearDial />{isSettingsOpen ? <PencilRing seed="system" /> : null}{updateMark ? <i className="ws2-news" aria-hidden="true" /> : null}</span>
            <span className="word" aria-hidden="true">系统</span>
          </button>
          </Tip>
          <Tip label="断开连接">
          <button type="button" className="ws2-icon-btn ws2-unplug" onClick={() => setUnplugAsk(true)} aria-label="断开连接" aria-haspopup="dialog">
            <OpenSwitch />
          </button>
          </Tip>
          </div>
        </div>
      </header>

      {/* Folding and opening the list is one short move, whatever starts it (#467). */}
      <SideColumn collapsed={isHistoryCollapsed} reduced={reducedMotion} inert={isSettingsOpen || isMemoryOpen} list={(rail) => (
        <MotionConfig transition={wsTransition(worldline, 'base')} reducedMotion="user">
        <HistorySidebar
          conversationTurns={listedTurns}
          isCollapsed={rail}
          onToggle={() => setIsHistoryCollapsed((v) => !v)}
          conversations={conversations}
          activeId={pendingConversation?.conversationId ?? activeConversationId}
          searchQuery={conversationSearch}
          onSearchChange={setConversationSearch}
          onSelect={(conversation) => {
            if (relocating) return;
            if (window.innerWidth < 1240) {
              setIsHistoryCollapsed(true);
              // The drawer's rows leave with it; the keyboard returns to the control that opened it.
              sideToggleRef.current?.focus({ preventScroll: true });
            }
            void selectConversation(conversation);
          }}
          onNew={() => { if (!relocating) void createConversation(defaultIdentityMode); }}
          onRename={async (conversation, title) => {
            if (relocating) return;
            const updated = await patchConversation(conversation, { title });
            if (!workstationMountedRef.current || latestWorldlineRef.current !== worldline) return;
            setConversations(current => current.map(row => row.id === updated.id
              ? { ...row, title: updated.title } : row));
          }}
          onTogglePin={toggleConversationPin}
          onDelete={(conversation) => { void deleteConversation(conversation); }}
          onForget={(conversation) => { if (relocating) return; setForgetError(null); setForgetTarget(conversation); }}
          busy={relocating || (conversationBusy && !pendingConversation)}
          loadFailed={conversationListFailed && conversationListWorldline !== worldline}
          refreshFailed={conversationListFailed && conversationListWorldline === worldline}
          onRetry={() => { void loadConversations().catch(() => undefined); }}
        />
        </MotionConfig>
      )} />
      <SideGrip
        root={overlayRoot}
        width={sideWidth}
        collapsed={isHistoryCollapsed}
        inert={isSettingsOpen || isMemoryOpen}
        onWidth={settleSideWidth}
        onCollapsed={setIsHistoryCollapsed}
        onResizing={setSideResizing}
      />

      <section className="ws2-talk" inert={isSettingsOpen || isMemoryOpen}>
        <div className="ws2-transcript-wrap">
          <SelectionCopyMenu>
          <div
            ref={transcriptViewportRef}
            className="terminal-chat-viewport ws2-transcript"
            data-testid="transcript-viewport"
            onScroll={transcriptScroll.onScroll}
            onWheel={transcriptScroll.onUserIntent}
            onTouchStart={transcriptScroll.onUserIntent}
            onPointerDown={transcriptScroll.onUserIntent}
            onKeyDown={transcriptScroll.onKeyDown}
            data-scroll-overflow={transcriptScroll.overflow}
            data-scroll-start={transcriptScroll.atStart}
            data-scroll-end={transcriptScroll.atEnd}
          >
            {visibleMessages.length === 0 && queuedTurns.length === 0 ? (
              // An empty conversation is a note left on the sheet (SG: a scrap of notebook paper taped down; β: a framed
              // slip). When the line is up it simply invites you to start, in each worldline's own voice.
              <div className="ws2-empty">
                <div className={`ws2-empty-card ${emptyStateKind}`}>
                  <i className="ws2-empty-tape a" aria-hidden="true" /><i className="ws2-empty-tape b" aria-hidden="true" />
                  <small className="ws2-empty-kicker">{dateLabel} ({dayLabel})</small>
                  <h2 className="ws2-empty-head">
                    {showSetupStatus ? '尚未接通' : sessionUsable ? EMPTY_INVITE[worldline].head : sessionConnecting || reconnecting ? '正在接通' : '暂时无法接通'}
                  </h2>
                  <p className={`ws2-empty-msg ${emptyStateKind}`}>
                    {sessionUsable && !needsApiKey
                      ? EMPTY_INVITE[worldline].line
                      : emptyStateMessage.replace(/^>\s*/, '')}
                  </p>
                  {needsApiKey && (
                    <div className="ws2-empty-actions">
                      <button type="button" className="ws2-empty-action" onClick={() => openConnectionsAt('key')}>
                        填写密钥
                      </button>
                      <button type="button" className="ws2-empty-action is-quiet" onClick={() => openConnectionsAt('list')}>
                        换一个接入
                      </button>
                    </div>
                  )}
                  {(reconnectStopped || linkLost) && (
                    <div className="ws2-empty-actions">
                      <button type="button" className="ws2-empty-action" onClick={handleReconnect}>重新连接</button>
                    </div>
                  )}
                  <div className="ws2-empty-rule" aria-hidden="true">
                    <i /><span>{worldline === 'beta' ? 'β' : 'STEINS;GATE'} · {DIVERGENCE[worldline]}%</span>
                  </div>
                </div>
              </div>
            ) : (
              <div className="ws2-lines">
                {visibleMessages.map((msg) => (
                  msg.systemError ? (
                    <article key={msg.id} className="ws2-line ws2-line-error">
                      <p className="system-error-content" role="alert"><ErrorText content={msg.content} /></p>
                    </article>
                  ) : msg.role === 'user' ? (
                    <article key={msg.id} className="ws2-line ws2-line-user" data-message-id={msg.id}>
                      <header><span className="ws2-who" data-testid="speaker-user" data-blank={userHudLabel === '——' ? '' : undefined}>{userHudLabel}</span></header>
                      <MessageMenu
                        message={msg}
                        messages={visibleMessages}
                        replay={replayStatus}
                        disabled={relocating}
                        onCopy={handleCopyMessage}
                        onTruncateRequest={(target) => { setTruncateError(null); setTruncateTarget(target); }}
                      />
                      <SentExtras extras={extrasOf(msg)} />
                      {!onlyAttachments(msg.content, extrasOf(msg)) && (
                        <p
                          className="ws2-user-text"
                          {...(contentHasJapaneseKana(msg.content) ? { lang: 'ja' as const } : {})}
                        >
                          {msg.content}
                        </p>
                      )}
                      <RecordedMarks messageId={msg.id} changes={msg.memoryRecorded} onOpen={openMemoryFromMark} />
                    </article>
                  ) : (
                    <article key={msg.id} className={`ws2-line ws2-line-kurisu${arrival.arriving(`m:${msg.id}`, Boolean(msg.streaming)) ? ' ws2-arrive' : ''}`} data-message-id={msg.id}>
                      <header>
                        <span className="ws2-who" data-testid="speaker-assistant">
                          <span className="ws2-who-name" data-testid="speaker-assistant-primary">KURISU</span>
                          <span className="ws2-who-sub" data-testid="speaker-assistant-secondary">Amadeus</span>
                        </span>
                      </header>
                      <MessageMenu
                        message={msg}
                        messages={visibleMessages}
                        replay={replayStatus}
                        disabled={relocating}
                        onReplay={(targetMsg) => { void handleReplayMessage(targetMsg); }}
                        onStopReplay={() => stopReplay(true)}
                        onCopy={handleCopyMessage}
                        onTruncateRequest={(target) => { setTruncateError(null); setTruncateTarget(target); }}
                      />
                      <BilingualMessage
                        layout="paragraph"
                        segments={msg.segments || []}
                        streaming={Boolean(msg.streaming)}
                        fallbackJa={msg.content}
                        fallbackZh={msg.translation}
                        translationScope={msg.translationScope}
                        speakingId={isPlaying && replayStatus?.phase !== 'playing' && msg.id === lastAssistantId ? speakingId : null}
                        arriving={sentenceArrivals(arrival, msg.id, msg.segments, Boolean(msg.streaming))}
                      />
                      {sheetsOf(msg).map((sheet) => (sheet.kind === 'sources' ? (
                        <SourcesNote key={sheet.id} sheet={sheet} />
                      ) : (
                        <SheetSlip
                          key={sheet.id}
                          sheet={sheet}
                          pinned={desk.sheet?.id === sheet.id}
                          canPin={desk.canPin}
                          arriving={freshSheets.has(sheet.id)}
                          onPin={desk.pin}
                        />
                      )))}
                      {replayStatus?.messageId === msg.id && (
                        <div className="ws2-replay-bar" data-testid="replay-status-bar" role="status">
                          {replayStatus.phase === 'loading' ? (
                            <span>正在准备语音…</span>
                          ) : (
                            <>
                              <span className="ws2-replay-tag">{replayStatus.source === 'original' ? '原声' : '补合成'}</span>
                              <span>正在重播</span>
                            </>
                          )}
                          <button type="button" onClick={() => stopReplay(true)}>停止</button>
                        </div>
                      )}
                      {!msg.streaming && msg.memoryRefs ? (
                        <ReferencedMarks messageId={msg.id} refs={msg.memoryRefs} onOpen={openMemoryFromMark} />
                      ) : null}
                      {msg.streaming && isThinking && operationLabel && (
                        <div className="ws2-thinking" aria-busy={activityBusy}>
                          <ActStatus act={actOf(activeTool, isThinking) ?? 'thinking'} worldline={worldline} testId="activity-operation-label" />
                        </div>
                      )}
                      {msg.streaming && isSynthesizing && !isThinking && (
                        <div className="ws2-voicing">正在合成语音…</div>
                      )}
                      {msg.id === lastAssistantId && !showRunningNotice
                        && (isSynthesizing || (isPlaying && replayStatus?.phase !== 'playing')) && (
                        <div className="ws2-actions is-latest" role="group" aria-label="Current response controls">
                          <button type="button" onClick={handleStopVoice}>停止本句</button>
                        </div>
                      )}
                    </article>
                  )
                ))}
              </div>
            )}
            {queuedTurns.map((taskId) => {
              const text = activeConversationTurns?.queuedTexts?.[taskId];
              const previewId = text ? `queued-${taskId}` : undefined;
              return (
                <div key={taskId} className="ws2-turn-notice">
                  {text && <p id={previewId} className="ws2-queued-message">{text}</p>}
                  <div className="ws2-replay-bar">
                    <span role="status">她在等另一段回复结束。</span>
                    <button type="button" aria-describedby={previewId} onClick={() => {
                      if (withdrawTurn(taskId) && text) {
                        composerHandoffUntil.current = Date.now() + 3000;
                        preserveEditDraft(text);
                      }
                    }}>撤回排队</button>
                  </div>
                </div>
              );
            })}
            {showRunningNotice && (
              <div className="ws2-replay-bar ws2-turn-notice">
                <span role="status">她还在回复。</span>
              </div>
            )}
          </div>
          </SelectionCopyMenu>
          {/* Back to the latest entry: a pencil arrow in the log's lower right corner, over the faded band, never over a line. */}
          {showJumpToLatest && (
            <button
              type="button"
              className="ws2-to-latest"
              data-testid="jump-to-latest"
              aria-label="跳到最新"
              onClick={handleJumpToLatest}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault();
                  handleJumpToLatest();
                }
              }}
            >
              回到最新
            </button>
          )}
        </div>

        {/* One notice line over the composer: whatever stands highest is said, the rest wait their turn. Order: data
            moved and waiting for a restart > the conversation's connection was removed > the link to the local service >
            no key > this message is too long > a switch that did not apply > a switch that waits for the next turn > a
            restore that failed at startup. */}
        <NoticeSlot notices={[
          !isSettingsOpen && dataRelocation && {
            key: 'relocation',
            node: <RelocationRestartBanner state={dataRelocation} onUpdate={setDataRelocation} />,
          },
          providerGone && {
            key: 'provider-gone',
            node: (
              <div className="ws2-provider-gone" role="status">
                这段对话原来使用的「{activeProvider?.display_name || '接入'}」已被移除。聊天记录仍在；请在下方重新选择模型后继续，不会自动换到其他厂商。
              </div>
            ),
          },
          (reconnectStopped || reconnecting || linkLost) && visibleMessages.length > 0 && {
            key: 'link',
            node: (
              <div className={`ws2-link-state${linkLost || reconnectStopped ? ' is-lost' : ''}`} role="status">
                <span>{reconnectStopMessage ?? (linkLost ? '自动重连没有成功。' : `连接中断，正在自动重连（${retryCount}）。`)}</span>
                {(linkLost || reconnectStopped) && (
                  <span className="ws2-notice-ways"><button type="button" onClick={handleReconnect}>重新连接</button></span>
                )}
              </div>
            ),
          },
          needsApiKey && !providerGone && visibleMessages.length > 0 && {
            key: 'key-missing',
            node: (
              <div className="ws2-key-missing" role="status">
                <span>「{activeProvider?.display_name || activeProviderId}」还没有密钥，她现在听不到你。</span>
                <span className="ws2-notice-ways">
                  <button type="button" onClick={() => openConnectionsAt('key')}>填写密钥</button>
                  <button type="button" onClick={() => openConnectionsAt('list')}>换一个接入</button>
                </span>
              </div>
            ),
          },
          messageTooLong && {
            key: 'too-long',
            node: <div className="ws2-apply-error" role="alert"><span>消息太长了，请分几次发（上限 8000 字）。</span></div>,
          },
          modelApplyError && {
            key: 'apply-error',
            node: (
              <div className="ws2-apply-error" role="alert">
                <span>{modelApplyError}</span>
                <span className="ws2-notice-ways">
                  <button type="button" aria-label="关闭提示" onClick={() => setModelApplyError(null)}>知道了</button>
                </span>
              </div>
            ),
          },
          nextTurnNotice && {
            key: 'next-turn',
            node: <div className="ws2-pending" role="status"><span>{nextTurnNotice}</span></div>,
          },
          restoreFailure && {
            key: 'restore',
            node: <RestoreNotice onOpen={() => openMenu('data')} onDismiss={restoreFailure.dismiss} />,
          },
        ]} />
        {/* The composer: one console under the log (workstation/composer/Composer.tsx, v0.2 C2) — the text, a tray for what
            goes with it, one bar holding every capability and the model, closed at its right end by the sheet's own send
            key (SG a clock hand, β a Nixie filament; workstation/SendKey.tsx). */}
        <Composer
          worldline={worldline}
          onSubmit={handleSend}
          preview={composerPreview}
          field={(
            <TextFieldMenu fieldRef={composerRef}>
            <textarea
              id="ws2-composer-input"
              ref={composerRef}
              rows={2}
              value={inputText}
              onChange={(e) => { if (!stopMode) windRef.current += 1; setInputText(e.target.value); hearKeystroke(); }}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) {
                  if (e.key === 'Enter' || e.key === 'Escape') e.stopPropagation();
                  return;
                }
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  if (!submitBlocked) e.currentTarget.form?.requestSubmit();
                }
              }}
              className="chat-input-field"
              placeholder="对红莉栖说点什么……"
              aria-label="输入消息"
              disabled={typingBlocked}
            />
            </TextFieldMenu>
          )}
          // In stop mode the key says how to stop without it: Esc.
          sendKey={(
            <Tip label={stopMode ? '停止回复（Esc）' : undefined} side="top">
            <button
              type="button"
              className={`ws2-send${stopMode ? ' is-stop' : ''}`}
              disabled={sendKeyDisabled}
              aria-label={stopMode ? '停止回复（Esc）' : '发送'}
              onPointerDown={() => {
                sendKeyPressRef.current = { mode: stopMode ? 'stop' : 'send', source: 'pointer' };
              }}
              onMouseDown={() => {
                if (sendKeyPressRef.current?.source === 'pointer') return;
                sendKeyPressRef.current = { mode: stopMode ? 'stop' : 'send', source: 'mouse' };
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  if (e.repeat) {
                    e.preventDefault();
                    return;
                  }
                  sendKeyPressRef.current = { mode: stopMode ? 'stop' : 'send', source: 'key' };
                }
              }}
              onPointerCancel={() => { sendKeyPressRef.current = null; }}
              onBlur={() => { sendKeyPressRef.current = null; }}
              onClick={(e) => {
                const pressedMode = sendKeyPressRef.current?.mode ?? null;
                sendKeyPressRef.current = null;
                const currentMode = stopMode ? 'stop' : 'send';
                if (pressedMode !== null && pressedMode !== currentMode) {
                  e.preventDefault();
                  return;
                }
                if (currentMode === 'stop') {
                  handleCancelTurn();
                } else {
                  e.currentTarget.form?.requestSubmit();
                }
              }}
            >
              <SendKey
                worldline={worldline}
                wound={windRef.current}
                length={[...inputText].length}
                mode={stopMode ? 'stop' : 'send'}
              />
            </button>
            </Tip>
          )}
          model={(compact) => (
            <div className="ws2-model">
              <ProviderControls
                providers={providers.filter((row) => (
                  // Removed and not-yet-admitted connections leave the selector; the current one stays visible as the history source.
                  (row.enabled !== false && !pendingProviders.includes(row.id)) || row.id === activeProviderId
                ))}
                activeProviderId={activeProviderId}
                activeModelId={activeModelId}
                models={shelved(modelShelf, activeProviderId, availableModels, activeModelId)}
                disabled={conversationBusy || relocating}
                lockProvider={replyRunning}
                onManageConnections={() => openMenu('connections')}
                loadingModels={modelsLoading}
                providersFailed={providerListFailed}
                providersLoaded={providerListLoaded}
                onRetryProviders={() => { void loadProviders().catch(() => undefined); }}
                discoveryStatus={modelsDiscoveryStatus}
                thinkingValue={thinkingWant && thinkingWant.providerId === activeProviderId && thinkingWant.model === activeModelId
                  ? thinkingWant.value : reasoningEffort}
                thinkingConfirmed={Boolean(liveRuntime)}
                lastEnabledThinking={readStoredThinking(activeProviderId, activeModelId, true)}
                alert={modelAlert}
                onProviderChange={changeProvider}
                onModelChange={changeModel}
                onThinkingChange={changeThinking}
                onRefreshModels={() => { void loadProviderModels(activeProviderId, true); }}
                onConfigureCredential={(providerId) => openConnectionRow(providerId, 'key')}
                abilitiesOf={stage2.enabled ? stage2.abilitiesOf : undefined}
                compact={compact}
              />
            </div>
          )}
        />
      </section>

      <section className={`ws2-stage presence-${presence}`} inert={isMemoryOpen || undefined}>
        <div className="ws2-seam" aria-hidden="true" />
        {/* The link is down: the sheet's clock has stopped, and the sheet says so in red. */}
        {linkState === 'down' && (
          <Stamp className="ws2-link-stamp" sub="OFFLINE" tilt={-8}>未连接</Stamp>
        )}
        {/* Amadeus window: a dot-matrix field behind her that stirs while she thinks and pulses while she speaks. */}
        <div className="ws2-matrix" aria-hidden="true" />
        {/* Light from the screen side. On the lit edge (upper right) the figure's own colour is lifted toward the light
            over a soft band — hair strands and cloth folds keep their grain, dark line work stays dark — with a narrower
            glint on its brightest strands; cool on SG, warm on β. A soft shade sits on the far edge. No outline. */}
        <svg className="ws2-rim-defs" width="0" height="0" aria-hidden="true" focusable="false">
          <defs>
            <filter id="ws2-rim-sg" x="-4%" y="-2%" width="108%" height="104%" colorInterpolationFilters="sRGB">
              <feColorMatrix in="SourceGraphic" type="matrix" values=".965 0 0 0 0  0 .97 0 0 .004  0 0 .99 0 .014  0 0 0 1 0" result="tone" />
              <feOffset in="SourceAlpha" dx="10" dy="0" result="farShift" />
              <feComposite in="SourceAlpha" in2="farShift" operator="out" result="farEdge" />
              <feGaussianBlur in="farEdge" stdDeviation="6" result="farSoft" />
              <feComposite in="farSoft" in2="SourceAlpha" operator="in" result="farMask" />
              <feFlood floodColor="rgb(16,20,34)" floodOpacity=".42" />
              <feComposite in2="farMask" operator="in" result="shade" />
              <feBlend in="shade" in2="tone" mode="multiply" result="toned" />
              <feOffset in="SourceAlpha" dx="-16" dy="9" result="litShift" />
              <feComposite in="SourceAlpha" in2="litShift" operator="out" result="litEdge" />
              <feGaussianBlur in="litEdge" stdDeviation="9" result="litSoft" />
              <feComposite in="litSoft" in2="SourceAlpha" operator="in" result="litMask" />
              <feColorMatrix in="SourceGraphic" type="matrix" values=".858 0 0 0 .039  0 .99 0 0 .045  0 0 1.1 0 .05  0 0 0 0 1" result="bounce" />
              <feComposite in="bounce" in2="litMask" operator="in" result="wash" />
              <feBlend in="wash" in2="toned" mode="screen" result="washed" />
              <feOffset in="SourceAlpha" dx="-3" dy="1.8" result="glintShift" />
              <feComposite in="SourceAlpha" in2="glintShift" operator="out" result="glintEdge" />
              <feGaussianBlur in="glintEdge" stdDeviation="1.4" result="glintSoft" />
              <feComposite in="glintSoft" in2="SourceAlpha" operator="in" result="glintMask" />
              <feColorMatrix in="SourceGraphic" type="matrix" values=".166 .558 .056 0 0  .191 .644 .065 0 0  .213 .715 .072 0 0  0 0 0 0 1" result="luma" />
              <feComponentTransfer in="luma" result="sheen">
                <feFuncR type="gamma" amplitude="1.3" exponent="1.8" />
                <feFuncG type="gamma" amplitude="1.3" exponent="1.8" />
                <feFuncB type="gamma" amplitude="1.3" exponent="1.8" />
              </feComponentTransfer>
              <feComposite in="sheen" in2="glintMask" operator="in" result="glintRaw" />
              <feComponentTransfer in="glintRaw" result="glint"><feFuncA type="linear" slope=".8" /></feComponentTransfer>
              <feBlend in="glint" in2="washed" mode="screen" />
            </filter>
            <filter id="ws2-rim-beta" x="-4%" y="-2%" width="108%" height="104%" colorInterpolationFilters="sRGB">
              <feColorMatrix in="SourceGraphic" type="matrix" values=".99 0 0 0 .012  0 .965 0 0 .004  0 0 .93 0 0  0 0 0 1 0" result="tone" />
              <feOffset in="SourceAlpha" dx="10" dy="0" result="farShift" />
              <feComposite in="SourceAlpha" in2="farShift" operator="out" result="farEdge" />
              <feGaussianBlur in="farEdge" stdDeviation="6" result="farSoft" />
              <feComposite in="farSoft" in2="SourceAlpha" operator="in" result="farMask" />
              <feFlood floodColor="rgb(34,20,12)" floodOpacity=".46" />
              <feComposite in2="farMask" operator="in" result="shade" />
              <feBlend in="shade" in2="tone" mode="multiply" result="toned" />
              <feOffset in="SourceAlpha" dx="-16" dy="9" result="litShift" />
              <feComposite in="SourceAlpha" in2="litShift" operator="out" result="litEdge" />
              <feGaussianBlur in="litEdge" stdDeviation="9" result="litSoft" />
              <feComposite in="litSoft" in2="SourceAlpha" operator="in" result="litMask" />
              <feColorMatrix in="SourceGraphic" type="matrix" values="1.1 0 0 0 .05  0 .924 0 0 .042  0 0 .704 0 .032  0 0 0 0 1" result="bounce" />
              <feComposite in="bounce" in2="litMask" operator="in" result="wash" />
              <feBlend in="wash" in2="toned" mode="screen" result="washed" />
              <feOffset in="SourceAlpha" dx="-3" dy="1.8" result="glintShift" />
              <feComposite in="SourceAlpha" in2="glintShift" operator="out" result="glintEdge" />
              <feGaussianBlur in="glintEdge" stdDeviation="1.4" result="glintSoft" />
              <feComposite in="glintSoft" in2="SourceAlpha" operator="in" result="glintMask" />
              <feColorMatrix in="SourceGraphic" type="matrix" values=".213 .715 .072 0 0  .179 .601 .061 0 0  .136 .458 .046 0 0  0 0 0 0 1" result="luma" />
              <feComponentTransfer in="luma" result="sheen">
                <feFuncR type="gamma" amplitude="1.3" exponent="1.8" />
                <feFuncG type="gamma" amplitude="1.3" exponent="1.8" />
                <feFuncB type="gamma" amplitude="1.3" exponent="1.8" />
              </feComponentTransfer>
              <feComposite in="sheen" in2="glintMask" operator="in" result="glintRaw" />
              <feComponentTransfer in="glintRaw" result="glint"><feFuncA type="linear" slope=".8" /></feComponentTransfer>
              <feBlend in="glint" in2="washed" mode="screen" />
            </filter>
          </defs>
        </svg>

        <AvatarViewer
          variant="stage"
          emotion={emotion}
          isSpeaking={isPlaying}
          glitchState={glitchState}
        />
        {/* The sheet's title block, in the frame's lower-right corner as on a drawing: whom the figure is of, how she
            is now, and her voice. */}
        <div className="ws2-plate" data-presence={presence}>
          <div className="ws2-plate-name" aria-hidden="true"><span lang="ja">牧瀬紅莉栖</span><i>Amadeus</i></div>
          <div className="ws2-plate-row">
            <span className="ws2-plate-key" aria-hidden="true">STATE</span>
            <PresenceIndicator state={presence} />
          </div>
          <div className="ws2-plate-row is-voice">
            <span className="ws2-plate-key" aria-hidden="true">VOICE</span>
            <VoiceScope
              volume={voiceVolume}
              muted={voiceMuted}
              speaking={isPlaying}
              onVolume={handleVoiceVolumeChange}
              onToggleMute={() => setVoiceMuted((m) => !m)}
              onStop={() => { audioService.playSFX('ui', sfxVolume); handleStopVoice(); }}
            />
          </div>
          {!packInstalled && (
            <button
              type="button"
              className="ws2-plate-pack"
              onClick={() => openMenu('character')}
            >
              装素材包
            </button>
          )}
        </div>
        {isSettingsOpen && (() => {
          const latest = visibleMessages.find((msg) => msg.id === lastAssistantId);
          const zh = latest
            ? ((latest.segments || []).map((segment) => segment.zh).join('') || latest.translation || latest.content)
            : '';
          return (
            <div className="ws2-stage-preview">
              <div className="head"><span className="who">KURISU</span><span className="state"><i aria-hidden="true" />{presenceLabel}</span></div>
              <p>{isThinking ? '……' : zh || '……'}</p>
              {(isPlaying || isSynthesizing) && (
                <button type="button" onClick={handleStopVoice}>■ 停止本句</button>
              )}
            </div>
          );
        })()}
      </section>

      {/* [511] A sheet out in its own window (U 12-09: non-modal, floating over the conversation; the stage stays clear). */}
      {desk.sheet && !isSettingsOpen && !isMemoryOpen && (
        <SheetDesk
          sheet={desk.sheet}
          sheets={conversationSheets}
          closing={desk.closing}
          onSelect={desk.select}
          onClose={() => desk.close()}
        />
      )}

      <div className="ws2-toasts">
        <PresenceToast
          open={deletedRefreshWorldline === worldline && conversationListFailed}
          className="audio-error-toast session-error-toast"
          role="status"
        >
          {() => (
            <>
              <div className="ws2-toast-body">
                <span className="audio-error-msg">会话已删除，但列表刷新失败。</span>
                <button type="button" onClick={() => { void loadConversations().catch(() => undefined); }}>重试刷新</button>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setDeletedRefreshWorldline(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={sessionError}
          className="audio-error-toast session-error-toast"
          testId="session-error-toast"
          role="status"
        >
          {(err) => (err.kind === 'session' ? (
            <>
              <div className="ws2-toast-body">
                <Tip label={sessionErrorText(err.code).known ? undefined : err.code} side="top" align="start">
                  <span className="audio-error-msg" data-code={err.code}>{sessionErrorText(err.code).text}</span>
                </Tip>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setSessionError(null)}
              >
                ×
              </button>
            </>
          ) : (
            <>
              <div className="ws2-toast-body">
                <span className="audio-error-msg">
                  世界线切换失败，已留在原来的世界线。{WORLDLINE_ERROR_HINTS[err.code] ?? '请稍后再试。'}
                </span>
              </div>
              <button type="button" className="ws2-toast-dismiss" onClick={() => setSessionError(null)}>知道了</button>
            </>
          ))}
        </PresenceToast>

        <PresenceToast
          value={conversationOpenError}
          className="audio-error-toast session-error-toast"
          testId="conversation-open-error-toast"
          role="status"
        >
          {(code) => (
            <>
              <div className="ws2-toast-body" data-code={code}>
                <Tip label={openErrorText(code).known ? undefined : code} side="top" align="start">
                  <span className="audio-error-msg">{openErrorText(code).text}</span>
                </Tip>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setConversationOpenError(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={conversationCreateError}
          className="audio-error-toast session-error-toast"
          role="alert"
        >
          {(message) => (
            <>
              <div className="ws2-toast-body">
                <span className="audio-error-msg">{message}</span>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setConversationCreateError(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={audioError}
          className="audio-error-toast"
          testId="audio-error-toast"
          role="alert"
        >
          {(err) => (
            <>
              <div className="ws2-toast-body">
                <Tip label={`TTS · ${err}`} side="top" align="start">
                  <span className="audio-error-msg" data-code={err}>
                    {(err === 'service_error' || err === 'service_unavailable') && '语音服务暂时不可用，这一轮只显示文字。'}
                    {err === 'unknown' && '语音出了点问题，这一轮只显示文字。'}
                    {!['service_error', 'service_unavailable', 'unknown'].includes(err) && '语音未能播放，这一轮只显示文字。'}
                  </span>
                </Tip>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setAudioError(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={audioInfo}
          className="audio-error-toast info"
          testId={audioError ? 'audio-info-toast' : 'audio-error-toast'}
          role="status"
        >
          {(info) => (
            <div className="ws2-toast-body">
              <span className="audio-error-msg">
                {info.code === 'action_only' && '这句是动作描写，不朗读。'}
                {info.code === 'tts_absent' && '未检测到语音服务，自动朗读已关闭，只显示文字。可在「声音」里重新打开。'}
              </span>
            </div>
          )}
        </PresenceToast>

        <PresenceToast
          value={assetPackError}
          className="audio-error-toast"
          testId="asset-pack-toast"
          role="alert"
        >
          {(text) => (
            <>
              <div className="ws2-toast-body">
                <span className="audio-error-msg">{text}</span>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setAssetPackError(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={assetPackInfo}
          className="audio-error-toast info"
          testId={assetPackError ? 'asset-pack-info-toast' : 'asset-pack-toast'}
          role="status"
        >
          {(info) => (
            <div className="ws2-toast-body">
              <span className="audio-error-msg">{info.text}</span>
            </div>
          )}
        </PresenceToast>

        <PresenceToast
          value={messageError}
          className="audio-error-toast"
          testId="message-action-toast"
          role="alert"
        >
          {(text) => (
            <>
              <div className="ws2-toast-body">
                <span className="audio-error-msg">{text}</span>
              </div>
              <button
                type="button"
                className="ws2-toast-close"
                aria-label="关闭提示"
                onClick={() => setMessageError(null)}
              >
                ×
              </button>
            </>
          )}
        </PresenceToast>

        <PresenceToast
          value={messageInfo}
          className="audio-error-toast info"
          testId={messageError ? 'message-action-info-toast' : 'message-action-toast'}
          role="status"
        >
          {(info) => (
            <div className="ws2-toast-body">
              <span className="audio-error-msg">{info.text}</span>
            </div>
          )}
        </PresenceToast>
      </div>

      {memoryPresence.shown ? (
        // The sheet rises over the page as it steps back, and sinks away as the page comes forward (sheet.css).
        <div
          key={memoryPresence.shown.n}
          className={`ws2-memory-layer${memoryPresence.leaving ? ' leaving' : ''}`}
          data-reduced-fade={memoryPresence.leaving ? 'out' : 'in'}
          inert={memoryPresence.leaving || undefined}
          onAnimationEnd={(event) => { if (memoryPresence.leaving && event.target === event.currentTarget) memoryPresence.done(); }}
        >
          <MemorySpace
            sessionId={sessionId}
            chatWorldline={worldline}
            chatIdentityMode={activeIdentityMode}
            onClose={closeMemory}
            controlRef={memoryControlRef}
            link={memoryLink}
            revisit={memoryPresence.shown.revisit}
          />
        </div>
      ) : null}

      <SystemMenu
        open={isSettingsOpen}
        section={menuSection}
        onSection={setMenuSection}
        onClose={closeMenu}
        returnFocusRef={systemButtonRef}
        marks={updateMark ? { about: '有新版本' } : undefined}
      >
        {/* Fixed slots keep the embedded SettingsModal mounted across sections, so unsaved drafts survive. */}
        {menuMounted && (
        <div className="ws2-conn">
        {isSettingsOpen && dataRelocation && (
          <div className="ws2-conn-relocate">
            <RelocationRestartBanner state={dataRelocation} onUpdate={setDataRelocation} />
          </div>
        )}
        <div className="ws2-conn-detail">
        <SystemMenu.Pane section="worldline">
          <WorldlinePanel
            worldline={worldline}
            busy={Boolean(shift) || relocating}
            ledger={worldlineLedger}
            onShift={(to) => {
              if (relocating) return;
              if (turnActive || isSynthesizing || isPlaying) setShiftConfirm(to);
              else startShift(to);
            }}
          />
        </SystemMenu.Pane>
        <SystemMenu.Pane section="connections">
          <ConnectionsPanel
            providers={providers}
            activeProviderId={activeProviderId}
            activeModelId={activeModelId}
            locked={turnActive || isSynthesizing || conversationBusy || relocating}
            relocating={relocating}
            onRelocating={() => markDataRelocating()}
            checkFor={(providerId, modelId) => chatChecks[checkKey(providerId, modelId)]}
            onCheck={(providerId, modelId) => runChatCheck(providerId, modelId)}
            onUse={changeProvider}
            onAdmit={admitProvider}
            onReload={loadProviders}
            onConfigChanged={(providerId) => {
              bumpConfigVersion(providerId);
              if (providerId === activeProviderIdRef.current) {
                setPendingConfigReconnect((current) => ({ providerId, seq: (current?.seq ?? 0) + 1 }));
              }
            }}
            search={{
              active: webSearchActiveProvider,
              providers: webSearchProviders,
              onSelect: handleSelectWebSearchProvider,
              onSaveKey: handleSaveWebSearchKey,
              onClear: handleClearWebSearchCredential,
            }}
            pool={stage2.pool ? { pool: stage2.pool, update: stage2.updatePool } : undefined}
          />
        </SystemMenu.Pane>
        <SystemMenu.Pane section="sound">
          <div className="ws2-sound-panel">
            <SoundChannel
              name="角色语音"
              hint="红莉栖的日语语音"
              volume={voiceVolume}
              onVolume={handleVoiceVolumeChange}
              enabled={!voiceMuted}
              onEnabled={(on) => setVoiceMuted(!on)}
            />
            <SoundChannel name="背景音乐" hint="BGM" volume={bgmVolume} onVolume={setBgmVolume} enabled={enableBgm} onEnabled={setEnableBgm} />
            <SoundChannel name="界面音效" hint="送信 · 菜单 · 提示" volume={sfxVolume} onVolume={setSfxVolume} enabled={enableSfx} onEnabled={setEnableSfx} />
            <div className="ws2-m-group">语音合成</div>
          </div>
        </SystemMenu.Pane>
        <SystemMenu.Pane section="data">
          <DataPanel relocation={dataRelocation} onRelocationChange={setDataRelocation} />
        </SystemMenu.Pane>
        <SystemMenu.Pane section="usage">
          <UsagePanel
            conversationId={activeConversationId}
            providerName={(id) => providers.find((row) => row.id === id)?.display_name ?? id}
            relocating={relocating}
          />
        </SystemMenu.Pane>
        <SystemMenu.Pane section="about">
          <AboutPanel relocating={relocating} onRelocating={() => markDataRelocating()} />
        </SystemMenu.Pane>
        <div className="ws2-settings-host" hidden={menuSection !== 'sound' && menuSection !== 'character'}>
      <SettingsModal
        variant="embedded"
        tab={menuSection === 'sound' ? 'voice' : 'basic'}
        active={menuSection === 'sound' || menuSection === 'character'}
        isOpen={isSettingsOpen}
        onClose={closeMenu}
        worldline={worldline}
        sessionId={sessionId}
        apiKey={apiKey}
        credentialConfigured={credentialConfigured}
        credentialStatus={credentialStatus}
        webSearchApiKey={webSearchApiKey}
        webSearchConfigured={webSearchConfigured}
        webSearchStatus={webSearchCredentialStatus}
        webSearchActiveProvider={webSearchActiveProvider}
        webSearchProviders={webSearchProviders}
        webSearchFallbackNote={webSearchFallbackNote}
        onSelectWebSearchProvider={handleSelectWebSearchProvider}
        systemPrompt={systemPrompt}
        enableTts={enableTts}
        sovitsUrl={sovitsUrl}
        enableBgm={enableBgm}
        bgmVolume={bgmVolume}
        enableSfx={enableSfx}
        sfxVolume={sfxVolume}
        identityMode={defaultIdentityMode}
        selfName={selfName}
        providerDisplayName={activeProvider?.display_name || activeProviderId}
        providerBaseUrl={activeProvider?.base_url}
        providerDefaultModel={activeProvider?.default_model}
        credentialRequired={activeProvider?.credential_required !== false}
        baseUrlConfigurable={Boolean(activeProvider?.base_url_configurable)}
        modelOptions={availableModels}
        reasoningEffort={reasoningEffort}
        customProfiles={providers
          .filter((row) => row.source === 'user_config' || row.id === 'custom' || row.id.startsWith('custom:'))
          .map((row) => ({
            id: row.id,
            display_name: row.display_name,
            default_model: row.default_model,
            base_url: row.base_url,
            enabled: row.enabled !== false,
            configured: Boolean(row.configured),
          }))}
        onCreateCustomProfile={async (input) => {
          if (relocating) throw new Error('data_relocating');
          const response = await apiFetch('/api/providers/custom-profiles', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(input),
          });
          if (!response.ok) {
            await flagIfRelocating(response);
            throw new Error('profile_create_failed');
          }
          // The backend creates it as pending; it joins the chat selector once the check passes or it is enabled by hand.
          const created = await response.json() as { provider_id: string; default_model?: string; configuration_version?: string | null };
          await loadProviders();
          if (!created.default_model) return;
          const result = await runChatCheck(created.provider_id, created.default_model, bumpConfigVersion(created.provider_id));
          if (result?.status === 'ok') await admitProvider(created.provider_id, created.default_model, created.configuration_version);
        }}
        onDisableCustomProfile={async (providerId) => {
          if (relocating) throw new Error('data_relocating');
          const response = await apiFetch(`/api/providers/custom-profiles/${encodeURIComponent(providerId)}`,
            { method: 'DELETE' },
          );
          if (!response.ok) {
            await flagIfRelocating(response);
            throw new Error('profile_disable_failed');
          }
          // Keep the current selection so the user sees「已停用/不可用」until
          // they explicitly pick another provider — never auto-jump to DeepSeek.
          await loadProviders();
          void loadProviderModels(providerId, true);
        }}
        onSaveSettings={async (settings) => {
          if (!('apiKey' in settings)) {
            // An embedded patch carries only its own fields; everything else is the live state, so a connection
            // switched or a search provider picked since the menu opened is never written back.
            await handleSaveSettings({
              worldline, apiKey: '', webSearchApiKey: '', webSearchProvider: webSearchActiveProvider,
              systemPrompt, enableTts, sovitsUrl, enableBgm, bgmVolume, enableSfx, sfxVolume,
              identityMode: defaultIdentityMode, selfName, baseUrl: '', model: '', reasoningEffort,
              ...settings,
            });
            return;
          }
          await handleSaveSettings(settings);
          if (menuSection !== 'connections') return;
          // Saving connection details invalidates the old result and verifies the selected model once.
          const version = bumpConfigVersion(activeProviderId);
          void runChatCheck(activeProviderId, settings.model || activeModelId, version);
        }}
        onClearWebSearchCredential={handleClearWebSearchCredential}
      />
        </div>
        <SystemMenu.Pane section="character">
          <AssetPackGroup
            relocating={relocating}
            onNotice={(text, kind = 'info') => {
              if (kind === 'error') setAssetPackError(text);
              else setAssetPackInfo({ text });
            }}
          />
        </SystemMenu.Pane>
        </div>
        </div>
        )}
      </SystemMenu>

      {shift && (
        <WorldlineShift
          transaction={shift}
          onCovered={closeMenu}
          onDone={() => {
            if (shiftRef.current !== shift) return;
            if (shift.error) setSessionError({ kind: 'worldline', code: shift.error });
            if (entryInterruptedByShiftRef.current) {
              entryInterruptedByShiftRef.current = false;
              setConversationReconnectEpoch(conversationEpochRef.current);
            }
            shift.dispose();
            shiftRef.current = null;
            setConversationBusy(false);
            setShift(null);
          }}
        />
      )}

      <PresenceModal open={unplugAsk}>
        {({ leaving, done }) => (
          <ConfirmDialog
            title="断开连接？"
            confirmLabel="断开"
            leaving={leaving}
            onExited={done}
            onConfirm={() => {
              setUnplugAsk(false);
              if (turnActive || isSynthesizing) handleCancelTurn();
              else handleStopVoice();
              onLogout();
            }}
            onCancel={() => setUnplugAsk(false)}
          >
            <p>回到登录页。对话都已存好，再次进入就能接着聊。</p>
            {turnActive || isSynthesizing || isPlaying
              ? <p className="ws2-dialog-hint">她还在回复，断开会停下这一轮。</p>
              : null}
          </ConfirmDialog>
        )}
      </PresenceModal>

      <PresenceModal value={shiftConfirm} resetKey={shiftConfirm ?? undefined}>
        {(to, { leaving, done }) => (
          <ConfirmDialog
            title="跃迁到另一条世界线？"
            confirmLabel="跃迁"
            leaving={leaving}
            onExited={done}
            onConfirm={() => {
              setShiftConfirm(null);
              startShift(to);
            }}
            onCancel={() => setShiftConfirm(null)}
          >
            <p>她会在原世界线继续回复。</p>
          </ConfirmDialog>
        )}
      </PresenceModal>

      <PresenceModal value={deleteTarget} resetKey={deleteTarget?.id}>
        {(target, { leaving, done }) => (
          <ConfirmDialog
            title="删除这段对话？"
            confirmLabel="删除会话"
            danger
            stamp={<Stamp sub={numberOf(target.id)}>不可撤回</Stamp>}
            leaving={leaving}
            onExited={done}
            returnFocus={() => sessionDialogFallback(wsRootRef.current, target.id, activeConversationId === null)}
            busy={deleteBusy}
            error={deleteError}
            onConfirm={() => { void confirmDeleteConversation(); }}
            onCancel={() => { setDeleteTarget(null); setDeleteError(null); }}
          >
            <p>「{target.title}」的聊天记录以及这段对话对应的手记都将被永久删除。</p>
            <label className="ws2-dialog-check">
              <input
                type="checkbox"
                checked={deleteForgetLongTerm}
                disabled={deleteBusy}
                onChange={(event) => setDeleteForgetLongTerm(event.target.checked)}
              />
              <span>
                同时忘掉只在这段对话里提过的事
                <small>你手动确认、修改或置顶的记忆，以及其他对话也提过的事会保留。</small>
              </span>
            </label>
            <p className="ws2-dialog-hint" data-testid={leaving ? undefined : 'delete-diary-note'}>
              无论是否勾选，这段对话对应的手记都会随会话一并删除，无法恢复。
            </p>
            <p className="ws2-dialog-hint">{BACKUP_RESIDUE_NOTE}</p>
          </ConfirmDialog>
        )}
      </PresenceModal>

      <PresenceModal value={forgetTarget} resetKey={forgetTarget?.id}>
        {(target, { leaving, done }) => (
          <ForgetConversationModal
            title={target.title}
            no={numberOf(target.id)}
            leaving={leaving}
            onExited={done}
            busy={conversationBusy}
            error={forgetError}
            onClose={() => { if (!conversationBusy) { setForgetTarget(null); setForgetError(null); } }}
            onConfirm={(forgetLongTerm) => { void forgetConversation(forgetLongTerm); }}
          />
        )}
      </PresenceModal>

      <PresenceModal
        value={truncateTarget}
        resetKey={truncateTarget ? `${truncateTarget.mode}:${truncateTarget.message.id}` : undefined}
      >
        {(target, { leaving, done }) => (
          <TruncateConfirmDialog
            target={target}
            leaving={leaving}
            onExited={done}
            busy={truncateBusy}
            error={truncateError}
            onConfirm={(editedText) => { void handleConfirmTruncate(editedText); }}
            onCancel={() => {
              if (!truncateBusy) {
                const failedEdit = failedEditDraftRef.current;
                failedEditDraftRef.current = null;
                setTruncateTarget(null);
                setTruncateError(null);
                if (failedEdit) preserveEditDraft(failedEdit);
              }
            }}
          />
        )}
      </PresenceModal>

      {TTS_DEBUG_ENABLED && (
        <TtsDebugPanel
          sendDebugTts={sendDebugTts}
          isSynthesizing={isSynthesizing}
          isPlaying={isPlaying}
        />
      )}
    </div>
    </TipProvider>
    </OverlayRootContext.Provider>
  );
};
