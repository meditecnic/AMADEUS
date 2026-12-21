import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type MutableRefObject,
} from 'react';
import { ProviderControls } from '../../components/ProviderControls';
import { normalizeIdentityMode, type IdentityMode } from '../../components/SettingsModal';
import type { UseAmadeusWSReturn } from '../../hooks/useAmadeusWS';
import {
  capabilityHint,
  useCapabilities,
  type CapabilityManifest,
} from '../capabilities';
import { CapabilityMarks } from '../CapabilityHints';
import { TextFieldMenu } from '../menus';
import { SendKey } from '../SendKey';
import type { Stage2 } from '../stage2/source';
import type { ModelAbilities, SentAttachment, TurnExtras } from '../stage2/types';
import { Tip } from '../Tip';
import type { ConversationCreateResult, ConversationEntryOptions } from '../useConversationManager';
import type { ProviderRuntimeController } from '../useProviderRuntime';
import { hearKeystroke } from '../voiceEnvelope';
import {
  AttachmentUploadError,
  deleteAttachment,
  fetchCapabilities,
  isOcrItem,
  isRejectedAttachmentErrorCode,
  resolveUploadMime,
  uploadAttachment,
} from './attachmentApi';
import { Composer, type ComposerPreview } from './Composer';
import { keepPreviews } from './sentPreviews';
import { attachmentsLine, toSentAttachment, useComposerTray, type TrayItem } from './tray';
import { useDraftStore } from './useDraftStore';
import { joinSpoken } from './voice';
import type { VoiceScope } from './VoiceCapture';

type WatchLeaveReason = 'scope' | 'runtime' | 'thinking' | 'identity';

interface SendWatch {
  worldline: string;
  scope: string | null;
  runtime: string;
  thinking: string | null;
  identity: IdentityMode;
  left: WatchLeaveReason | null;
}

const parseScope = (scope: string): { worldline: string; conversationId: string | null } => {
  const sep = scope.indexOf(':');
  const worldline = scope.slice(0, sep);
  const id = scope.slice(sep + 1);
  return { worldline, conversationId: id === 'draft' ? null : id };
};

export interface WorkstationComposerHandle {
  fieldElement: () => HTMLTextAreaElement | null;
  preserveDraft: (editedText: string, noticeText?: string) => void;
  stashUnsent: (scope: string, content: string) => void;
  markMaterializing: (scope: string | null, target?: string | null) => void;
  markDeleted: (deletedScope: string, wasActive: boolean) => void;
  requestFocusWindow: (ms: number) => void;
  lockHandoff: () => void;
  clearAltCapabilities: () => void;
}

export interface WorkstationComposerProps {
  worldline: 'steins_gate' | 'beta';
  sessionId: string;
  capabilitiesEnabled: boolean;
  entering: boolean;
  reducedMotion: boolean;
  relocating: boolean;
  overlayBlocked: boolean;
  activeConversationId: string | null;
  activeConversationIdRef: MutableRefObject<string | null>;
  latestWorldlineRef: MutableRefObject<'steins_gate' | 'beta'>;
  conversationEpochRef: MutableRefObject<number>;
  conversationBusy: boolean;
  defaultIdentityMode: IdentityMode;
  providerRuntime: ProviderRuntimeController;
  stage2: Stage2;
  searchConfigured: boolean;
  typingBlocked: boolean;
  submitBlocked: boolean;
  replyRunning: boolean;
  queuedTurnsCount: number;
  stopMode: boolean;
  isPlaying: boolean;
  hasActiveOrPendingPlayback: () => boolean;
  stopPlayerOnly: () => void;
  stopVoice: () => void;
  playSendSfx: () => void;
  canSendChat?: UseAmadeusWSReturn['canSendChat'];
  sendChat: UseAmadeusWSReturn['sendChat'];
  createConversation: (mode: IdentityMode, options?: ConversationEntryOptions) => Promise<ConversationCreateResult>;
  pushMessageNotice: (notice: { text: string; kind: 'info' | 'error' }) => void;
  onCancelTurn: () => void;
  onStopVoice: () => void;
  onOpenConnections: () => void;
  onConfigureCredential: (providerId: string) => void;
  onTooLongChange: (tooLong: boolean) => void;
  onSendOrigin: (origin: { x: number; y: number } | null) => void;
  onSentNow: (sentNow: { content: string; extras: TurnExtras } | null) => void;
  onScrollToLatest: () => void;
}

export const WorkstationComposer = forwardRef<WorkstationComposerHandle, WorkstationComposerProps>(
  function WorkstationComposer(
    {
      worldline,
      sessionId,
      capabilitiesEnabled,
      entering,
      reducedMotion,
      relocating,
      overlayBlocked,
      activeConversationId,
      activeConversationIdRef,
      latestWorldlineRef,
      conversationEpochRef,
      conversationBusy,
      defaultIdentityMode,
      providerRuntime,
      stage2,
      searchConfigured,
      typingBlocked,
      submitBlocked,
      replyRunning,
      queuedTurnsCount,
      stopMode,
      isPlaying,
      hasActiveOrPendingPlayback,
      stopPlayerOnly,
      stopVoice,
      playSendSfx,
      canSendChat,
      sendChat,
      createConversation,
      pushMessageNotice,
      onCancelTurn,
      onStopVoice,
      onOpenConnections,
      onConfigureCredential,
      onTooLongChange,
      onSendOrigin,
      onSentNow,
      onScrollToLatest,
    },
    ref,
  ) {
    const draft = useDraftStore({
      worldline,
      activeConversationId,
      entering,
      typingBlocked,
      pushMessageNotice,
      onTooLongChange,
    });

    useEffect(() => {
      onTooLongChange(draft.messageTooLong);
    }, [draft.messageTooLong, onTooLongChange]);

    const [altCapabilityCache, setAltCapabilityCache] = useState<Record<string, CapabilityManifest>>({});
    const altCapabilityRequestedRef = useRef<Set<string>>(new Set());

    const capabilitiesOf = useCallback((modelId: string): ModelAbilities => {
      const stage2Ability = stage2.enabled ? stage2.abilitiesOf(modelId) : null;
      if (stage2Ability) return stage2Ability;
      const manifest = altCapabilityCache[`${providerRuntime.activeProviderId}\u0000${modelId}`];
      if (manifest?.capabilities?.vision) {
        const vision = capabilityHint('vision', manifest.capabilities.vision).usable;
        const webHint = capabilityHint('web_search', manifest.capabilities.web_search);
        const web = webHint.usable
          ? (manifest.capabilities.web_search.state === 'via' ? 'via' : 'ready')
          : 'unsupported';
        return { vision, web };
      }
      return { vision: false, web: 'unsupported' };
    }, [providerRuntime.activeProviderId, altCapabilityCache, stage2]);

    const uploadTrayItem = useCallback(async (item: TrayItem, convId: string, wl: string) => {
      if (item.kind === 'paste') {
        return uploadAttachment({
          conversationId: convId,
          sessionId,
          worldline: wl,
          name: item.name || '粘贴文本.txt',
          kind: 'paste',
          mime: 'text/plain',
          body: item.text ?? '',
        });
      }
      const file = item.file;
      if (!file) throw new Error('文件内容不可用，请重新选择。');
      return uploadAttachment({
        conversationId: convId,
        sessionId,
        worldline: wl,
        name: item.name,
        kind: 'file',
        mime: item.mime || resolveUploadMime(file),
        body: file,
      });
    }, [sessionId]);

    const trayTransport = useMemo(() => ({
      canUpload: (scope: string) => parseScope(scope).conversationId !== null,
      upload: (scope: string, item: TrayItem) => {
        const { worldline: wl, conversationId } = parseScope(scope);
        if (!conversationId) return Promise.reject(new Error('会话尚未创建。'));
        return uploadTrayItem(item, conversationId, wl);
      },
      discard: (scope: string, attachmentId: string) => {
        const { worldline: wl, conversationId } = parseScope(scope);
        if (!conversationId) return Promise.resolve();
        return deleteAttachment({
          conversationId,
          attachmentId,
          sessionId,
          worldline: wl,
        });
      },
    }), [sessionId, uploadTrayItem]);

    const tray = useComposerTray(draft.draftScopeKey, trayTransport);
    const [uploadingByScope, setUploadingByScope] = useState<Record<string, number>>({});
    const beginScopeUpload = useCallback((scope: string) => {
      setUploadingByScope((current) => ({ ...current, [scope]: (current[scope] ?? 0) + 1 }));
    }, []);
    const endScopeUpload = useCallback((scope: string) => {
      setUploadingByScope((current) => {
        const count = (current[scope] ?? 0) - 1;
        if (count <= 0) {
          const next = { ...current };
          delete next[scope];
          return next;
        }
        return { ...current, [scope]: count };
      });
    }, []);
    const [ocrCrossVendorConfirmed, setOcrCrossVendorConfirmed] = useState(false);

    const capabilities = useCapabilities(
      capabilitiesEnabled ? providerRuntime.activeProviderId : null,
      providerRuntime.activeModelId,
    );
    const activeStage2 = stage2.enabled ? stage2.abilitiesOf(providerRuntime.activeModelId) : null;
    const abilities: ModelAbilities = activeStage2 ?? {
      vision: capabilities.usable('vision'),
      web: capabilities.usable('web_search')
        ? (capabilities.manifest?.capabilities.web_search.state === 'via' ? 'via' : 'ready')
        : 'unsupported',
    };

    const trayItems = tray.items;
    const trayBlind = !abilities.vision && trayItems.some((item) => item.kind === 'image');
    const visionHint = capabilities.hint('vision');
    const ocrEntry = capabilities.manifest?.capabilities.ocr;
    const ocrHint = capabilities.hint('ocr');
    const trayOcrIds = trayItems.filter((item) => isOcrItem(item)).map((item) => item.id).join(',');
    const trayHasOcr = trayOcrIds.length > 0;
    const ocrUsable = stage2.enabled ? true : capabilities.usable('ocr');
    const ocrVia = !stage2.enabled && ocrEntry?.state === 'via';
    const trayOcrBlocked = !stage2.enabled && trayHasOcr && !ocrUsable;
    const trayOcrUnconfirmed = !stage2.enabled && trayHasOcr && ocrUsable && ocrVia && !ocrCrossVendorConfirmed;

    useEffect(() => {
      setOcrCrossVendorConfirmed(false);
    }, [providerRuntime.activeProviderId, providerRuntime.activeModelId, activeConversationId, worldline, trayOcrIds]);

    useEffect(() => {
      if (!capabilitiesEnabled || !providerRuntime.activeProviderId || !trayBlind || stage2.enabled) return undefined;
      const missing = providerRuntime.availableModels
        .filter((row) => row.callable && row.id !== providerRuntime.activeModelId)
        .slice(0, 8)
        .map((row) => row.id)
        .filter((modelId) => !altCapabilityRequestedRef.current.has(`${providerRuntime.activeProviderId}\u0000${modelId}`));
      if (!missing.length) return undefined;
      const controller = new AbortController();
      for (const modelId of missing) {
        const key = `${providerRuntime.activeProviderId}\u0000${modelId}`;
        altCapabilityRequestedRef.current.add(key);
        void fetchCapabilities(providerRuntime.activeProviderId, modelId, controller.signal).then((manifest) => {
          if (controller.signal.aborted) {
            altCapabilityRequestedRef.current.delete(key);
            return;
          }
          if (manifest) setAltCapabilityCache((current) => ({ ...current, [key]: manifest }));
        });
      }
      return () => controller.abort();
    }, [capabilitiesEnabled, providerRuntime.activeProviderId, providerRuntime.activeModelId, providerRuntime.availableModels, trayBlind, stage2.enabled]);

    const uploadingCurrentScope = (uploadingByScope[draft.draftScopeKey] ?? 0) > 0;
    const trayHeld = trayBlind || trayOcrBlocked || trayOcrUnconfirmed || tray.reading || uploadingCurrentScope;
    const deletedScopesRef = useRef(new Set<string>());

    const replyRunningRef = useRef(replyRunning);
    replyRunningRef.current = replyRunning;
    const queuedTurnsLengthRef = useRef(queuedTurnsCount);
    queuedTurnsLengthRef.current = queuedTurnsCount;
    const relocatingRef = useRef(relocating);
    relocatingRef.current = relocating;
    const conversationBusyRef = useRef(conversationBusy);
    conversationBusyRef.current = conversationBusy;
    const defaultIdentityModeRef = useRef<IdentityMode>(normalizeIdentityMode(defaultIdentityMode));
    defaultIdentityModeRef.current = normalizeIdentityMode(defaultIdentityMode);
    const thinkingRef = useRef<string | null>(providerRuntime.thinkingValue ?? null);
    thinkingRef.current = providerRuntime.thinkingValue ?? null;

    const sendKeyPressRef = useRef<{ mode: 'send' | 'stop'; source: 'pointer' | 'mouse' | 'key' } | null>(null);
    const sendKeyDisabled = stopMode
      ? relocating
      : (submitBlocked || trayHeld || (!draft.inputText.trim() && !trayItems.length));

    useEffect(() => {
      if (sendKeyDisabled) sendKeyPressRef.current = null;
    }, [sendKeyDisabled]);

    const markMaterializing = useCallback((scope: string | null, target: string | null = null) => {
      draft.markMaterializing(scope, target);
      tray.markMaterializing(scope, target);
    }, [draft.markMaterializing, tray.markMaterializing]);

    useImperativeHandle(ref, () => ({
      fieldElement: () => draft.composerRef.current,
      preserveDraft: draft.preserveDraft,
      stashUnsent: draft.stashUnsent,
      markMaterializing,
      markDeleted: (deletedScope: string, wasActive: boolean) => {
        deletedScopesRef.current.add(deletedScope);
        tray.deleteScope(deletedScope);
        draft.voicePreviewsRef.current.delete(deletedScope);
        draft.markDeleted(deletedScope, wasActive);
      },
      requestFocusWindow: draft.requestFocusWindow,
      lockHandoff: draft.lockHandoff,
      clearAltCapabilities: () => { altCapabilityRequestedRef.current.clear(); },
    }), [
      draft.composerRef,
      draft.lockHandoff,
      draft.markDeleted,
      draft.preserveDraft,
      draft.requestFocusWindow,
      draft.stashUnsent,
      draft.voicePreviewsRef,
      markMaterializing,
      tray.deleteScope,
    ]);

    const mountedRef = useRef(true);
    useEffect(() => {
      mountedRef.current = true;
      return () => { mountedRef.current = false; };
    }, []);
    const runtimeKey = `${providerRuntime.activeProviderId}\u0000${providerRuntime.activeModelId}`;
    const thinkingKey = providerRuntime.thinkingValue ?? null;
    const identityKey = normalizeIdentityMode(defaultIdentityMode);
    const sendWatchesRef = useRef(new Set<SendWatch>());

    const currentRuntime = () => `${providerRuntime.activeProviderIdRef.current}\u0000${providerRuntime.activeModelIdRef.current}`;
    const currentThinking = () => {
      const scope = `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
      const confirmed = providerRuntime.confirmedRuntimeRef.current;
      if (confirmed?.scope === scope
        && confirmed.providerId === providerRuntime.activeProviderIdRef.current
        && confirmed.model === providerRuntime.activeModelIdRef.current) {
        return confirmed.reasoningEffort ?? null;
      }
      return thinkingRef.current;
    };

    const flagWatches = (reason: WatchLeaveReason) => {
      sendWatchesRef.current.forEach((watch) => {
        if (watch.left === null) watch.left = reason;
      });
    };

    useEffect(() => {
      const scope = `${worldline}:${activeConversationId ?? 'draft'}`;
      sendWatchesRef.current.forEach((watch) => {
        if (watch.left === 'scope') return;
        const away = watch.scope === null ? watch.worldline !== worldline : watch.scope !== scope;
        if (away) {
          watch.left = 'scope';
        } else if (watch.runtime !== runtimeKey) {
          if (watch.left === null) watch.left = 'runtime';
        } else if (watch.thinking !== thinkingKey) {
          if (watch.left === null) watch.left = 'thinking';
        } else if (watch.identity !== identityKey) {
          if (watch.left === null) watch.left = 'identity';
        }
      });
    }, [activeConversationId, worldline, runtimeKey, thinkingKey, identityKey]);

    const handleProviderChange = (providerId: string, nextModel?: string) => {
      if (
        providerId !== providerRuntime.activeProviderIdRef.current
        || (nextModel && nextModel !== providerRuntime.activeModelIdRef.current)
      ) {
        flagWatches('runtime');
      }
      providerRuntime.changeProvider(providerId, nextModel);
    };

    const handleModelChange = (modelId: string) => {
      if (modelId !== providerRuntime.activeModelIdRef.current) {
        flagWatches('runtime');
      }
      providerRuntime.changeModel(modelId);
    };

    const handleThinkingChange = (value: string) => {
      if (value !== currentThinking()) {
        flagWatches('thinking');
      }
      providerRuntime.changeThinking(value);
    };

    const handleSend = async (e: FormEvent) => {
      e.preventDefault();
      const attached = tray.items;
      if ((!draft.inputText.trim() && !attached.length) || draft.messageTooLong || submitBlocked || trayHeld) return;
      const watch: SendWatch = {
        worldline: latestWorldlineRef.current,
        scope: draft.draftScopeKey,
        runtime: currentRuntime(),
        thinking: currentThinking(),
        identity: defaultIdentityModeRef.current,
        left: null,
      };
      sendWatchesRef.current.add(watch);
      try {
        await sendPressed(attached, watch);
      } finally {
        sendWatchesRef.current.delete(watch);
      }
    };

    const sendPressed = async (attached: TrayItem[], watch: SendWatch) => {
      const typed = draft.inputText;
      const pressedScope = draft.draftScopeKey;
      const pressedRuntime = watch.runtime;
      const pressedThinking = watch.thinking;
      const pressedIdentity = watch.identity;
      const voicePreviewId = draft.voicePreviewsRef.current.get(pressedScope) ?? null;
      let targetConversationId = activeConversationId;
      let pinnedEpoch = conversationEpochRef.current;
      const targetWorldline = latestWorldlineRef.current;
      const targetScope = () => `${targetWorldline}:${targetConversationId ?? 'draft'}`;
      const scopeNow = () => `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
      const stillThere = () => mountedRef.current
        && watch.left === null
        && latestWorldlineRef.current === targetWorldline
        && activeConversationIdRef.current === targetConversationId
        && conversationEpochRef.current === pinnedEpoch
        && currentRuntime() === pressedRuntime
        && currentThinking() === pressedThinking
        && defaultIdentityModeRef.current === pressedIdentity;
      const deleteMatchingPreview = (key: string) => {
        if (voicePreviewId && draft.voicePreviewsRef.current.get(key) === voicePreviewId) {
          draft.voicePreviewsRef.current.delete(key);
        }
      };
      const giveBack = (reason?: WatchLeaveReason) => {
        if (!mountedRef.current) return;
        const scope = targetScope();
        const previews = draft.voicePreviewsRef.current;
        if (deletedScopesRef.current.has(scope)) {
          deleteMatchingPreview(scope);
          deleteMatchingPreview(pressedScope);
          pushMessageNotice({ text: '原来的会话已经删除，那条没有发出去。', kind: 'error' });
          return;
        }
        const effectiveReason = reason ?? watch.left ?? (
          scope !== scopeNow() || conversationEpochRef.current !== pinnedEpoch
            ? 'scope'
            : currentRuntime() !== pressedRuntime
              ? 'runtime'
              : currentThinking() !== pressedThinking
                ? 'thinking'
                : defaultIdentityModeRef.current !== pressedIdentity
                  ? 'identity'
                  : null
        );
        if (scope !== scopeNow()) {
          if (voicePreviewId) {
            if (pressedScope !== scope) deleteMatchingPreview(pressedScope);
            if (!previews.has(scope)) previews.set(scope, voicePreviewId);
          }
          const text = typed.trim();
          if (text && !(draft.draftsByScopeRef.current.get(scope) ?? '').includes(text)) {
            draft.stashUnsent(scope, text);
          }
          pushMessageNotice({
            text: attached.length
              ? '发送途中离开了原来的会话，那条没有发出去，原文和附件都还留在那里。'
              : '发送途中离开了原来的会话，那条没有发出去，原文还留在那里。',
            kind: 'error',
          });
          return;
        }
        const leavingNow = conversationEpochRef.current !== pinnedEpoch || conversationBusyRef.current;
        if (effectiveReason === 'scope') {
          const text = leavingNow
            ? (attached.length
              ? '发送途中离开了原来的会话，那条没有发出去，原文和附件都还留在那里。'
              : '发送途中离开了原来的会话，那条没有发出去，原文还留在那里。')
            : '发送途中离开过这个会话，那条没有发出去，要发请再按一次发送。';
          pushMessageNotice({ text, kind: 'error' });
          return;
        }
        const reasonLead: Record<Exclude<WatchLeaveReason, 'scope'>, string> = {
          runtime: '发送途中换了模型，',
          thinking: '发送途中改了思考档，',
          identity: '发送途中改了身份，',
        };
        const lead = effectiveReason ? reasonLead[effectiveReason] : '';
        const tail = attached.length ? '这条没有发出去，原文和附件还在输入框里。' : '这条没有发出去，原文还在输入框里。';
        pushMessageNotice({ text: `${lead}${tail}`, kind: 'error' });
      };

      if (!targetConversationId && (pressedIdentity === 'self' || attached.length > 0)) {
        markMaterializing(pressedScope);
        watch.scope = null;
        const created = await createConversation(pressedIdentity, {
          deferPlaybackStop: true,
          onCreated: (conversationId) => {
            const createdScope = `${targetWorldline}:${conversationId}`;
            markMaterializing(pressedScope, createdScope);
          },
        });
        const entered = created.status === 'created' && await created.entered
          && created.requestEpoch === conversationEpochRef.current;
        if (!entered) {
          markMaterializing(null);
          const leftDuringCreate = watch.left !== null
            || pressedScope !== scopeNow()
            || (created.status === 'created' && created.requestEpoch !== conversationEpochRef.current);
          if (leftDuringCreate) giveBack(watch.left ?? 'scope');
          return;
        }
        targetConversationId = created.conversation.id;
        pinnedEpoch = created.requestEpoch;
        const createdScope = targetScope();
        tray.commitMaterialize(pressedScope, createdScope);
        watch.scope = createdScope;
        if (watch.left === null && scopeNow() !== watch.scope) watch.left = 'scope';
        if (!stillThere()) {
          giveBack();
          return;
        }
        if (replyRunningRef.current || queuedTurnsLengthRef.current > 0 || relocatingRef.current) return;
      }

      let going: SentAttachment[] = attached.map(toSentAttachment);
      const attachmentIds: string[] = [];
      if (attached.length > 0 && targetConversationId) {
        const uploadScope = targetScope();
        const latestInScope = new Map(tray.itemsIn(uploadScope).map((row) => [row.id, row]));
        const itemsToSend = attached.map((item) => latestInScope.get(item.id) ?? item);
        const needsUpload = itemsToSend.some((item) => !item.attachmentId);
        if (needsUpload) beginScopeUpload(uploadScope);
        let failedItem: TrayItem | null = null;
        try {
          const resolved: SentAttachment[] = [];
          for (const item of itemsToSend) {
            failedItem = item;
            if (item.attachmentId) {
              attachmentIds.push(item.attachmentId);
              resolved.push(toSentAttachment(item));
            } else {
              const uploaded = await uploadTrayItem(item, targetConversationId, targetWorldline);
              const keptOnTray = tray.markUploaded(uploadScope, item.id, uploaded);
              if (!keptOnTray && !deletedScopesRef.current.has(uploadScope)) {
                void deleteAttachment({
                  conversationId: targetConversationId,
                  attachmentId: uploaded.id,
                  sessionId,
                  worldline: targetWorldline,
                });
              }
              attachmentIds.push(uploaded.id);
              resolved.push({ ...uploaded });
              if (!stillThere()) break;
            }
          }
          going = resolved;
        } catch (err) {
          console.warn('Attachment upload before send failed:', err);
          if (failedItem && mountedRef.current) {
            const message = err instanceof Error && err.message ? err.message : '附件上传失败，请重试。';
            if (err instanceof AttachmentUploadError && isRejectedAttachmentErrorCode(err.code)) {
              tray.failItem(uploadScope, failedItem.id, message);
            } else {
              tray.setError(uploadScope, `${failedItem.name}：${message}`);
            }
          }
          if (!stillThere()) giveBack();
          return;
        } finally {
          if (needsUpload) endScopeUpload(uploadScope);
        }
        if (!stillThere()) {
          giveBack();
          return;
        }
      }

      const trimmedInput = typed.trim();
      const textToSend = stage2.enabled && !trimmedInput && attachmentIds.length === 0
        ? attachmentsLine(attached)
        : trimmedInput;
      if (!textToSend && attachmentIds.length === 0) return;
      if (canSendChat && !(attachmentIds.length ? canSendChat(textToSend, attachmentIds) : canSendChat(textToSend))) {
        giveBack(conversationBusyRef.current ? 'scope' : undefined);
        return;
      }
      if (isPlaying) {
        stopPlayerOnly();
        stopVoice();
      }
      playSendSfx();
      const composer = draft.composerRef.current;
      if (composer && !reducedMotion) {
        const box = composer.getBoundingClientRect();
        const cs = window.getComputedStyle(composer);
        onSendOrigin({
          x: box.left + (parseFloat(cs.paddingLeft) || 0),
          y: box.top + (parseFloat(cs.paddingTop) || 0) - composer.scrollTop,
        });
      }
      const canLook = stage2.pool ? true : searchConfigured;
      if (stage2.enabled && !(await stage2.compose({ attachments: going, web: canLook && abilities.web !== 'unsupported' }))) {
        if (!stillThere()) giveBack();
        return;
      }
      if (!stillThere()) {
        giveBack();
        return;
      }
      const sendScope = targetScope();
      const sentIds = new Set(attached.map((item) => item.id));
      const itemsToRestore = tray.itemsIn(sendScope).filter((item) => sentIds.has(item.id));
      let restored = false;
      const restoreRejectedSend = () => {
        if (restored || !mountedRef.current || deletedScopesRef.current.has(sendScope)) return;
        restored = true;
        onSentNow(null);
        if (voicePreviewId && !draft.voicePreviewsRef.current.has(sendScope)) {
          draft.voicePreviewsRef.current.set(sendScope, voicePreviewId);
        }
        if (typed.trim()) {
          draft.stashUnsent(sendScope, typed);
        }
        if (itemsToRestore.length) {
          tray.restoreScope(sendScope, itemsToRestore);
        }
      };
      const sendOptions = {
        ...(attachmentIds.length ? { attachmentIds, attachments: going } : {}),
        ...(voicePreviewId ? { voicePreviewId } : {}),
      };
      const sent = Object.keys(sendOptions).length
        ? sendChat(textToSend, undefined, restoreRejectedSend, sendOptions)
        : sendChat(textToSend, undefined, restoreRejectedSend);
      if (!sent) {
        giveBack(conversationBusyRef.current ? 'scope' : undefined);
        return;
      }
      if (restored) return;
      deleteMatchingPreview(pressedScope);
      deleteMatchingPreview(sendScope);
      if (going.length) {
        onSentNow({ content: textToSend, extras: { attachments: going, web: false, sheets: [] } });
        keepPreviews(tray.releaseScope(sendScope, sentIds));
      } else if (stage2.enabled) {
        onSentNow(null);
        keepPreviews(tray.releaseScope(sendScope, sentIds));
      }
      draft.clearScope(sendScope);
      onScrollToLatest();
      draft.setInputText((current) => {
        if (current === typed) return '';
        return current.startsWith(typed) ? current.slice(typed.length).trimStart() : current;
      });
      draft.lockHandoff();
      if (document.activeElement instanceof HTMLElement && document.activeElement !== draft.composerRef.current) {
        document.activeElement.blur();
      }
      draft.composerRef.current?.focus({ preventScroll: true });
    };

    const visionModel = providerRuntime.availableModels.find(
      (row) => row.callable && row.id !== providerRuntime.activeModelId && capabilitiesOf(row.id).vision,
    ) ?? null;

    const composerPreview: ComposerPreview = {
      tray,
      abilities,
      modelName: providerRuntime.availableModels.find((row) => row.id === providerRuntime.activeModelId)?.display_name ?? providerRuntime.activeModelId,
      visionModel: visionModel ? { id: visionModel.id, name: visionModel.display_name } : null,
      visionHint: stage2.enabled ? undefined : visionHint,
      ocr: stage2.enabled ? undefined : {
        usable: ocrUsable,
        via: ocrVia,
        reasonText: ocrHint.text,
        sendsTo: ocrHint.sendsTo,
        providerName: providerRuntime.activeProvider?.display_name || providerRuntime.activeProviderId,
        confirmed: ocrCrossVendorConfirmed,
        onConfirmChange: setOcrCrossVendorConfirmed,
      },
      onOpenConnections,
      onSwitchModel: handleModelChange,
      onRestorePaste: (text) => {
        draft.setInputText((current) => (current.trim() ? `${current.replace(/\s+$/, '')}\n${text}` : text));
        draft.composerRef.current?.focus({ preventScroll: true });
      },
      dropOff: overlayBlocked,
    };

    const voiceScope: VoiceScope = {
      sessionId,
      worldline,
      draftKey: draft.draftScopeKey,
      onText: (text, previewId, spokenIn) => {
        if (previewId) draft.voicePreviewsRef.current.set(spokenIn, previewId);
        if (spokenIn !== draft.draftScopeKey) {
          draft.draftsByScopeRef.current.set(spokenIn, joinSpoken(draft.draftsByScopeRef.current.get(spokenIn) ?? '', text));
          return;
        }
        draft.setInputText((current) => joinSpoken(current, text));
        draft.composerRef.current?.focus({ preventScroll: true });
      },
      beforeListen: () => {
        if (stopMode) onCancelTurn();
        else if (hasActiveOrPendingPlayback()) onStopVoice();
      },
      capability: capabilities.hint('voice_input'),
    };

    return (
      <Composer
        worldline={worldline}
        onSubmit={handleSend}
        preview={composerPreview}
        voiceScope={voiceScope}
        abilities={<CapabilityMarks capabilities={capabilities} onOpen={onOpenConnections} />}
        field={(
          <TextFieldMenu fieldRef={draft.composerRef}>
            <textarea
              id="ws2-composer-input"
              ref={draft.composerRef}
              rows={2}
              value={draft.inputText}
              onChange={(e) => {
                if (!stopMode) draft.windRef.current += 1;
                draft.setInputText(e.target.value);
                hearKeystroke();
              }}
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
                  onCancelTurn();
                } else {
                  e.currentTarget.form?.requestSubmit();
                }
              }}
            >
              <SendKey
                worldline={worldline}
                wound={draft.windRef.current}
                length={[...draft.inputText].length}
                mode={stopMode ? 'stop' : 'send'}
              />
            </button>
          </Tip>
        )}
        model={(compact) => (
          <div className="ws2-model">
            <ProviderControls
              providers={providerRuntime.selectableProviders}
              activeProviderId={providerRuntime.activeProviderId}
              activeModelId={providerRuntime.activeModelId}
              models={providerRuntime.shelvedModels}
              disabled={conversationBusy || relocating}
              lockProvider={replyRunning}
              onManageConnections={onOpenConnections}
              loadingModels={providerRuntime.modelsLoading}
              providersFailed={providerRuntime.providerListFailed}
              providersLoaded={providerRuntime.providerListLoaded}
              onRetryProviders={() => { void providerRuntime.loadProviders().catch(() => undefined); }}
              discoveryStatus={providerRuntime.modelsDiscoveryStatus}
              thinkingValue={providerRuntime.thinkingValue}
              thinkingConfirmed={Boolean(providerRuntime.liveRuntime)}
              lastEnabledThinking={providerRuntime.lastEnabledThinking}
              alert={providerRuntime.modelAlert}
              onProviderChange={handleProviderChange}
              onModelChange={handleModelChange}
              onThinkingChange={handleThinkingChange}
              onRefreshModels={() => { void providerRuntime.loadProviderModels(providerRuntime.activeProviderId, true); }}
              onConfigureCredential={onConfigureCredential}
              abilitiesOf={stage2.enabled ? stage2.abilitiesOf : undefined}
              compact={compact}
            />
          </div>
        )}
      />
    );
  },
);
