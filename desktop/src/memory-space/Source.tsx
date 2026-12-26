// Where a line was said: the whole conversation as it stands, read-only, laid over the page like the original sheet
// pulled out of the file, and opened on that line. Nothing here sends, plays or switches the conversation you came from.
import { useEffect, useLayoutEffect, useRef } from 'react';

import { hm } from './chartFormat';
import { copy } from './copy';
import { LineView, marked } from './Leaf';
import { turnsOf } from './said/page';
import type { Line, Talk } from './said/talks';
import type { IdentityMode } from './types';

export type SourceProps = {
  talk: Talk;
  identity: IdentityMode;
  /** The line to open on; null opens on the edge named by `edge`. */
  lineId: number | null;
  edge: 'start' | 'end' | null;
  state: { status: 'loading' } | { status: 'failed'; gone: boolean } | { status: 'ready'; lines: Line[] };
  term: string;
  scopeLabel: string;
  onBack: () => void;
  onRetry: () => void;
};

export function Source({ talk, identity, lineId, edge, state, term, scopeLabel, onBack, onRetry }: SourceProps) {
  const backRef = useRef<HTMLButtonElement | null>(null);
  const listRef = useRef<HTMLOListElement | null>(null);
  useEffect(() => { backRef.current?.focus({ preventScroll: true }); }, []);
  const ready = state.status === 'ready';
  // Open on the line: it stands a third of the way down, without a scroll to wait for.
  useLayoutEffect(() => {
    if (!ready) return;
    const list = listRef.current;
    const scroller = list?.closest<HTMLElement>('.m-source-body');
    if (!list || !scroller) return;
    if (lineId !== null) {
      const row = list.querySelector<HTMLElement>(`[data-line="${lineId}"]`);
      if (row) scroller.scrollTop = Math.max(0, row.offsetTop - scroller.clientHeight / 3);
    } else if (edge === 'end') scroller.scrollTop = scroller.scrollHeight;
  }, [ready, lineId, edge]);

  const numbered = ready ? turnsOf(state.lines).flatMap((turn, t) => turn.map((line, k) => ({ line, no: k === 0 ? t + 1 : undefined }))) : [];
  return (
    <section className="m-source" data-testid="memory-source" data-talk={talk.id} aria-labelledby="m-source-title">
      <header className="m-source-head">
        <button ref={backRef} type="button" className="m-key m-source-back" data-testid="memory-source-back" onClick={onBack}>
          <svg viewBox="0 0 14 14" width="13" height="13" aria-hidden="true"><path d="M8.5 2.5 4 7l4.5 4.5M4 7h9" /></svg>
          <span>{copy.sourceBack}</span>
          <kbd aria-hidden="true">Esc</kbd>
        </button>
        <div className="m-source-title">
          <span className="stamp" aria-hidden="true">{copy.source}<i>{copy.readOnly}</i></span>
          <h2 id="m-source-title">「{marked(talk.title, term)}」</h2>
        </div>
        <p className="meta">
          <span>{copy.year(talk.at)}.{copy.date(talk.at).replace('/', '.')} {hm(talk.at)}</span>
          <span>{scopeLabel}</span>
          {ready ? <span>{copy.sourceLines(state.lines.length)}</span> : null}
          <span className="note">{copy.sourceNote}</span>
        </p>
      </header>
      <div className="m-source-body">
        {state.status === 'loading' ? <p className="m-leaf-state" role="status">{copy.reading}</p> : null}
        {state.status === 'failed' ? (
          <div className="m-leaf-state" role="alert">
            <p>{state.gone ? copy.pageGone : copy.pageFailed}</p>
            {state.gone ? null : <button type="button" className="m-quiet" onClick={onRetry}>{copy.retry}</button>}
          </div>
        ) : null}
        {ready ? (
          <>
            {lineId !== null && !state.lines.some((line) => line.id === lineId) ? <p className="m-leaf-state">{copy.lineGone}</p> : null}
            <ol ref={listRef} className="m-lines is-source">
              {numbered.map(({ line, no }) => (
                <LineView key={line.id} line={line} identity={identity} term={term} lit={line.id === lineId} no={no} />
              ))}
            </ol>
          </>
        ) : null}
      </div>
    </section>
  );
}
