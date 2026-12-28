import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type MutableRefObject,
} from 'react';
import { ProviderControls } from '../../components/ProviderControls';
import { normalizeIdentityMode, type IdentityMode } from '../../components/SettingsModal';
import type { UseAmadeusWSReturn } from '../../hooks/useAmadeusWS';
import { useCapabilities } from '../capabilities';
import { INVITE } from '../invite';
import { TextFieldMenu } from '../menus';
import { SendKey } from '../SendKey';
import type { TurnExtras } from '../stage2/types';
import { Tip } from '../Tip';
import type { ConversationCreateResult, ConversationEntryOptions } from '../useConversationManager';
import type { ProviderRuntimeController } from '../useProviderRuntime';
import { hearKeystroke } from '../voiceEnvelope';
import {
  AttachmentUploadError,
  type AttachmentRecord,
  deleteAttachment,
  isRejectedAttachmentErrorCode,
  resolveUploadMime,
  uploadAttachment,
} from './attachmentApi';
import type { TruncateTarget } from '../MessageMenu';
import type { LineEdit } from '../useMessageTruncate';
import { Composer, type ComposerPreview } from './Composer';
import { FallingChalk } from './FallingChalk';
import { RestingButterfly } from './RestingButterfly';
import { Speaker, type SpeakerProps } from './Speaker';
import { keepPreviews } from './sentPreviews';
import { needsEyes, sentItem, toSentAttachment, uploadedItem, useComposerTray, type TrayItem } from './tray';
import { editScopeOf, useDraftStore } from './useDraftStore';
import { joinSpoken } from './voice';
import type { VoiceScope } from './VoiceCapture';

/** A line taken off the composer, on its way out. */
interface Outgoing {
  worldline: 'steins_gate' | 'beta';
  /** Where it was written, and where it goes back if it cannot go out. */
  scope: string;
  typed: string;
  items: TrayItem[];
  voicePreviewId: string | null;
  /** The line as its conversation shows it while its files are on the way. */
  lineId?: string;
}

const parseScope = (scope: string): { worldline: string; conversationId: string | null } => {
  const sep = scope.indexOf(':');
  const worldline = scope.slice(0, sep);
  const [id] = scope.slice(sep + 1).split('#');
  return { worldline, conversationId: id === 'draft' ? null : id };
};

const idsOf = (items: readonly TrayItem[]) => items.flatMap((item) => (item.attachmentId ? [item.attachmentId] : []));

export interface WorkstationComposerHandle {
  fieldElement: () => HTMLTextAreaElement | null;
  /** A conversation was picked in the list: from now on what is written is its own. `take`: the keys go to the field too. */
  turnTo: (conversationId: string, take: boolean) => void;
  /** It is open, or could not be opened. */
  turned: (conversationId: string) => void;
  openEdit: (page: string, target: TruncateTarget) => void;
  closeEdit: (page: string, messageId: number, sent: boolean) => void;
  /** Puts a line that could not go out back on its conversation's page. */
  restoreDraft: (page: string, text: string, items: readonly TrayItem[], notice: string) => void;
  /** The model in use can read all of these. */
  canRead: (attachments: readonly AttachmentRecord[]) => boolean;
  stashUnsent: (scope: string, content: string) => void;
  markMaterializing: (scope: string | null, target?: string | null) => void;
  /** What is half written here goes along to the blank page, unless a line waits there already. */
  takeToBlankPage: () => void;
  markDeleted: (deletedScope: string, wasActive: boolean) => void;
  requestFocusWindow: (ms: number) => void;
  lockHandoff: () => void;
}

export interface WorkstationComposerProps {
  worldline: 'steins_gate' | 'beta';
  sessionId: string;
  capabilitiesEnabled: boolean;
  entering: boolean;
  reducedMotion: boolean;
  /** Nothing is said yet and she can be spoken to: the page asks what about, in chalk or by β's butterfly. */
  waiting: boolean;
  relocating: boolean;
  overlayBlocked: boolean;
  activeConversationId: string | null;
  activeConversationIdRef: MutableRefObject<string | null>;
  latestWorldlineRef: MutableRefObject<'steins_gate' | 'beta'>;
  conversationBusy: boolean;
  defaultIdentityMode: IdentityMode;
  /** Who the first line will be from; null once there is one. */
  speaker: SpeakerProps | null;
  /** The microphone is open, or not any more. */
  onHearing: (on: boolean) => void;
  providerRuntime: ProviderRuntimeController;
  /** Some search service would take a look-up now. */
  searchReady: boolean;
  typingBlocked: boolean;
  submitBlocked: boolean;
  replyRunning: boolean;
  stopMode: boolean;
  isPlaying: boolean;
  hasActiveOrPendingPlayback: () => boolean;
  finishSentence: () => void;
  playSendSfx: () => void;
  canSendChat?: UseAmadeusWSReturn['canSendChat'];
  sendChat: UseAmadeusWSReturn['sendChat'];
  showLine: UseAmadeusWSReturn['showLine'];
  hideLine: UseAmadeusWSReturn['hideLine'];
  sendElsewhere: UseAmadeusWSReturn['sendElsewhere'];
  /** The sent line on the composer to be changed. */
  editing: TruncateTarget | null;
  editBusy: boolean;
  onSubmitEdit: (edit: LineEdit) => void;
  onCancelEdit: () => void;
  createConversation: (mode: IdentityMode, options?: ConversationEntryOptions) => Promise<ConversationCreateResult>;
  onBlankPageActivity?: () => void;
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
      waiting,
      relocating,
      overlayBlocked,
      activeConversationId,
      activeConversationIdRef,
      latestWorldlineRef,
      conversationBusy,
      defaultIdentityMode,
      speaker,
      onHearing,
      providerRuntime,
      searchReady,
      typingBlocked,
      submitBlocked,
      replyRunning,
      stopMode,
      isPlaying,
      hasActiveOrPendingPlayback,
      finishSentence,
      playSendSfx,
      canSendChat,
      sendChat,
      showLine,
      hideLine,
      sendElsewhere,
      editing: editingLine,
      editBusy,
      onSubmitEdit,
      onCancelEdit,
      createConversation,
      onBlankPageActivity,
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
    // Opening a conversation takes a moment; its page is on the composer from the click, and only sending waits.
    const [opening, setOpening] = useState<string | null>(null);
    const takeKeysRef = useRef(false);
    const editing = opening ? null : editingLine;
    const fieldLocked = opening ? relocating : typingBlocked;
    const draft = useDraftStore({
      worldline,
      activeConversationId: opening ?? activeConversationId,
      editingId: editing?.message.dbId ?? null,
      entering,
      typingBlocked: fieldLocked,
      onTooLongChange,
    });

    useLayoutEffect(() => {
      if (!opening || !takeKeysRef.current) return;
      takeKeysRef.current = false;
      draft.composerRef.current?.focus({ preventScroll: true });
    }, [opening, draft.composerRef]);

    useEffect(() => {
      onTooLongChange(draft.messageTooLong);
    }, [draft.messageTooLong, onTooLongChange]);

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

    const capabilities = useCapabilities(
      capabilitiesEnabled ? providerRuntime.activeProviderId : null,
      providerRuntime.activeModelId,
    );
    const seesImages = capabilities.usable('vision');

    const trayItems = tray.items;
    const trayBlind = !seesImages && trayItems.some(needsEyes);
    const visionHint = capabilities.hint('vision');

    useEffect(() => {
      if (!activeConversationId && !opening && (draft.inputText.length > 0 || trayItems.length > 0)) {
        onBlankPageActivity?.();
      }
    }, [activeConversationId, opening, draft.inputText, trayItems.length, onBlankPageActivity]);

    const uploadingCurrentScope = (uploadingByScope[draft.draftScopeKey] ?? 0) > 0;
    const trayHeld = trayBlind || tray.reading || uploadingCurrentScope || editBusy;
    const deletedScopesRef = useRef(new Set<string>());

    const defaultIdentityModeRef = useRef<IdentityMode>(normalizeIdentityMode(defaultIdentityMode));
    defaultIdentityModeRef.current = normalizeIdentityMode(defaultIdentityMode);
    const sendKeyRef = useRef<HTMLButtonElement>(null);
    const sendKeyPressRef = useRef<{ mode: 'send' | 'stop'; source: 'pointer' | 'mouse' | 'key' } | null>(null);
    // A changed line is always taken, so that it can be told what it is waiting for.
    const held = opening !== null || (editing ? typingBlocked : submitBlocked);
    // With something written the key sends it, also into her reply; Esc stops her either way.
    const stopKey = stopMode && (held || (!draft.inputText.trim() && !trayItems.length));
    const sendKeyDisabled = stopKey
      ? relocating
      : (held || trayHeld || (!draft.inputText.trim() && !trayItems.length));

    useEffect(() => {
      if (sendKeyDisabled) sendKeyPressRef.current = null;
    }, [sendKeyDisabled]);

    const markMaterializing = useCallback((scope: string | null, target: string | null = null) => {
      draft.markMaterializing(scope, target);
      tray.markMaterializing(scope, target);
    }, [draft.markMaterializing, tray.markMaterializing]);

    useImperativeHandle(ref, () => ({
      fieldElement: () => draft.composerRef.current,
      turnTo: (conversationId, take) => { takeKeysRef.current = take; setOpening(conversationId); },
      turned: (conversationId) => setOpening((current) => (current === conversationId ? null : current)),
      openEdit: (page, target) => {
        const { dbId, content, attachments = [] } = target.message;
        if (!dbId) return;
        const scope = editScopeOf(page, dbId);
        draft.draftsByScopeRef.current.set(scope, content);
        tray.replaceScope(scope, attachments.filter((item) => item.id && item.available !== false).map(sentItem));
        window.setTimeout(() => {
          const field = draft.composerRef.current;
          field?.focus({ preventScroll: true });
          field?.setSelectionRange(field.value.length, field.value.length);
        }, 0);
      },
      closeEdit: (page, messageId, sent) => {
        const scope = editScopeOf(page, messageId);
        if (sent) keepPreviews(tray.releaseScope(scope));
        else tray.replaceScope(scope, []);
        draft.voicePreviewsRef.current.delete(scope);
        draft.markDeleted(scope, scope === draft.draftScopeKey);
      },
      restoreDraft: (page, text, items, notice) => {
        if (deletedScopesRef.current.has(page)) return;
        draft.stashUnsent(page, text);
        tray.restoreScope(page, items);
        pushMessageNotice({ text: notice, kind: 'error' });
      },
      canRead: (attachments) => seesImages || !attachments.some(needsEyes),
      stashUnsent: draft.stashUnsent,
      markMaterializing,
      takeToBlankPage: () => {
        const blank = `${latestWorldlineRef.current}:draft`;
        if (draft.draftsByScopeRef.current.get(blank)?.trim()) return;
        if (draft.inputText.trim() || tray.items.length) markMaterializing(draft.draftScopeKey, blank);
      },
      markDeleted: (deletedScope: string, wasActive: boolean) => {
        deletedScopesRef.current.add(deletedScope);
        tray.deleteScope(deletedScope);
        draft.voicePreviewsRef.current.delete(deletedScope);
        draft.markDeleted(deletedScope, wasActive);
      },
      requestFocusWindow: draft.requestFocusWindow,
      lockHandoff: draft.lockHandoff,
    }), [
      draft.composerRef,
      draft.draftScopeKey,
      draft.draftsByScopeRef,
      draft.inputText,
      draft.lockHandoff,
      draft.markDeleted,
      draft.requestFocusWindow,
      draft.stashUnsent,
      draft.voicePreviewsRef,
      latestWorldlineRef,
      markMaterializing,
      pushMessageNotice,
      seesImages,
      tray.deleteScope,
      tray.items.length,
      tray.releaseScope,
      tray.replaceScope,
      tray.restoreScope,
    ]);

    const mountedRef = useRef(true);
    useEffect(() => {
      mountedRef.current = true;
      return () => { mountedRef.current = false; };
    }, []);
    /** Empties the composer: what is pressed goes out as it was, whatever is written or opened after it. */
    const takeLine = (): Outgoing => {
      const scope = draft.draftScopeKey;
      const line: Outgoing = {
        worldline: latestWorldlineRef.current,
        scope,
        typed: draft.inputText,
        items: tray.items,
        voicePreviewId: draft.voicePreviewsRef.current.get(scope) ?? null,
      };
      draft.voicePreviewsRef.current.delete(scope);
      tray.releaseScope(scope);
      draft.clearScope(scope);
      draft.setInputText('');
      return line;
    };

    const onScreen = (scope: string) => (
      scope === `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`
    );

    const giveBack = (line: Outgoing, notice?: string) => {
      if (line.lineId) hideLine?.(line.lineId);
      if (!mountedRef.current) return;
      if (deletedScopesRef.current.has(line.scope)) {
        pushMessageNotice({ text: '原来的会话已经删除，那条没有发出去。', kind: 'error' });
        return;
      }
      if (line.voicePreviewId && !draft.voicePreviewsRef.current.has(line.scope)) {
        draft.voicePreviewsRef.current.set(line.scope, line.voicePreviewId);
      }
      if (line.typed.trim()) draft.stashUnsent(line.scope, line.typed);
      tray.restoreScope(line.scope, line.items);
      const kept = line.items.length ? '原文和附件' : '原文';
      const text = onScreen(line.scope) ? notice : `有一条没有发出去，${kept}放回了那段对话的输入框。`;
      if (text) pushMessageNotice({ text, kind: 'error' });
    };

    const canGoOut = (content: string, ids: readonly string[]) => (
      !canSendChat || (ids.length ? canSendChat(content, ids) : canSendChat(content))
    );

    /** The first line of a blank page needs a conversation before its files have a place. */
    const openConversation = async (line: Outgoing): Promise<boolean> => {
      const blank = line.scope;
      markMaterializing(blank);
      const created = await createConversation(defaultIdentityModeRef.current, {
        onCreated: (conversationId) => {
          line.scope = `${line.worldline}:${conversationId}`;
          markMaterializing(blank, line.scope);
        },
      });
      if (created.status === 'created') {
        line.scope = `${line.worldline}:${created.conversation.id}`;
        if (await created.entered) tray.commitMaterialize(blank, line.scope);
      }
      // What was written meanwhile followed onto the new page, or stays on the blank one.
      markMaterializing(null);
      return created.status === 'created';
    };

    const uploadFiles = async (line: Outgoing, conversationId: string): Promise<boolean> => {
      beginScopeUpload(line.scope);
      let current: TrayItem | undefined;
      try {
        for (const item of line.items) {
          current = item;
          if (item.attachmentId) continue;
          const record = await uploadTrayItem(item, conversationId, line.worldline);
          line.items = line.items.map((row) => (row === item ? uploadedItem(item, record) : row));
        }
        return true;
      } catch (err) {
        console.warn('Attachment upload before send failed:', err);
        giveBack(line);
        if (current && mountedRef.current && !deletedScopesRef.current.has(line.scope)) {
          const message = err instanceof Error && err.message ? err.message : '附件上传失败，请重试。';
          if (err instanceof AttachmentUploadError && isRejectedAttachmentErrorCode(err.code)) {
            tray.failItem(line.scope, current.id, message);
          } else {
            tray.setError(line.scope, `${current.name}：${message}`);
          }
        }
        return false;
      } finally {
        endScopeUpload(line.scope);
      }
    };

    const show = (line: Outgoing, conversationId: string) => showLine?.({
      worldline: line.worldline, conversationId, content: line.typed.trim(), attachments: line.items.map(toSentAttachment),
    });

    const sendLine = async (line: Outgoing) => {
      let conversationId = parseScope(line.scope).conversationId;
      if (!conversationId && line.items.length) {
        if (!await openConversation(line)) {
          giveBack(line);
          return;
        }
        conversationId = parseScope(line.scope).conversationId;
        if (conversationId) line.lineId = show(line, conversationId);
      }
      if (conversationId && line.items.some((item) => !item.attachmentId)) {
        line.lineId ??= show(line, conversationId);
        if (!await uploadFiles(line, conversationId)) return;
      }
      if (deletedScopesRef.current.has(line.scope) || (!seesImages && line.items.some((item) => needsEyes(toSentAttachment(item))))) {
        giveBack(line);
        return;
      }

      const content = line.typed.trim();
      const attachments = line.items.map(toSentAttachment);
      const attachmentIds = idsOf(line.items);
      let rejected = false;
      let sentHere = false;
      const onRejected = (away = !sentHere) => {
        if (rejected) return;
        rejected = true;
        onSentNow(null);
        giveBack(line, !away ? undefined : '刚才那条没有发出去，已经放回输入框。');
      };
      const here = onScreen(line.scope) && canGoOut(content, attachmentIds);
      if (here) announceSend();
      const options = {
        ...(attachmentIds.length ? { attachmentIds, attachments } : {}),
        ...(line.voicePreviewId ? { voicePreviewId: line.voicePreviewId } : {}),
        ...(line.lineId ? { lineId: line.lineId } : {}),
      };
      sentHere = here && (Object.keys(options).length
        ? sendChat(content, undefined, onRejected, options)
        : sendChat(content, undefined, onRejected));
      if (!sentHere) {
        if (!conversationId || !line.lineId || !sendElsewhere) {
          giveBack(line, '刚才那条没有发出去，已经放回输入框。');
          return;
        }
        sendElsewhere({
          id: line.lineId, worldline: line.worldline, conversationId, content, attachments, attachmentIds,
          voicePreviewId: line.voicePreviewId, onRejected,
        });
      }
      if (rejected) return;
      keepPreviews(line.items.flatMap(({ name, size, preview }) => (preview ? [{ name, size, preview }] : [])));
      if (!sentHere) return;
      if (attachments.length) onSentNow({ content, extras: { attachments } });
      onScrollToLatest();
    };

    const announceSend = () => {
      if (isPlaying || hasActiveOrPendingPlayback()) finishSentence();
      playSendSfx();
    };

    /** Enter while nothing can go out yet: the key shakes its head, and a note says what it waits for. */
    const refuse = () => {
      if (!draft.inputText.trim() && !tray.items.length) return;
      if (!reducedMotion) {
        sendKeyRef.current?.animate?.([0, -3, 3, -2, 0].map((x) => ({ transform: `translateX(${x}px)` })), { duration: 260, easing: 'ease-out' });
      }
      pushMessageNotice({
        kind: 'info',
        text: opening ? '这段对话还在打开，稍等再按一次。'
          : '上一条还没处理完，稍等再按一次。',
      });
    };

    const handleSend = (e: FormEvent) => {
      e.preventDefault();
      if ((!draft.inputText.trim() && !tray.items.length) || draft.messageTooLong || held || trayHeld) return;
      if (editing) {
        onSubmitEdit({
          text: draft.inputText.trim(),
          items: tray.items,
          voicePreviewId: draft.voicePreviewsRef.current.get(draft.draftScopeKey) ?? null,
        });
        return;
      }
      if (!activeConversationId) onBlankPageActivity?.();
      const ids = idsOf(tray.items);
      const waits = ids.length < tray.items.length;
      if (!waits && !canGoOut(draft.inputText.trim(), ids)) {
        pushMessageNotice({
          text: tray.items.length ? '这条没有发出去，原文和附件还在输入框里。' : '这条没有发出去，原文还在输入框里。', kind: 'error',
        });
        return;
      }
      const composer = draft.composerRef.current;
      if (composer && !reducedMotion) {
        const box = composer.getBoundingClientRect();
        const cs = window.getComputedStyle(composer);
        onSendOrigin({
          x: box.left + (parseFloat(cs.paddingLeft) || 0),
          y: box.top + (parseFloat(cs.paddingTop) || 0) - composer.scrollTop,
        });
      }
      void sendLine(takeLine());
      draft.lockHandoff();
      if (document.activeElement instanceof HTMLElement && document.activeElement !== composer) {
        document.activeElement.blur();
      }
      composer?.focus({ preventScroll: true });
    };

    const visionModel = providerRuntime.availableModels.find(
      (row) => row.callable && row.id !== providerRuntime.activeModelId && row.takes_images,
    ) ?? null;

    const composerPreview: ComposerPreview = {
      tray,
      seesImages,
      modelName: providerRuntime.availableModels.find((row) => row.id === providerRuntime.activeModelId)?.display_name ?? providerRuntime.activeModelId,
      visionModel: visionModel ? { id: visionModel.id, name: visionModel.display_name } : null,
      visionHint,
      onOpenConnections,
      onSwitchModel: providerRuntime.changeModel,
      onRestorePaste: (text) => {
        draft.setInputText((current) => (current.trim() ? `${current.replace(/\s+$/, '')}\n${text}` : text));
        draft.composerRef.current?.focus({ preventScroll: true });
      },
      dropOff: overlayBlocked,
      thumbnailScope: activeConversationId ? { conversationId: activeConversationId, sessionId, worldline } : undefined,
    };

    const voiceScope: VoiceScope = {
      sessionId,
      worldline,
      setupBlocked: overlayBlocked || typingBlocked,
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
        onEdge={!opening && !editing && (worldline === 'beta'
          ? <RestingButterfly away={!waiting || draft.inputText !== ''} hold={entering} says={INVITE} />
          : <FallingChalk written={draft.inputText !== ''} waiting={waiting} />)}
        speaker={speaker && !opening && !editing && <Speaker {...speaker} />}
        onHearing={onHearing}
        worldline={worldline}
        onSubmit={handleSend}
        preview={composerPreview}
        voiceScope={voiceScope}
        editing={editing && { quote: editing.message.content.trim() || editing.message.attachments?.[0]?.name || '', onCancel: onCancelEdit }}
        field={(
          <TextFieldMenu fieldRef={draft.composerRef}>
            <textarea
              id="ws2-composer-input"
              ref={draft.composerRef}
              rows={2}
              value={draft.inputText}
              onChange={(e) => {
                if (!stopKey) draft.windRef.current += 1;
                if (!activeConversationId && !opening && e.target.value.length > 0) onBlankPageActivity?.();
                draft.setInputText(e.target.value);
                hearKeystroke();
              }}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) {
                  if (e.key === 'Enter' || e.key === 'Escape') e.stopPropagation();
                  return;
                }
                if (e.key === 'Escape' && editing && !stopMode) {
                  e.preventDefault();
                  onCancelEdit();
                  return;
                }
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  if (held) refuse();
                  else e.currentTarget.form?.requestSubmit();
                }
              }}
              className="chat-input-field"
              placeholder="对红莉栖说点什么……"
              aria-label="输入消息"
              disabled={fieldLocked}
              readOnly={editBusy}
            />
          </TextFieldMenu>
        )}
        sendKey={(
          <Tip label={stopKey ? '停止回复（Esc）' : undefined} side="top">
            <button
              ref={sendKeyRef}
              type="button"
              className={`ws2-send${stopKey ? ' is-stop' : ''}`}
              disabled={sendKeyDisabled}
              aria-label={stopKey ? '停止回复（Esc）' : '发送'}
              onPointerDown={() => {
                sendKeyPressRef.current = { mode: stopKey ? 'stop' : 'send', source: 'pointer' };
              }}
              onMouseDown={() => {
                if (sendKeyPressRef.current?.source === 'pointer') return;
                sendKeyPressRef.current = { mode: stopKey ? 'stop' : 'send', source: 'mouse' };
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  if (e.repeat) {
                    e.preventDefault();
                    return;
                  }
                  sendKeyPressRef.current = { mode: stopKey ? 'stop' : 'send', source: 'key' };
                }
              }}
              onPointerCancel={() => { sendKeyPressRef.current = null; }}
              onBlur={() => { sendKeyPressRef.current = null; }}
              onClick={(e) => {
                const pressedMode = sendKeyPressRef.current?.mode ?? null;
                sendKeyPressRef.current = null;
                const currentMode = stopKey ? 'stop' : 'send';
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
                mode={stopKey ? 'stop' : 'send'}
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
              alert={providerRuntime.modelAlert}
              onProviderChange={providerRuntime.changeProvider}
              onModelChange={providerRuntime.changeModel}
              onThinkingChange={providerRuntime.changeThinking}
              onRefreshModels={() => { void providerRuntime.loadProviderModels(providerRuntime.activeProviderId, true); }}
              onConfigureCredential={onConfigureCredential}
              searchReady={searchReady}
              compact={compact}
            />
          </div>
        )}
      />
    );
  },
);
