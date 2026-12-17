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
  type AttachmentRecord,
  deleteAttachment,
  fetchCapabilities,
  isOcrItem,
  resolveUploadMime,
  uploadAttachment,
} from './attachmentApi';
import { Composer, type ComposerPreview } from './Composer';
import { keepPreviews } from './sentPreviews';
import { attachmentsLine, uploadedItem, useComposerTray, type TrayItem } from './tray';
import { useDraftStore } from './useDraftStore';
import { joinSpoken } from './voice';
import type { VoiceScope } from './VoiceCapture';

interface SendWatch {
  worldline: string;
  scope: string | null;
  runtime: string;
  left: 'scope' | 'runtime' | null;
}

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

    const trayTransport = useMemo(() => (
      activeConversationId
        ? {
          upload: (item: TrayItem) => uploadTrayItem(item, activeConversationId, worldline),
          discard: (attachmentId: string) => deleteAttachment({
            conversationId: activeConversationId,
            attachmentId,
            sessionId,
            worldline,
          }),
        }
        : undefined
    ), [activeConversationId, sessionId, uploadTrayItem, worldline]);

    const tray = useComposerTray(trayTransport);
    const [uploadingDraftAttachments, setUploadingDraftAttachments] = useState(false);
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

    const trayHeld = trayBlind || trayOcrBlocked || trayOcrUnconfirmed || tray.reading || uploadingDraftAttachments;
    const { clear: clearTray, release: releaseTray, restore: restoreTray } = tray;
    const trayItemsRef = useRef(trayItems);
    trayItemsRef.current = trayItems;
    const sendsInFlightRef = useRef(0);
    const trayCarryToRef = useRef<string | null>(null);
    const trayByScopeRef = useRef(new Map<string, TrayItem[]>());
    const deletedScopesRef = useRef(new Set<string>());
    const trayScopeRef = useRef(draft.draftScopeKey);
    useEffect(() => {
      const scope = `${worldline}:${activeConversationId ?? 'draft'}`;
      const previous = trayScopeRef.current;
      trayScopeRef.current = scope;
      if (previous === scope) return;
      if (trayCarryToRef.current === scope) {
        trayCarryToRef.current = null;
        return;
      }
      if (sendsInFlightRef.current > 0) {
        if (trayItemsRef.current.length && !deletedScopesRef.current.has(previous)) {
          trayByScopeRef.current.set(previous, trayItemsRef.current);
        }
        releaseTray();
      } else {
        clearTray();
      }
      const kept = trayByScopeRef.current.get(scope);
      if (kept) {
        trayByScopeRef.current.delete(scope);
        restoreTray(kept);
      }
    }, [activeConversationId, worldline, clearTray, releaseTray, restoreTray]);

    const replyRunningRef = useRef(replyRunning);
    replyRunningRef.current = replyRunning;
    const queuedTurnsLengthRef = useRef(queuedTurnsCount);
    queuedTurnsLengthRef.current = queuedTurnsCount;
    const relocatingRef = useRef(relocating);
    relocatingRef.current = relocating;

    const sendKeyPressRef = useRef<{ mode: 'send' | 'stop'; source: 'pointer' | 'mouse' | 'key' } | null>(null);
    const sendKeyDisabled = stopMode
      ? relocating
      : (submitBlocked || trayHeld || (!draft.inputText.trim() && !trayItems.length));

    useEffect(() => {
      if (sendKeyDisabled) sendKeyPressRef.current = null;
    }, [sendKeyDisabled]);

    useImperativeHandle(ref, () => ({
      fieldElement: () => draft.composerRef.current,
      preserveDraft: draft.preserveDraft,
      stashUnsent: draft.stashUnsent,
      markMaterializing: draft.markMaterializing,
      markDeleted: (deletedScope: string, wasActive: boolean) => {
        deletedScopesRef.current.add(deletedScope);
        trayByScopeRef.current.delete(deletedScope);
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
      draft.markMaterializing,
      draft.preserveDraft,
      draft.requestFocusWindow,
      draft.stashUnsent,
    ]);

    const mountedRef = useRef(true);
    useEffect(() => {
      mountedRef.current = true;
      return () => { mountedRef.current = false; };
    }, []);
    const runtimeKey = `${providerRuntime.activeProviderId}\u0000${providerRuntime.activeModelId}`;
    const runtimeRef = useRef(runtimeKey);
    runtimeRef.current = runtimeKey;
    const sendWatchesRef = useRef(new Set<SendWatch>());
    useEffect(() => {
      const scope = `${worldline}:${activeConversationId ?? 'draft'}`;
      sendWatchesRef.current.forEach((watch) => {
        if (watch.left === 'scope') return;
        const away = watch.scope === null ? watch.worldline !== worldline : watch.scope !== scope;
        if (away) watch.left = 'scope';
        else if (watch.runtime !== runtimeKey) watch.left = 'runtime';
      });
    }, [activeConversationId, worldline, runtimeKey]);

    const handleSend = async (e: FormEvent) => {
      e.preventDefault();
      const attached = tray.items;
      if ((!draft.inputText.trim() && !attached.length) || draft.messageTooLong || submitBlocked || trayHeld) return;
      const watch: SendWatch = {
        worldline: latestWorldlineRef.current,
        scope: draft.draftScopeKey,
        runtime: runtimeRef.current,
        left: null,
      };
      sendsInFlightRef.current += 1;
      sendWatchesRef.current.add(watch);
      try {
        await sendPressed(attached, watch);
      } finally {
        sendWatchesRef.current.delete(watch);
        sendsInFlightRef.current -= 1;
      }
    };

    const sendPressed = async (attached: TrayItem[], watch: SendWatch) => {
      const typed = draft.inputText;
      const pressedScope = draft.draftScopeKey;
      const pressedRuntime = watch.runtime;
      const voicePreviewId = draft.voicePreviewsRef.current.get(pressedScope) ?? null;
      let targetConversationId = activeConversationId;
      const targetWorldline = latestWorldlineRef.current;
      const uploads = new Map<string, AttachmentRecord>();
      const targetScope = () => `${targetWorldline}:${targetConversationId ?? 'draft'}`;
      const scopeNow = () => `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
      const stillThere = () => mountedRef.current
        && watch.left === null
        && latestWorldlineRef.current === targetWorldline
        && activeConversationIdRef.current === targetConversationId
        && runtimeRef.current === pressedRuntime;
      const giveBack = () => {
        if (!mountedRef.current) return;
        const scope = targetScope();
        const withUploads = (items: TrayItem[]) => items.map((item) => {
          const record = uploads.get(item.id);
          return record ? uploadedItem(item, record) : item;
        });
        const previews = draft.voicePreviewsRef.current;
        if (scope === scopeNow()) {
          if (uploads.size) restoreTray(withUploads(trayItemsRef.current));
          let text = '发送途中离开过这个会话，那条没有发出去，要发请再按一次发送。';
          if (watch.left !== 'scope') {
            text = attached.length
              ? '发送途中换了模型，这条没有发出去，原文和附件还在输入框里。'
              : '发送途中换了模型，这条没有发出去，原文还在输入框里。';
          }
          pushMessageNotice({ text, kind: 'error' });
          return;
        }
        if (deletedScopesRef.current.has(scope)) {
          previews.delete(scope);
          previews.delete(pressedScope);
          pushMessageNotice({ text: '原来的会话已经删除，那条没有发出去。', kind: 'error' });
          return;
        }
        if (voicePreviewId) {
          previews.delete(pressedScope);
          previews.set(scope, voicePreviewId);
        }
        const text = typed.trim();
        if (text && !(draft.draftsByScopeRef.current.get(scope) ?? '').includes(text)) draft.stashUnsent(scope, text);
        if (attached.length) trayByScopeRef.current.set(scope, withUploads(trayByScopeRef.current.get(scope) ?? attached));
        pushMessageNotice({
          text: attached.length
            ? '发送途中离开了原来的会话，那条没有发出去，原文和附件都还留在那里。'
            : '发送途中离开了原来的会话，那条没有发出去，原文还留在那里。',
          kind: 'error',
        });
      };

      if (!targetConversationId && (normalizeIdentityMode(defaultIdentityMode) === 'self' || attached.length > 0)) {
        const mode = normalizeIdentityMode(defaultIdentityMode);
        draft.markMaterializing(pressedScope);
        watch.scope = null;
        const created = await createConversation(mode, {
          deferPlaybackStop: true,
          onCreated: (conversationId) => {
            const createdScope = `${targetWorldline}:${conversationId}`;
            draft.markMaterializing(pressedScope, createdScope);
            if (attached.length > 0) trayCarryToRef.current = createdScope;
          },
        });
        const entered = created.status === 'created' && await created.entered
          && created.requestEpoch === conversationEpochRef.current;
        if (!entered) {
          trayCarryToRef.current = null;
          draft.markMaterializing(null);
          if (pressedScope !== scopeNow()) giveBack();
          return;
        }
        targetConversationId = created.conversation.id;
        watch.scope = targetScope();
        if (watch.left === null && scopeNow() !== watch.scope) watch.left = 'scope';
        if (!stillThere()) {
          giveBack();
          return;
        }
        if (replyRunningRef.current || queuedTurnsLengthRef.current > 0 || relocatingRef.current) return;
      }

      let going: SentAttachment[] = tray.forSend();
      const attachmentIds: string[] = [];
      if (attached.length > 0 && targetConversationId) {
        const needsUpload = attached.some((item) => !item.attachmentId);
        if (needsUpload) setUploadingDraftAttachments(true);
        try {
          const resolved: SentAttachment[] = [];
          for (const item of attached) {
            if (item.attachmentId) {
              attachmentIds.push(item.attachmentId);
              resolved.push({
                id: item.attachmentId,
                kind: item.kind,
                name: item.name,
                ...(item.mime ? { mime: item.mime } : {}),
                size: item.size,
                ...(item.pages !== undefined ? { pages: item.pages } : {}),
                ...(item.chars !== undefined ? { chars: item.chars } : {}),
                ...(item.thumbnail !== undefined ? { thumbnail: item.thumbnail } : {}),
                ...(item.available !== undefined ? { available: item.available } : {}),
              });
            } else {
              const uploaded = await uploadTrayItem(item, targetConversationId, targetWorldline);
              uploads.set(item.id, uploaded);
              attachmentIds.push(uploaded.id);
              resolved.push({ ...uploaded });
            }
          }
          going = resolved;
        } catch (err) {
          console.warn('Attachment upload before send failed:', err);
          if (!stillThere()) giveBack();
          return;
        } finally {
          if (needsUpload) setUploadingDraftAttachments(false);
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
      if (canSendChat && !(attachmentIds.length ? canSendChat(textToSend, attachmentIds) : canSendChat(textToSend))) return;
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
      if (stage2.enabled && !(await stage2.compose({ attachments: going, web: canLook && abilities.web !== 'unsupported' }))) return;
      if (!stillThere()) {
        giveBack();
        return;
      }
      const sendOptions = {
        ...(attachmentIds.length ? { attachmentIds, attachments: going } : {}),
        ...(voicePreviewId ? { voicePreviewId } : {}),
      };
      const sent = Object.keys(sendOptions).length
        ? sendChat(textToSend, undefined, undefined, sendOptions)
        : sendChat(textToSend);
      if (!sent) return;
      draft.voicePreviewsRef.current.delete(pressedScope);
      draft.voicePreviewsRef.current.delete(targetScope());
      if (going.length) {
        onSentNow({ content: textToSend, extras: { attachments: going, web: false, sheets: [] } });
        keepPreviews(tray.release());
      } else if (stage2.enabled) {
        onSentNow(null);
        keepPreviews(tray.release());
      }
      draft.clearScope(targetScope());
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
      onSwitchModel: providerRuntime.changeModel,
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
              onProviderChange={providerRuntime.changeProvider}
              onModelChange={providerRuntime.changeModel}
              onThinkingChange={providerRuntime.changeThinking}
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
