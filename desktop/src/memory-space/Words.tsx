// The reading side of the memory page for one scope: the days on the left, a page of what was said in the middle,
// the shape of time on the right. Searching and wandering land on the same page; a line opens where it was said.
// Mounted afresh for each scope (keyed by it), so nothing read under one scope is shown under another.
import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { copy } from './copy';
import { Days } from './Days';
import type { ChartScope } from './scope';
import { Leaf } from './Leaf';
import { createLibrary, type Library, type Search } from './said/library';
import { neighbours, windowOf } from './said/page';
import { keepPlace, placeOf } from './said/place';
import type { Hit } from './said/find';
import type { Line, Read, Talk } from './said/talks';
import { Shape } from './Shape';
import { Source } from './Source';

export type WordsControl = {
  /** Steps back one layer (the source, then the far view); false when there is nothing left to step back from. */
  unwind: () => boolean;
  focusFind: () => void;
};

type Page = { talkId: string; anchor: number | null; fromEnd: boolean; from: 'earlier' | 'later' | null };
type Opened = { talkId: string; lineId: number | null; edge: 'start' | 'end' | null; back: number | null };
type LinesState = { talkId: string; read: Read<Line[]> | null };

const SEARCH_WAIT_MS = 220;

function useSize(ref: React.RefObject<HTMLElement | null>) {
  const [size, setSize] = useState({ width: 400, height: 600 });
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const measure = () => {
      const width = Math.round(el.clientWidth) || 400;
      const height = Math.round(el.clientHeight) || 600;
      setSize((now) => (now.width === width && now.height === height ? now : { width, height }));
    };
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    observer?.observe(el);
    window.addEventListener('resize', measure);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); };
  }, [ref]);
  return size;
}

export type WordsProps = {
  scope: ChartScope;
  scopeKey: string;
  scopeLabel: string;
  reducedMotion: boolean;
  /** Out of sight behind the archive or the voices: the cone rests. */
  shown: boolean;
  announce: (text: string) => void;
};

export const Words = forwardRef<WordsControl, WordsProps>(function Words({ scope, scopeKey, scopeLabel, reducedMotion, shown, announce }, ref) {
  // Made and ended by the effect, so a StrictMode replay gets a fresh one rather than a library already closed.
  const [library, setLibrary] = useState<Library | null>(null);
  useEffect(() => {
    const made = createLibrary(scope);
    setLibrary(made);
    return () => made.dispose();
  }, [scope]);
  const restored = useRef(placeOf(scopeKey)).current;

  const [talks, setTalks] = useState<Talk[] | null>(null);
  const [talksFailed, setTalksFailed] = useState(false);
  const [talksTick, setTalksTick] = useState(0);
  useEffect(() => {
    if (!library) return undefined;
    let live = true;
    setTalksFailed(false);
    void library.talks(talksTick > 0).then((read) => {
      if (!live) return;
      if (read.ok) setTalks(read.value); else setTalksFailed(true);
    });
    return () => { live = false; };
  }, [library, talksTick]);

  const [page, setPage] = useState<Page | null>(restored ? { talkId: restored.talkId, anchor: restored.lineId, fromEnd: false, from: null } : null);
  // With the conversations in hand: a remembered page still there stays; otherwise the newest one opens on its end.
  useEffect(() => {
    if (!talks) return;
    setPage((now) => {
      if (now && talks.some((talk) => talk.id === now.talkId)) return now;
      const newest = talks[talks.length - 1];
      return newest ? { talkId: newest.id, anchor: null, fromEnd: true, from: null } : null;
    });
  }, [talks]);

  const [lines, setLines] = useState<LinesState | null>(null);
  const [linesTick, setLinesTick] = useState(0);
  const pageTalk = page?.talkId ?? null;
  useEffect(() => {
    if (!pageTalk || !library) return undefined;
    let live = true;
    setLines((now) => (now?.talkId === pageTalk ? now : { talkId: pageTalk, read: null }));
    void library.lines(pageTalk, linesTick > 0).then((read) => { if (live) setLines({ talkId: pageTalk, read }); });
    return () => { live = false; };
  }, [library, pageTalk, linesTick]);

  const [term, setTerm] = useState(restored?.term ?? '');
  const [query, setQuery] = useState(restored?.term.trim() ?? '');
  const [search, setSearch] = useState<Search | null>(null);
  const [searchTick, setSearchTick] = useState(0);
  const composing = useRef(false);
  useEffect(() => {
    if (composing.current) return undefined;
    const next = term.trim();
    if (next === query) return undefined;
    const timer = window.setTimeout(() => setQuery(next), next ? SEARCH_WAIT_MS : 0);
    return () => window.clearTimeout(timer);
  }, [term, query]);
  useEffect(() => {
    if (!query || !library) { setSearch(null); return undefined; }
    return library.search(query, setSearch);
  }, [library, query, searchTick]);
  const [picked, setPicked] = useState(restored?.picked ?? null);

  const [opened, setOpened] = useState<Opened | null>(null);
  const [far, setFar] = useState(false);

  useEffect(() => {
    if (page) keepPlace(scopeKey, { talkId: page.talkId, lineId: page.anchor, term, picked });
  }, [scopeKey, page, term, picked]);

  const byId = useMemo(() => new Map((talks ?? []).map((talk) => [talk.id, talk])), [talks]);
  const byIdRef = useRef(byId);
  byIdRef.current = byId;
  const [peek, setPeek] = useState<string | null>(null);
  const [now] = useState(() => Date.now());
  const talk = page ? byId.get(page.talkId) ?? null : null;
  const { earlier, later } = talk && talks ? neighbours(talks, talk.id) : { earlier: null, later: null };

  const turnTo = useCallback((next: Talk, anchor: number | null = null) => {
    setOpened(null);
    setPage((now) => {
      const was = now ? byIdRef.current.get(now.talkId) : undefined;
      const from = !was || was.id === next.id ? null : next.at < was.at ? 'later' : 'earlier';
      return { talkId: next.id, anchor, fromEnd: false, from };
    });
    announce(copy.turnedTo(next.at));
  }, [announce]);

  const leafRef = useRef<HTMLDivElement | null>(null);
  // A new page is read from its top, or from the line it was opened for.
  useLayoutEffect(() => {
    const leaf = leafRef.current;
    if (!leaf || !page) return;
    const lit = page.anchor !== null ? leaf.querySelector<HTMLElement>(`[data-line="${page.anchor}"]`) : null;
    if (lit) leaf.scrollTop = Math.max(0, lit.offsetTop - leaf.clientHeight / 3);
    else leaf.scrollTop = 0;
  }, [page, lines?.read]);
  // Turning the page takes the old one away with whatever had focus on it: the keys stay on the page, on the control
  // that turns the same way when there is one, so the next press turns again.
  const turnedBy = useRef<'earlier' | 'later' | null>(null);
  useLayoutEffect(() => {
    const side = turnedBy.current;
    turnedBy.current = null;
    const active = document.activeElement;
    if (active && active !== document.body && active.isConnected) return;
    const turn = leafRef.current?.querySelector<HTMLElement>('.m-leaf-turn');
    const target = (side ? turn?.querySelector<HTMLElement>(`.${side}`) : null)
      ?? turn?.querySelector<HTMLElement>('button') ?? leafRef.current?.querySelector<HTMLElement>('.m-leaf');
    target?.focus({ preventScroll: true });
  }, [page?.talkId]);

  const pickHit = (hit: Hit) => {
    setPicked({ talkId: hit.talkId, lineId: hit.lineId });
    const target = byId.get(hit.talkId);
    if (target) turnTo(target, hit.lineId);
    setFar(false);
  };

  const opens = useRef(new Map<number, HTMLButtonElement>());
  const openRef = useCallback((lineId: number) => (node: HTMLButtonElement | null) => {
    if (node) opens.current.set(lineId, node); else opens.current.delete(lineId);
  }, []);
  const moreRef = useRef<HTMLElement | null>(null);
  const openSource = (line: Line | null, edge: 'start' | 'end' = 'start') => {
    if (!page) return;
    moreRef.current = document.activeElement as HTMLElement | null;
    setOpened({ talkId: page.talkId, lineId: line?.id ?? null, edge: line ? null : edge, back: line?.id ?? null });
  };
  const closeSource = () => {
    const back = opened?.back ?? null;
    setOpened(null);
    // Focus goes back to what opened the source, once the page is live again.
    window.requestAnimationFrame(() => {
      const target = (back !== null ? opens.current.get(back) : null) ?? moreRef.current;
      target?.focus({ preventScroll: true });
    });
  };

  const findRef = useRef<HTMLInputElement | null>(null);
  useImperativeHandle(ref, () => ({
    unwind: () => {
      if (opened) { closeSource(); return true; }
      if (far) { setFar(false); return true; }
      return false;
    },
    focusFind: () => { setFar(false); findRef.current?.focus(); findRef.current?.select(); },
  }));

  // Left and right turn the page, when the keys are not writing somewhere.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
      const target = event.target instanceof Element ? event.target : null;
      if (target?.closest('input, textarea, select, [contenteditable="true"], [role="slider"]')) return;
      if (opened) return;
      if (event.key === 'ArrowLeft' && earlier) { event.preventDefault(); turnTo(earlier); }
      else if (event.key === 'ArrowRight' && later) { event.preventDefault(); turnTo(later); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [earlier, later, opened, turnTo]);

  const figureRef = useRef<HTMLDivElement | null>(null);
  const size = useSize(figureRef);
  const lit = useMemo(() => new Set(query && search ? search.hits.map((hit) => hit.talkId) : []), [query, search]);

  const read = lines && page && lines.talkId === page.talkId ? lines.read : null;
  const leafState = !read ? { status: 'loading' as const }
    : !read.ok ? { status: 'failed' as const, gone: read.error.kind === 'gone' }
      : {
        status: 'ready' as const,
        window: windowOf(read.value, page!.anchor, page!.fromEnd),
        lineMissing: page!.anchor !== null && !read.value.some((line) => line.id === page!.anchor),
      };
  // Beside its point when stepped back: the line the page was opened on, or the first thing said that day.
  const calloutLine = useMemo(() => {
    if (!read?.ok || !page) return null;
    const line = read.value.find((l) => l.id === page.anchor) ?? read.value[0];
    const text = line ? (line.who === 'her' ? line.zh ?? line.said : line.said) : null;
    return text && text.length > 40 ? `${text.slice(0, 39)}…` : text;
  }, [read, page]);
  const sourceTalk = opened ? byId.get(opened.talkId) ?? null : null;
  const sourceRead = opened && lines?.talkId === opened.talkId ? lines.read : null;
  const sourceState = !sourceRead ? { status: 'loading' as const }
    : !sourceRead.ok ? { status: 'failed' as const, gone: sourceRead.error.kind === 'gone' }
      : { status: 'ready' as const, lines: sourceRead.value };

  return (
    <div className="m-words" data-far={far || undefined} data-source={opened ? 'open' : undefined}>
      <Days
        talks={talks}
        talksFailed={talksFailed}
        current={page?.talkId ?? null}
        term={term}
        search={search}
        picked={picked}
        identity={scope.identityMode}
        inputRef={findRef}
        onTerm={(next, isComposing) => { composing.current = isComposing; setTerm(next); if (!next) setPicked(null); }}
        onPickTalk={(next) => { setPicked(null); setFar(false); turnTo(next); }}
        onPickHit={pickHit}
        onPeek={setPeek}
        onRetry={() => { if (query) setSearchTick((n) => n + 1); else setTalksTick((n) => n + 1); }}
      />
      <div className="m-read" data-testid="memory-read" inert={far || undefined}>
        <div ref={leafRef} className="m-read-scroll" inert={opened ? true : undefined} aria-hidden={opened ? true : undefined}>
          {talk ? (
            <Leaf
              key={talk.id}
              talk={talk}
              identity={scope.identityMode}
              state={leafState}
              term={query}
              lit={page?.anchor ?? null}
              earlier={earlier}
              later={later}
              scopeLabel={scopeLabel}
              from={page?.from ?? null}
              now={now}
              onTurn={(next, side) => { turnedBy.current = side; turnTo(next); }}
              onOpen={openSource}
              onRetry={() => setLinesTick((n) => n + 1)}
              openRef={openRef}
            />
          ) : talks && !talks.length ? <p className="m-leaf-state m-empty" data-testid="memory-empty">{copy.empty}</p>
            : talksFailed ? null : <p className="m-leaf-state" role="status">{copy.loading}</p>}
        </div>
        {opened && sourceTalk ? (
          <Source
            talk={sourceTalk}
            identity={scope.identityMode}
            lineId={opened.lineId}
            edge={opened.edge}
            state={sourceState}
            term={query}
            scopeLabel={scopeLabel}
            onBack={closeSource}
            onRetry={() => setLinesTick((n) => n + 1)}
          />
        ) : null}
      </div>
      <div className="m-figure" data-testid="memory-figure">
        <div className="m-figure-bar">
          <button type="button" className="m-key m-far" data-testid="memory-far" aria-pressed={far} onClick={() => setFar((was) => !was)}>
            <svg viewBox="0 0 14 14" width="13" height="13" aria-hidden="true">
              {far ? <path d="M5.5 1.5v4h-4M8.5 12.5v-4h4M1.5 5.5l4-4M12.5 8.5l-4 4" /> : <path d="M1.5 5.5v-4h4M12.5 8.5v4h-4M1.5 1.5l4 4M12.5 12.5l-4-4" />}
            </svg>
            <span>{far ? copy.near : copy.far}</span>
          </button>
        </div>
        <div ref={figureRef} className="m-figure-draw">
          <Shape
            talks={talks}
            scope={scope}
            current={page?.talkId ?? null}
            lit={lit}
            peek={peek}
            line={calloutLine}
            width={size.width}
            height={size.height}
            reducedMotion={reducedMotion}
            hidden={!shown}
            far={far}
            onPick={(talkId) => { const next = byId.get(talkId); if (next) { setFar(false); turnTo(next); } }}
          />
        </div>
      </div>
    </div>
  );
});
