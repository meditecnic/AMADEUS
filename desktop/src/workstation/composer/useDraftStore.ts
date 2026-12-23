import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type MutableRefObject,
  type RefObject,
} from 'react';
import { isUserMessageTooLong } from '../useMessageTruncate';

const withUnsent = (current: string, text: string) => {
  if (!current.trim()) return text;
  if (!text.trim()) return current;
  return current.trim() === text.trim() ? current : `${text}\n\n${current}`;
};

export const editScopeOf = (page: string, messageId: number) => `${page}#${messageId}`;

export interface UseDraftStoreParams {
  worldline: 'steins_gate' | 'beta';
  activeConversationId: string | null;
  /** The sent line being edited; it is written on its own page, so the unsent draft waits untouched. */
  editingId?: number | null;
  entering: boolean;
  typingBlocked: boolean;
  onTooLongChange?: (tooLong: boolean) => void;
}

export interface DraftStoreController {
  draftScopeKey: string;
  inputText: string;
  setInputText: React.Dispatch<React.SetStateAction<string>>;
  inputTextRef: MutableRefObject<string>;
  messageTooLong: boolean;
  composerRef: RefObject<HTMLTextAreaElement | null>;
  windRef: MutableRefObject<number>;
  voicePreviewsRef: MutableRefObject<Map<string, string>>;
  draftsByScopeRef: MutableRefObject<Map<string, string>>;
  stashUnsent: (scope: string, content: string) => void;
  markMaterializing: (scope: string | null, target?: string | null) => void;
  markDeleted: (deletedScope: string, wasActive: boolean) => void;
  clearScope: (scope: string) => void;
  requestFocusWindow: (ms: number) => void;
  lockHandoff: () => void;
}

export function useDraftStore({
  worldline,
  activeConversationId,
  editingId = null,
  entering,
  typingBlocked,
  onTooLongChange,
}: UseDraftStoreParams): DraftStoreController {
  const [inputText, setInputTextState] = useState('');
  const inputTextRef = useRef(inputText);
  inputTextRef.current = inputText;
  const onTooLongChangeRef = useRef(onTooLongChange);
  onTooLongChangeRef.current = onTooLongChange;
  const setInputText = useCallback<React.Dispatch<React.SetStateAction<string>>>((value) => {
    const next = typeof value === 'function' ? value(inputTextRef.current) : value;
    inputTextRef.current = next;
    setInputTextState(next);
    onTooLongChangeRef.current?.(isUserMessageTooLong(next));
  }, []);
  const messageTooLong = isUserMessageTooLong(inputText);

  const pageKey = `${worldline}:${activeConversationId ?? 'draft'}`;
  const draftScopeKey = editingId === null ? pageKey : editScopeOf(pageKey, editingId);
  const draftsByScopeRef = useRef<Map<string, string>>(new Map());
  const draftScopeRef = useRef(draftScopeKey);
  const materializeDraftFromRef = useRef<string | null>(null);
  const materializeDraftToRef = useRef<string | null>(null);
  const deletedDraftScopeRef = useRef<string | null>(null);
  const voicePreviewsRef = useRef(new Map<string, string>());

  useLayoutEffect(() => {
    const previous = draftScopeRef.current;
    if (previous === draftScopeKey) return;
    draftScopeRef.current = draftScopeKey;
    if (materializeDraftFromRef.current === previous) {
      materializeDraftFromRef.current = null;
      const target = materializeDraftToRef.current;
      materializeDraftToRef.current = null;
      if (target === draftScopeKey) {
        draftsByScopeRef.current.delete(previous);
        const currentText = inputTextRef.current;
        if (currentText) draftsByScopeRef.current.set(draftScopeKey, currentText);
        else draftsByScopeRef.current.delete(draftScopeKey);
        const preview = voicePreviewsRef.current.get(previous);
        if (preview) {
          voicePreviewsRef.current.delete(previous);
          voicePreviewsRef.current.set(draftScopeKey, preview);
        }
        return;
      }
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
  }, [draftScopeKey, setInputText]);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const windRef = useRef(0);
  const composerHandoffUntil = useRef<number | null>(null);

  const handComposerFocus = useCallback(() => {
    if (composerHandoffUntil.current === null) composerHandoffUntil.current = Date.now() + 3000;
    if (Date.now() > composerHandoffUntil.current) return;
    const composer = composerRef.current;
    const active = document.activeElement;
    if (active && active !== document.body && active !== composer) {
      composerHandoffUntil.current = 0;
      return;
    }
    if (!composer || composer.disabled || active === composer) return;
    composer.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    if (!entering) handComposerFocus();
  }, [entering, typingBlocked, handComposerFocus]);

  const draftScopeKeyRef = useRef(draftScopeKey);
  draftScopeKeyRef.current = draftScopeKey;
  useEffect(() => {
    if (!inputText.trim()) voicePreviewsRef.current.delete(draftScopeKeyRef.current);
  }, [inputText]);

  const stashUnsent = useCallback((scope: string, content: string) => {
    if (scope === draftScopeRef.current) {
      setInputText((current) => withUnsent(current, content));
      window.setTimeout(() => composerRef.current?.focus({ preventScroll: true }), 0);
      return;
    }
    draftsByScopeRef.current.set(scope, withUnsent(draftsByScopeRef.current.get(scope) ?? '', content));
  }, [setInputText]);

  const markMaterializing = useCallback((scope: string | null, target: string | null = null) => {
    materializeDraftFromRef.current = scope;
    materializeDraftToRef.current = target;
  }, []);

  const markDeleted = useCallback((deletedScope: string, wasActive: boolean) => {
    draftsByScopeRef.current.delete(deletedScope);
    if (wasActive) {
      deletedDraftScopeRef.current = deletedScope;
      composerHandoffUntil.current = Date.now() + 3000;
    }
  }, []);

  const clearScope = useCallback((scope: string) => {
    draftsByScopeRef.current.delete(scope);
  }, []);

  const requestFocusWindow = useCallback((ms: number) => {
    composerHandoffUntil.current = Date.now() + ms;
  }, []);

  const lockHandoff = useCallback(() => {
    composerHandoffUntil.current = Number.POSITIVE_INFINITY;
  }, []);

  return {
    draftScopeKey,
    inputText,
    setInputText,
    inputTextRef,
    messageTooLong,
    composerRef,
    windRef,
    voicePreviewsRef,
    draftsByScopeRef,
    stashUnsent,
    markMaterializing,
    markDeleted,
    clearScope,
    requestFocusWindow,
    lockHandoff,
  };
}
