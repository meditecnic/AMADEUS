import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { SentAttachment } from '../stage2/types';
import {
  isSupportedUploadMime,
  resolveUploadMime,
  unsupportedAttachmentCopy,
  type AttachmentRecord,
  type SheetCut,
} from './attachmentApi';

/** A paste longer than this becomes a chip instead of filling the field. */
export const PASTE_CHIP_CHARS = 1500;
export const TRAY_LIMIT = 8;
/** How long a new local-only item shows as being read in, before it can be removed or sent. */
const READ_MS = 520;
const AGAIN_MS = 900;

export interface TrayItem {
  id: string;
  kind: SentAttachment['kind'];
  name: string;
  size: number;
  mime?: string;
  pages?: number | null;
  chars?: number;
  cut?: SheetCut[];
  /** Backend attachment id once uploaded. */
  attachmentId?: string;
  thumbnail?: boolean;
  available?: boolean;
  /** Original file reference for deferred upload (e.g. draft conversation). */
  file?: File;
  /** A paste keeps its text, to be put back or uploaded on send. */
  text?: string;
  /** An image's local preview (object URL), released with the item. */
  preview?: string;
  /** File extension, upper case, for the tag on a file chip. */
  ext?: string;
  /** It went out with a line already: taking it off the tray leaves that line's own copy alone. */
  sent?: boolean;
  /** You closed the note that says how far it was read. */
  cutSeen?: boolean;
  /** A dropped or picked file's identity (name, size, last change), so the same file is not attached twice. */
  key?: string;
  phase: 'reading' | 'ready';
}

export interface TrayTransport {
  canUpload?: (scope: string) => boolean;
  /** Upload one newly added item immediately when a conversation exists. */
  upload?: (scope: string, item: TrayItem) => Promise<AttachmentRecord>;
  /** Delete an uploaded draft attachment when removed before sending. */
  discard?: (scope: string, attachmentId: string) => Promise<void>;
}

export interface Tray {
  items: TrayItem[];
  /** The last change, for the polite announcement under the tray. */
  said: string;
  /** What was not attached and why (size, pages, unsupported type, one too many). */
  errorNote: string | null;
  /** A chip that was just offered again: it stirs, once, instead of a second copy joining the tray. */
  again: string | null;
  reading: boolean;
  addFiles: (files: File[]) => void;
  addPaste: (text: string) => void;
  remove: (id: string) => void;
  /** Takes a paste back off the tray and returns its text. */
  unpaste: (id: string) => string;
  clear: () => void;
  clearError: () => void;
  /** Closes the note about a file read only in part. */
  dismissCut: (id: string) => void;
  /** Empties the tray once the line went out, handing over the images' previews instead of letting them go. */
  release: () => Array<{ name: string; size: number; preview: string }>;
  forSend: () => SentAttachment[];
}

export interface ScopedTray extends Tray {
  markMaterializing: (fromScope: string | null, toScope?: string | null) => void;
  commitMaterialize: (fromScope: string, toScope: string) => void;
  setError: (scope: string, message: string) => void;
  failItem: (scope: string, itemId: string, message: string) => void;
  releaseScope: (scope: string, itemIds?: ReadonlySet<string>) => Array<{ name: string; size: number; preview: string }>;
  restoreScope: (scope: string, items: readonly TrayItem[]) => void;
  deleteScope: (scope: string) => void;
  /** Puts these on a scope's tray in place of what it held; the server lets go of what was never sent. */
  replaceScope: (scope: string, items: readonly TrayItem[]) => void;
}

interface ScopeTrayState {
  items: TrayItem[];
  said: string;
  errorNote: string | null;
  again: string | null;
}

const EMPTY_ITEMS: TrayItem[] = [];
const EMPTY_SCOPE: ScopeTrayState = { items: EMPTY_ITEMS, said: '', errorNote: null, again: null };

let serial = 0;
const extOf = (name: string) => {
  const dot = name.lastIndexOf('.');
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).slice(0, 4).toUpperCase() : 'FILE';
};

/** Only a model that sees images can read it: a picture, or a scanned document, which has pages but no text. */
export const needsEyes = (item: Pick<TrayItem, 'kind' | 'pages' | 'chars'>) => (
  item.kind === 'image' || (item.kind === 'file' && Boolean(item.pages) && item.chars === 0)
);

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatChars(chars: number): string {
  return chars >= 1000 ? `${(chars / 1000).toFixed(1)}k 字` : `${chars} 字`;
}

const SHEETS_NAMED = 3;

/** How far each long sheet of a workbook was read. */
export function formatCut(cut: readonly SheetCut[]): string {
  const named = cut.slice(0, SHEETS_NAMED)
    .map(({ sheet, row }) => (row ? `「${sheet}」只读到第 ${row} 行` : `「${sheet}」没读`));
  if (cut.length > SHEETS_NAMED) named.push(`还有 ${cut.length - SHEETS_NAMED} 张表也没读完`);
  return named.join('，');
}

export function uploadedItem(item: TrayItem, record: AttachmentRecord): TrayItem {
  return {
    ...item,
    attachmentId: record.id,
    kind: record.kind,
    name: record.name,
    mime: record.mime,
    size: record.size,
    ...(record.pages !== undefined ? { pages: record.pages } : {}),
    ...(record.chars !== undefined ? { chars: record.chars } : {}),
    ...(record.cut ? { cut: record.cut } : {}),
    thumbnail: record.thumbnail,
    available: record.available,
    phase: 'ready',
  };
}

/** An attachment the server already holds, put on the tray again. */
export function storedItem(record: AttachmentRecord): TrayItem {
  return uploadedItem({
    id: `tray-${++serial}`, kind: record.kind, name: record.name, size: record.size, phase: 'ready',
    ...(record.kind === 'file' ? { ext: extOf(record.name) } : {}),
  }, record);
}

/** A file of a line already sent, on the tray while that line is edited. */
export function sentItem(attachment: SentAttachment): TrayItem {
  return {
    id: `tray-${++serial}`, kind: attachment.kind, name: attachment.name, size: attachment.size, phase: 'ready', sent: true,
    attachmentId: attachment.id, mime: attachment.mime, pages: attachment.pages, chars: attachment.chars,
    thumbnail: attachment.thumbnail, available: attachment.available, cut: attachment.cut, cutSeen: true,
    ...(attachment.kind === 'file' ? { ext: extOf(attachment.name) } : {}),
  };
}

export function toSentAttachment(item: TrayItem): SentAttachment {
  return {
    ...(item.attachmentId ? { id: item.attachmentId } : {}),
    kind: item.kind,
    name: item.name,
    ...(item.mime ? { mime: item.mime } : {}),
    size: item.size,
    ...(item.pages !== undefined ? { pages: item.pages } : {}),
    ...(item.chars !== undefined ? { chars: item.chars } : {}),
    ...(item.cut ? { cut: item.cut } : {}),
    ...(item.thumbnail !== undefined ? { thumbnail: item.thumbnail } : {}),
    ...(item.available !== undefined ? { available: item.available } : {}),
  };
}

const isEmptyScope = (state: ScopeTrayState) => (
  state.items.length === 0 && !state.said && state.errorNote === null && state.again === null
);

export function useComposerTray(scopeKey: string, transport?: TrayTransport): ScopedTray {
  const [trays, setTrays] = useState<Map<string, ScopeTrayState>>(() => new Map());
  const traysRef = useRef(trays);
  const scopeRef = useRef(scopeKey);
  const activeScopeRef = useRef(scopeKey);
  activeScopeRef.current = scopeKey;
  const materializeFromRef = useRef<string | null>(null);
  const materializeToRef = useRef<string | null>(null);
  const deletedScopesRef = useRef(new Set<string>());
  const timers = useRef(new Set<number>());
  const transportRef = useRef(transport);
  transportRef.current = transport;
  const mountedRef = useRef(true);

  const commit = useCallback((next: Map<string, ScopeTrayState>) => {
    traysRef.current = next;
    setTrays(next);
  }, []);

  const updateScope = useCallback((
    targetScope: string,
    updater: (current: ScopeTrayState) => ScopeTrayState,
  ) => {
    const current = traysRef.current.get(targetScope) ?? EMPTY_SCOPE;
    const updated = updater(current);
    if (updated === current) return;
    const next = new Map(traysRef.current);
    if (isEmptyScope(updated)) next.delete(targetScope);
    else next.set(targetScope, updated);
    commit(next);
  }, [commit]);

  const moveScope = useCallback((fromScope: string, toScope: string) => {
    if (fromScope === toScope) return;
    const source = traysRef.current.get(fromScope);
    if (!source) return;
    const next = new Map(traysRef.current);
    next.delete(fromScope);
    const existing = next.get(toScope);
    if (existing && existing.items.length > 0) {
      const seenIds = new Set(existing.items.map((item) => item.id));
      const merged = [...existing.items, ...source.items.filter((item) => !seenIds.has(item.id))];
      next.set(toScope, { ...existing, items: merged });
    } else {
      next.set(toScope, source);
    }
    commit(next);
  }, [commit]);

  useLayoutEffect(() => {
    const previous = scopeRef.current;
    if (previous === scopeKey) return;
    scopeRef.current = scopeKey;
    if (materializeFromRef.current === previous) {
      materializeFromRef.current = null;
      const target = materializeToRef.current;
      materializeToRef.current = null;
      if (target === scopeKey) {
        moveScope(previous, scopeKey);
      }
    }
  }, [scopeKey, moveScope]);

  const markMaterializing = useCallback((fromScope: string | null, toScope: string | null = null) => {
    materializeFromRef.current = fromScope;
    materializeToRef.current = toScope;
  }, []);

  const commitMaterialize = useCallback((fromScope: string, toScope: string) => {
    if (materializeFromRef.current === fromScope) {
      materializeFromRef.current = null;
      materializeToRef.current = null;
    }
    moveScope(fromScope, toScope);
  }, [moveScope]);

  const settleLater = useCallback((ids: string[]) => {
    const idSet = new Set(ids);
    const timer = window.setTimeout(() => {
      timers.current.delete(timer);
      if (!mountedRef.current) return;
      let changed = false;
      const next = new Map(traysRef.current);
      for (const [scope, state] of traysRef.current) {
        if (!state.items.some((item) => idSet.has(item.id) && item.phase === 'reading')) continue;
        changed = true;
        next.set(scope, {
          ...state,
          items: state.items.map((item) => (idSet.has(item.id) ? { ...item, phase: 'ready' } : item)),
        });
      }
      if (changed) commit(next);
    }, READ_MS);
    timers.current.add(timer);
  }, [commit]);

  const markUploaded = useCallback((targetScope: string, itemId: string, record: AttachmentRecord): boolean => {
    const state = traysRef.current.get(targetScope);
    if (!state || !state.items.some((row) => row.id === itemId)) return false;
    updateScope(targetScope, (current) => ({
      ...current,
      items: current.items.map((row) => (row.id === itemId ? uploadedItem(row, record) : row)),
    }));
    return true;
  }, [updateScope]);

  const setError = useCallback((targetScope: string, message: string) => {
    updateScope(targetScope, (current) => ({
      ...current,
      errorNote: message,
      said: message,
    }));
  }, [updateScope]);

  const failItem = useCallback((targetScope: string, itemId: string, message: string) => {
    const state = traysRef.current.get(targetScope);
    const target = state?.items.find((row) => row.id === itemId);
    if (!target) return;
    if (target.preview) URL.revokeObjectURL(target.preview);
    updateScope(targetScope, (current) => ({
      ...current,
      items: current.items.filter((row) => row.id !== itemId),
      errorNote: `${target.name}：${message}`,
      said: `${target.name} 未附上：${message}`,
    }));
  }, [updateScope]);

  const uploadItems = useCallback((originScope: string, kept: TrayItem[]) => {
    const currentTransport = transportRef.current;
    const canUpload = currentTransport?.canUpload
      ? currentTransport.canUpload(originScope)
      : Boolean(currentTransport?.upload);
    const upload = currentTransport?.upload;
    if (!canUpload || !upload) {
      settleLater(kept.map((item) => item.id));
      return;
    }
    for (const item of kept) {
      void upload(originScope, item).then((record) => {
        if (!mountedRef.current) return;
        const keptOnTray = markUploaded(originScope, item.id, record);
        if (!keptOnTray && !deletedScopesRef.current.has(originScope)) {
          void transportRef.current?.discard?.(originScope, record.id);
        }
      }).catch((err: unknown) => {
        if (!mountedRef.current) return;
        const message = err instanceof Error && err.message ? err.message : '附件上传失败。';
        failItem(originScope, item.id, message);
      });
    }
  }, [failItem, markUploaded, settleLater]);

  const add = useCallback((offered: TrayItem[], rejectedNote: string | null = null) => {
    const originScope = activeScopeRef.current;
    const currentItems = traysRef.current.get(originScope)?.items ?? EMPTY_ITEMS;
    const seen = new Map(currentItems.filter((item) => item.key).map((item) => [item.key!, item]));
    const repeats: TrayItem[] = [];
    const next = offered.filter((item) => {
      const earlier = item.key ? seen.get(item.key) : undefined;
      if (earlier) {
        repeats.push(earlier);
        if (item.preview) URL.revokeObjectURL(item.preview);
        return false;
      }
      if (item.key) seen.set(item.key, item);
      return true;
    });
    const already = repeats.length ? `${[...new Set(repeats.map((item) => item.name))].join('、')} 已经附上了。` : '';
    const onTray = repeats.find((item) => currentItems.includes(item));
    if (onTray) {
      updateScope(originScope, (current) => ({ ...current, errorNote: rejectedNote, again: onTray.id }));
      const timer = window.setTimeout(() => {
        timers.current.delete(timer);
        if (!mountedRef.current) return;
        updateScope(originScope, (current) => (current.again === onTray.id ? { ...current, again: null } : current));
      }, AGAIN_MS);
      timers.current.add(timer);
    }
    const room = Math.max(0, TRAY_LIMIT - currentItems.length);
    const kept = next.slice(0, room);
    next.slice(room).forEach((item) => { if (item.preview) URL.revokeObjectURL(item.preview); });
    const leftOver = next.slice(room).map((item) => item.name);
    const fullNote = leftOver.length ? `最多附 ${TRAY_LIMIT} 个，${leftOver.join('、')} 没有附上。` : '';
    const errorNote = [rejectedNote, fullNote].filter(Boolean).join('') || null;
    if (!kept.length) {
      updateScope(originScope, (current) => ({ ...current, errorNote, said: errorNote ?? already }));
      return;
    }
    const attachedLine = `已附上 ${kept.map((item) => item.name).join('、')}。${already}`;
    updateScope(originScope, (current) => ({
      ...current,
      items: [...current.items, ...kept],
      errorNote,
      said: `${attachedLine}${errorNote ?? ''}`,
    }));
    uploadItems(originScope, kept);
  }, [updateScope, uploadItems]);

  const addFiles = useCallback((files: File[]) => {
    const accepted: TrayItem[] = [];
    const rejected = new Map<string, Set<string>>();
    for (const file of files) {
      const mime = resolveUploadMime(file);
      if (!isSupportedUploadMime(mime)) {
        const copy = unsupportedAttachmentCopy(file.name);
        rejected.set(copy, (rejected.get(copy) ?? new Set()).add(file.name || '未命名文件'));
        continue;
      }
      const image = mime.startsWith('image/');
      const name = file.name || (image ? '粘贴的图片.png' : '未命名文件');
      accepted.push({
        id: `tray-${++serial}`, kind: image ? 'image' : 'file', name, size: file.size, mime, file, phase: 'reading',
        ...(file.name ? { key: `${file.name}\u0000${file.size}\u0000${file.lastModified}` } : {}),
        ...(image && typeof URL.createObjectURL === 'function' ? { preview: URL.createObjectURL(file) } : {}),
        ...(image ? {} : { ext: extOf(name) }),
      });
    }
    const rejectedNote = [...rejected].map(([copy, names]) => `${[...names].join('、')}：${copy}`).join('') || null;
    if (!accepted.length) {
      if (rejectedNote) setError(activeScopeRef.current, rejectedNote);
      return;
    }
    add(accepted, rejectedNote);
  }, [add, setError]);

  const addPaste = useCallback((text: string) => {
    add([{
      id: `tray-${++serial}`, kind: 'paste', name: '粘贴文本.txt', mime: 'text/plain',
      size: new Blob([text]).size, chars: [...text].length, text, phase: 'reading',
    }]);
  }, [add]);

  const letGo = useCallback((scope: string, item: TrayItem) => {
    if (item.sent) return;
    if (item.preview) URL.revokeObjectURL(item.preview);
    if (item.attachmentId) void transportRef.current?.discard?.(scope, item.attachmentId);
  }, []);

  const drop = useCallback((id: string) => {
    const originScope = activeScopeRef.current;
    const currentItems = traysRef.current.get(originScope)?.items ?? EMPTY_ITEMS;
    const item = currentItems.find((row) => row.id === id);
    if (item) letGo(originScope, item);
    updateScope(originScope, (current) => ({
      ...current,
      items: current.items.filter((row) => row.id !== id),
    }));
    return item;
  }, [letGo, updateScope]);

  const remove = useCallback((id: string) => {
    const originScope = activeScopeRef.current;
    const item = drop(id);
    if (item) {
      updateScope(originScope, (current) => ({ ...current, said: `已移除 ${item.name}。` }));
    }
  }, [drop, updateScope]);

  const unpaste = useCallback((id: string) => {
    const originScope = activeScopeRef.current;
    const item = drop(id);
    if (item) {
      updateScope(originScope, (current) => ({ ...current, said: '粘贴的文字已放回输入框。' }));
    }
    return item?.text ?? '';
  }, [drop, updateScope]);

  const replaceScope = useCallback((targetScope: string, items: readonly TrayItem[]) => {
    traysRef.current.get(targetScope)?.items.forEach((item) => letGo(targetScope, item));
    updateScope(targetScope, () => ({ ...EMPTY_SCOPE, items: [...items] }));
  }, [letGo, updateScope]);

  const clear = useCallback(() => replaceScope(activeScopeRef.current, EMPTY_ITEMS), [replaceScope]);

  const dismissCut = useCallback((id: string) => {
    updateScope(activeScopeRef.current, (current) => ({
      ...current, items: current.items.map((item) => (item.id === id ? { ...item, cutSeen: true } : item)),
    }));
  }, [updateScope]);

  const clearError = useCallback(() => {
    updateScope(activeScopeRef.current, (current) => (current.errorNote === null ? current : { ...current, errorNote: null }));
  }, [updateScope]);

  const releaseScope = useCallback((targetScope: string, itemIds?: ReadonlySet<string>) => {
    const current = traysRef.current.get(targetScope);
    if (!current) return [];
    const released = itemIds ? current.items.filter((item) => itemIds.has(item.id)) : current.items;
    const remaining = itemIds ? current.items.filter((item) => !itemIds.has(item.id)) : EMPTY_ITEMS;
    const kept = released.flatMap(({ name, size, preview }) => (preview ? [{ name, size, preview }] : []));
    updateScope(targetScope, (state) => ({
      ...state,
      items: remaining,
      said: '',
      errorNote: null,
    }));
    return kept;
  }, [updateScope]);

  const release = useCallback(() => releaseScope(activeScopeRef.current), [releaseScope]);

  const restoreScope = useCallback((targetScope: string, items: readonly TrayItem[]) => {
    if (!items.length || deletedScopesRef.current.has(targetScope)) return;
    updateScope(targetScope, (current) => {
      const seenIds = new Set(current.items.map((item) => item.id));
      const seenKeys = new Set(current.items.filter((item) => item.key).map((item) => item.key!));
      const restored = items.filter((item) => !seenIds.has(item.id) && (!item.key || !seenKeys.has(item.key)));
      if (!restored.length) return current;
      return {
        ...current,
        items: [...restored, ...current.items],
      };
    });
  }, [updateScope]);

  const deleteScope = useCallback((targetScope: string) => {
    deletedScopesRef.current.add(targetScope);
    const current = traysRef.current.get(targetScope);
    if (!current) return;
    current.items.forEach((item) => {
      if (item.preview && !item.sent) URL.revokeObjectURL(item.preview);
    });
    const next = new Map(traysRef.current);
    next.delete(targetScope);
    commit(next);
  }, [commit]);


  const forSend = useCallback(() => (
    (traysRef.current.get(activeScopeRef.current)?.items ?? EMPTY_ITEMS).map(toSentAttachment)
  ), []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      timers.current.forEach((timer) => window.clearTimeout(timer));
      traysRef.current.forEach((state) => {
        state.items.forEach((item) => { if (item.preview && !item.sent) URL.revokeObjectURL(item.preview); });
      });
    };
  }, []);

  const current = trays.get(scopeKey) ?? EMPTY_SCOPE;

  return {
    items: current.items,
    said: current.said,
    errorNote: current.errorNote,
    again: current.again,
    reading: current.items.some((item) => item.phase === 'reading'),
    addFiles,
    addPaste,
    remove,
    unpaste,
    clear,
    clearError,
    dismissCut,
    release,
    forSend,
    markMaterializing,
    commitMaterialize,
    setError,
    failItem,
    releaseScope,
    restoreScope,
    deleteScope,
    replaceScope,
  };
}
