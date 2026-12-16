import { useCallback, useEffect, useRef, useState } from 'react';
import type { SentAttachment } from '../stage2/types';
import { resolveUploadMime, type AttachmentRecord } from './attachmentApi';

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
  /** A dropped or picked file's identity (name, size, last change), so the same file is not attached twice. */
  key?: string;
  phase: 'reading' | 'ready';
}

export interface TrayTransport {
  /** Upload one newly added item immediately when a conversation exists. */
  upload?: (item: TrayItem) => Promise<AttachmentRecord>;
  /** Delete an uploaded draft attachment when removed before sending. */
  discard?: (attachmentId: string) => Promise<void>;
}

export interface Tray {
  items: TrayItem[];
  /** The last change, for the polite announcement under the tray. */
  said: string;
  /** Visible error note when an upload is rejected (size, pages, unsupported type). */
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
  /** Empties the tray once the line went out, handing over the images' previews instead of letting them go. */
  release: () => Array<{ name: string; size: number; preview: string }>;
  /** Puts items set aside earlier back on the tray as they were, without uploading them again. */
  restore: (items: TrayItem[]) => void;
  forSend: () => SentAttachment[];
}

let serial = 0;
const extOf = (name: string) => {
  const dot = name.lastIndexOf('.');
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).slice(0, 4).toUpperCase() : 'FILE';
};

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Legacy prototype helper: names attachments when a side-channel line has no words. */
export function attachmentsLine(items: Array<{ kind: SentAttachment['kind']; name: string }>): string {
  return items.map((item) => (item.kind === 'paste' ? '（一段粘贴的文字）' : `「${item.name}」`)).join('');
}

export function formatChars(chars: number): string {
  return chars >= 1000 ? `${(chars / 1000).toFixed(1)}k 字` : `${chars} 字`;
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
    thumbnail: record.thumbnail,
    available: record.available,
    phase: 'ready',
  };
}

export function useComposerTray(transport?: TrayTransport): Tray {
  const [items, setItems] = useState<TrayItem[]>([]);
  const [said, setSaid] = useState('');
  const [errorNote, setErrorNote] = useState<string | null>(null);
  const [again, setAgain] = useState<string | null>(null);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const timers = useRef(new Set<number>());
  const transportRef = useRef(transport);
  transportRef.current = transport;
  const scopeEpochRef = useRef(0);

  const settleLater = useCallback((ids: string[]) => {
    const timer = window.setTimeout(() => {
      timers.current.delete(timer);
      setItems((current) => current.map((item) => (ids.includes(item.id) ? { ...item, phase: 'ready' } : item)));
    }, READ_MS);
    timers.current.add(timer);
  }, []);

  const uploadItems = useCallback((kept: TrayItem[]) => {
    const upload = transportRef.current?.upload;
    if (!upload) {
      settleLater(kept.map((item) => item.id));
      return;
    }
    const epoch = scopeEpochRef.current;
    for (const item of kept) {
      void upload(item).then((record) => {
        if (epoch !== scopeEpochRef.current) {
          void transportRef.current?.discard?.(record.id);
          return;
        }
        setItems((current) => {
          const exists = current.some((row) => row.id === item.id);
          if (!exists) {
            void transportRef.current?.discard?.(record.id);
            return current;
          }
          return current.map((row) => (row.id === item.id ? uploadedItem(row, record) : row));
        });
      }).catch((err: unknown) => {
        if (epoch !== scopeEpochRef.current) return;
        const message = err instanceof Error && err.message ? err.message : '附件上传失败。';
        setItems((current) => {
          const target = current.find((row) => row.id === item.id);
          if (target?.preview) URL.revokeObjectURL(target.preview);
          return current.filter((row) => row.id !== item.id);
        });
        setErrorNote(`${item.name}：${message}`);
        setSaid(`${item.name} 未附上：${message}`);
      });
    }
  }, [settleLater]);

  const add = useCallback((offered: TrayItem[]) => {
    setErrorNote(null);
    // The same file twice (in this batch, or already on the tray) is attached once.
    const seen = new Map(itemsRef.current.filter((item) => item.key).map((item) => [item.key!, item]));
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
    const onTray = repeats.find((item) => itemsRef.current.includes(item));
    if (onTray) {
      setAgain(onTray.id);
      const timer = window.setTimeout(() => { timers.current.delete(timer); setAgain(null); }, AGAIN_MS);
      timers.current.add(timer);
    }
    const room = Math.max(0, TRAY_LIMIT - itemsRef.current.length);
    const kept = next.slice(0, room);
    next.slice(room).forEach((item) => { if (item.preview) URL.revokeObjectURL(item.preview); });
    if (!kept.length) {
      setSaid(already || `最多附 ${TRAY_LIMIT} 个，没有再加。`);
      return;
    }
    setItems((current) => [...current, ...kept]);
    setSaid(`已附上 ${kept.map((item) => item.name).join('、')}${next.length > kept.length ? `；最多附 ${TRAY_LIMIT} 个` : ''}。${already}`);
    uploadItems(kept);
  }, [uploadItems]);

  const addFiles = useCallback((files: File[]) => {
    add(files.map((file) => {
      const mime = resolveUploadMime(file);
      const image = mime.startsWith('image/');
      const name = file.name || (image ? '粘贴的图片.png' : '未命名文件');
      return {
        id: `tray-${++serial}`, kind: image ? 'image' : 'file', name, size: file.size, mime, file, phase: 'reading',
        ...(file.name ? { key: `${file.name}\u0000${file.size}\u0000${file.lastModified}` } : {}),
        ...(image && typeof URL.createObjectURL === 'function' ? { preview: URL.createObjectURL(file) } : {}),
        ...(image ? {} : { ext: extOf(name) }),
      } satisfies TrayItem;
    }));
  }, [add]);

  const addPaste = useCallback((text: string) => {
    add([{
      id: `tray-${++serial}`, kind: 'paste', name: '粘贴文本.txt', mime: 'text/plain',
      size: new Blob([text]).size, chars: [...text].length, text, phase: 'reading',
    }]);
  }, [add]);

  const drop = useCallback((id: string) => {
    const item = itemsRef.current.find((row) => row.id === id);
    if (item?.preview) URL.revokeObjectURL(item.preview);
    if (item?.attachmentId) void transportRef.current?.discard?.(item.attachmentId);
    setItems((current) => current.filter((row) => row.id !== id));
    return item;
  }, []);

  const remove = useCallback((id: string) => {
    const item = drop(id);
    if (item) setSaid(`已移除 ${item.name}。`);
  }, [drop]);

  const unpaste = useCallback((id: string) => {
    const item = drop(id);
    if (item) setSaid('粘贴的文字已放回输入框。');
    return item?.text ?? '';
  }, [drop]);

  const clear = useCallback(() => {
    scopeEpochRef.current += 1;
    itemsRef.current.forEach((item) => {
      if (item.preview) URL.revokeObjectURL(item.preview);
      if (item.attachmentId) void transportRef.current?.discard?.(item.attachmentId);
    });
    setItems([]);
    setSaid('');
    setErrorNote(null);
  }, []);

  const clearError = useCallback(() => setErrorNote(null), []);

  const release = useCallback(() => {
    scopeEpochRef.current += 1;
    const kept = itemsRef.current.flatMap(({ name, size, preview }) => (preview ? [{ name, size, preview }] : []));
    itemsRef.current = [];
    setItems([]);
    setSaid('');
    setErrorNote(null);
    return kept;
  }, []);

  const restore = useCallback((kept: TrayItem[]) => {
    scopeEpochRef.current += 1;
    itemsRef.current = kept;
    setItems(kept);
    setSaid('');
    setErrorNote(null);
  }, []);

  const forSend = useCallback(() => itemsRef.current.map(({
    attachmentId, kind, name, mime, size, pages, chars, thumbnail, available,
  }) => ({
    ...(attachmentId ? { id: attachmentId } : {}),
    kind,
    name,
    ...(mime ? { mime } : {}),
    size,
    ...(pages !== undefined ? { pages } : {}),
    ...(chars !== undefined ? { chars } : {}),
    ...(thumbnail !== undefined ? { thumbnail } : {}),
    ...(available !== undefined ? { available } : {}),
  })), []);

  useEffect(() => () => {
    timers.current.forEach((timer) => window.clearTimeout(timer));
    itemsRef.current.forEach((item) => { if (item.preview) URL.revokeObjectURL(item.preview); });
  }, []);

  return {
    items, said, errorNote, again,
    reading: items.some((item) => item.phase === 'reading'),
    addFiles, addPaste, remove, unpaste, clear, clearError, release, restore, forSend,
  };
}
