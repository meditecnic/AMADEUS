import React, { lazy, Suspense, useState, useEffect, useLayoutEffect, useCallback, useRef, useSyncExternalStore } from 'react';
import { useExitPresence } from '../design-system/useExitPresence';
import { useReducedMotion } from '../design-system/useReducedMotion';
import {
  getOrCreateAmadeusSessionId,
  useAmadeusWS,
  type LeftOut,
  type Message,
} from '../hooks/useAmadeusWS';
import {
  loadStoredIdentityMode,
  loadStoredSelfName,
  normalizeIdentityMode,
  persistIdentityMode,
  type IdentityMode,
} from './SettingsModal';
import { HistorySidebar } from './HistorySidebar';
import * as assetPackMod from '../assetPack';
import { Atmosphere } from '../workstation/Atmosphere';
import { DIVERGENCE, useTunedValue } from '../workstation/Nixie';
import { WorkstationHeader } from '../workstation/WorkstationHeader';
import { type MenuSection } from '../workstation/SystemMenu';
import { SettingsOverlay } from '../workstation/SettingsOverlay';
import { refreshCapabilities, serviceName } from '../workstation/capabilities';
import { rememberWorkstationFonts } from '../workstation/fontWarmup';
import { ShiftTransaction } from '../workstation/shiftTransaction';
import { sessionDialogFallback } from '../workstation/focusHandoff';
import { SideColumn, SideGrip, SIDE_WIDTH_KEY, loadSideWidth } from '../workstation/SideGrip';
import { PresenceModal } from '../design-system/PresenceModal';
import { type DataRelocationState } from '../workstation/DataPanel';
import { useRestoreFailure } from '../workstation/RestoreNotice';
import { WorkstationToasts } from '../workstation/WorkstationToasts';
import { checkAfterLogin, updateWaiting, useUpdates } from '../workstation/updates';
import { StageColumn } from '../workstation/StageColumn';
import { conversationNo, nextConversationNumber } from '../workstation/numbering';
import { OverlayRootContext, TipProvider } from '../workstation/Tip';
import { useKeptVoices } from '../workstation/keptVoices';
import { TruncateConfirmDialog, formatReplayError } from '../workstation/MessageMenu';
import { focusConnectionRow, focusConnectionsTarget } from '../workstation/connections/connectionFocus';
import { routeLookup } from '../workstation/stage2/searchPool';
import { SearchSettingsContext, useSearchSettings } from '../workstation/useSearchSettings';
import { useWorkstationPlayback } from '../workstation/useWorkstationPlayback';
import { readStoredThinking } from '../workstation/thinkingStorage';
import { usePendingConfigReconnect, useProviderRuntime, type RuntimeWSBridge } from '../workstation/useProviderRuntime';
import {
  useConversationManager,
  useConversationReconnects,
  type ConversationManagerBridge,
} from '../workstation/useConversationManager';
import { useMessageTruncate } from '../workstation/useMessageTruncate';
import {
  filterVisibleMessages,
  TranscriptPane,
  type TranscriptPaneHandle,
} from '../workstation/TranscriptPane';
import { WorkstationNotices } from '../workstation/WorkstationNotices';
import {
  WorkstationComposer,
  type WorkstationComposerHandle,
} from '../workstation/composer/WorkstationComposer';
import { useSheetDesk } from '../workstation/sheets/useSheetDesk';
import { AskTogether } from '../workstation/working/AskTogether';
import { useEstimates } from '../workstation/working/useEstimates';
import { GoingAlong, Table, type AtTheTable } from '../workstation/working/WorkingSlip';
import { WorkingSheet } from '../workstation/working/WorkingSheet';
import type { Estimate } from '../workstation/working/estimate';
import type { DeskSheet, WorkingPage } from '../workstation/stage2/types';
import '../workstation/working/working.css';
import { SheetDesk } from '../workstation/sheets/SheetDesk';
import '../workstation/sheets/sheets.css';
import { SIGNAL_MS } from '../workstation/shiftFaults';
import { ShiftSignal } from '../workstation/ShiftSignal';
import { WorldlineShift } from '../workstation/WorldlineShift';
import { scheduleShiftPrewarm } from '../workstation/shiftStage';
import { wsTransition } from '../workstation/motionTokens';
import { useTrialOptions } from '../workstation/trialOptions';
import { MotionConfig } from 'motion/react';
import { ForgetConversationModal } from './ForgetConversationModal';
import { DeleteConversationDialog, ShiftDialog, UnplugDialog } from '../workstation/WorkstationDialogs';
import type { MemoryLink, MemorySpaceControl } from '../memory-space/MemorySpace';
import { type MemoryOpenRequest } from '../memory-space/ChatMarks';

const LazyMemorySpace = lazy(() => import('../memory-space/MemorySpace').then((m) => ({ default: m.MemorySpace })));

/**
 * Post-login entrance, driven by the login terminal's timeline:
 * locked (mounted under the login terminal while the password is typed: drawn, but inert, and nothing is read,
 * connected or played until it is unlocked) → hold (unlocked, still, under the drafting sheet) → draft (the pen sweeps the sheet away and the
 * instruments are drawn in behind it) → docked (the title wordmark has landed in the header) → done.
 * 'none' skips it (reduced motion, tests, direct mounts).
 */
export type EntrancePhase = 'none' | 'locked' | 'hold' | 'draft' | 'docked' | 'done';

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

// Memory sessions opened in this run of the app. Kept outside the workstation, which is mounted afresh after a re-login.
const memorySeenThisRun = new Set<string>();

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
  // Locked: drawn ahead under the login terminal (the first entrance still stalled while its pictures, layers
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
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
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
  const [messageTooLong, setMessageTooLong] = useState(false);
  const assetPackRevision = useSyncExternalStore(
    (cb) => assetPackMod.subscribeAssetPack?.(cb) ?? (() => {}),
    () => assetPackMod.getAssetPackRevision?.() ?? 0,
  );
  const [assetPackError, setAssetPackError] = useState<string | null>(null);
  const [assetPackInfo, setAssetPackInfo] = useState<{ text: string } | null>(null);
  const [sessionId] = useState(getOrCreateAmadeusSessionId);
  const workstationMountedRef = useRef(true);
  useEffect(() => {
    workstationMountedRef.current = true;
    return () => {
      workstationMountedRef.current = false;
      refreshCapabilities();
    };
  }, []);
  const latestWorldlineRef = useRef(worldline);
  latestWorldlineRef.current = worldline;
  const [messageError, setMessageError] = useState<string | null>(null);
  const [messageInfo, setMessageInfo] = useState<{ text: string } | null>(null);
  const pushMessageNotice = useCallback((notice: { text: string; kind: 'info' | 'error' }) => {
    if (notice.kind === 'error') setMessageError(notice.text);
    else setMessageInfo({ text: notice.text });
  }, []);
  const [dataRelocation, setDataRelocation] = useState<DataRelocationState | null>(null);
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

  const presentationScopeRef = useRef<string | null>(null);
  const convBridgeRef = useRef<ConversationManagerBridge>({
    status: 'CONNECTING',
    sessionState: 'unknown',
    turnActive: false,
    isSynthesizing: false,
    hasStreamingMessages: false,
    draftProviderId: 'deepseek',
    model: 'deepseek-flash',
    defaultIdentityMode: 'okabe',
    presentationScope: '',
    presentationScopeRef,
    switchConversation: () => false,
    cancelTurn: () => undefined,
    invalidatePendingRuntime: () => undefined,
    stopAllPlayback: () => undefined,
    cancelPendingScroll: () => undefined,
    clearLocalSend: () => undefined,
    onDraftConversationDeleted: () => undefined,
  });
  const conv = useConversationManager({
    locked,
    relocating,
    worldline,
    sessionId,
    workstationMountedRef,
    latestWorldlineRef,
    flagIfRelocating,
    pushMessageNotice,
    bridgeRef: convBridgeRef,
  });
  const activeConversationId = conv.activeConversationId;
  const activeConversationIdRef = conv.activeConversationIdRef;
  const activeConversation = conv.activeConversation;

  const presentationScope = `${sessionId}:${worldline}:${activeConversationId ?? 'draft'}`;
  useLayoutEffect(() => {
    presentationScopeRef.current = presentationScope;
    return () => { presentationScopeRef.current = null; };
  }, [presentationScope]);
  const transcriptRef = useRef<TranscriptPaneHandle>(null);
  const composerHandleRef = useRef<WorkstationComposerHandle>(null);
  const previousWorldlineRef = useRef(worldline);
  const committedWorldlineRef = useRef(worldline);
  const pendingWorldlineRollbackRef = useRef<'steins_gate' | 'beta' | null>(null);
  const suppressedWorldlineEffectRef = useRef<'steins_gate' | 'beta' | null>(null);
  const entryInterruptedByShiftRef = useRef(false);

  const [defaultIdentityMode, setDefaultIdentityMode] = useState<IdentityMode>(() =>
    loadStoredIdentityMode(),
  );
  const [selfName, setSelfName] = useState<string>(() => loadStoredSelfName());
  const [sessionError, setSessionError] = useState<{
    kind: 'session' | 'worldline';
    code: string;
  } | null>(null);
  const [menuSection, setMenuSection] = useState<MenuSection>('worldline');
  const trial = useTrialOptions(!locked);
  const playback = useWorkstationPlayback({
    paced: trial.pacing,
    locked,
    relocating,
    worldline,
    sessionId,
    assetPackRevision,
    activeConversationIdRef,
    flagIfRelocating,
    pushMessageNotice,
  });
  const onKeepFault = useCallback((code: string | undefined, step: 'keep' | 'drop') => pushMessageNotice(
    step === 'keep' && code ? formatReplayError(code) : { text: step === 'keep' ? '没存下来，请稍后再试。' : '没能取消，请稍后再试。', kind: 'error' },
  ), [pushMessageNotice]);
  const keptVoices = useKeptVoices({ sessionId, worldline, paused: locked || isMemoryOpen, onError: onKeepFault });
  // The quiet update check, once per run; a waiting version is marked on the 系统 key and under 关于.
  const updates = useUpdates();
  const updateMark = updateWaiting(updates);
  useEffect(() => { if (!locked) checkAfterLogin(); }, [locked]);
  const [shiftConfirm, setShiftConfirm] = useState<'steins_gate' | 'beta' | null>(null);
  // The plug at the end of the header is reached for out of curiosity too: it asks before it lets go.
  const [unplugAsk, setUnplugAsk] = useState(false);
  /** The microphone is open. */
  const [hearing, setHearing] = useState(false);
  const [leftOut, setLeftOut] = useState<LeftOut | null>(null);
  const wsRootRef = useRef<HTMLDivElement>(null);
  // Tips and menus portal into the root so they carry the worldline palette (state, so portals re-render once it exists).
  const [overlayRoot, setOverlayRoot] = useState<HTMLDivElement | null>(null);
  const setWsRoot = useCallback((el: HTMLDivElement | null) => {
    wsRootRef.current = el;
    setOverlayRoot(el);
  }, []);
  // The header wordmark that arrives with the entrance is already inked; a later worldline change redraws it.
  const inkedLine = useRef<string | null>(entering ? worldline : null);
  useEffect(() => {
    if (inkedLine.current !== worldline) inkedLine.current = null;
  }, [worldline]);
  const [shift, setShift] = useState<ShiftTransaction | null>(null);
  const shiftRef = useRef<ShiftTransaction | null>(null);
  /** The line just reached while its last signal faults die out. Outlives the shift; nothing waits for it. */
  const [settling, setSettling] = useState<'steins_gate' | 'beta' | null>(null);
  useEffect(() => {
    if (!settling) return undefined;
    const timer = window.setTimeout(() => setSettling(null), SIGNAL_MS.settle[settling]);
    return () => window.clearTimeout(timer);
  }, [settling]);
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
  const openConnectionsAt = useCallback((target: 'key' | 'list') => {
    openMenu('connections');
    focusConnectionsTarget(target);
  }, [openMenu]);
  const openConnectionRow = useCallback((providerId: string, focus: 'key' | 'row') => {
    openMenu('connections');
    focusConnectionRow(providerId, focus);
  }, [openMenu]);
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

  const wsBridgeRef = useRef<RuntimeWSBridge>({ reconnect: () => undefined });
  const providerRuntime = useProviderRuntime({
    locked,
    relocating,
    worldline,
    activeConversationId,
    activeConversation,
    conversationBusy: conv.conversationBusy,
    workstationMountedRef,
    latestWorldlineRef,
    activeConversationIdRef,
    conversationEpochRef: conv.conversationEpochRef,
    pendingConversationRef: conv.pendingConversationRef,
    shiftRef,
    wsBridgeRef,
    openConnectionsAt,
    openConnectionRow,
    onConversationRuntimeCommitted: conv.updateConversationRuntime,
    onPicked: conv.stayHere,
  });
  const searchSettings = useSearchSettings({ enabled: !locked, onRelocating: flagIfRelocating });
  const initialSynced = conv.initialSynced && providerRuntime.initialSynced && searchSettings.initialSynced;

  const activeIdentityMode = normalizeIdentityMode(
    activeConversation ? activeConversation.identity_mode : defaultIdentityMode,
  );
  const userHudLabel = activeIdentityMode === 'self'
    ? (selfName.trim() ? selfName.trim() : '——')
    : 'OKABE';

  // WebSocket hook connection management
  const {
    status,
    sessionState,
    messages,
    isThinking,
    isTurnActive,
    isSynthesizing,
    pendingSpeech,
    activeTool,
    activeQuery,
    activeNotice,
    emotion,
    conversationTurns,
    regenerate,
    regenerating,
    withdrawTurn,
    showLine,
    hideLine,
    sendElsewhere,
    lineLeaving,
    sendChat,
    canSendChat,
    stopVoice,
    cancelTurn,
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
    voiceReached,
  } = useAmadeusWS({
    enabled: !locked,
    sessionId,
    conversationId: activeConversationId,
    pendingConversation: conv.pendingConversation,
    systemPrompt,
    worldline,
    identityMode: defaultIdentityMode,
    selfName,
    enableTts: playback.enableTts,
    sovitsUrl: playback.sovitsUrl,
    providerId: providerRuntime.activeProviderId,
    model: providerRuntime.activeModelId,
    reasoningEffort: providerRuntime.reasoningEffort,
    getAuthRuntime: providerRuntime.getAuthRuntime,
    onAudioChunk: playback.enqueueAudioChunk,
    onAudioDegraded: playback.handleAudioDegraded,
    voiceOf: playback.voiceOf,
    voiceBusy: playback.voiceBusy,
    paced: trial.pacing,
    onSendSettled: playback.settleSentence,
    onTurnStarted: (conversationId) => {
      playback.stopReplay();
      playback.settleSentence(true);
      if (conversationId) {
        if (!activeConversationIdRef.current) {
          const draftScope = `${latestWorldlineRef.current}:draft`;
          composerHandleRef.current?.markMaterializing(draftScope, `${latestWorldlineRef.current}:${conversationId}`);
          const runtime = providerRuntime.confirmedRuntimeRef.current;
          if (runtime?.scope === draftScope) {
            providerRuntime.commitRuntime(runtime, latestWorldlineRef.current, conversationId);
          }
        }
        transcriptRef.current?.remapLocalSendScope(`${sessionId}:${worldline}:${conversationId}`);
        conv.selectConversationRow(conversationId);
        conv.scheduleConversationRefresh();
      }
    },
    onSessionReady: ({ conversationId, conversationMode, worldline: readyWorldline, requestEpoch, runtime }) => {
      const target = conv.pendingConversationRef.current;
      if (target && (target.worldline !== readyWorldline || conversationMode !== 'history')) return false;
      if (!conv.acceptConversationEntry({ conversationId, worldline: readyWorldline, requestEpoch })) return false;
      if (target && !runtime) {
        runtime = { providerId: target.providerId, model: target.model,
          reasoningEffort: readStoredThinking(target.providerId, target.model) };
      }
      if (runtime) {
        const wl = readyWorldline ?? latestWorldlineRef.current;
        const id = conversationId === undefined ? activeConversationIdRef.current : conversationId;
        conv.markActiveConversation(id);
        providerRuntime.commitRuntime(runtime, wl, id);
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
      const target = conv.pendingConversationRef.current;
      if (!conv.acceptConversationEntry({ conversationId, worldline: switchedWorldline, requestEpoch })) return false;
      conv.markActiveConversation(conversationId);
      conv.setConversationBusy(false);
      providerRuntime.setNextTurnNotice(null);
      const row = conv.conversationsRef.current.find((item) => item.id === conversationId);
      const providerId = target?.providerId || row?.provider_id || providerRuntime.draftProviderIdRef.current;
      const model = target?.model || row?.model_id || providerRuntime.modelRef.current;
      providerRuntime.commitRuntime(runtime ?? {
        providerId, model,
        reasoningEffort: switchedEffort === undefined ? readStoredThinking(providerId, model) : switchedEffort,
      }, switchedWorldline ?? latestWorldlineRef.current, conversationId);
      return true;
    },
    onConversationSwitchError: ({ code, requestEpoch, conversationId, phase }) => {
      const target = conv.pendingConversationRef.current;
      if (target && target.requestEpoch === requestEpoch && target.conversationId === conversationId
        && conv.conversationEpochRef.current === requestEpoch) {
        if (phase === 'switch') {
          conv.abandonConversationEntry(false);
        } else if (phase === 'auth') {
          conv.abandonConversationEntry();
        } else if (code === 'socket_not_ready' || code === 'connection_closed') {
          conv.setConversationReconnectEpoch(requestEpoch);
        } else {
          conv.abandonConversationEntry();
        }
        if (code === 'conversation_not_found') void conv.loadConversations().catch(() => undefined);
        setSessionError({ kind: 'session', code });
        return true;
      }
      if (requestEpoch !== undefined) return false;
      conv.setConversationBusy(false);
      setSessionError({ kind: 'session', code });
    },
    onWorldlineSwitched: ({
      worldline: switchedWorldline,
      requestId,
      providerId: switchedProviderId,
      model: switchedModel,
      reasoningEffort: switchedEffort,
    }) => {
      const targetProvider = switchedProviderId || providerRuntime.draftProviderIdRef.current;
      const targetModel = switchedModel || providerRuntime.modelRef.current;
      const run = shiftRef.current;
      if (!run) providerRuntime.invalidatePendingRuntime();
      providerRuntime.commitRuntime({
        providerId: targetProvider, model: targetModel,
        reasoningEffort: switchedEffort === undefined ? readStoredThinking(targetProvider, targetModel) : switchedEffort,
      }, switchedWorldline, null);
      if (!run) {
        committedWorldlineRef.current = switchedWorldline;
        pendingWorldlineRollbackRef.current = null;
        conv.setConversationBusy(false);
        providerRuntime.activeProviderIdRef.current = targetProvider;
        providerRuntime.activeModelIdRef.current = targetModel;
        conv.clearSelectedConversations();
      }
      providerRuntime.reconcileWorldlineThinking({
        switchedWorldline,
        targetProvider,
        targetModel,
        switchedEffort,
        committedWorldlineRef,
      });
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
      conv.setConversationBusy(false);
      setSessionError({ kind: 'worldline', code });
    },
    onTurnCompleted: (reconcileHistory) => {
      transcriptRef.current?.clearLocalSend();
      searchSettings.bumpUsage();
      const conversationId = activeConversationIdRef.current;
      if (conversationId) conv.refreshMessageIds(conversationId, reconcileHistory);
      conv.scheduleConversationRefresh();
    },
    onTurnHistorySaved: conv.refreshMessageIds,
    onBackgroundHistorySaved: (conversationId) => {
      conv.refreshMessageIds(conversationId, true);
      void conv.loadConversations().catch(() => undefined);
    },
    onUnsent: ({ worldline: line, conversationId, content }) => {
      composerHandleRef.current?.stashUnsent(`${line}:${conversationId}`, content);
    },
    onLocalSend: (id) => transcriptRef.current?.markLocalSend(id),
    goingAlong: () => estimatesRef.current.filter((row) => row.untold.length && !row.held)
      .map((row) => ({ estimate_id: row.id, moves: row.untold })),
    onLeftOut: setLeftOut,
  });
  // isThinking drops at the first sentence; the turn itself (and its lock) lasts until it ends.
  // Test doubles that only report isThinking still lock through it.
  wsBridgeRef.current = { reconnect, setRuntime, clearConversationEntryErrors };
  const turnActive = Boolean(isTurnActive || isThinking);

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
    playback.stopPlayerOnly();
    conv.setConversationBusy(true);
    conv.markActiveConversation(null);
    if (!switchWorldline(worldline) && pendingWorldlineRollbackRef.current !== null) {
      pendingWorldlineRollbackRef.current = null;
      suppressedWorldlineEffectRef.current = rollbackWorldline;
      onWorldlineChange(rollbackWorldline);
      conv.setConversationBusy(false);
    }
  }, [onWorldlineChange, switchWorldline, worldline]);

  const presentationMessages = shift && !shift.committed ? shiftSourceMessages.current : messages;
  const visibleMessages = filterVisibleMessages(presentationMessages, {
    needsApiKey: providerRuntime.needsApiKey,
    activeProviderId: providerRuntime.activeProviderId,
    credentialConfigured: providerRuntime.credentialConfigured,
    sessionState,
  });
  // She may have written on a sheet whenever a reply brings moves or ends, and a line taken back takes them off again.
  const herMoves = messages.reduce((count, msg) => count + (msg.sheets ?? []).reduce((sum, sheet) => sum + (sheet.kind === 'estimate' ? sheet.moves.length : 0), 0), 0);
  const table = useEstimates({
    sessionId, worldline, conversationId: locked ? null : activeConversationId,
    beat: `${turnActive}:${herMoves}:${messages.length}`,
    onFailed: () => pushMessageNotice({ kind: 'error', text: '这一笔没写上，请再试一次。' }),
  });
  const estimatesRef = useRef<Estimate[]>([]);
  estimatesRef.current = table.desk.estimates;
  const pageOf = (estimate: Estimate): WorkingPage => ({ kind: 'estimate', id: estimate.id, no: estimate.no, title: estimate.question, estimate });
  const [asking, setAsking] = useState(false);
  const conversationSheets: DeskSheet[] = [
    ...visibleMessages.flatMap((msg) => msg.sheets ?? []).filter((sheet) => sheet.kind === 'text'),
    ...table.desk.estimates.map(pageOf),
  ].sort((a, b) => a.no - b.no);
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
  const showSetupStatus = providerRuntime.needsApiKey && !reconnectStopped && !reconnecting && !linkLost
    && !sessionConnecting;

  const [glitchState, setGlitchState] = useState<'none' | 'light' | 'heavy'>('none');

  const triggerGlitch = useCallback((intensity: 'light' | 'heavy') => {
    setGlitchState(intensity);
    const duration = intensity === 'heavy' ? 250 : 120;
    window.setTimeout(() => {
      setGlitchState('none');
    }, duration);
  }, []);

  const speakingTurnId = playback.speakingSource?.turnId;
  useEffect(() => {
    if (speakingTurnId && playback.speakingId !== null) voiceReached(speakingTurnId, playback.speakingId);
  }, [playback.speakingId, speakingTurnId, voiceReached]);

  const { stayHere } = conv;
  const hear = useCallback((on: boolean) => {
    setHearing(on);
    if (on) stayHere();
  }, [stayHere]);
  /** Before the first line: a conversation keeps its identity, so another one means another blank page. */
  const speakAs = (mode: IdentityMode) => {
    if (mode === activeIdentityMode || relocating) return;
    stayHere();
    setDefaultIdentityMode(mode);
    persistIdentityMode(mode);
    updateConfig({ identityMode: mode });
    if (!activeConversationId) return;
    void conv.createConversation(mode, {
      reuseEmpty: true,
      onCreated: (id) => composerHandleRef.current?.markMaterializing(`${worldline}:${activeConversationId}`, `${worldline}:${id}`),
    });
  };

  const speakingConversationId = playback.speakingSource?.conversationId ?? pendingSpeech?.conversationId ?? playback.replayStatus?.conversationId;
  convBridgeRef.current = {
    status,
    sessionState,
    turnActive,
    isSynthesizing,
    hasStreamingMessages: messages.some((message) => message.streaming),
    draftProviderId: providerRuntime.draftProviderId,
    model: providerRuntime.model,
    defaultIdentityMode,
    presentationScope,
    presentationScopeRef,
    switchConversation,
    cancelTurn,
    resetToDraft,
    hydrateMessageIds,
    invalidatePendingRuntime: providerRuntime.invalidatePendingRuntime,
    speakingConversationId,
    stopAllPlayback: playback.stopAllPlayback,
    cancelPendingScroll: () => transcriptRef.current?.cancelPendingScroll(),
    clearLocalSend: () => transcriptRef.current?.clearLocalSend(),
    onDraftConversationDeleted: (deletedScope, wasActive) => {
      truncate.forgetPage(deletedScope);
      composerHandleRef.current?.markDeleted(deletedScope, wasActive);
    },
  };

  useConversationReconnects({
    conv,
    presentationScope,
    worldline,
    status,
    reconnect,
  });

  const hasConnectionTurns = turnActive
    || isSynthesizing
    || messages.some((message) => message.streaming)
    || Object.values(conversationTurns ?? {}).some((turn) => turn.running || turn.queued.length > 0);
  usePendingConfigReconnect({
    runtime: providerRuntime,
    hasConnectionTurns,
    conversationBusy: conv.conversationBusy,
    hasPendingConversation: Boolean(conv.pendingConversation),
    hasShift: Boolean(shift),
    relocating,
    reconnect,
  });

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
    if (status === 'ERROR' && providerRuntime.credentialConfigured) {
      playback.playSfx('error');
    }
  }, [status, providerRuntime.credentialConfigured, playback.playSfx]);

  const handleStopVoice = () => {
    playback.stopAllPlayback();
    stopVoice();
  };

  const handleCancelTurn = () => {
    transcriptRef.current?.clearLocalSend();
    transcriptRef.current?.cancelPendingScroll();
    cancelTurn();
    playback.stopAllPlayback();
  };

  const startShift = (to: 'steins_gate' | 'beta') => {
    if (relocating || shiftRef.current || to === worldline) return;
    entryInterruptedByShiftRef.current = conv.pendingConversationRef.current !== null;
    if (entryInterruptedByShiftRef.current) conv.abandonConversationEntry(false);
    playback.fadeOutAndStop(400);
    const run = new ShiftTransaction(`shift-${crypto.randomUUID()}`, worldline, to, () => {
      if (shiftRef.current !== run) return;
      committedWorldlineRef.current = to;
      suppressedWorldlineEffectRef.current = to;
      pendingWorldlineRollbackRef.current = null;
      conv.clearConversationsForShift();
      onWorldlineChange(to);
    });
    shiftSourceMessages.current = messages;
    shiftRef.current = run;
    setSessionError(null);
    conv.setConversationOpenError(null);
    conv.setConversationBusy(true);
    setSettling(null);
    setShift(run);
    run.start((toLine, requestId) => (
      switchWorldline(toLine, requestId, null)
    ));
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
  const awaitingWorldline = conv.conversationBusy && committedWorldlineRef.current !== worldline;
  const online = status === 'READY' && !providerRuntime.needsApiKey && !sessionRejected && !sessionPending && !awaitingWorldline;
  // C11: a working link keeps its one word, ONLINE; every other state is said plainly.
  const connectionLabel = reconnectStopped ? '未连接 · 已停止重连'
    : awaitingWorldline ? '等待世界线确认…'
    : online ? 'ONLINE'
    : reconnecting ? `重连中… ${retryCount}`
    : linkLost ? '未连接 · 重连失败'
    : showSetupStatus ? '未连接 · 待配置'
    : sessionRejected ? '未连接 · 会话被拒绝'
    : status === 'CONNECTING' || sessionPending ? '连接中…' : '未连接';
  // Her voice goes on in the conversation you left: the list marks it, and her corner says where and goes back there.
  const speakingId = speakingConversationId && speakingConversationId !== activeConversationId ? speakingConversationId : undefined;
  const speakingRow = conv.conversations.find((conversation) => conversation.id === speakingId);
  const elsewhere = speakingId
    ? { title: speakingRow?.title, onGo: () => { if (speakingRow && !relocating) void conv.selectConversation(speakingRow); } }
    : null;
  const presence = isThinking ? 'thinking' : playback.isPlaying ? 'speaking' : isSynthesizing ? 'voicing' : hearing ? 'listening' : online ? 'idle' : sessionConnecting || reconnecting ? 'connecting' : 'offline';
  /** The sheet's own reading of the link: down (nothing is coming back) stamps the sheet and stops its clock. */
  const linkState = online ? 'up'
    : sessionConnecting || reconnecting ? 'connecting'
    : showSetupStatus ? 'setup'
    : awaitingWorldline || sessionPending ? 'connecting'
    : 'down';
  const lastAssistantId = [...visibleMessages].reverse().find((msg) => msg.role === 'assistant' && !msg.systemError)?.id;
  const saying = () => {
    if (isThinking || !(turnActive || playback.isPlaying || isSynthesizing)) return '';
    const latest = visibleMessages.find((msg) => msg.id === lastAssistantId);
    const sentences = latest?.segments ?? [];
    return sentences.map((segment) => segment.zh).join('') || latest?.translation
      || (sentences.some((segment) => segment.subtitle === 'coming') ? '' : latest?.content || '');
  };
  const activeConversationTurns = activeConversationId ? conversationTurns?.[activeConversationId] : undefined;
  const queuedTurns = activeConversationTurns?.queued ?? [];
  const listedTurns = activeConversationId && turnActive
    ? { ...conversationTurns, [activeConversationId]: { running: true, queued: queuedTurns } }
    : conversationTurns;
  const showRunningNotice = activeConversationTurns?.running && !messages.some((message) => message.streaming);
  const replyRunning = turnActive || isSynthesizing || Boolean(activeConversationTurns?.running);
  const typingBlocked = status !== 'READY' || sessionState === 'rejected' || sessionState === 'unknown'
    || conv.conversationBusy || conv.conversationReconnectEpoch !== null || providerRuntime.providerGone || relocating;
  const submitBlocked = Boolean(regenerating) || typingBlocked || queuedTurns.length > 0
    // The first line of a blank page has no conversation yet that a second one could go to.
    || (replyRunning && !activeConversationId);
  const speakingHere = playback.speakingSource !== null && playback.speakingSource.conversationId === activeConversationId;
  const stopMode = Boolean(turnActive || isSynthesizing || showRunningNotice || speakingHere);
  const desk = useSheetDesk({
    sheets: conversationSheets,
    regions: () => [
      transcriptRef.current?.viewportElement() ?? null,
      document.querySelector<HTMLElement>('.ws2 [data-desk-body]'),
      composerHandleRef.current?.fieldElement() ?? null,
    ],
    replyStoppable: stopMode,
    blocked: isSettingsOpen || isMemoryOpen,
  });
  const showSheet = (estimate: Estimate) => {
    const send = () => {
      playback.stopAllPlayback();
      if (sendChat('', undefined, undefined, { showSheets: true })) transcriptRef.current?.scrollToLatest();
      else pushMessageNotice({ kind: 'error', text: '现在给不了她看，请稍后再试。' });
    };
    if (estimate.held) void table.move(estimate.id, { act: 'show' }).then((moved) => { if (moved) send(); });
    else send();
  };
  const askTogether = async (question: string) => {
    if (!activeConversationIdRef.current) {
      const made = await conv.createConversation(defaultIdentityMode, { reuseEmpty: true });
      if (made.status !== 'created' || !await made.entered) return;
    }
    const opened = await table.open(question, activeConversationIdRef.current);
    if (!opened) return;
    setAsking(false);
    desk.pin(pageOf(opened));
    showSheet(opened);
  };
  const atTheTable: AtTheTable = {
    estimates: table.desk.estimates, pinnedId: desk.sheet?.id, canPin: desk.canPin, busy: table.busy, canShow: !submitBlocked,
    pin: (estimate, from) => {
      setAsking(false);
      desk.pin(pageOf(estimate), from);
      // You go on talking under it, from where the talk is now.
      if (desk.sheet?.id !== estimate.id) transcriptRef.current?.scrollToLatest();
    },
    move: (id, move) => {
      void table.move(id, move).then((moved) => {
        // Both numbers are up: from here on the sheet is what you work at.
        if (moved && move.act === 'guess' && desk.canPin && desk.sheet?.id !== id) desk.pin(pageOf(moved));
      });
    },
    show: showSheet,
  };
  const truncate = useMessageTruncate({
    sessionId,
    relocating,
    sessionState,
    providerGone: providerRuntime.providerGone,
    turnActive: turnActive || Boolean(regenerating),
    isSynthesizing,
    activeConversationRunning: Boolean(activeConversationTurns?.running),
    queuedTurnsCount: queuedTurns.length,
    latestWorldlineRef,
    activeConversationIdRef,
    conversationEpochRef: conv.conversationEpochRef,
    conversations: conv.conversations,
    conversationBusy: conv.conversationBusy,
    conversationReconnectEpoch: conv.conversationReconnectEpoch,
    messageIdRefreshRef: conv.messageIdRefreshRef,
    messageHistoryReadRef: conv.messageHistoryReadRef,
    fetchMessageIds: conv.fetchMessageIds,
    selectConversation: conv.selectConversation,
    scheduleConversationRefresh: conv.scheduleConversationRefresh,
    flagIfRelocating,
    pushMessageNotice,
    stopAllPlayback: playback.stopAllPlayback,
    isPlaying: playback.isPlaying,
    stopVoice,
    hydrateMessageIds,
    applyTruncate,
    canSendChat,
    sendChat,
    openEdit: (...edit) => composerHandleRef.current?.openEdit(...edit),
    closeEdit: (...edit) => composerHandleRef.current?.closeEdit(...edit),
    restoreDraft: (...draft) => composerHandleRef.current?.restoreDraft(...draft),
    canRead: (attachments) => composerHandleRef.current?.canRead(attachments) ?? false,
    onEditSent: () => {
      playback.playSfx('send');
      transcriptRef.current?.scrollToLatest();
      composerHandleRef.current?.lockHandoff();
    },
  });
  const handleCancelTurnRef = useRef(handleCancelTurn);
  handleCancelTurnRef.current = handleCancelTurn;

  useEffect(() => {
    setLeftOut(null);
  }, [activeConversationId, worldline, providerRuntime.activeModelId]);

  useEffect(() => {
    if (!replyRunning && providerRuntime.nextTurnNotice) providerRuntime.setNextTurnNotice(null);
  }, [replyRunning, providerRuntime.nextTurnNotice, providerRuntime.setNextTurnNotice]);

  const shortcutBlocked = relocating
    || entering
    || isSettingsOpen
    || isMemoryOpen
    || Boolean(shift)
    || unplugAsk
    || Boolean(shiftConfirm)
    || Boolean(conv.deleteTarget)
    || Boolean(conv.forgetTarget)
    || Boolean(truncate.target);

  useEffect(() => {
    if (!stopMode && locked) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || shortcutBlocked) return;
      const isCancel = stopMode && event.key === 'Escape';
      const isToggleRail = !locked && !event.repeat
        && event.code === 'Backslash' && event.ctrlKey && !event.altKey && !event.shiftKey && !event.metaKey;
      if (!isCancel && !isToggleRail) return;
      if (document.querySelector(
        '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .ws2-picker.open, .conversation-rename-input',
      )) return;
      event.preventDefault();
      if (isCancel) handleCancelTurnRef.current();
      else setIsHistoryCollapsed((v) => !v);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [stopMode, locked, shortcutBlocked]);

  return (
    <SearchSettingsContext.Provider value={searchSettings}>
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
      onMouseDown={playback.initAudio}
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
      <Atmosphere worldline={worldline} still={locked || linkState === 'down'} />
      {entering && (
        <>
          <i
            className="ws2-ent-timer"
            aria-hidden="true"
            onAnimationEnd={(e) => { if (e.animationName === 'ws2-ent-timer') onEntranceSettled?.(); }}
          />
        </>
      )}

      {/* The header follows the page under it: on the conversation it carries the session list's toggle and
          the session's title; on the system page, a way back and where you are; the memory page has the whole sheet. */}
      <WorkstationHeader
        worldline={worldline}
        inked={inkedLine.current === worldline}
        dateLabel={dateLabel}
        dayLabel={dayLabel}
        menuOpen={isSettingsOpen}
        menuSection={menuSection}
        onBack={() => { closeMenu(); systemButtonRef.current?.focus({ preventScroll: true }); }}
        sideCollapsed={isHistoryCollapsed}
        onToggleSide={() => setIsHistoryCollapsed((v) => !v)}
        sideToggleRef={sideToggleRef}
        title={activeConversation?.title || undefined}
        titleNo={conv.activeConversationNo ? conversationNo(conv.activeConversationNo) : undefined}
        sheets={conversationSheets}
        canPinSheet={desk.canPin}
        onJumpSheet={(sheet) => {
          // One you opened yourself has no slip in the log until she has laid it out.
          if (sheet.kind === 'estimate' && !document.querySelector(`.ws2-transcript [data-sheet-id="${CSS.escape(sheet.id)}"]`)) desk.pin(sheet);
          else transcriptRef.current?.jumpToSheet(sheet.id);
        }}
        onPinSheet={(sheet) => { setAsking(false); desk.pin(sheet); }}
        shelf={table.desk.shelf}
        score={table.desk.score}
        onAskSheet={() => { desk.close(false); setAsking(true); }}
        onBringSheet={(row) => { void table.bring(row).then((brought) => { if (brought) atTheTable.pin(brought); }); }}
        memoryOpen={isMemoryOpen}
        relocating={relocating}
        onMemory={() => {
          if (isMemoryOpen) {
            (memoryControlRef.current?.requestClose ?? closeMemory)();
            return;
          }
          if (relocating) return;
          openMemory('', null);
        }}
        eggNote={eggNote}
        meter={meter}
        onMeter={() => { if (isSettingsOpen && menuSection === 'worldline') closeMenu(); else openMenu('worldline'); }}
        online={online}
        awaitingWorldline={awaitingWorldline}
        linkPending={linkState === 'connecting'}
        linkStatus={showSetupStatus ? 'SETUP' : awaitingWorldline ? 'SYNC' : sessionRejected ? 'REJECTED' : status}
        connectionLabel={connectionLabel}
        updateMark={updateMark}
        updateVersion={updateMark && 'update' in updates && updates.update ? updates.update.version : undefined}
        onSystem={() => {
          playback.playSfx('ui');
          if (isSettingsOpen) closeMenu(); else openMenu();
        }}
        systemButtonRef={systemButtonRef}
        onUnplug={() => setUnplugAsk(true)}
      />

      {/* Folding and opening the list is one short move, whatever starts it (#467). */}
      <SideColumn collapsed={isHistoryCollapsed} reduced={reducedMotion} inert={isSettingsOpen || isMemoryOpen} list={(rail) => (
        <MotionConfig transition={wsTransition(worldline, 'base')} reducedMotion="user">
        <HistorySidebar
          conversationTurns={listedTurns}
          speakingId={speakingId}
          isCollapsed={rail}
          onToggle={() => setIsHistoryCollapsed((v) => !v)}
          conversations={conv.conversations}
          nextNo={nextConversationNumber(conv.conversations, defaultIdentityMode)}
          activeId={conv.pendingConversation?.conversationId ?? activeConversationId}
          searchResults={conv.searchResults}
          searchQuery={conv.conversationSearch}
          onSearchChange={conv.setConversationSearch}
          onPick={(conversation, byPointer) => composerHandleRef.current?.turnTo(conversation.id, byPointer)}
          onSelect={(conversation) => {
            const turned = () => composerHandleRef.current?.turned(conversation.id);
            if (relocating) { turned(); return; }
            if (window.innerWidth < 1240) {
              setIsHistoryCollapsed(true);
              if (document.activeElement !== composerHandleRef.current?.fieldElement()) sideToggleRef.current?.focus({ preventScroll: true });
            }
            void conv.selectConversation(conversation).finally(turned);
          }}
          onNew={() => {
            if (relocating) return;
            const here = conv.activeConversationId;
            void conv.createConversation(defaultIdentityMode, { reuseEmpty: true }).then(async (made) => {
              // Already on the unused one: the note stirs and the cursor waits in the line, or the button looks dead.
              if (made.status !== 'created' || made.conversation.id !== here || !await made.entered) return;
              document.querySelector('.ws2-fly, .ws2-chalk-head')?.animate?.(
                [{ rotate: '0deg' }, { rotate: '1.6deg' }, { rotate: '-1deg' }, { rotate: '0deg' }],
                { duration: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : 420, easing: 'ease-in-out' },
              );
              // The field takes the cursor only once it is drawn open again.
              requestAnimationFrame(() => composerHandleRef.current?.fieldElement()?.focus({ preventScroll: true }));
            });
          }}
          onRename={(conversation, title) => conv.renameConversation(conversation, title)}
          onTogglePin={conv.toggleConversationPin}
          onDelete={(conversation) => { conv.requestDeleteConversation(conversation); }}
          onForget={(conversation) => { if (relocating) return; conv.setForgetError(null); conv.setForgetTarget(conversation); }}
          busy={relocating || (conv.conversationBusy && !conv.pendingConversation)}
          loadFailed={conv.conversationListFailed && conv.conversationListWorldline !== worldline}
          refreshFailed={conv.conversationListFailed && conv.conversationListWorldline === worldline}
          onRetry={() => { void conv.loadConversations().catch(() => undefined); }}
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
        <Table.Provider value={atTheTable}>
        <TranscriptPane
          ref={transcriptRef}
          worldline={worldline}
          sessionId={sessionId}
          activeConversationId={activeConversationId}
          presentationScope={presentationScope}
          presentationMessages={presentationMessages}
          visibleMessages={visibleMessages}
          messages={messages}
          pinnedSheetId={desk.sheet?.id}
          canPinSheet={desk.canPin}
          onPinSheet={desk.pin}
          status={status}
          sessionState={sessionState}
          isThinking={isThinking}
          isSynthesizing={isSynthesizing}
          activeTool={activeTool}
          activeQuery={activeQuery}
          activeNotice={activeNotice}
          reducedMotion={reducedMotion}
          paused={Boolean(shift && !shift.committed)}
          relocating={relocating}
          userHudLabel={userHudLabel}
          lastAssistantId={lastAssistantId}
          replayStatus={playback.replayStatus}
          isPlaying={playback.isPlaying}
          speakingId={playback.speakingId}
          speakingSource={playback.speakingSource ?? (pendingSpeech?.conversationId !== activeConversationId ? pendingSpeech : null)}
          onRegenerate={!submitBlocked && regenerate ? (message) => {
            if (!message.dbId) return;
            playback.stopAllPlayback();
            void regenerate(message.dbId).catch((error) => pushMessageNotice({
              kind: 'error', text: error.message === 'turn_busy' ? '她正在回复，请稍后再试。' : '未能重新生成，请核对最新消息和附件。',
            }));
          } : undefined}
          onContinue={!submitBlocked ? () => {
            playback.stopAllPlayback();
            if (sendChat('接着说')) transcriptRef.current?.scrollToLatest();
            else pushMessageNotice({ kind: 'error', text: '现在发不出去，请稍后再试。' });
          } : undefined}
          keepOf={(message) => (activeConversationId && message.dbId ? keptVoices.stateOf(activeConversationId, message.dbId) : 'open')}
          voiceOn={playback.enableTts}
          onKeep={(message) => { if (activeConversationId && message.dbId) void keptVoices.toggle(activeConversationId, message.dbId); }}
          onReplay={(targetMsg) => { stopVoice(); void playback.replayMessage(targetMsg); }}
          onStopReplay={() => playback.stopReplay(true)}
          onStopVoice={handleStopVoice}
          onTruncateRequest={truncate.request}
          editingId={truncate.editing?.message.dbId ?? null}
          onOpenMemory={openMemoryFromMark}
          pushMessageNotice={pushMessageNotice}
          queuedTurns={queuedTurns}
          queuedTexts={activeConversationTurns?.queuedTexts}
          lineLeaving={Boolean(lineLeaving)}
          onWithdrawTurn={(taskId, text) => {
            if (withdrawTurn(taskId, text)) composerHandleRef.current?.requestFocusWindow(3000);
          }}
          regenerating={regenerating}
          showRunningNotice={Boolean(showRunningNotice)}
          showSetupStatus={showSetupStatus}
          sessionUsable={sessionUsable}
          sessionConnecting={sessionConnecting}
          reconnecting={reconnecting}
          linkLost={linkLost}
          reconnectStopped={reconnectStopped}
          reconnectStopMessage={reconnectStopMessage}
          retryCount={retryCount}
          retryMax={retry?.max ?? 5}
          needsApiKey={providerRuntime.needsApiKey}
          activeProviderId={providerRuntime.activeProviderId}
          activeProviderLabel={providerRuntime.activeProvider?.display_name || serviceName(providerRuntime.activeProviderId)}
          onOpenConnections={openConnectionsAt}
          onReconnect={reconnect}
        />
        </Table.Provider>

        <WorkstationNotices
          isSettingsOpen={isSettingsOpen}
          dataRelocation={dataRelocation}
          onRelocationChange={setDataRelocation}
          providerGone={providerRuntime.providerGone}
          activeProviderDisplayName={providerRuntime.activeProvider?.display_name || serviceName(providerRuntime.activeProviderId)}
          activeProviderId={providerRuntime.activeProviderId}
          reconnectStopped={reconnectStopped}
          reconnecting={reconnecting}
          linkLost={linkLost}
          reconnectStopMessage={reconnectStopMessage}
          retryCount={retryCount}
          hasVisibleMessages={visibleMessages.length > 0}
          onReconnect={reconnect}
          needsApiKey={providerRuntime.needsApiKey}
          onOpenConnections={openConnectionsAt}
          messageTooLong={messageTooLong}
          modelApplyError={providerRuntime.modelApplyError}
          onDismissModelApplyError={() => providerRuntime.setModelApplyError(null)}
          nextTurnNotice={providerRuntime.nextTurnNotice}
          leftOut={leftOut}
          onDismissLeftOut={() => setLeftOut(null)}
          restoreFailure={restoreFailure}
          onOpenData={() => openMenu('data')}
        />
        {!turnActive && <GoingAlong estimates={table.desk.estimates} onLeave={(estimate) => { void table.move(estimate.id, { act: 'hold' }); }} />}
        <WorkstationComposer
          ref={composerHandleRef}
          worldline={worldline}
          sessionId={sessionId}
          capabilitiesEnabled={!locked && initialSynced}
          entering={entering}
          reducedMotion={reducedMotion}
          perched={worldline === 'beta' && sessionUsable && !providerRuntime.needsApiKey && !replyRunning
            && visibleMessages.length === 0 && queuedTurns.length === 0}
          relocating={relocating}
          overlayBlocked={isSettingsOpen || isMemoryOpen}
          activeConversationId={activeConversationId}
          activeConversationIdRef={activeConversationIdRef}
          latestWorldlineRef={latestWorldlineRef}
          conversationBusy={conv.conversationBusy}
          defaultIdentityMode={defaultIdentityMode}
          speaker={sessionUsable && !replyRunning && visibleMessages.length === 0 && queuedTurns.length === 0
            ? { mode: conv.conversationBusy ? defaultIdentityMode : activeIdentityMode, selfName, onChange: speakAs } : null}
          onHearing={hear}
          onBegun={stayHere}
          providerRuntime={providerRuntime}
          searchReady={Boolean(searchSettings.pool && routeLookup(searchSettings.pool).kind !== 'none')}
          typingBlocked={typingBlocked}
          submitBlocked={submitBlocked}
          replyRunning={replyRunning}
          stopMode={stopMode}
          isPlaying={playback.isPlaying}
          hasActiveOrPendingPlayback={playback.hasActiveOrPendingPlayback}
          finishSentence={playback.finishSentence}
          playSendSfx={() => playback.playSfx('send')}
          canSendChat={canSendChat}
          sendChat={sendChat}
          showLine={showLine}
          hideLine={hideLine}
          sendElsewhere={sendElsewhere}
          editing={truncate.editing}
          editBusy={truncate.busy}
          onSubmitEdit={(edit) => { void truncate.submitEdit(edit); }}
          onCancelEdit={truncate.cancelEdit}
          createConversation={conv.createConversation}
          pushMessageNotice={pushMessageNotice}
          onCancelTurn={handleCancelTurn}
          onStopVoice={handleStopVoice}
          onOpenConnections={() => openMenu('connections')}
          onConfigureCredential={(providerId) => openConnectionRow(providerId, 'key')}
          onTooLongChange={setMessageTooLong}
          onSendOrigin={(origin) => transcriptRef.current?.setSendOrigin(origin)}
          onSentNow={(sentNow) => transcriptRef.current?.setSentNow(sentNow)}
          onScrollToLatest={() => transcriptRef.current?.scrollToLatest()}
        />
      </section>

      <StageColumn
        presence={presence}
        elsewhere={elsewhere}
        inert={isMemoryOpen}
        offline={linkState === 'down'}
        emotion={emotion}
        speaking={playback.isPlaying}
        glitchState={glitchState}
        voiceVolume={playback.voiceVolume}
        voiceMuted={playback.voiceMuted}
        onVoiceVolume={playback.setVoiceVolume}
        onToggleMute={playback.toggleVoiceMute}
        onScopeStop={() => { playback.playSfx('ui'); handleStopVoice(); }}
        saying={isSettingsOpen ? saying() : ''}
      />

      {/* A sheet out in its own window (non-modal, floating over the conversation; the stage stays clear). */}
      {desk.sheet && !isSettingsOpen && !isMemoryOpen && (
        <SheetDesk
          sheet={desk.sheet}
          sheets={conversationSheets}
          closing={desk.closing}
          onSelect={desk.select}
          onClose={() => desk.close()}
          working={desk.sheet.kind === 'estimate' && desk.sheet.estimate ? (
            <WorkingSheet
              key={desk.sheet.id}
              estimate={desk.sheet.estimate}
              busy={table.busy}
              canShow={!submitBlocked}
              onMove={(move) => { if (desk.sheet) void table.move(desk.sheet.id, move); }}
              onShow={() => { if (desk.sheet?.kind === 'estimate' && desk.sheet.estimate) showSheet(desk.sheet.estimate); }}
            />
          ) : null}
        />
      )}
      {asking && !isSettingsOpen && !isMemoryOpen && (
        <AskTogether ready={!submitBlocked} onAsk={askTogether} onClose={() => { setAsking(false); composerHandleRef.current?.fieldElement()?.focus({ preventScroll: true }); }} />
      )}

      <WorkstationToasts
        deletedRefreshFailed={conv.deletedRefreshWorldline === worldline && conv.conversationListFailed}
        onRetryRefresh={() => { void conv.loadConversations().catch(() => undefined); }}
        onDismissDeletedRefresh={() => conv.setDeletedRefreshWorldline(null)}
        sessionError={sessionError}
        onDismissSessionError={() => setSessionError(null)}
        openError={conv.conversationOpenError}
        onDismissOpenError={() => conv.setConversationOpenError(null)}
        createError={conv.conversationCreateError}
        onDismissCreateError={() => conv.setConversationCreateError(null)}
        audioError={playback.audioError}
        onDismissAudioError={() => playback.setAudioError(null)}
        audioInfo={playback.audioInfo}
        assetPackError={assetPackError}
        onDismissAssetPackError={() => setAssetPackError(null)}
        assetPackInfo={assetPackInfo}
        messageError={messageError}
        onDismissMessageError={() => setMessageError(null)}
        messageInfo={messageInfo}
      />

      {memoryPresence.shown ? (
        // The sheet rises over the page as it steps back, and sinks away as the page comes forward (sheet.css).
        <div
          key={memoryPresence.shown.n}
          className={`ws2-memory-layer${memoryPresence.leaving ? ' leaving' : ''}`}
          data-reduced-fade={memoryPresence.leaving ? 'out' : 'in'}
          inert={memoryPresence.leaving || undefined}
          onAnimationEnd={(event) => { if (memoryPresence.leaving && event.target === event.currentTarget) memoryPresence.done(); }}
        >
          <Suspense fallback={null}>
            <LazyMemorySpace
              sessionId={sessionId}
              chatWorldline={worldline}
              chatIdentityMode={activeIdentityMode}
              onClose={closeMemory}
              controlRef={memoryControlRef}
              link={memoryLink}
              voice={{
                keptId: playback.replayStatus?.keptId ?? null,
                heard: playback.replayStatus?.phase === 'playing' && playback.isPlaying,
                play: (line, onFault) => { stopVoice(); void playback.playKept(line, onFault); },
                stop: () => playback.stopReplay(true),
              }}
              revisit={memoryPresence.shown.revisit}
            />
          </Suspense>
        </div>
      ) : null}

      <SettingsOverlay
        open={isSettingsOpen}
        entering={entering}
        section={menuSection}
        onSection={setMenuSection}
        onClose={closeMenu}
        returnFocusRef={systemButtonRef}
        updateMark={updateMark}
        relocation={dataRelocation}
        onRelocationChange={setDataRelocation}
        markDataRelocating={markDataRelocating}
        onConversationsMoved={conv.scheduleConversationRefresh}
        flagIfRelocating={flagIfRelocating}
        worldline={worldline}
        onWorldlineChange={onWorldlineChange}
        latestWorldlineRef={latestWorldlineRef}
        sessionId={sessionId}
        activeConversationId={activeConversationId}
        presentationScope={presentationScope}
        presentationScopeRef={presentationScopeRef}
        shiftActive={Boolean(shift)}
        turnActive={turnActive}
        isSynthesizing={isSynthesizing}
        conversationBusy={conv.conversationBusy}
        systemPrompt={systemPrompt}
        onSystemPromptChange={setSystemPrompt}
        defaultIdentityMode={defaultIdentityMode}
        onDefaultIdentityModeChange={setDefaultIdentityMode}
        selfName={selfName}
        onSelfNameChange={setSelfName}
        providerRuntime={providerRuntime}
        playback={playback}
        searchSettings={searchSettings}
        onShift={(to) => {
          if (relocating) return;
          if (turnActive || isSynthesizing || playback.isPlaying) setShiftConfirm(to);
          else startShift(to);
        }}
        updateConfig={updateConfig}
        reconnect={reconnect}
        onAssetPackNotice={(text, kind = 'info') => {
          if (kind === 'error') setAssetPackError(text);
          else setAssetPackInfo({ text });
        }}
      />

      {shift && (
        <WorldlineShift
          transaction={shift}
          onCovered={closeMenu}
          onLanding={() => setSettling(shift.to)}
          onDone={() => {
            if (shiftRef.current !== shift) return;
            if (shift.error) setSessionError({ kind: 'worldline', code: shift.error });
            if (entryInterruptedByShiftRef.current) {
              entryInterruptedByShiftRef.current = false;
              conv.setConversationReconnectEpoch(conv.conversationEpochRef.current);
            }
            shift.dispose();
            shiftRef.current = null;
            conv.setConversationBusy(false);
            setShift(null);
          }}
        />
      )}

      {settling && <ShiftSignal mode="settle" line={settling} />}

      <UnplugDialog
        open={unplugAsk}
        replying={turnActive || isSynthesizing || playback.isPlaying}
        onConfirm={() => {
          setUnplugAsk(false);
          if (turnActive || isSynthesizing) handleCancelTurn();
          else handleStopVoice();
          onLogout();
        }}
        onCancel={() => setUnplugAsk(false)}
      />

      <ShiftDialog
        to={shiftConfirm}
        onConfirm={(to) => {
          setShiftConfirm(null);
          startShift(to);
        }}
        onCancel={() => setShiftConfirm(null)}
      />

      <DeleteConversationDialog
        target={conv.deleteTarget}
        numberOf={conv.numberOf}
        hasKeptVoices={keptVoices.anyFrom}
        returnFocus={(id) => sessionDialogFallback(wsRootRef.current, id, activeConversationId === null)}
        busy={conv.deleteBusy}
        error={conv.deleteError}
        forgetLongTerm={conv.deleteForgetLongTerm}
        onForgetLongTerm={conv.setDeleteForgetLongTerm}
        onConfirm={() => { void conv.confirmDeleteConversation(); }}
        onCancel={() => { conv.setDeleteTarget(null); conv.setDeleteError(null); }}
      />

      <PresenceModal value={conv.forgetTarget} resetKey={conv.forgetTarget?.id}>
        {(target, { leaving, done }) => (
          <ForgetConversationModal
            title={target.title}
            no={conv.numberOf(target.id)}
            hasKeptVoices={keptVoices.anyFrom(target.id)}
            leaving={leaving}
            onExited={done}
            busy={conv.conversationBusy}
            error={conv.forgetError}
            onClose={() => { if (!conv.conversationBusy) { conv.setForgetTarget(null); conv.setForgetError(null); } }}
            onConfirm={(forgetLongTerm) => { void conv.forgetConversation(forgetLongTerm); }}
          />
        )}
      </PresenceModal>

      <PresenceModal
        value={truncate.target}
        resetKey={truncate.target ? `${truncate.target.mode}:${truncate.target.message.id}` : undefined}
      >
        {(target, { leaving, done }) => (
          <TruncateConfirmDialog
            target={target}
            leaving={leaving}
            onExited={done}
            busy={truncate.busy}
            error={truncate.error}
            onConfirm={() => { void truncate.confirm(); }}
            onCancel={truncate.cancel}
          />
        )}
      </PresenceModal>

    </div>
    </TipProvider>
    </OverlayRootContext.Provider>
    </SearchSettingsContext.Provider>
  );
};
