import {
  useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode,
} from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { useExitPresence } from './useExitPresence';
import { useWritingReturn } from './focusHandoff';
import { Tip } from './Tip';
import { AbilityGlyph } from './composer/glyphs';
import { accessWords, isChatModel } from './providerCatalog';
import { gearOutline } from './drafting';
import { consoleParts } from './consoleFrame';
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
/** The deck as the console's drawer: its sides on the console's, its foot on the bar (`bottom`), at least as tall as the
 *  field it covers (`floor`); `lift`, how far it stands above the console; `keyX`/`keyW`, the key it came from. */
interface Frame { left: number; right: number; bottom: number; floor: number; lift: number; keyX: number; keyW: number }

const CURRENT = '\u0000current';
/** A connection's tile in the strip, with its gap. */
const TILE = 38;
/** 「管理连接…」: a small wheel cut like the sheet's other gears (the 系统 dial, the send key's bezel). */
const GEAR = gearOutline(8, 4.4);

/**
 * The model deck (v0.2 design session 12-09; U: the old picker was poor to use). Two parts, the way the tools that
 * do this well lay it out (T3 Code's provider rail, a command palette's keys):
 *
 * - a strip under the search with every connection, its browsed one named at the strip's end: the one in use is
 *   dotted, a browsed one is underlined by a sliding tab, one without its key keeps a quiet key on its tile and says so
 *   only when you look at it; it runs across, as ← → walk it, and costs the list no height;
 * - one-line rows under it, for the browsed connection, or for every connection while you type — a model of another
 *   connection is chosen in one step (connection and model together).
 *
 * In the composer it is the console's own drawer: as wide as the console, laid over its field with its foot on the
 * bar, the console's frame risen to hold it; the key it came from stays in sight under it, lit, and the panel never
 * leaves the window.
 *
 * It says as little as it can ("ui要做到不言自明，小字有些太多了"): no key legend, no spec line; the request
 * ID and what a model can do are read out with its row and drawn as marks. Keys: type to search; ↑ ↓ move; ↵ choose;
 * ← → change the browsed connection while the search is empty; hold Ctrl to see 1–9 and press one. The accessible
 * contract stays: button「模型」→ listbox「模型」→ options named by label.
 */
export function ModelPicker({
  value, options, onChange, disabled = false, sourceId, sourceName, sourceMark, otherSources = [], onSource, onNeedsKey,
  onManage, title, refresh, head,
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
  /** Laid into the panel's top. */
  head?: ReactNode;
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
  const [glide, setGlide] = useState<{ top: number; height: number } | null>(null);
  // The row the pointer last marked, and in which list: it is under the pointer already, so the list holds still for it.
  const pointed = useRef<{ row: number; list: string } | null>(null);
  const deckRef = useRef<HTMLDivElement>(null);
  const [frame, setFrame] = useState<Frame | null>(null);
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
  const listKey = q ? `q${q}` : `l${browseId}`;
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
    pointed.current = null;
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

  // In the composer the deck takes the console's width, stands on its bar and covers its field; the console's frame
  // rises by what the deck stands above the field, so the drawer is held in it.
  useLayoutEffect(() => {
    if (!presence.shown) return undefined;
    const measure = () => {
      const root = rootRef.current;
      const parts = consoleParts(root);
      if (!root || !parts) { setFrame(null); return; }
      const box = parts.frame.getBoundingClientRect();
      const bar = parts.bar.getBoundingClientRect();
      const key = triggerRef.current?.getBoundingClientRect();
      const at = root.getBoundingClientRect();
      const floor = Math.round(bar.top - box.top);
      const next: Frame = {
        left: box.left - at.left, right: at.right - box.right, bottom: at.bottom - bar.top, floor,
        lift: Math.max(0, (deckRef.current?.offsetHeight ?? floor) - floor),
        keyX: key ? key.left - box.left : 0, keyW: key?.width ?? 0,
      };
      setFrame((was) => (was && (Object.keys(next) as (keyof Frame)[]).every((k) => was[k] === next[k]) ? was : next));
    };
    measure();
    const deck = deckRef.current;
    const sized = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (deck) sized?.observe(deck);
    window.addEventListener('resize', measure);
    return () => { sized?.disconnect(); window.removeEventListener('resize', measure); };
  }, [presence.shown]);
  // The frame stays up while the deck is open and comes down as it goes.
  useLayoutEffect(() => {
    const el = consoleParts(rootRef.current)?.frame;
    if (!el || !open || !frame) return undefined;
    el.style.setProperty('--c2-lift', `${frame.lift}px`);
    return () => { el.style.removeProperty('--c2-lift'); };
  }, [open, frame]);

  // The highlight glides between rows, and the list scrolls only itself to keep it in view.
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
    const underPointer = pointed.current?.row === active && pointed.current.list === listKey;
    if (body && body.clientHeight && !underPointer) {
      // Measured in the body's own scroll box: offsets would also count the search and the strip above it.
      const top = el.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop;
      // The first row brings back the top, with whatever head sits over it.
      if (active <= 0) body.scrollTop = 0;
      else if (top < body.scrollTop) body.scrollTop = top - 4;
      else if (top + el.offsetHeight > body.scrollTop + body.clientHeight) body.scrollTop = top + el.offsetHeight - body.clientHeight + 4;
    }
  }, [active, rows, presence.shown, browseId, listKey]);

  const goBrowse = (index: number) => {
    const next = conns[(index + conns.length) % conns.length];
    if (!next || next.id === browseId) return;
    setDir(conns.indexOf(next) > browseIndex ? 1 : -1);
    setBrowse(next.id);
    setQuery('');
    setTyped(true);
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
    else if (event.key === 'ArrowDown') { event.preventDefault(); pointed.current = null; setActive((i) => Math.min(rows.length - 1, i + 1)); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); pointed.current = null; setActive((i) => Math.max(0, i - 1)); }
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
          className={`ws2-picker-pop ws2-deck${presence.leaving ? ' leaving' : ''}${typed ? '' : ' cascade'}${held ? ' is-held' : ''}${frame ? ' is-drawer' : ''}`}
          style={frame ? {
            left: frame.left, right: frame.right, bottom: frame.bottom, width: 'auto', minHeight: frame.floor,
            '--key-x': `${frame.keyX}px`, '--key-w': `${frame.keyW}px`,
          } as CSSProperties : undefined}
          onKeyDown={onKeyDown}
          onKeyUp={(event) => { if (event.key === 'Control' || event.key === 'Meta') setHeld(false); }}
          inert={presence.leaving}
          aria-hidden={presence.leaving || undefined}
          onAnimationEnd={(e) => { if (presence.leaving && /^ws2-(pick|drawer)-out$/.test(e.animationName)) presence.done(); }}
        >
          <div className="ws2-picker-searchrow">
            <input
              ref={searchRef}
              className="ws2-picker-search"
              aria-label="搜索模型"
              aria-controls={listId}
              aria-activedescendant={rows.length && !presence.leaving ? optionId(Math.min(active, rows.length - 1)) : undefined}
              placeholder="搜索模型"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setTyped(true); setActive(0); }}
            />
            {onManage && (
              <Tip label="管理连接…" side="top">
                <button type="button" className="ws2-picker-refresh ws2-deck-gear" aria-label="管理连接…" onClick={() => { close('none'); onManage(); }}>
                  <svg viewBox="-8 -8 16 16" aria-hidden="true"><path d={GEAR} /><circle r="1.9" /></svg>
                </button>
              </Tip>
            )}
            {refresh && (
              <Tip label={refresh.loading ? '正在刷新模型列表' : refresh.failure ?? '刷新模型列表'} side="top">
                <button
                  type="button"
                  className={`ws2-picker-refresh${refresh.loading ? ' is-loading' : ''}${refresh.failure ? ' is-failed' : ''}`}
                  aria-label="刷新模型列表"
                  disabled={refresh.disabled || refresh.loading}
                  onClick={refresh.onRefresh}
                >
                  <span aria-hidden="true">↻</span>
                </button>
              </Tip>
            )}
          </div>
          {refresh?.failure && <p className="ws2-picker-note" role="status">{refresh.failure}</p>}
          {head}
          <div className="ws2-deck-main">
            {conns.length > 1 && (
              <div className="ws2-deck-rail" role="group" aria-label="连接">
                <span className={`ws2-deck-tab${q ? ' is-off' : ''}`} aria-hidden="true" style={{ transform: `translateX(${browseIndex * TILE}px)` }} />
                {conns.map((conn, i) => (
                  <Tip key={conn.id} label={conn.name} side="top">
                    <button
                      type="button"
                      className={`ws2-deck-tile${conn.current ? ' is-current' : ''}${conn.needsKey ? ' needs-key' : ''}${conn.locked ? ' is-locked' : ''}`}
                      style={{ '--i': i } as CSSProperties}
                      aria-label={conn.name}
                      aria-pressed={!q && conn.id === browseId}
                      aria-description={conn.current ? '正在使用' : conn.needsKey ? accessWords(conn.id).short : conn.locked ? '回复中暂不可切换' : undefined}
                      onClick={() => { goBrowse(i); searchRef.current?.focus({ preventScroll: true }); }}
                    >
                      {conn.mark ?? <span className="ws2-deck-initial" aria-hidden="true">{conn.name.slice(0, 1)}</span>}
                      {conn.needsKey && (
                        <svg className="key" viewBox="0 0 10 10" aria-hidden="true"><circle cx="3.2" cy="3.2" r="2.1" /><path d="M4.7 4.7 8.8 8.8M7 7l1-1M8 8l.9-.9" /></svg>
                      )}
                    </button>
                  </Tip>
                ))}
                {!q && (
                  <span className="ws2-deck-name" key={`n${browseId}`} data-dir={dir}>
                    {browsed.name}
                    {browsed.locked && <small className="ws2-deck-using is-locked">回复中暂不可切换</small>}
                  </span>
                )}
              </div>
            )}
            <div className="ws2-picker-body" ref={bodyRef}>
              {!q && conns.length === 1 && (
                <div className="ws2-picker-group" key={`h${browseId}`} data-dir={dir}>
                  {browsed.mark}{browsed.name}
                  {browsed.locked && <small className="ws2-deck-using is-locked">回复中暂不可切换</small>}
                </div>
              )}
              {!q && browsed.needsKey ? (
                <div className="ws2-deck-keyless" key={`k${browseId}`} data-dir={dir}>
                  <span className="big" aria-hidden="true">{browsed.mark}</span>
                  <button type="button" className="ws2-deck-cta" onClick={() => toKey(browsed)}>
                    <svg viewBox="0 0 12 12" aria-hidden="true"><circle cx="3.8" cy="3.8" r="2.4" /><path d="M5.5 5.5 10.6 10.6M8.6 8.6l1.2-1.2M9.8 9.8l1-1" /></svg>
                    {accessWords(browsed.id).act}
                  </button>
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
                    const header = q && conn.id !== lastConn ? conn : null;
                    lastConn = conn.id;
                    const off = Boolean(option.disabled || conn.locked);
                    const selected = conn.current && option.value === value;
                    return [
                      header && (
                        <li key={`g${conn.id}`} role="presentation" className="ws2-picker-group is-inline">{conn.mark}{conn.name}</li>
                      ),
                      <li
                        key={`${conn.id}\u0000${option.value}`}
                        id={optionId(i)}
                        data-row={i}
                        style={{ '--i': Math.min(i, PICKER_CASCADE_CAP) } as CSSProperties}
                        role="option"
                        aria-selected={selected}
                        aria-disabled={off ? 'true' : undefined}
                        aria-description={[option.hint, marksDescription(option.marks), conn.locked && '回复中暂不可切换'].filter(Boolean).join(' · ') || undefined}
                        className={`${i === Math.min(active, rows.length - 1) ? 'active' : ''}${off ? ' disabled' : ''}`}
                        onMouseMove={() => { if (active !== i) { pointed.current = { row: i, list: listKey }; setActive(i); } }}
                        onPointerEnter={(event) => {
                          const label = event.currentTarget.querySelector<HTMLElement>('.label');
                          if (label) label.title = label.scrollWidth > label.clientWidth ? option.label : '';
                        }}
                        onClick={() => choose(row)}
                      >
                        <span className="label">{option.label}</span>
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
          </div>
        </div>
      )}
    </div>
  );
}
