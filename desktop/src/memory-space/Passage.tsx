import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { SentExtras } from '../workstation/composer/SentExtras';
import type { KeptVoice } from '../workstation/keptVoices';
import type { DiaryBrowseRow } from './archiveApi';
import { hm, md } from './chartFormat';
import { parseMs } from './chartTime';
import type { ChartScope } from './fetchChart';
import type { Line, Place, Sitting } from './library';
import type { Note, NoteMap } from './notes';
import { slot } from './slots';
import type { VoicePlayer } from './VoicesView';

/** One sitting, set as the conversation sets it: her lines hang from the red rule, yours keep to the right. The line
 *  the reader came for stands at the same height on every page; the rest of the talk is above and below it. */

export type Entry = { id: string; at: number } & ({ line: Line; diary?: undefined } | { diary: DiaryBrowseRow; line?: undefined });

export function entriesOf(lines: readonly Line[], diaries: readonly DiaryBrowseRow[]): Entry[] {
  const entries: Entry[] = lines.map((line) => ({ id: `l${line.id}`, at: line.at, line }));
  for (const diary of diaries) {
    const after = entries.reduce((at, entry, i) => (entry.line && (diary.lastMessageId === null || entry.line.id <= diary.lastMessageId) ? i : at), -1);
    entries.splice(after + 1, 0, { id: `d${diary.diaryId}`, at: parseMs(diary.writtenAt), diary });
  }
  return entries;
}

/** The entry a place names, or the one that stands for its hour: her answer there if there is one. */
export function entryAt(entries: readonly Entry[], place: Place): Entry | null {
  const named = entries.find((entry) => (place.diaryId ? entry.diary?.diaryId === place.diaryId : place.lineId !== undefined && entry.line?.id === place.lineId));
  if (named) return named;
  let best: Entry | null = null;
  for (const entry of entries) if (!best || Math.abs(entry.at - place.at) <= Math.abs(best.at - place.at)) best = entry;
  return best;
}

const ROOM = 60;
const WINDOW = 120;

export const isJapanese = (text: string) => /[぀-ヿ]/.test(text);

function Marked({ text, find }: { text: string; find: string }) {
  if (!find) return text;
  const out: ReactNode[] = [];
  const low = text.toLowerCase();
  const key = find.toLowerCase();
  let from = 0;
  for (let at = low.indexOf(key); at >= 0 && out.length < 40; at = low.indexOf(key, from)) {
    if (at > from) out.push(text.slice(from, at));
    out.push(<mark key={at}>{text.slice(at, at + key.length)}</mark>);
    from = at + key.length;
  }
  out.push(text.slice(from));
  return out;
}

export function Passage({
  sitting, entries, here, held, notes, voices, player, scope, name, find, reduced, scrollRef, resume, onHere, onHold, onNote, onGo, turnRef,
}: {
  sitting: Sitting;
  entries: readonly Entry[];
  here: string | null;
  /** Kept to be read beside other days. */
  held: string | null;
  notes: NoteMap;
  voices: ReadonlyMap<string, KeptVoice>;
  player: VoicePlayer;
  scope: ChartScope;
  name: string;
  find: string;
  reduced: boolean;
  scrollRef: { current: HTMLDivElement | null };
  /** Where the line stood when this page was left, to put it back exactly there. */
  resume: number | null;
  onHere: (entry: Entry) => void;
  onHold: (entry: Entry) => void;
  onNote: (note: Note) => void;
  onGo: (place: Place) => void;
  /** Past the first or last line: the keyboard goes on to the page before or after. */
  turnRef: { current: (by: -1 | 1) => void };
}) {
  const hereIndex = Math.max(0, entries.findIndex((entry) => entry.id === here));
  const [span, setSpan] = useState(() => ({ from: Math.max(0, hereIndex - ROOM), to: Math.min(entries.length, hereIndex + ROOM) }));
  const listRef = useRef<HTMLOListElement>(null);
  const [unfolded, setUnfolded] = useState<string | null>(null);
  const [fault, setFault] = useState<{ id: string; text: string } | null>(null);
  // What must not move when something above it grows: the line being read, at the height it has now.
  const anchor = useRef<{ id: string; y: number } | null>(null);
  const shown = entries.length > WINDOW ? entries.slice(span.from, span.to) : entries;

  const lineOf = (id: string) => listRef.current?.querySelector<HTMLElement>(`[data-entry="${CSS.escape(id)}"]`) ?? null;
  const [pads, setPads] = useState<{ top: number; bottom: number }>({ top: 0, bottom: 0 });

  useLayoutEffect(() => {
    const box = scrollRef.current;
    const list = listRef.current;
    if (!box || !list) return undefined;
    const settle = (first: boolean) => {
      const h = box.clientHeight;
      const target = resume !== null && first ? resume : Math.round(h * .36);
      const el = here ? lineOf(here) : null;
      const padded = parseFloat(list.style.paddingTop) || 0;
      const content = list.offsetHeight - padded - (parseFloat(list.style.paddingBottom) || 0);
      if (content <= h - 104) {
        // The whole talk fits: nothing scrolls, and the line stands as near its height as the talk allows.
        const top = Math.max(28, Math.min(target - ((el?.offsetTop ?? padded) - padded), h - 76 - content));
        list.style.paddingTop = `${top}px`;
        list.style.paddingBottom = '0px';
        setPads((was) => (was.top === top && was.bottom === 0 ? was : { top, bottom: 0 }));
        return;
      }
      const top = Math.max(28, target - 40);
      const bottom = Math.max(96, h - target - 80);
      setPads((was) => (was.top === top && was.bottom === bottom ? was : { top, bottom }));
      list.style.paddingTop = `${top}px`;
      list.style.paddingBottom = `${bottom}px`;
      if (first && el) { box.scrollTop = el.offsetTop - target; anchor.current = { id: el.dataset.entry!, y: target }; return; }
      const kept = anchor.current && lineOf(anchor.current.id);
      if (kept) box.scrollTop = kept.offsetTop - anchor.current!.y;
    };
    list.style.paddingTop = '0px';
    list.style.paddingBottom = '0px';
    settle(true);
    if (typeof ResizeObserver === 'undefined') return undefined;
    let ready = false;
    const observer = new ResizeObserver(() => { if (ready) settle(false); ready = true; });
    observer.observe(box);
    for (const child of list.children) observer.observe(child);
    return () => observer.disconnect();
    // Settles once per page; moving within it is the reader's.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sitting.key, span.from, span.to]);

  const onScroll = () => {
    const box = scrollRef.current;
    if (!box) return;
    const el = here ? lineOf(here) : null;
    if (el) anchor.current = { id: here!, y: el.offsetTop - box.scrollTop };
    if (entries.length <= WINDOW) return;
    const near = 600;
    const from = box.scrollTop < near && span.from > 0 ? Math.max(0, span.from - ROOM) : span.from;
    const to = box.scrollHeight - box.scrollTop - box.clientHeight < near && span.to < entries.length ? Math.min(entries.length, span.to + ROOM) : span.to;
    if (from !== span.from || to !== span.to) {
      // Anchor on something that stays: the first line in view.
      const seen = [...(listRef.current?.children ?? [])].find((child) => (child as HTMLElement).offsetTop >= box.scrollTop) as HTMLElement | undefined;
      if (seen?.dataset.entry) anchor.current = { id: seen.dataset.entry, y: seen.offsetTop - box.scrollTop };
      setSpan({ from, to });
    }
  };

  const step = (by: -1 | 1) => {
    const next = entries[hereIndex + by];
    if (!next) { turnRef.current(by); return; }
    onHere(next);
    const el = lineOf(next.id);
    const box = scrollRef.current;
    if (!el || !box) return;
    el.focus({ preventScroll: true });
    const y = el.offsetTop - box.scrollTop;
    const [low, high] = [box.clientHeight * .22, box.clientHeight * .62];
    const to = y < low ? el.offsetTop - low : y + el.offsetHeight > high ? el.offsetTop - Math.max(low, high - el.offsetHeight) : null;
    if (to !== null) box.scrollTo?.({ top: to, behavior: reduced ? 'auto' : 'smooth' });
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.target !== event.currentTarget && !(event.target as HTMLElement).dataset.entry) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); event.stopPropagation(); step(event.key === 'ArrowDown' ? 1 : -1); }
  };

  const thumbnails = useMemo(() => ({ conversationId: sitting.talkId, sessionId: scope.sessionId, worldline: scope.worldline }), [sitting.talkId, scope]);
  return (
    <div className="mp" ref={(node) => { scrollRef.current = node; }} onScroll={onScroll}>
      <ol className="mp-lines" ref={listRef} style={{ paddingTop: pads.top, paddingBottom: pads.bottom }} onKeyDown={onKeyDown}>
        {shown.map((entry) => {
          const mine = entry.id === here;
          const line = entry.line;
          const voice = line?.who === 'her' ? voices.get(`${sitting.talkId}:${line.id}`) : undefined;
          const playing = Boolean(voice && player.keptId === voice.id);
          const taken = line ? notes.get(line.id) ?? [] : [];
          const [later, earlier] = [taken.find((note) => note.later)?.later, taken.find((note) => note.earlier)?.earlier];
          const open = unfolded === entry.id;
          return (
            <li
              key={entry.id}
              data-entry={entry.id}
              data-who={line ? line.who : 'diary'}
              data-here={mine || undefined}
              aria-current={mine || undefined}
              tabIndex={mine ? 0 : -1}
              onClick={() => { if (!mine && !window.getSelection()?.toString()) onHere(entry); }}
            >
              <header>
                <span className="who">{line?.who === 'you' ? name : 'KURISU'}</span>
                {line && !line.timed ? null : <time dateTime={new Date(entry.at).toISOString()}>{line ? hm(entry.at) : `手记 ${md(entry.at)} ${hm(entry.at)}`}</time>}
              </header>
              {line?.who === 'you' ? (
                <>
                  {line.text.trim() ? <p className="said" lang={isJapanese(line.text) ? 'ja' : undefined}><Marked text={line.text} find={find} /></p> : null}
                  {line.attachments.length ? <SentExtras extras={{ attachments: line.attachments }} thumbnailScope={thumbnails} /> : null}
                </>
              ) : line ? (
                <>
                  {line.zh ? <p className="zh"><Marked text={line.zh} find={find} /></p> : null}
                  <p className={line.zh ? 'ja' : 'ja is-alone'} lang="ja"><Marked text={line.text} find={find} /></p>
                  {line.sheets.map((title, i) => <p key={i} className="sheet">{title}</p>)}
                </>
              ) : (
                <>
                  <p className="hand" lang="ja"><Marked text={entry.diary!.bodyJa} find={find} /></p>
                  {entry.diary!.bodyZh ? <p className="hand-zh"><Marked text={entry.diary!.bodyZh} find={find} /></p> : null}
                </>
              )}
              <div className="mp-marks">
                {voice ? (
                  <button type="button" className="play" data-on={playing || undefined} aria-label={playing ? '停止' : `听「${voice.ja}」`} aria-busy={playing && !player.heard}
                    onClick={() => { setFault(null); if (playing) player.stop(); else player.play(voice, (text) => setFault({ id: entry.id, text })); }}>
                    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d={playing ? 'M4 4h6v6H4z' : 'M4.5 3 10.8 7 4.5 11z'} /></svg>
                  </button>
                ) : null}
                {taken.length ? (
                  <button type="button" className="note" aria-expanded={open} onClick={() => setUnfolded(open ? null : entry.id)}>
                    <i aria-hidden="true" />记下了 {taken.length} 条
                  </button>
                ) : null}
                {earlier ? (
                  <button type="button" className="when" aria-label={`${slot('earlier')} ${md(earlier.at)}`} onClick={() => onGo(earlier)}><span aria-hidden="true">←</span>{md(earlier.at)}</button>
                ) : null}
                {later ? (
                  <button type="button" className="when" aria-label={`${slot('later')} ${md(later.at)}`} onClick={() => onGo(later)}>{md(later.at)}<span aria-hidden="true">→</span></button>
                ) : null}
                <button type="button" className="hold" aria-label={slot(entry.id === held ? 'release' : 'hold')} aria-pressed={entry.id === held} tabIndex={mine ? 0 : -1} onClick={() => onHold(entry)}>
                  <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M5 1.8h4M5.6 1.8v4L3.8 8h6.4L8.4 5.8v-4M7 8v4.4" /></svg>
                </button>
              </div>
              {fault?.id === entry.id ? <p className="mp-fault" role="alert">{fault.text}</p> : null}
              {open ? (
                <ul className="mp-notes">
                  {taken.map((note) => <li key={note.key}><button type="button" onClick={() => onNote(note)}>{note.text}</button></li>)}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
