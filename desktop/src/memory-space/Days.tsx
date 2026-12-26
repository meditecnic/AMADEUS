// The left column, where the conversation list stands in the workstation and drawn the same way: one spine, a node
// for each day you talked, its date and time joined by a dot leader over its first words, the open one ringed in
// pencil. While words are being looked for, the spine carries the lines that hold them instead.
import { useEffect, useRef, type KeyboardEvent, type RefObject } from 'react';

import { Lens, PencilRing } from '../workstation/TitleStrip';
import { hm } from './chartFormat';
import { copy } from './copy';
import { marked } from './Leaf';
import { results, type Hit, type Result } from './said/find';
import type { Search } from './said/library';
import { byMonth } from './said/page';
import type { Talk } from './said/talks';
import type { IdentityMode } from './types';

export type DaysProps = {
  talks: readonly Talk[] | null;
  talksFailed: boolean;
  current: string | null;
  term: string;
  search: Search | null;
  picked: { talkId: string; lineId: number } | null;
  identity: IdentityMode;
  inputRef: RefObject<HTMLInputElement | null>;
  onTerm: (term: string, composing: boolean) => void;
  onPickTalk: (talk: Talk) => void;
  onPickHit: (hit: Hit) => void;
  /** The day or line the pointer or the keys rest on, before it is opened: the cone shows where it is. */
  onPeek: (talkId: string | null) => void;
  onRetry: () => void;
};

/** Up and down walk a list of buttons; Home and End go to its ends. Focus never leaves the list this way. */
function walk(event: KeyboardEvent<HTMLElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
  const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button[data-walk]')];
  if (!items.length) return;
  event.preventDefault();
  const at = items.indexOf(document.activeElement as HTMLButtonElement);
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
    : Math.max(0, Math.min(items.length - 1, at + (event.key === 'ArrowDown' ? 1 : -1)));
  items[next].focus();
}

function Slot({ at, time, ring, ringSeed, tail }: { at: number; time: number; ring: boolean; ringSeed: string; tail?: string }) {
  return (
    <span className="m-slot">
      <span className="date">{copy.date(at)}{ring ? <PencilRing seed={ringSeed} rx={21} ry={10.5} /> : null}</span>
      <i className="leader" aria-hidden="true" />
      <time>{Number.isFinite(time) ? hm(time) : ''}</time>
      {tail ? <span className="tail">{tail}</span> : null}
    </span>
  );
}

function HitRow({ hit, talk, identity, on, onPick, onPeek }: {
  hit: Hit; talk: Talk | undefined; identity: IdentityMode; on: boolean; onPick: () => void; onPeek: (id: string | null) => void;
}) {
  const kind = hit.who === 'you' ? copy.hitYou(identity) : hit.field === 'zh' ? copy.hitSub : copy.hitHer;
  return (
    <li className="m-node" data-on={on || undefined}>
      <button type="button" data-walk="" className="m-row m-hit" aria-current={on || undefined} onClick={onPick}
        onPointerEnter={() => onPeek(hit.talkId)} onPointerLeave={() => onPeek(null)} onFocus={() => onPeek(hit.talkId)} onBlur={() => onPeek(null)}>
        <Slot at={hit.talkAt} time={hit.at} ring={on} ringSeed={`${hit.talkId}:${hit.lineId}`} tail={kind} />
        <span className="piece" lang={hit.who === 'her' && hit.field === 'said' ? 'ja' : undefined}>
          {hit.piece[0]}<mark>{hit.piece[1]}</mark>{hit.piece[2]}
        </span>
        {talk ? <span className="from">「{talk.title}」</span> : null}
      </button>
    </li>
  );
}

function TitleRow({ talk, term, on, onPick, onPeek }: {
  talk: Talk; term: string; on: boolean; onPick: () => void; onPeek: (id: string | null) => void;
}) {
  return (
    <li className="m-node" data-on={on || undefined}>
      <button type="button" data-walk="" className="m-row m-hit is-title" aria-current={on || undefined} onClick={onPick}
        onPointerEnter={() => onPeek(talk.id)} onPointerLeave={() => onPeek(null)} onFocus={() => onPeek(talk.id)} onBlur={() => onPeek(null)}>
        <Slot at={talk.at} time={talk.at} ring={on} ringSeed={`${talk.id}:title`} tail={copy.hitTitle} />
        <span className="piece">「{marked(talk.title, term)}」</span>
      </button>
    </li>
  );
}

export function Days({
  talks, talksFailed, current, term, search, picked, identity, inputRef, onTerm, onPickTalk, onPickHit, onPeek, onRetry,
}: DaysProps) {
  const finding = term.trim().length > 0;
  const byId = new Map((talks ?? []).map((talk) => [talk.id, talk]));
  const listRef = useRef<HTMLDivElement | null>(null);
  const thisYear = new Date().getFullYear();
  // The page in hand stays in sight in the list of days.
  useEffect(() => {
    if (finding || !current) return;
    const day = [...(listRef.current?.querySelectorAll<HTMLElement>('[data-day]') ?? [])].find((el) => el.dataset.day === current);
    day?.scrollIntoView?.({ block: 'nearest' });
  }, [current, finding]);

  const shown = search && search.term === term.trim() ? search : null;
  const rows: Result[] = finding ? results(shown?.hits ?? [], talks ?? [], term) : [];
  const titles = rows.filter((row) => row.kind === 'title').length;
  const pick = (row: Result) => (row.kind === 'title' ? onPickTalk(row.talk) : onPickHit(row.hit));

  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter' && rows.length) { event.preventDefault(); pick(rows[0]); }
    else if (event.key === 'ArrowDown') {
      const first = listRef.current?.querySelector<HTMLButtonElement>('button[data-walk]');
      if (first) { event.preventDefault(); first.focus(); }
    } else if (event.key === 'Escape' && term) { event.preventDefault(); event.stopPropagation(); onTerm('', false); }
  };

  return (
    <nav className="m-days" aria-label={copy.days}>
      <label className={`m-find${term ? ' has-term' : ''}`}>
        <Lens />
        <input
          ref={inputRef}
          type="search"
          data-testid="memory-find"
          value={term}
          placeholder={copy.findHint}
          aria-label={copy.find}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => onTerm(event.target.value, (event.nativeEvent as InputEvent).isComposing === true)}
          onCompositionEnd={(event) => onTerm(event.currentTarget.value, false)}
          onKeyDown={onKey}
        />
        {term ? (
          <button type="button" className="m-find-clear" aria-label={copy.findClear} onClick={() => { onTerm('', false); inputRef.current?.focus(); }}>
            <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true"><path d="M2 2l8 8M10 2l-8 8" /></svg>
          </button>
        ) : null}
      </label>

      <div ref={listRef} className="m-days-list" onKeyDown={walk}>
        <div className="m-spine">
          {finding ? (
            <section aria-label={copy.results} data-testid="memory-results">
              <p className="m-days-note" role="status" aria-live="polite">
                {shown ? (
                  <>
                    {shown.hits.length ? <span className="n">{copy.found(shown.hits.length)}</span> : null}
                    {titles ? <span className="n">{copy.titled(titles)}</span> : null}
                    {!shown.done && shown.pending ? <span>{copy.finding(shown.pending)}</span> : null}
                    {shown.done && !rows.length && !shown.error ? <span>{copy.nothing}</span> : null}
                  </>
                ) : <span>{copy.loading}</span>}
              </p>
              {shown?.error ? (
                <p className="m-days-note" role="alert">{copy.findFailed} <button type="button" className="m-quiet" onClick={onRetry}>{copy.retry}</button></p>
              ) : null}
              {shown && shown.done && shown.missed ? (
                <p className="m-days-note" role="status">{copy.missed(shown.missed)} <button type="button" className="m-quiet" onClick={onRetry}>{copy.retry}</button></p>
              ) : null}
              <ol>
                {rows.map((row) => (row.kind === 'title' ? (
                  <TitleRow key={`${row.talk.id}:title`} talk={row.talk} term={term} on={!picked && row.talk.id === current}
                    onPick={() => pick(row)} onPeek={onPeek} />
                ) : (
                  <HitRow key={`${row.hit.talkId}:${row.hit.lineId}`} hit={row.hit} talk={byId.get(row.hit.talkId)} identity={identity}
                    on={picked?.talkId === row.hit.talkId && picked.lineId === row.hit.lineId} onPick={() => pick(row)} onPeek={onPeek} />
                )))}
              </ol>
            </section>
          ) : talksFailed ? (
            <p className="m-days-note" role="alert">{copy.unavailable} <button type="button" className="m-quiet" onClick={onRetry}>{copy.retry}</button></p>
          ) : talks === null ? (
            <p className="m-days-note" role="status">{copy.loading}</p>
          ) : !talks.length ? (
            <p className="m-days-note">{copy.empty}</p>
          ) : byMonth(talks).map((group, g) => (
            <section key={group.key} className="m-month" aria-label={copy.month(group.year, group.month, group.year === thisYear)}
              style={{ '--g': g } as React.CSSProperties}>
              <h3 aria-hidden="true"><b>{group.month}</b>{copy.monthUnit(group.year, group.year === thisYear)}</h3>
              <ol>
                {group.talks.map((talk, i) => (
                  <li key={talk.id} className="m-node" data-on={talk.id === current || undefined} style={{ '--i': i } as React.CSSProperties}>
                    <button type="button" data-walk="" data-day={talk.id} className="m-row m-day" aria-current={talk.id === current || undefined}
                      onClick={() => onPickTalk(talk)}
                      onPointerEnter={() => onPeek(talk.id)} onPointerLeave={() => onPeek(null)} onFocus={() => onPeek(talk.id)} onBlur={() => onPeek(null)}>
                      <Slot at={talk.at} time={talk.at} ring={talk.id === current} ringSeed={talk.id} />
                      <span className="title">{talk.title}</span>
                    </button>
                  </li>
                ))}
              </ol>
            </section>
          ))}
        </div>
      </div>
    </nav>
  );
}
