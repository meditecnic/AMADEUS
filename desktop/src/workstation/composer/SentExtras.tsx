import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useFocusTrap } from '../useFocusTrap';
import type { SentAttachment, TurnExtras } from '../stage2/types';
import { fetchAttachmentThumbnail } from './attachmentApi';
import { previewOf } from './sentPreviews';
import { attachmentsLine, formatChars, formatSize } from './tray';
import './sent.css';

/** A line that is only its attachments: empty text or legacy stand-in words are not shown as yours. */
export function onlyAttachments(content: string, extras: TurnExtras | undefined): boolean {
  if (!extras?.attachments.length) return false;
  return content.trim() === '' || content === attachmentsLine(extras.attachments);
}

interface Looking { src: string; name: string; size: number; note: string | null; from: HTMLElement | null }

export interface ThumbnailScope {
  conversationId: string;
  sessionId: string;
  worldline: string;
}

/** Under a line of yours: what went with it. An image goes as the picture itself;
 *  a file or a long paste as a slip. */
export function SentExtras({ extras, thumbnailScope }: {
  extras: TurnExtras | undefined;
  thumbnailScope?: ThumbnailScope;
}) {
  const [looking, setLooking] = useState<Looking | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  if (!extras || !extras.attachments.length) return null;
  const shots = extras.attachments.filter((item) => item.kind === 'image');
  const slips = extras.attachments.filter((item) => item.kind !== 'image');
  return (
    <ul ref={listRef} className={`ws2-sent${shots.length === 1 ? ' is-single' : ''}`} aria-label={shots.some((item) => item.delivered === false) ? '这句的附件' : '随这句发出'}>
      {shots.map((item, i) => (
        <Shot key={`i-${item.id ?? item.name}-${i}`} item={item} scope={item.thumbnailScope ?? thumbnailScope} onLook={setLooking} />
      ))}
      {slips.map((item, i) => (
        <li key={`f-${item.id ?? item.name}-${i}`} className="ws2-sent-slip">
          <span className="k" aria-hidden="true">{item.kind === 'paste' ? '¶' : extOf(item.name)}</span>
          {item.kind === 'paste' ? `粘贴文本 · ${formatChars(item.chars ?? 0)}` : `${item.name} · ${formatSize(item.size)}`}
        </li>
      ))}
      {looking && <LightTable looking={looking} anchor={listRef} onClose={() => setLooking(null)} />}
    </ul>
  );
}

const extOf = (name: string) => {
  const dot = name.lastIndexOf('.');
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).slice(0, 4).toUpperCase() : 'FILE';
};

function Shot({ item, scope, onLook }: {
  item: SentAttachment;
  scope?: ThumbnailScope;
  onLook: (looking: Looking) => void;
}) {
  const localSrc = previewOf(item);
  const [remoteSrc, setRemoteSrc] = useState<string | null>(null);
  const [broken, setBroken] = useState(false);

  const canFetchRemote = Boolean(
    !localSrc
    && item.id
    && item.thumbnail
    && item.available !== false
    && scope?.conversationId,
  );

  useEffect(() => {
    if (!canFetchRemote || !item.id || !scope) return undefined;
    const controller = new AbortController();
    let objectUrl: string | null = null;
    void fetchAttachmentThumbnail({
      conversationId: scope.conversationId,
      attachmentId: item.id,
      sessionId: scope.sessionId,
      worldline: scope.worldline,
      signal: controller.signal,
    }).then((url) => {
      if (controller.signal.aborted) {
        if (url && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
        return;
      }
      objectUrl = url;
      setRemoteSrc(url);
    });
    return () => {
      controller.abort();
      if (objectUrl && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(objectUrl);
    };
  }, [canFetchRemote, item.id, scope?.conversationId, scope?.sessionId, scope?.worldline]);

  const src = localSrc ?? remoteSrc;
  const noticeId = useId();
  const notice = item.delivered === false ? '图片未确认送达' : null;
  const describedBy = notice ? noticeId : undefined;
  if (!src || broken) {
    return (
      <li className="ws2-shot is-blank" title={item.name}>
        <span className="ws2-shot-blank" role="img" aria-label={item.name} aria-describedby={describedBy}><span aria-hidden="true">{item.name}</span></span>
        {notice && <small id={noticeId}>{notice}</small>}
      </li>
    );
  }
  return (
    <li className="ws2-shot">
      <button
        type="button"
        aria-label={`查看 ${item.name}`}
        aria-describedby={describedBy}
        onClick={(event) => onLook({
          src,
          name: item.name,
          size: item.size,
          note: item.delivered === null ? '升级前发送' : null,
          from: event.currentTarget,
        })}
      >
        <img src={src} alt={item.name} draggable={false} onError={() => setBroken(true)} />
      </button>
      {notice && <small id={noticeId}>{notice}</small>}
    </li>
  );
}

/** The picture at full size over the workstation; Esc, a click anywhere, or 关闭 puts it back. */
function LightTable({ looking, anchor, onClose }: { looking: Looking; anchor: React.RefObject<HTMLElement | null>; onClose: () => void }) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  useFocusTrap(dialogRef, true);
  useEffect(() => {
    const from = looking.from;
    closeRef.current?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      onClose();
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      if (from?.isConnected) from.focus({ preventScroll: true });
    };
  }, [looking, onClose]);
  const sheet = (
    <div ref={dialogRef} tabIndex={-1} className="ws2-lighttable" role="dialog" aria-modal="true" aria-label={looking.name} onClick={onClose}>
      <figure onClick={(event) => event.stopPropagation()}>
        <img src={looking.src} alt={looking.name} />
        <figcaption>
          <span>{looking.name}</span>
          <span className="sz">{formatSize(looking.size)}</span>
          {looking.note && <span className="sz">{looking.note}</span>}
        </figcaption>
      </figure>
      <button ref={closeRef} type="button" className="ws2-lighttable-close" aria-label="关闭" onClick={onClose}>
        <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M2 2l10 10M12 2L2 12" /></svg>
      </button>
    </div>
  );
  const root = anchor.current?.closest<HTMLElement>('.ws2');
  return root ? createPortal(sheet, root) : sheet;
}
