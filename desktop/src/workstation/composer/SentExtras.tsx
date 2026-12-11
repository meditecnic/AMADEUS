import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { SentAttachment, TurnExtras } from '../stage2/types';
import { previewOf } from './sentPreviews';
import { attachmentsLine, formatChars, formatSize } from './tray';
import './sent.css';

/** A line that is only its attachments: the words were stand-ins for chat.send, so they are not shown as yours. */
export function onlyAttachments(content: string, extras: TurnExtras | undefined): boolean {
  return Boolean(extras?.attachments.length) && content === attachmentsLine(extras!.attachments);
}

interface Looking { src: string; name: string; size: number; from: HTMLElement | null }

/** Under a line of yours: what went with it. An image goes as the picture itself (U 12-09: a filename reads strange);
 *  a file or a long paste as a slip. Whether she looks anything up is hers to decide (U 12-09), so it is said under
 *  her reply (SourcesNote), not here. */
export function SentExtras({ extras }: { extras: TurnExtras | undefined }) {
  const [looking, setLooking] = useState<Looking | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  if (!extras || !extras.attachments.length) return null;
  const shots = extras.attachments.filter((item) => item.kind === 'image');
  const slips = extras.attachments.filter((item) => item.kind !== 'image');
  return (
    <ul ref={listRef} className={`ws2-sent${shots.length === 1 ? ' is-single' : ''}`} aria-label="随这句发出">
      {shots.map((item, i) => <Shot key={`i-${item.name}-${i}`} item={item} onLook={setLooking} />)}
      {slips.map((item, i) => (
        <li key={`f-${item.name}-${i}`} className="ws2-sent-slip">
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

function Shot({ item, onLook }: { item: SentAttachment; onLook: (looking: Looking) => void }) {
  const src = previewOf(item);
  const [broken, setBroken] = useState(false);
  if (!src || broken) {
    // Opened again later: the bytes never left this window, so the print is blank and keeps only the name.
    return (
      <li className="ws2-shot is-blank" title={item.name}>
        <span className="ws2-shot-blank" role="img" aria-label={item.name}><span aria-hidden="true">{item.name}</span></span>
      </li>
    );
  }
  return (
    <li className="ws2-shot">
      <button
        type="button"
        aria-label={`查看 ${item.name}`}
        onClick={(event) => onLook({ src, name: item.name, size: item.size, from: event.currentTarget })}
      >
        <img src={src} alt={item.name} draggable={false} onError={() => setBroken(true)} />
      </button>
    </li>
  );
}

/** The picture at full size over the workstation; Esc, a click anywhere, or 关闭 puts it back. */
function LightTable({ looking, anchor, onClose }: { looking: Looking; anchor: React.RefObject<HTMLElement | null>; onClose: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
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
    <div className="ws2-lighttable" role="dialog" aria-modal="true" aria-label={looking.name} onClick={onClose}>
      <figure onClick={(event) => event.stopPropagation()}>
        <img src={looking.src} alt={looking.name} />
        <figcaption><span>{looking.name}</span><span className="sz">{formatSize(looking.size)}</span></figcaption>
      </figure>
      <button ref={closeRef} type="button" className="ws2-lighttable-close" aria-label="关闭" onClick={onClose}>
        <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M2 2l10 10M12 2L2 12" /></svg>
      </button>
    </div>
  );
  const root = anchor.current?.closest<HTMLElement>('.ws2');
  return root ? createPortal(sheet, root) : sheet;
}
