import { useState, type ReactNode } from 'react';

export interface BilingualSegment {
  id: number;
  ja: string;
  zh: string;
  translationError?: string;
  subtitle?: 'coming' | 'never';
}

interface BilingualMessageProps {
  segments: BilingualSegment[];
  streaming: boolean;
  fallbackJa?: string;
  fallbackZh?: string;
  translationScope?: 'turn';
  /** paragraph: Chinese reads as one flowing paragraph with the Japanese original below; sentences stay linked. */
  layout?: 'pairs' | 'paragraph';
  /** Sentence currently heard (paragraph layout): lit in both languages while her voice plays it. */
  speakingId?: number | null;
  /** The sentence being heard in a line that has no sentence alignment (history): lit where it stands in the Japanese. */
  speakingJa?: string;
  /** Paragraph layout: sentences first seen live; presentation only, ignored for whole-turn repairs. */
  arriving?: { ja: ReadonlySet<number>; zh: ReadonlySet<number> };
  /** Paragraph layout: marks that follow the last Japanese word. */
  tail?: ReactNode;
}

/** Nothing will bring its Chinese any more, and nothing has said why. */
const untranslated = (segment: BilingualSegment) => Boolean(segment.ja?.trim())
  && !segment.zh?.trim() && !segment.translationError && !segment.subtitle;

function heardIn(ja: string, heard: string | undefined): ReactNode {
  const at = heard ? ja.indexOf(heard) : -1;
  if (!heard || at < 0) return ja;
  return <>{ja.slice(0, at)}<span className="s speaking">{heard}</span>{ja.slice(at + heard.length)}</>;
}

export function BilingualMessage({
  segments,
  streaming,
  fallbackJa = '',
  fallbackZh = '',
  translationScope,
  layout = 'pairs',
  speakingId = null,
  speakingJa,
  arriving,
  tail,
}: BilingualMessageProps) {
  const [hot, setHot] = useState<number | null>(null);
  const ordered = [...segments].sort((a, b) => a.id - b.id);
  const wholeTurn = translationScope === 'turn';
  // History and whole-turn repairs have no reliable sentence alignment.
  const rows = ordered.length && !wholeTurn
    ? ordered
    : [{
      id: 0,
      ja: ordered.length ? ordered.map(segment => segment.ja).join('') : fallbackJa,
      zh: fallbackZh,
    } as BilingualSegment];

  if (layout === 'paragraph') {
    // Her words stand where they will stay: the reading line above them is there before its first subtitle is.
    const waiting = rows.find(segment => segment.subtitle === 'coming');
    const reading = Boolean(waiting) || rows.some(segment => segment.zh);
    const degraded = rows.some(segment => segment.translationError);
    const linked = rows.length > 1;
    // A repair is not fresh sentence output, so it never plays an arrival.
    const arrival = wholeTurn ? undefined : arriving;
    const bind = (id: number, lang: 'ja' | 'zh') => {
      const arrive = arrival?.[lang].has(id) ? ' arrive' : '';
      return linked ? {
        className: `s${hot === id ? ' hot' : ''}${speakingId === id ? ' speaking' : ''}${arrive}`,
        onMouseEnter: () => setHot(id),
        onMouseLeave: () => setHot(null),
      } : { className: `s${arrive}` };
    };
    return (
      <div className={`bilingual-message paragraph ${streaming ? 'streaming' : 'static'}`}>
        {wholeTurn && <p className="translation-scope">整段译文</p>}
        {reading && (
          <p className="chinese-main">
            {rows.map(segment => (
              <span key={segment.id} {...bind(segment.id, 'zh')}>
                {segment.zh || (segment === waiting ? <em className="translation-pending">翻译中</em> : null)}
              </span>
            ))}
          </p>
        )}
        <p className={reading ? 'japanese-sub' : 'japanese-raw'} lang="ja">
          {rows.map(segment => (
            <span key={segment.id} {...bind(segment.id, 'ja')}>
              {heardIn(segment.ja, linked ? undefined : speakingJa)}
              {!streaming && untranslated(segment) && (
                <span className="translation-missing" lang="zh-CN">未译</span>
              )}
            </span>
          ))}
          {tail}
        </p>
        {degraded && (
          <p className="translation-degraded" role="status">
            中文翻译暂不可用，已保留日文原文
          </p>
        )}
      </div>
    );
  }

  return (
    <div className={`bilingual-message ${streaming ? 'streaming' : 'static'}`}>
      {wholeTurn && <p className="translation-scope">整段译文</p>}
      {rows.map(segment => (
        <div className="bilingual-segment" key={segment.id}>
          {segment.zh && <p className="chinese-main">{segment.zh}</p>}
          <p className={segment.zh ? 'japanese-sub' : 'japanese-raw'} lang="ja">
            {segment.ja}
            {!streaming && untranslated(segment) && (
              <span className="translation-missing" lang="zh-CN">未译</span>
            )}
          </p>
          {segment.translationError && (
            <p className="translation-degraded" role="status">
              中文翻译暂不可用，已保留日文原文
            </p>
          )}
        </div>
      ))}
    </div>
  );
}
