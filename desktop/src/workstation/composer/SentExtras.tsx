import type { TurnExtras } from '../stage2/types';
import { formatChars, formatSize } from './tray';

/** Under a line of yours: what went with it — files, images, a long paste — and whether it could look things up. */
export function SentExtras({ extras }: { extras: TurnExtras | undefined }) {
  if (!extras || (!extras.attachments.length && !extras.web)) return null;
  return (
    <ul className="ws2-sent" aria-label="随这句发出">
      {extras.web && <li className="web"><span className="k" aria-hidden="true">WEB</span>联网</li>}
      {extras.attachments.map((item, i) => (
        <li key={`${item.name}-${i}`}>
          <span className="k" aria-hidden="true">{item.kind === 'image' ? 'IMG' : item.kind === 'paste' ? '¶' : 'FILE'}</span>
          {item.kind === 'paste' ? `粘贴文本 · ${formatChars(item.chars ?? 0)}` : `${item.name} · ${formatSize(item.size)}`}
        </li>
      ))}
    </ul>
  );
}
