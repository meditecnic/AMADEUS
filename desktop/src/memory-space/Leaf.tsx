// One page: a stretch of one conversation, dated like an entry in a notebook. Who spoke stands in the margin, the
// words to the right of the red margin rule, the time of each line in pencil beside it. Her Chinese reads first and
// her Japanese sits under it, as in the conversation itself; your words stand as you typed them.
import type { ReactNode } from 'react';

import { hm } from './chartFormat';
import { copy } from './copy';
import { PencilBracket } from './Pencil';
import { fold } from './said/find';
import type { Window } from './said/page';
import type { Line, Talk } from './said/talks';
import type { IdentityMode } from './types';

/** The words looked for, marked where they stand in `text`. */
export function marked(text: string, term: string): ReactNode {
  const needle = fold(term.trim());
  if (!needle) return text;
  const folded = fold(text);
  if (folded.length !== text.length) return text;
  const out: ReactNode[] = [];
  let from = 0;
  for (let at = folded.indexOf(needle); at >= 0; at = folded.indexOf(needle, at + needle.length)) {
    out.push(text.slice(from, at), <mark key={at}>{text.slice(at, at + needle.length)}</mark>);
    from = at + needle.length;
  }
  out.push(text.slice(from));
  return out.length > 1 ? <>{out}</> : text;
}

export function LineView({ line, identity, term, lit, no, onOpen, openRef }: {
  line: Line;
  identity: IdentityMode;
  term: string;
  lit: boolean;
  /** The turn's number in the conversation, where the whole of it is shown. */
  no?: number;
  onOpen?: (line: Line) => void;
  openRef?: (node: HTMLButtonElement | null) => void;
}) {
  const who = line.who === 'her' ? copy.her : copy.you(identity);
  const at = Number.isFinite(line.at) ? hm(line.at) : '';
  return (
    <li className={`m-line is-${line.who}`} data-line={line.id} data-lit={lit || undefined} aria-current={lit || undefined}>
      <span className="m-line-who" aria-hidden="true">
        {no !== undefined ? <span className="no">{copy.turnNo(no)}</span> : null}
        <span className="w">{who}</span>
      </span>
      {lit ? <PencilBracket seed={`${line.talkId}:${line.id}`} /> : null}
      <div className="m-line-words">
        <span className="sr">{who}：</span>
        {line.who === 'her' ? (
          line.zh ? (
            <>
              <p className="zh">{marked(line.zh, term)}</p>
              <p className="ja" lang="ja">{marked(line.said, term)}</p>
            </>
          ) : <p className="ja solo" lang="ja">{marked(line.said, term)}</p>
        ) : <p className="you">{marked(line.said, term)}</p>}
      </div>
      <span className="m-line-at" aria-hidden="true">{at}</span>
      {onOpen ? (
        <button type="button" className="m-line-open" ref={openRef} aria-label={copy.openAt(who, at)} onClick={() => onOpen(line)}>
          <span>{copy.open}</span>
          <svg viewBox="0 0 10 10" width="9" height="9" aria-hidden="true"><path d="M2.5 7.5 7.5 2.5M3.5 2.5h4v4" /></svg>
        </button>
      ) : null}
    </li>
  );
}

export type LeafProps = {
  talk: Talk;
  identity: IdentityMode;
  state: { status: 'loading' } | { status: 'failed'; gone: boolean } | { status: 'ready'; window: Window; lineMissing: boolean };
  term: string;
  lit: number | null;
  earlier: Talk | null;
  later: Talk | null;
  scopeLabel: string;
  /** Which way the page was turned to get here: it comes in from that side. */
  from: 'earlier' | 'later' | null;
  now: number;
  onTurn: (talk: Talk, side: 'earlier' | 'later') => void;
  onOpen: (line: Line | null, edge?: 'start' | 'end') => void;
  onRetry: () => void;
  /** The open control of each line, for focus to come back to after the source closes. */
  openRef: (lineId: number) => (node: HTMLButtonElement | null) => void;
};

export function Leaf({ talk, identity, state, term, lit, earlier, later, scopeLabel, from, now, onTurn, onOpen, onRetry, openRef }: LeafProps) {
  return (
    <article className="m-leaf" data-testid="memory-leaf" data-talk={talk.id} data-from={from ?? undefined} aria-labelledby={`m-leaf-${talk.id}`} tabIndex={-1}>
      <header className="m-leaf-head">
        <h2 id={`m-leaf-${talk.id}`} aria-label={`${copy.spoken(talk.at)} ${hm(talk.at)}，「${talk.title}」`}>
          <span className="d" aria-hidden="true">{copy.date(talk.at)}</span>
          <span className="dow" aria-hidden="true">({copy.dow(talk.at)})</span>
        </h2>
        <p className="m-leaf-ago" aria-hidden="true">
          <span className="ago">{copy.ago(talk.at, now)}</span>
          <span className="t">{hm(talk.at)}</span>
        </p>
        <p className="m-leaf-title" aria-hidden="true">
          <span className="name">「{marked(talk.title, term)}」</span>
          <span className="meta">{copy.year(talk.at)} · {scopeLabel}</span>
        </p>
      </header>
      {state.status === 'loading' ? <p className="m-leaf-state" role="status">{copy.reading}</p> : null}
      {state.status === 'failed' ? (
        <div className="m-leaf-state" role="alert">
          <p>{state.gone ? copy.pageGone : copy.pageFailed}</p>
          {state.gone ? null : <button type="button" className="m-quiet" onClick={onRetry}>{copy.retry}</button>}
        </div>
      ) : null}
      {state.status === 'ready' ? (
        <div className="m-leaf-body">
          {state.lineMissing ? <p className="m-leaf-state">{copy.lineGone}</p> : null}
          {state.window.before ? (
            <button type="button" className="m-leaf-more" onClick={() => onOpen(null, 'start')}>{copy.linesBefore(state.window.before)}</button>
          ) : null}
          <ol className="m-lines">
            {state.window.lines.map((line) => (
              <LineView key={line.id} line={line} identity={identity} term={term} lit={line.id === lit} onOpen={onOpen} openRef={openRef(line.id)} />
            ))}
          </ol>
          {state.window.after ? (
            <button type="button" className="m-leaf-more is-after" onClick={() => onOpen(null, 'end')}>{copy.linesAfter(state.window.after)}</button>
          ) : null}
        </div>
      ) : null}
      <nav className="m-leaf-turn" aria-label={copy.pages}>
        {earlier ? (
          <button type="button" className="earlier" aria-label={copy.earlierTo(earlier.at)} onClick={() => onTurn(earlier, 'earlier')}>
            <span className="k"><i aria-hidden="true">←</i>{copy.earlier}</span>
            <span className="d">{copy.date(earlier.at)}</span>
            <span className="n">{earlier.title}</span>
          </button>
        ) : <span />}
        {later ? (
          <button type="button" className="later" aria-label={copy.laterTo(later.at)} onClick={() => onTurn(later, 'later')}>
            <span className="k">{copy.later}<i aria-hidden="true">→</i></span>
            <span className="d">{copy.date(later.at)}</span>
            <span className="n">{later.title}</span>
          </button>
        ) : <span />}
      </nav>
    </article>
  );
}
