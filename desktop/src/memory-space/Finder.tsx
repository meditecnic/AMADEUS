import { useEffect, useRef, type KeyboardEvent, type RefObject } from 'react';
import { Lens } from '../workstation/TitleStrip';
import { ymd } from './chartFormat';
import type { Excerpt, Hit } from './seek';
import { Words } from './Words';
import { slot } from './slots';
import { WEEKDAY } from './Rail';

/** The one place to look from, where the conversation keeps its own search. */
export function Finder({ inputRef, value, onChange, onClear, onKey }: {
  inputRef: RefObject<HTMLInputElement | null>;
  value: string;
  /** `settled`: not in the middle of an input method's word. */
  onChange: (value: string, settled: boolean) => void;
  onClear: () => void;
  onKey: (event: KeyboardEvent<HTMLInputElement>) => void;
}) {
  const composing = useRef(false);
  return (
    <div className="mk" data-filled={value ? true : undefined}>
      <Lens />
      <input
        ref={inputRef}
        type="text"
        role="searchbox"
        data-testid="memory-query"
        aria-label="搜索记忆内容"
        placeholder="搜索记忆内容"
        autoComplete="off"
        spellCheck={false}
        value={value}
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={(event) => { composing.current = false; onChange(event.currentTarget.value, true); }}
        onChange={(event) => onChange(event.currentTarget.value, !composing.current)}
        onKeyDown={(event) => { if (!event.nativeEvent.isComposing && event.keyCode !== 229) onKey(event); }}
      />
      {value ? (
        <button type="button" aria-label="清除" onClick={onClear}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" /></svg>
        </button>
      ) : null}
    </div>
  );
}

/** A talk nobody named is called by its first line: said once is enough. */
const named = (hit: Hit) => hit.kind === 'you' && [hit.zh, hit.ja].some((cut) => cut && `${cut.before}${cut.match}${cut.after}`.replace(/^…/, '').startsWith(hit.talk!.title.replace(/…$/, '')));

const Cut = ({ of }: { of: Excerpt }) => <>{of.before}{of.match ? <mark>{of.match}</mark> : null}{of.after}</>;

/** Found lines hang on the same rule as the page they open: the day in the margin, who said it, and the words around. */
export function Found({ label, hits, cursor, name, status, more, partial, scrollRef, onCursor, onOpen, onMore, onRetry }: {
  label: string;
  hits: readonly Hit[];
  cursor: string | null;
  name: string;
  status: 'reading' | 'ready' | 'failed';
  more: boolean;
  partial: boolean;
  scrollRef: { current: HTMLDivElement | null };
  onCursor: (key: string) => void;
  onOpen: (hit: Hit) => void;
  onMore: () => void;
  onRetry: () => void;
}) {
  const listRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    listRef.current?.querySelector('[data-cursor]')?.scrollIntoView?.({ block: 'nearest' });
  }, [cursor]);
  const thisYear = new Date().getFullYear();
  return (
    <div className="ms" ref={(node) => { scrollRef.current = node; }}>
      {status === 'failed' ? (
        <div className="ms-note" role="alert"><p>无法读取记忆。</p><button type="button" className="m-btn" onClick={onRetry}>重试</button></div>
      ) : null}
      {partial ? <div className="ms-note" role="status"><Words of="partial" /><button type="button" className="m-btn" onClick={onRetry}>重试</button></div> : null}
      {status === 'ready' && !hits.length ? <p className="ms-none" role="status">没有符合条件的记忆</p> : null}
      <ul ref={listRef} id="memory-found" role="listbox" aria-label={label} aria-busy={status === 'reading'}>
        {hits.map((hit, i) => {
          const day = new Date(hit.at);
          const same = i > 0 && ymd(hits[i - 1].at) === ymd(hit.at);
          return (
            <li key={hit.key} id={`found-${hit.key}`} role="option" aria-selected={hit.key === cursor} data-cursor={hit.key === cursor || undefined} data-kind={hit.kind} data-same={same || undefined}
              onPointerMove={() => { if (hit.key !== cursor) onCursor(hit.key); }} onClick={() => onOpen(hit)}>
              <span className="day">
                {same ? null : <><b>{String(day.getMonth() + 1).padStart(2, '0')}/{String(day.getDate()).padStart(2, '0')}</b><small>{day.getFullYear() === thisYear ? `(${WEEKDAY[day.getDay()]})` : day.getFullYear()}</small></>}
              </span>
              <span className="words">
                <span className="who">{hit.kind === 'you' ? name : hit.kind === 'her' ? 'KURISU' : hit.kind === 'diary' ? 'KURISU · 手记' : hit.kind === 'record' ? <i aria-hidden="true" /> : null}
                  {hit.talk?.title && hit.kind !== 'record' && !named(hit) ? <small>{hit.kind === 'talk' && hit.zh ? <>「<Cut of={hit.zh} />」</> : `「${hit.talk.title}」`}</small> : null}
                </span>
                {hit.zh && hit.kind !== 'talk' ? <span className="zh"><Cut of={hit.zh} /></span> : null}
                {hit.ja ? <span className="ja" lang="ja"><Cut of={hit.ja} /></span> : null}
              </span>
            </li>
          );
        })}
      </ul>
      {more ? <button type="button" className="ms-more" onClick={onMore} aria-label={slot('more')}><Words of="more" /></button> : null}
    </div>
  );
}
