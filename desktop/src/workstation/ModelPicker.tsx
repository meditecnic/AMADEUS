import {
  useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode,
} from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { useExitPresence } from './useExitPresence';
import { useWritingReturn } from './focusHandoff';
import { Tip } from './Tip';
import { AbilityGlyph } from './composer/glyphs';
import { accessWords, isChatModel } from './providerCatalog';
import './modelDeck.css';

/** Options past this index enter together, so a long catalog finishes its cascade promptly. */
export const PICKER_CASCADE_CAP = 8;

/** `hint` is the request ID when it differs from the name: shown on the spec line, never part of the name. `marks`
 *  are what the model can do: engraved beside the name and read out with it — a capability,
 *  never a verdict on the model (the menu lists the vendor's models alike, nothing folded, nothing marked
 *  「未评估」). `context` is the context window in tokens, when the catalog knows it. */
export interface PickerOption {
  value: string; label: string; triggerLabel?: string; disabled?: boolean; hint?: string;
  marks?: { vision: boolean; web: boolean; thinking: boolean };
  context?: number | null;
}

export function marksDescription(marks: PickerOption['marks']): string | undefined {
  if (!marks) return undefined;
  const can = [marks.vision && '看图', marks.web && '联网', marks.thinking && '思考'].filter(Boolean);
  return can.length ? `能${can.join('、')}` : '只读文字';
}
/** Another connection. A ready one is browsed in the panel with its models (`models`; else the one it would answer
 *  with, `model`); one without a key shows where the key is filled in. */
export interface PickerSource {
  id: string; name: string; model?: string; mark?: ReactNode; needsKey?: boolean; locked?: boolean; models?: PickerOption[];
}
export interface PickerRefresh { onRefresh: () => void; loading: boolean; disabled: boolean; failure?: string | null }

interface Conn {
  id: string; name: string; mark?: ReactNode; current: boolean; needsKey: boolean; locked: boolean; models: PickerOption[];
}
interface Row { conn: Conn; option: PickerOption }

const CURRENT = '\u0000current';

/** How much of a name says again what the one above it said, before and after what is its own: names in a long list
 *  are told apart by the rest. Whole words only. */
export function saidAbove(label: string, above: string | undefined): [number, number] {
  if (!above || above === label) return [0, 0];
  const joint = /[\s\-_./:·]/;
  let head = 0;
  while (head < label.length && head < above.length && label[head] === above[head]) head += 1;
  while (head > 0 && !joint.test(label[head - 1])) head -= 1;
  let tail = 0;
  while (tail < label.length - head && tail < above.length - head && label[label.length - 1 - tail] === above[above.length - 1 - tail]) tail += 1;
  while (tail > 0 && !joint.test(label[label.length - tail])) tail -= 1;
  if (head + tail >= label.length) return [0, 0];
  return [head >= 3 ? head : 0, tail >= 3 ? tail : 0];
}
/** Below this many names there is nothing to look for. */
const LONG = 6;

/**
 * The models, set out as a page of the log (v0.2 design session 12-27). Nothing is laid over the conversation: the log
 * steps back (conversation.css) and the names stand on the same wall, on the log's own measures. In the margin, where
 * the log says who is speaking, are the connections; inside the rule the diamond that marks her lines marks the model in
 * use; the names start where the words on the composer start. What is being written stays in sight below.
 *
 * - What a connection has goes down from the line of its own name.
 * - One mark each: in use, the diamond; pointed at, a wash along the row with its stretch of the rule lit. What a model
 *   can do shows on the row pointed at.
 * - The search stands at the foot, next to the composer, where it stays put while the names above it thin out.
 *
 * It says as little as it can ("ui要做到不言自明，小字有些太多了"). Keys: type to search; ↑ ↓ move; ↵ choose; ← → change
 * the connection looked at while the search is empty; hold Ctrl to see 1–9 and press one. The accessible contract stays:
 * button「模型」→ listbox「模型」→ options named by label; group「连接」→ a button per connection.
 */
export function ModelPicker({
  value, options, onChange, disabled = false, sourceId, sourceName, sourceMark, otherSources = [], onSource, onNeedsKey,
  onManage, title, refresh,
}: {
  value: string;
  options: PickerOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  sourceId?: string;
  sourceName: string;
  sourceMark?: ReactNode;
  otherSources?: PickerSource[];
  /** Another connection was chosen, with the model picked from it (absent: its own default). */
  onSource?: (id: string, model?: string) => void;
  onNeedsKey?: (id: string) => void;
  onManage?: () => void;
  title?: string;
  refresh?: PickerRefresh;
}) {
  const [open, setOpen] = useState(false);
  const [hushed, setHushed] = useState(false);
  const [query, setQuery] = useState('');
  // Typing filters in place; only the opening plays the cascade.
  const [typed, setTyped] = useState(false);
  const [browse, setBrowse] = useState(CURRENT);
  const prevSourceRef = useRef(sourceId);
  useEffect(() => {
    if (prevSourceRef.current !== sourceId) {
      prevSourceRef.current = sourceId;
      setBrowse(sourceId ?? CURRENT);
    }
  }, [sourceId]);
  const [dir, setDir] = useState(0);
  const [held, setHeld] = useState(false);
  const reducedMotion = useReducedMotion();
  // Selection and Esc commit at once; the panel only plays a shorter, inert exit after them.
  const presence = useExitPresence(open ? true : null, reducedMotion);
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const deckRef = useRef<HTMLDivElement>(null);
  const [glide, setGlide] = useState<{ top: number; height: number } | null>(null);
  // Where the pointer was last seen. A list that moves under a resting pointer is not a pointer that moved.
  const pointer = useRef({ x: -1, y: -1 });
  const moved = useRef<'keys' | 'pointer'>('keys');
  const listId = useId();
  const current = options.find((option) => option.value === value);

  const conns = useMemo<Conn[]>(() => [
    { id: sourceId ?? CURRENT, name: sourceName, mark: sourceMark, current: true, needsKey: false, locked: false, models: options },
    ...(onSource ? otherSources.filter((source) => !source.needsKey) : []).map((source) => ({
      id: source.id, name: source.name, mark: source.mark, current: false, needsKey: false, locked: Boolean(source.locked),
      models: source.models?.length ? source.models : [{ value: source.model ?? '', label: source.model || '默认模型' }],
    })),
    ...otherSources.filter((source) => source.needsKey && (onNeedsKey || onSource)).map((source) => ({
      id: source.id, name: source.name, mark: source.mark, current: false, needsKey: true, locked: false, models: [],
    })),
  ], [sourceId, sourceName, sourceMark, options, otherSources, onSource, onNeedsKey]);
  const browseId = conns.some((conn) => conn.id === browse) ? browse : conns[0].id;
  const browsed = conns.find((conn) => conn.id === browseId)!;
  const browseIndex = conns.indexOf(browsed);

  const visibleModels = (conn: Conn) => conn.models.filter(
    (option) => isChatModel(option.value) || (conn.current && option.value === value),
  );
  const q = query.trim().toLocaleLowerCase();
  const matches = (option: PickerOption) => option.label.toLocaleLowerCase().includes(q) || option.value.toLocaleLowerCase().includes(q);
  const rows = useMemo<Row[]>(() => (q
    ? conns.filter((conn) => !conn.needsKey).flatMap((conn) => conn.models.filter(matches).map((option) => ({ conn, option })))
    : visibleModels(browsed).map((option) => ({ conn: browsed, option }))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  ), [q, conns, browsed, value]);
  const shown = rows[Math.min(active, rows.length - 1)];
  const optionId = (i: number) => `${listId}-o${i}`;

  const writing = useWritingReturn();
  /** Where focus goes once it is shut: `key`, its key (or the line it was opened from); `line`, that line if any;
   *  `none`, nowhere (a click elsewhere, or a sheet opening, takes it). */
  const close = (to: 'key' | 'line' | 'none' = 'key') => {
    setOpen(false);
    setHeld(false);
    if (to === 'key') writing.back(triggerRef.current);
    else if (to === 'line') writing.back();
    else writing.clear();
  };
  const openPicker = () => {
    setQuery('');
    setTyped(false);
    setBrowse(sourceId ?? CURRENT);
    setDir(0);
    setOpen(true);
  };
  useEffect(() => {
    if (!open) return undefined;
    const selected = Math.max(0, visibleModels(conns[0]).findIndex((option) => option.value === value));
    moved.current = 'keys';
    setActive(selected);
    // The picker sits inside the clipped `.ws2` root; a plain focus() would scroll that root.
    searchRef.current?.focus({ preventScroll: true });
    const onDown = (event: MouseEvent) => { if (!rootRef.current?.contains(event.target as Node)) close('none'); };
    const onBlur = () => setHeld(false);
    document.addEventListener('mousedown', onDown);
    window.addEventListener('blur', onBlur);
    return () => { document.removeEventListener('mousedown', onDown); window.removeEventListener('blur', onBlur); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // The log makes room for as much as the names take; searching does not move it again.
  useLayoutEffect(() => {
    const deck = deckRef.current;
    const composer = deck?.closest<HTMLElement>('form');
    const page = composer?.parentElement;
    if (!open || !deck || !composer || !page) return;
    const room = composer.getBoundingClientRect().top - page.getBoundingClientRect().top;
    if (room > 0) deck.style.setProperty('--room', `${Math.floor(room - 36)}px`);
    const name = deck.querySelector<HTMLElement>('.ws2-deck-conn[aria-pressed="true"]');
    const rail = name?.parentElement;
    deck.style.setProperty('--from', `${name && rail ? name.offsetTop - rail.scrollTop - parseFloat(getComputedStyle(rail).paddingTop || '0') : 0}px`);
    const height = deck.offsetHeight;
    deck.style.minHeight = `${height}px`;
    page.style.setProperty('--deck', `${height + 12}px`);
  }, [open, browseId]);
  useLayoutEffect(() => {
    const page = deckRef.current?.closest('form')?.parentElement;
    if (!open || !page) return undefined;
    page.dataset.choosing = '';
    return () => { delete page.dataset.choosing; };
  }, [open]);

  // The highlight glides between rows. The keys and the search bring their row into view; the pointer is on it already.
  useLayoutEffect(() => {
    if (!presence.shown) return;
    const list = listRef.current;
    const el = list?.querySelector<HTMLElement>(`[data-row="${Math.min(active, rows.length - 1)}"]`);
    if (!el || !list) { setGlide((was) => (was === null ? was : null)); return; }
    const top = el.offsetTop;
    const height = el.offsetHeight;
    // Props arrive as fresh arrays each render: only a real move is a new state.
    setGlide((was) => (was && was.top === top && was.height === height ? was : { top, height }));
    const body = bodyRef.current;
    if (!body?.clientHeight || moved.current === 'pointer') return;
    // The names run out under a soft edge at both ends (modelDeck.css): the row is brought clear of it.
    const edge = 16;
    const at = el.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop;
    if (at - edge < body.scrollTop) body.scrollTop = at - edge;
    else if (at + height + edge > body.scrollTop + body.clientHeight) body.scrollTop = at + height + edge - body.clientHeight;
  }, [active, rows, presence.shown, browseId]);

  const goBrowse = (index: number) => {
    const next = conns[(index + conns.length) % conns.length];
    if (!next || next.id === browseId) return;
    setDir(conns.indexOf(next) > browseIndex ? 1 : -1);
    setBrowse(next.id);
    setQuery('');
    setTyped(true);
    moved.current = 'keys';
    setActive(Math.max(0, next.current ? visibleModels(next).findIndex((option) => option.value === value) : 0));
  };
  const choose = (row: Row | undefined) => {
    if (!row || row.option.disabled || row.conn.locked || row.conn.needsKey) return;
    if (row.conn.current) {
      close();
      if (row.option.value !== value) onChange(row.option.value);
      return;
    }
    close('line');
    onSource?.(row.conn.id, row.option.value || undefined);
  };
  const toKey = (conn: Conn) => { close('none'); (onNeedsKey ?? onSource)?.(conn.id); };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) {
      if (event.key === 'Enter' || event.key === 'Escape') event.stopPropagation();
      return;
    }
    if (event.key === 'Control' || event.key === 'Meta') { setHeld(true); return; }
    if ((event.ctrlKey || event.metaKey) && /^[1-9]$/.test(event.key)) {
      event.preventDefault();
      choose(rows[Number(event.key) - 1]);
      return;
    }
    const inText = event.target instanceof HTMLInputElement;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    else if (event.key === 'ArrowDown') { event.preventDefault(); moved.current = 'keys'; setActive((i) => Math.min(rows.length - 1, i + 1)); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); moved.current = 'keys'; setActive((i) => Math.max(0, i - 1)); }
    else if ((event.key === 'ArrowLeft' || event.key === 'ArrowRight') && !q && conns.length > 1 && (inText || event.target instanceof HTMLButtonElement || event.target === listRef.current)) {
      event.preventDefault();
      goBrowse(browseIndex + (event.key === 'ArrowRight' ? 1 : -1));
      if (!inText) searchRef.current?.focus({ preventScroll: true });
    } else if (event.key === 'Enter' && !(event.target instanceof HTMLButtonElement)) { event.preventDefault(); choose(shown); }
  };

  let lastConn: string | null = null;

  return (
    <div
      className={`ws2-picker${open ? ' open' : ''}`}
      ref={rootRef}
      onBlur={(event) => { if (open && !rootRef.current?.contains(event.relatedTarget as Node | null)) close('none'); }}
    >
      <Tip label={open || hushed ? undefined : title} side="top" align="end">
      <button
        type="button"
        ref={triggerRef}
        className="ws2-picker-trigger"
        aria-label="模型"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-description={title}
        disabled={disabled}
        onPointerLeave={() => setHushed(false)}
        onPointerDown={writing.mark}
        onClick={(event) => { setHushed(true); if (!event.detail) writing.clear(); if (open) close(); else openPicker(); }}
      >
        {sourceMark}
        <span className="name">{current?.triggerLabel ?? current?.label ?? (value || '选择模型')}</span>
      </button>
      </Tip>
      {presence.shown && (
        <div
          ref={deckRef}
          tabIndex={-1}
          data-conn={q ? undefined : browsed.name}
          className={`ws2-picker-pop ws2-deck${presence.leaving ? ' leaving' : ''}${typed ? '' : ' cascade'}${held ? ' is-held' : ''}`}
          onKeyDown={onKeyDown}
          onKeyUp={(event) => { if (event.key === 'Control' || event.key === 'Meta') setHeld(false); }}
          inert={presence.leaving}
          aria-hidden={presence.leaving || undefined}
          onAnimationEnd={(e) => { if (presence.leaving && e.animationName === 'ws2-deck-out') presence.done(); }}
        >
          {conns.length > 1 ? (
            <div className="ws2-deck-rail" role="group" aria-label="连接" data-away={q ? '' : undefined}>
              {conns.map((conn, i) => (
                <button
                  key={conn.id}
                  type="button"
                  className={`ws2-deck-conn${conn.current ? ' is-current' : ''}${conn.needsKey ? ' needs-key' : ''}`}
                  title={conn.name}
                  aria-label={conn.name}
                  aria-pressed={!q && conn.id === browseId}
                  aria-description={conn.current ? '正在使用' : conn.needsKey ? accessWords(conn.id).short : conn.locked ? '回复中暂不可切换' : undefined}
                  onClick={() => { goBrowse(i); searchRef.current?.focus({ preventScroll: true }); }}
                >
                  <span className="name">{conn.name}</span>
                  {conn.mark ?? <span className="ws2-deck-initial" aria-hidden="true">{conn.name.slice(0, 1)}</span>}
                </button>
              ))}
            </div>
          ) : (
            <div className="ws2-deck-rail"><p className="ws2-deck-conn is-alone"><span className="name">{browsed.name}</span>{browsed.mark}</p></div>
          )}
          <div className="ws2-picker-body" ref={bodyRef} data-found={q ? '' : undefined}>
            {!q && browsed.locked && <p className="ws2-deck-note">回复中暂不可切换</p>}
            {!q && browsed.needsKey ? (
              <div className="ws2-deck-keyless" key={`k${browseId}`} data-dir={dir}>
                <button type="button" className="ws2-deck-cta" onClick={() => toKey(browsed)}>{accessWords(browsed.id).act}</button>
              </div>
            ) : (
              <ul
                key={q ? 'search' : `l${browseId}`}
                ref={listRef}
                id={presence.leaving ? undefined : listId}
                role="listbox"
                aria-label="模型"
                className="ws2-picker-list"
                data-dir={q ? 0 : dir}
                tabIndex={-1}
              >
                {glide && <li className="ws2-deck-glide" role="presentation" aria-hidden="true" style={{ transform: `translateY(${glide.top}px)`, height: glide.height }} />}
                {rows.length === 0 && <li className="ws2-picker-empty" role="presentation">没有匹配的模型</li>}
                {rows.map((row, i) => {
                  const { option, conn } = row;
                  const above = rows[i - 1]?.conn === conn ? rows[i - 1].option.label : undefined;
                  const [before, after] = rows.length >= LONG ? saidAbove(option.label, above) : [0, 0];
                  const end = option.label.length - after;
                  const header = q && conn.id !== lastConn ? conn : null;
                  lastConn = conn.id;
                  const off = Boolean(option.disabled || conn.locked);
                  const selected = conn.current && option.value === value;
                  return [
                    header && conns.length > 1 && (
                      <li key={`g${conn.id}`} role="presentation" className="ws2-picker-group"><span className="ws2-deck-conn"><span className="name">{conn.name}</span>{conn.mark}</span></li>
                    ),
                    <li
                      key={`${conn.id}\u0000${option.value}`}
                      id={optionId(i)}
                      data-row={i}
                      style={{ '--i': Math.min(rows.length - 1 - i, PICKER_CASCADE_CAP) } as CSSProperties}
                      role="option"
                      aria-selected={selected}
                      aria-disabled={off ? 'true' : undefined}
                      aria-description={[option.hint, marksDescription(option.marks), conn.locked && '回复中暂不可切换'].filter(Boolean).join(' · ') || undefined}
                      className={`${i === Math.min(active, rows.length - 1) ? 'active' : ''}${off ? ' disabled' : ''}`}
                      onMouseMove={(event) => {
                        const { x, y } = pointer.current;
                        pointer.current = { x: event.clientX, y: event.clientY };
                        if (active === i || (x === event.clientX && y === event.clientY)) return;
                        moved.current = 'pointer';
                        setActive(i);
                      }}
                      onPointerEnter={(event) => {
                        const label = event.currentTarget.querySelector<HTMLElement>('.label');
                        if (label) label.title = label.scrollWidth > label.clientWidth ? option.label : '';
                      }}
                      onClick={() => choose(row)}
                    >
                      <span className="label">
                        {before > 0 && <span className="said">{option.label.slice(0, before)}</span>}
                        {option.label.slice(before, end)}
                        {after > 0 && <span className="said">{option.label.slice(end)}</span>}
                      </span>
                      {option.marks && (
                        <span className="marks" aria-hidden="true">
                          {option.marks.vision && <AbilityGlyph kind="vision" on />}
                          {option.marks.web && <AbilityGlyph kind="web" on />}
                          {option.marks.thinking && <AbilityGlyph kind="thinking" on />}
                        </span>
                      )}
                      {i < 9 && <kbd className="ws2-deck-num" aria-hidden="true">{i + 1}</kbd>}
                      {selected && <span className="check" aria-hidden="true" />}
                    </li>,
                  ];
                })}
              </ul>
            )}
          </div>
          {refresh?.failure && <p className="ws2-picker-note" role="status">{refresh.failure}</p>}
          <div className="ws2-picker-searchrow">
            <input
              ref={searchRef}
              className="ws2-picker-search"
              aria-label="搜索模型"
              aria-controls={listId}
              aria-activedescendant={rows.length && !presence.leaving ? optionId(Math.min(active, rows.length - 1)) : undefined}
              placeholder="搜索模型"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setTyped(true); moved.current = 'keys'; setActive(0); }}
            />
            {refresh && (
              <Tip label={refresh.loading ? '正在刷新模型列表' : refresh.failure ?? '刷新模型列表'} side="top">
                <button
                  type="button"
                  className={`ws2-picker-refresh${refresh.loading ? ' is-loading' : ''}${refresh.failure ? ' is-failed' : ''}`}
                  aria-label="刷新模型列表"
                  disabled={refresh.disabled || refresh.loading}
                  onClick={() => {
                    // It is disabled while it loads; the focus would fall out of the panel with it, and shut it.
                    searchRef.current?.focus({ preventScroll: true });
                    refresh.onRefresh();
                  }}
                >
                  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.6-3.7M13.2 2.2v2.6h-2.6" /></svg>
                </button>
              </Tip>
            )}
            {onManage && (
              <Tip label="管理连接…" side="top" align="end">
                <button type="button" className="ws2-picker-refresh" aria-label="管理连接…" onClick={() => { close('none'); onManage(); }}>
                  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.8 5h6.4M12.2 5h2M1.8 11h2M7.8 11h6.4" /><circle cx="10.2" cy="5" r="1.9" /><circle cx="5.8" cy="11" r="1.9" /></svg>
                </button>
              </Tip>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
