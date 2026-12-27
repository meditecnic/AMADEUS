import {
  useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type KeyboardEvent as ReactKeyboardEvent, type RefObject,
} from 'react';
import './MemorySpace.css';
import './archive.css';

import { loadStoredSelfName } from '../components/SettingsModal';
import { PresencePopover } from '../design-system/PresencePopover';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { Atmosphere } from '../workstation/Atmosphere';
import { listKeptVoices, type KeptVoice } from '../workstation/keptVoices';
import { DIVERGENCE, Nixie } from '../workstation/Nixie';
import { conversationNo } from '../workstation/numbering';
import { Engram, PencilRing } from '../workstation/TitleStrip';
import { ArchiveView } from './ArchiveView';
import { createArchiveModule, type ArchiveModule } from './archiveState';
import { hm, md } from './chartFormat';
import { parseMs } from './chartTime';
import { chartScopeKey, fetchMemoryChart, type ChartScope } from './fetchChart';
import { Finder, Found } from './Finder';
import { Funnel } from './funnel/Funnel';
import { layout, type Mark } from './funnel/layout';
import { createLibrary, diariesIn, landing, linesIn, sittingAt, type Library, type LibraryError, type Line, type Place, type Sitting } from './library';
import { notesFor, sourcePlace, type NoteMap } from './notes';
import { entriesOf, entryAt, Passage, type Entry } from './Passage';
import { glimpse, Rail, WEEKDAY } from './Rail';
import { fetchDetails, type DetailsCache, type DetailsLoadResult } from './readingDetails';
import { seek, type Hit, type Search } from './seek';
import { slot } from './slots';
import type { IdentityMode, MemoryChart, Worldline } from './types';
import { VoicesView, type VoicePlayer } from './VoicesView';
import { Words } from './Words';

/** Opens the space on a chat mark: the line the first of `select` was taken from; with nothing to select, the records in
 *  `mark` are laid out to choose from. Applies to the chat's own scope only. */
export type MemoryLink = {
  select: readonly string[];
  mark: readonly string[];
  hintAt: number | null;
};

export type MemorySpaceProps = {
  sessionId: string;
  chatWorldline: Worldline;
  chatIdentityMode: IdentityMode;
  onClose: () => void;
  /** Lets the header's memory key leave through the same unsaved-draft guard as Esc. */
  controlRef?: RefObject<MemorySpaceControl | null>;
  link?: MemoryLink | null;
  voice?: VoicePlayer;
  /** This session's space was already opened in this run. */
  revisit?: boolean;
  /** Leaves the space for the conversation a line is in. Without it the page only reads. */
  onGoTo?: (conversationId: string, messageId: number | null) => void;
};

export type MemorySpaceControl = { requestClose: () => void };

type Mode = 'near' | 'far' | 'archive' | 'voices';
const voicePlace = (kept: KeptVoice): Place => ({ talkId: kept.conversation_id, at: parseMs(kept.spoken_at), lineId: kept.message_id });
/** A place to come back to: what was on the sheet, and exactly where. */
type Frame = { mode: Mode; place: Place | null; y: number | null; found: boolean; query: string; cursor: string | null; scroll: number; pile: Pile | null };
type Pile = { label: string; hits: Hit[] };
type Kept = { place: Place; entry: Entry; at: number; sitting: string };

const HEADER = 60;
const FOOT = 14;
const SCOPES: Array<{ worldline: Worldline; identityMode: IdentityMode }> = [
  { identityMode: 'okabe', worldline: 'steins_gate' }, { identityMode: 'okabe', worldline: 'beta' },
  { identityMode: 'self', worldline: 'steins_gate' }, { identityMode: 'self', worldline: 'beta' },
];
const NO_PLAYER: VoicePlayer = { keptId: null, heard: false, play: () => undefined, stop: () => undefined };
const NO_NOTES: NoteMap = new Map();
const noteKey = (kind: 'fact' | 'experience', id: string) => `note:${kind}:${id}`;
const NO_VOICES: ReadonlyMap<string, KeptVoice> = new Map();

/** Where each scope was left, for as long as the app runs. Ids and a height, no words. */
const leftAt = new Map<string, { place: Place; y: number | null }>();
export const forgetPlaces = () => leftAt.clear();

const who = (mode: IdentityMode) => (mode === 'self' ? 'SELF' : 'OKABE');
const beforeSearch = (steps: readonly Frame[]) => steps.reduce((at, step, i) => (step.query ? at : i), -1);
const plainKey = (event: KeyboardEvent) => !event.ctrlKey && !event.metaKey && !event.altKey;

export function MemorySpace({ sessionId, chatWorldline, chatIdentityMode, onClose, controlRef, link, voice = NO_PLAYER, onGoTo }: MemorySpaceProps) {
  const reduced = useReducedMotion();
  const [worldline, setWorldline] = useState<Worldline>(chatWorldline);
  const [identityMode, setIdentityMode] = useState<IdentityMode>(chatIdentityMode);
  const scope: ChartScope = useMemo(() => ({ sessionId, worldline, identityMode }), [sessionId, worldline, identityMode]);
  const scopeKey = chartScopeKey(scope);
  const [scopeMenu, setScopeMenu] = useState(false);

  // Each scope is read into a library of its own; until this scope's is there, there is nothing on the sheet.
  const [opened, setOpened] = useState<Library>(() => createLibrary(scope));
  useEffect(() => {
    const mine = createLibrary(scope);
    setOpened(mine);
    void mine.open();
    return () => mine.dispose();
  }, [scope]);
  const [unread] = useState(() => createLibrary(scope));
  const library = opened.scope === scope ? opened : unread;
  const state = useSyncExternalStore(library.subscribe, library.snapshot);
  const [today] = useState(() => Date.now());

  const [mode, setMode] = useState<Mode>('near');
  const [place, setPlace] = useState<Place | null>(null);
  const [failed, setFailed] = useState(false);
  const [trail, setTrail] = useState<Frame[]>([]);
  const [resume, setResume] = useState<number | null>(null);
  const [turned, setTurned] = useState<-1 | 0 | 1>(0);
  const [held, setHeld] = useState<Kept | null>(null);
  const [pointed, setPointed] = useState<Sitting | null>(null);
  const [hover, setHover] = useState<string | null>(null);

  const [query, setQuery] = useState('');
  const [asked, setAsked] = useState('');
  const [pages, setPages] = useState(1);
  const [again, setAgain] = useState(0);
  const [foundOpen, setFoundOpen] = useState(false);
  const [search, setSearch] = useState<{ of: string; result: Search } | null>(null);
  const [searchFailed, setSearchFailed] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  /** Lines laid out to choose from without a search: what a reply was given, or sittings that lie over each other. */
  const [pile, setPile] = useState<Pile | null>(null);

  const [chart, setChart] = useState<{ key: string; chart: MemoryChart | null } | null>(null);
  const [notes, setNotes] = useState<{ key: string; notes: NoteMap } | null>(null);
  const [voices, setVoices] = useState<{ key: string; map: ReadonlyMap<string, KeptVoice> } | null>(null);
  const [record, setRecord] = useState<{ id: string; text: string } | null>(null);

  const sheetRef = useRef<HTMLElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const pageRef = useRef<HTMLDivElement | null>(null);
  const foundRef = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ width: 1440, height: 900, side: 256, stage: 580 });
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;

  // ---------- the library ----------

  const linkRef = useRef(link && (link.select.length || link.mark.length) ? { link, key: scopeKey } : null);
  const load = useCallback((kind: 'fact' | 'experience', recordId: string, signal?: AbortSignal) => (
    fetchDetails({ scope, kind, recordId }, { signal })
  ), [scope]);

  const [chartTick, setChartTick] = useState(0);
  useEffect(() => {
    const reading = new AbortController();
    fetchMemoryChart(scope, { signal: reading.signal }).then((result) => {
      if (reading.signal.aborted) return;
      setChart({ key: scopeKey, chart: result.type === 'ok' ? result.chart : null });
    }).catch(() => { if (!reading.signal.aborted) setChart({ key: scopeKey, chart: null }); });
    listKeptVoices({ sessionId, worldline }, reading.signal).then((items) => {
      if (!reading.signal.aborted) setVoices({ key: scopeKey, map: new Map(items.filter((item) => item.identity_mode === identityMode).map((item) => [`${item.conversation_id}:${item.message_id}`, item])) });
    }).catch(() => undefined);
    return () => reading.abort();
  }, [scope, scopeKey, sessionId, worldline, identityMode, chartTick]);
  const records = chart?.key === scopeKey ? chart.chart : null;
  /** The records were asked for and did not come. */
  const unrecorded = chart?.key === scopeKey && !chart.chart;
  const shelf = voices?.key === scopeKey ? voices.map : NO_VOICES;

  // ---------- where the reader is ----------

  const { sittings, talks, diaries } = state;
  /** What has been noted down, each on its own day. */
  const noted = useMemo((): Array<Mark & { of: 'fact' | 'experience'; id: string; label: string }> => (records ? [
    ...records.facts.map((row) => ({ of: 'fact' as const, kind: 'fact' as const, row, topics: row.topic_id ? [row.topic_id] : [] })),
    ...records.experiences.map((row) => ({ of: 'experience' as const, kind: 'fragment' as const, row, topics: [] })),
  ].map(({ of, kind, row, topics }) => ({ key: noteKey(of, row.id), of, kind, id: row.id, label: row.label, at: parseMs(row.created_at), pinned: row.is_pinned, topics })) : []), [records]);
  const talkOf = (id: string) => talks.find((talk) => talk.id === id) ?? null;
  const known = place && !place.record ? library.peek(place.talkId) : undefined;
  const sitting = place && !place.record ? sittingAt(sittings, place) : null;
  const pageLines = useMemo(() => (sitting && known ? linesIn(sitting, known) : null), [sitting, known]);
  const pageDiaries = useMemo(() => (sitting && known && pageLines ? diariesIn(diaries, sitting.talkId, pageLines, known) : []), [diaries, sitting, known, pageLines]);
  const entries = useMemo(() => (pageLines ? entriesOf(pageLines, pageDiaries) : null), [pageLines, pageDiaries]);
  const here = entries && place ? entryAt(entries, place) : null;

  const lineY = () => {
    const box = pageRef.current;
    const el = box?.querySelector<HTMLElement>('[data-here]');
    return box && el ? el.offsetTop - box.scrollTop : null;
  };

  /** Puts a place on the page. The old page stays until the new one can be read, so nothing blinks between them. */
  const going = useRef(0);
  const go = useCallback((next: Place, how: { y?: number | null; turn?: -1 | 0 | 1 } = {}) => {
    going.current += 1;
    const mine = going.current;
    const land = () => {
      if (mine !== going.current || library.closed) return;
      setFailed(false);
      setResume(how.y ?? null);
      setTurned(how.turn ?? 0);
      setPlace(next);
    };
    if (next.record || library.peek(next.talkId)) { land(); return; }
    library.talk(next.talkId).then(land, () => {
      if (mine !== going.current || library.closed) return;
      setPlace(next);
      setFailed(true);
    });
  }, [library]);

  /** The line a record was taken from, or the record itself when it names none that is left. */
  const goRecord = useCallback(async (kind: 'fact' | 'experience', id: string, at: number) => {
    let from = sourcePlace(await load(kind, id));
    // A record can outlive the talk it names.
    if (from) await library.talk(from.talkId).catch((error: LibraryError) => { if (error.kind === 'gone') from = null; });
    if (library.closed) return;
    go(from ?? { talkId: '', at, record: { kind, id } });
  }, [go, library, load]);

  // The first page of a visit: where the mark points, where this scope was left, or something recent to read.
  const landed = useRef<string | null>(null);
  useEffect(() => {
    if (state.status !== 'ready' || landed.current === scopeKey) return;
    const sent = linkRef.current?.key === scopeKey ? linkRef.current.link : null;
    if (sent && !records && !unrecorded) return;
    if (sent && records) {
      landed.current = scopeKey;
      linkRef.current = null;
      const rows = [
        ...records.facts.map((row) => ({ kind: 'fact' as const, id: row.id, label: row.label, at: parseMs(row.created_at) })),
        ...records.experiences.map((row) => ({ kind: 'experience' as const, id: row.id, label: row.label, at: parseMs(row.created_at) })),
      ];
      const one = sent.select.map((id) => rows.find((row) => row.id === id)).find(Boolean);
      const several = sent.mark.map((id) => rows.find((row) => row.id === id)).filter((row) => row !== undefined);
      if (one) { void goRecord(one.kind, one.id, one.at); return; }
      void landing(library).then((recent) => { if (recent && !library.closed) go(recent); });
      if (several.length) {
        setPile({ label: slot('results'), hits: several.map((row) => ({
          key: `${row.kind}:${row.id}`, at: row.at, kind: 'record', talk: null, ja: null, zh: { before: '', match: '', after: row.label }, place: { talkId: '', at: row.at, record: { kind: row.kind, id: row.id } },
        })) });
      }
      return;
    }
    landed.current = scopeKey;
    const left = leftAt.get(scopeKey);
    const still = left && !left.place.record && talks.some((talk) => talk.id === left.place.talkId) ? left : null;
    if (still) { go(still.place, { y: still.y }); return; }
    const mine = going.current;
    void landing(library).then((first) => {
      if (mine !== going.current || library.closed) return;
      if (first) go(first); else setWordless(true);
    });
  }, [state, scopeKey, records, unrecorded, talks, library, go, goRecord]);

  // Nothing was said that is still here, but something was noted down: then the newest note is what there is to read.
  const [wordless, setWordless] = useState(false);
  useEffect(() => {
    if (!wordless || place || !noted.length) return;
    const last = noted.reduce((a, b) => (b.at > a.at ? b : a));
    go({ talkId: '', at: last.at, record: { kind: last.of, id: last.id } });
  }, [wordless, place, noted, go]);

  // A page whose talk went away, or turned out to hold nothing, gives way to its neighbour.
  useEffect(() => {
    if (state.status !== 'ready' || !place || place.record || failed) return;
    if (known && known.length) return;
    if (!known && talks.some((talk) => talk.id === place.talkId)) return;
    const near = sittings.reduce<Sitting | null>((best, row) => (!best || Math.abs(row.at - place.at) < Math.abs(best.at - place.at) ? row : best), null);
    if (near) go({ talkId: near.talkId, at: near.until }); else setPlace(null);
  }, [state.status, sittings, talks, place, known, failed, go]);

  useEffect(() => {
    if (place && !place.record && !failed) leftAt.set(scopeKey, { place, y: null });
  }, [place, scopeKey, failed]);
  const lineYRef = useRef(lineY);
  lineYRef.current = lineY;
  useLayoutEffect(() => () => {
    const left = leftAt.get(scopeKeyRef.current);
    if (left) left.y = lineYRef.current();
  }, []);

  const index = sitting ? sittings.findIndex((row) => row.key === sitting.key) : -1;
  const older = index > 0 ? sittings[index - 1] : null;
  const newer = index >= 0 && index < sittings.length - 1 ? sittings[index + 1] : null;
  // The pages on either side are read ahead, so a turn is a turn and not a wait.
  useEffect(() => {
    if (!entries) return;
    for (const next of [older, newer]) if (next && !library.peek(next.talkId)) library.talk(next.talkId).catch(() => undefined);
  }, [entries, older, newer, library]);

  const placeOf = (row: Sitting): Place => ({ talkId: row.talkId, at: row.until });
  const turn = (by: -1 | 1, edge?: 'first' | 'last') => {
    const next = by < 0 ? older : newer;
    if (!next) return;
    go({ talkId: next.talkId, at: edge === 'first' ? next.at : next.until }, { turn: by });
  };
  const turnRef = useRef<(by: -1 | 1) => void>(() => undefined);
  turnRef.current = (by) => turn(by, by > 0 ? 'first' : 'last');

  // ---------- notes on the page ----------

  const lined = pageLines !== null;
  const pageKey = sitting ? `${scopeKey}|${sitting.key}` : null;
  useEffect(() => {
    if (!records || !sitting || !pageKey || !lined) return undefined;
    const reading = new AbortController();
    notesFor(scope, records, sitting.talkId, sitting.at, sitting.until, reading.signal)
      .then((found) => { if (!reading.signal.aborted) setNotes({ key: pageKey, notes: found }); }).catch(() => undefined);
    return () => reading.abort();
    // pageKey stands for the scope and the sitting.
  }, [records, pageKey, lined]);
  const kin = useMemo(() => (notes && notes.key === pageKey ? [...new Set([...notes.notes.values()].flat().map((note) => noteKey(note.kind, note.id)))] : []), [notes, pageKey]);

  const loneId = place?.record ? `${place.record.kind}:${place.record.id}` : null;
  useEffect(() => {
    if (!place?.record || !loneId) return undefined;
    const reading = new AbortController();
    void load(place.record.kind, place.record.id, reading.signal).then((result: DetailsLoadResult) => {
      if (reading.signal.aborted) return;
      if (result.type === 'ok') setRecord({ id: loneId, text: 'fact' in result.payload ? result.payload.fact.display_text : result.payload.experience.display_text });
      else if (result.type === 'not-found') setPlace(null); else setFailed(true);
    });
    return () => reading.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loneId, load]);

  // ---------- looking for a line ----------

  useEffect(() => {
    const words = asked.trim();
    if (!words || state.status !== 'ready') return undefined;
    const looking = new AbortController();
    const timer = window.setTimeout(() => {
      seek(library, words, pages, looking.signal).then((result) => {
        if (looking.signal.aborted) return;
        setSearchFailed(false);
        setSearch({ of: words, result });
        setCursor((now) => (result.hits.some((hit) => hit.key === now) ? now : result.hits[0]?.key ?? null));
      }).catch(() => { if (!looking.signal.aborted) setSearchFailed(true); });
    }, pages > 1 || again ? 0 : 130);
    return () => { window.clearTimeout(timer); looking.abort(); };
    // Reads the library as it is when asked; what the search itself opens must not ask again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked, pages, again, library, state.status === 'ready']);
  const words = asked.trim();
  const settled = search?.of === words ? search.result : null;
  const results = pile?.hits ?? (words ? (settled ?? search?.result)?.hits ?? [] : []);
  const choosing = Boolean(pile) || (foundOpen && Boolean(words));

  const frame = (): Frame => ({ mode, place, y: lineY(), found: foundOpen, query, cursor, scroll: foundRef.current?.scrollTop ?? 0, pile });
  const push = () => { const now = frame(); setTrail((steps) => [...steps, now]); };
  const clearSearch = () => { setQuery(''); setAsked(''); setSearch(null); setFoundOpen(false); setCursor(null); setPages(1); setSearchFailed(false); };

  const type = (value: string, done: boolean) => {
    if (!query && value) push();
    if (query && !value) { unsearch(); return; }
    // Other words start over from where the search began, not from a line an earlier one led to.
    setTrail((steps) => (query ? steps.slice(0, beforeSearch(steps) + 1) : steps));
    setQuery(value);
    setPile(null);
    if (mode !== 'near' && mode !== 'far') setMode('near');
    if (done) { setAsked(value); setPages(1); setFoundOpen(true); }
  };
  /** Lets the words go, and puts back the page they were looked for from. */
  const unsearch = () => {
    const from = beforeSearch(trail);
    const step = trail[from];
    clearSearch();
    setPile(null);
    setTrail(trail.slice(0, Math.max(0, from)));
    if (step) { setMode(step.mode); if (step.place) go(step.place, { y: step.y }); }
    wantFocus.current = 'input';
  };
  const openHit = (hit: Hit) => {
    push();
    setPile(null);
    setFoundOpen(false);
    setMode('near');
    if (hit.place.record) void goRecord(hit.place.record.kind, hit.place.record.id, hit.at); else go(hit.place);
    focusPage();
  };
  const scrollBack = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (choosing && scrollBack.current !== null && foundRef.current) { foundRef.current.scrollTop = scrollBack.current; scrollBack.current = null; }
  }, [choosing]);

  // ---------- focus ----------

  useEffect(() => { sheetRef.current?.focus({ preventScroll: true }); }, []);
  // Once there is something to find, the cursor waits in the search: an input method needs a field to begin in.
  const ready = state.status === 'ready' && sittings.length + noted.length > 0;
  const greeted = useRef(false);
  const cameWith = useRef(scopeKey);
  useEffect(() => {
    if (!ready || greeted.current) return;
    greeted.current = true;
    if (document.activeElement === sheetRef.current && (!link || scopeKey !== cameWith.current)) inputRef.current?.focus({ preventScroll: true });
  }, [ready, link, scopeKey]);
  const wantFocus = useRef<'page' | 'input' | null>(null);
  const focusPage = () => { wantFocus.current = 'page'; };
  useEffect(() => {
    if (wantFocus.current === 'page') {
      const el = pageRef.current?.querySelector<HTMLElement>('[data-here]');
      if (el) { wantFocus.current = null; el.focus({ preventScroll: true }); }
    } else if (wantFocus.current === 'input') { wantFocus.current = null; inputRef.current?.focus({ preventScroll: true }); }
  });

  // ---------- the archive and the voices ----------

  const [archiveSeen, setArchiveSeen] = useState(false);
  if (mode === 'archive' && !archiveSeen) setArchiveSeen(true);
  const [voicesSeen, setVoicesSeen] = useState(false);
  if (mode === 'voices' && !voicesSeen) setVoicesSeen(true);
  const afterArchive = useRef<() => void>(() => undefined);
  const archiveOpened = useRef<string | null>(null);
  const archiveRef = useRef<ArchiveModule | null>(null);
  const libraryRef = useRef(library);
  libraryRef.current = library;
  if (!archiveRef.current) {
    const cache: DetailsCache = new Map();
    archiveRef.current = createArchiveModule({
      detailsCache: cache,
      onRecordErased: () => {
        // What it said goes at once, wherever it is still on the sheet.
        setNotes(null); setRecord(null); setChart(null); setSearch(null); setPile(null);
        setChartTick((n) => n + 1);
        setAgain((n) => n + 1);
        setPlace((now) => (now?.record ? null : now));
        void libraryRef.current.refresh();
      },
      onExitArchive: () => afterArchive.current(),
      onCloseMemory: () => onCloseRef.current(),
      onScopeChangeSettled: () => { archiveOpened.current = scopeKeyRef.current; },
    });
  }
  const archive = archiveRef.current;
  useEffect(() => () => { archiveRef.current?.dispose(); archiveOpened.current = null; }, []);
  useEffect(() => {
    if (mode !== 'archive' || archiveOpened.current === scopeKey) return;
    if (archive.open(scope, { restore: true })) archiveOpened.current = scopeKey;
  }, [archive, mode, scope, scopeKey]);

  // The archive edits and deletes: what the page shows of it is read again on the way out.
  const leaveArchive = () => { setChartTick((n) => n + 1); void library.readDiaries(); };
  /** Leaves the archive by its own guard first: a draft that is not saved asks before anything moves. */
  const past = (then: () => void) => {
    if (mode !== 'archive') { then(); return; }
    afterArchive.current = () => { leaveArchive(); then(); };
    if (archive.handleExitRequest()) afterArchive.current();
  };
  const openArchive = (focus?: { kind: 'fact' | 'experience'; recordId: string }) => {
    push();
    if (focus) { archiveOpened.current = scopeKey; archive.open(scope, { focus }); }
    setMode('archive');
  };
  const show = (next: Mode) => {
    setScopeMenu(false);
    if (next === mode) { if (mode === 'far') back(); return; }
    past(() => {
      setPile(null);
      setFoundOpen(false);
      if (next === 'archive') { openArchive(); return; }
      if (mode === 'near') push();
      setMode(next);
      if (next === 'far') wantFocus.current = null;
    });
  };

  // ---------- the way back ----------

  const requestClose = () => {
    setScopeMenu(false);
    if (archive.handleCloseRequest()) onCloseRef.current();
  };
  useLayoutEffect(() => {
    if (!controlRef) return undefined;
    controlRef.current = { requestClose };
    return () => { controlRef.current = null; };
  });

  function back() {
    if (scopeMenu) { setScopeMenu(false); return; }
    if (mode === 'archive' && archive.handleBack()) return;
    if (pile) { setPile(null); return; }
    const step = trail[trail.length - 1];
    if (!step) { requestClose(); return; }
    past(() => {
      setTrail((steps) => steps.slice(0, -1));
      setMode(step.mode);
      setPointed(null);
      if (step.query) { setQuery(step.query); setAsked(step.query); setFoundOpen(step.found); setCursor(step.cursor); scrollBack.current = step.scroll; } else clearSearch();
      if (step.pile) { setPile(step.pile); setCursor(step.cursor); }
      if (step.place) go(step.place, { y: step.y });
      wantFocus.current = step.found || step.pile || (!step.query && query) ? 'input' : 'page';
    });
  }

  const pickScope = (next: { worldline: Worldline; identityMode: IdentityMode }) => {
    setScopeMenu(false);
    if (next.worldline === worldline && next.identityMode === identityMode) return;
    past(() => {
      // Nothing of the other scope stays on the sheet while the new one is read.
      const left = leftAt.get(scopeKey);
      if (left) left.y = lineY();
      going.current += 1;
      setPlace(null); setHeld(null); setPointed(null); setPile(null); setTrail([]); setNotes(null); setRecord(null); setFailed(false); setWordless(false); setMode('near');
      clearSearch();
      greeted.current = false;
      sheetRef.current?.focus({ preventScroll: true });
      setWorldline(next.worldline);
      setIdentityMode(next.identityMode);
    });
  };

  const inFar = mode === 'far';
  const near = mode === 'near';
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
      if (event.key === 'Escape') { event.preventDefault(); back(); return; }
      const target = event.target as HTMLElement | null;
      const typing = Boolean(target?.closest?.('input, textarea, select, [contenteditable="true"]'));
      if (event.key === '/' && !typing && plainKey(event)) { event.preventDefault(); inputRef.current?.focus({ preventScroll: true }); inputRef.current?.select(); return; }
      if (!plainKey(event) || event.shiftKey || choosing || (!near && !inFar)) return;
      if (typing && !(target === inputRef.current && !query)) return;
      if (target?.closest?.('[role="slider"], [role="listbox"]')) return;
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); turn(event.key === 'ArrowLeft' ? -1 : 1); }
      else if (inFar && event.key === 'Enter' && !target?.closest?.('button')) { event.preventDefault(); land(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  const onFindKey = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (!choosing) {
      if (event.key === 'ArrowDown' && !query) { event.preventDefault(); pageRef.current?.querySelector<HTMLElement>('[data-here]')?.focus({ preventScroll: true }); }
      if (event.key === 'Enter' && words) { event.preventDefault(); setFoundOpen(true); }
      return;
    }
    const at = results.findIndex((hit) => hit.key === cursor);
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setCursor(results[Math.min(results.length - 1, Math.max(0, at + (event.key === 'ArrowDown' ? 1 : -1)))]?.key ?? null);
    } else if (event.key === 'Enter' && at >= 0 && (pile || settled)) { event.preventDefault(); openHit(results[at]); }
  };

  // ---------- the figure ----------

  useLayoutEffect(() => {
    const el = sheetRef.current;
    const measure = () => {
      const width = el?.clientWidth || window.innerWidth;
      const height = el?.clientHeight || window.innerHeight;
      const page = el?.querySelector<HTMLElement>('.m-page');
      const side = page?.offsetLeft || 256;
      const next = { width, height, side, stage: Math.max(0, width - side - (page?.offsetWidth || width - side - 580)) };
      setSize((now) => (Object.keys(next).every((key) => now[key as keyof typeof now] === next[key as keyof typeof next]) ? now : next));
    };
    measure();
    window.addEventListener('resize', measure);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (observer && el) observer.observe(el);
    return () => { window.removeEventListener('resize', measure); observer?.disconnect(); };
  }, []);

  const read = chart?.key === scopeKey && state.status === 'ready';
  // Opening a talk to look at it leaves everything where it stood: only other contents make another figure.
  const contents = useMemo(() => {
    if (!read) return null;
    const wrote = new Map<string, number[]>();
    for (const diary of diaries) wrote.set(diary.conversationId, [...(wrote.get(diary.conversationId) ?? []), parseMs(diary.writtenAt)]);
    const said = sittings.map((row): Mark => {
      const diary = wrote.get(row.talkId)?.some((at) => at >= row.at && at - row.until < 86_400_000);
      return { key: row.key, at: row.at, kind: diary ? 'diary' : 'talk', topics: [] };
    });
    const marks = [...said, ...noted];
    const first = Math.min(...marks.map((mark) => mark.at), records?.origin_at ? parseMs(records.origin_at) || Infinity : Infinity);
    return JSON.stringify({
      marks: marks.map(({ key, at, kind, pinned, topics }): Mark => ({ key, at, kind, pinned, topics })),
      topics: (records?.topics ?? []).map((row) => ({ id: row.id, label: row.label, at: parseMs(row.created_at) })),
      origin: Number.isFinite(first) ? first : null,
    });
  }, [read, sittings, diaries, noted, records]);
  const plan = useMemo(() => (contents ? layout({ ...JSON.parse(contents) as Omit<Parameters<typeof layout>[0], 'today'>, today }) : null), [contents, today]);

  // While choosing, and from further back, the days on the list stand out; the page itself has only one day.
  const keyOf = useCallback((to: Place) => (to.record ? noteKey(to.record.kind, to.record.id) : sittingAt(sittings, to)?.key ?? null), [sittings]);
  const lit = useMemo(() => {
    if (mode === 'voices') return new Set([...shelf.values()].map((kept) => keyOf(voicePlace(kept))).filter((key) => key !== null));
    const hits = pile?.hits ?? (words && settled && (choosing || inFar) ? settled.hits : null);
    return hits && new Set(hits.map((hit) => keyOf(hit.place)).filter((key) => key !== null));
  }, [mode, shelf, pile, words, settled, choosing, inFar, keyOf]);
  const next = choosing ? results.find((hit) => hit.key === cursor) : null;

  const pointAt = (row: Sitting | null) => {
    setPointed((now) => (now?.key === row?.key ? now : row));
    if (row && !library.peek(row.talkId)) library.talk(row.talkId).catch(() => undefined);
  };
  const hoverKey = (key: string | null) => {
    setHover(key);
    pointAt(key ? sittings.find((row) => row.key === key) ?? null : null);
  };
  /** Drops back onto the page from the figure. */
  const land = (next?: Place) => {
    setTrail((steps) => (steps[steps.length - 1]?.mode === 'near' && !steps[steps.length - 1].query ? steps.slice(0, -1) : steps));
    setMode('near');
    hoverKey(null);
    if (next) go(next);
    focusPage();
  };
  const recordHit = (row: typeof noted[number]): Hit => ({
    key: row.key, at: row.at, kind: 'record', talk: null, ja: null, zh: { before: '', match: '', after: row.label }, place: { talkId: '', at: row.at, record: { kind: row.of, id: row.id } },
  });
  const landOn = (row: Sitting | typeof noted[number]) => {
    if ('of' in row) { land(); void goRecord(row.of, row.id, row.at); } else land(placeOf(row));
  };
  const pick = (keys: string[]) => {
    const rows = keys.map((key) => sittings.find((row) => row.key === key) ?? noted.find((row) => row.key === key)).filter((row) => row !== undefined);
    if (rows.length === 1) { landOn(rows[0]); return; }
    void Promise.all(rows.slice(0, 12).map(async (row): Promise<Hit | null> => {
      if ('of' in row) return recordHit(row);
      const said = await library.talk(row.talkId).catch(() => null);
      const line = said ? linesIn(row, said)[0] : null;
      return line ? {
        key: row.key, at: row.at, kind: line.who, talk: talkOf(row.talkId), ja: null, zh: { before: '', match: '', after: line.zh || line.text }, place: placeOf(row),
      } : null;
    })).then((hits) => { if (!library.closed) lay({ label: slot('overlap'), hits: hits.filter((hit) => hit !== null) }); });
  };
  const lay = (next: Pile) => { setPile(next); setCursor(next.hits[0]?.key ?? null); hoverKey(null); wantFocus.current = 'input'; };
  /** Everything noted under one subject, the newest first. */
  const openTopic = (id: string) => {
    const topic = records?.topics.find((row) => row.id === id);
    if (topic) lay({ label: topic.label, hits: noted.filter((row) => row.topics.includes(id)).sort((a, b) => b.at - a.at).map(recordHit) });
  };

  // ---------- what is on the sheet ----------

  const talk = sitting ? talkOf(sitting.talkId) : null;
  const shownAt = place?.record ? place.at : sitting ? here?.at ?? sitting.at : null;
  const date = new Date(shownAt ?? today);
  const thisYear = new Date(today).getFullYear();
  const name = identityMode === 'self' ? loadStoredSelfName() || 'SELF' : 'OKABE';
  const reading = near || inFar;
  const find = trail.some((step) => step.found) && !choosing ? words : '';
  const empty = state.status === 'ready' && !sittings.length && !noted.length;
  const hereAt = place?.record ? noted.find((row) => row.id === place.record?.id)?.at ?? null : sitting?.at ?? null;
  const hereKey = place?.record ? noteKey(place.record.kind, place.record.id) : sitting?.key ?? null;
  const stood = inFar && !pile;
  const beside = reading || mode === 'voices';
  const seat = stood
    ? { x: size.side, y: HEADER, width: size.width - size.side, height: size.height - HEADER - FOOT }
    : { x: size.width - size.stage, y: HEADER + 20, width: size.stage - 24, height: size.height - HEADER - FOOT - 40 };
  const lookLines = (row: Sitting | null) => {
    const said = row ? library.peek(row.talkId) : undefined;
    return row && said ? linesIn(row, said) : undefined;
  };
  const caption = pointed ? glimpse(lookLines(pointed) ?? []) : null;
  const overNote = hover ? noted.find((row) => row.key === hover) ?? null : null;
  const over = pointed ?? overNote;
  const railHeight = Math.max(160, size.height - HEADER - FOOT - 96);
  const turnLabel = (row: Sitting) => (md(row.at) === md(date.getTime()) && new Date(row.at).getFullYear() === date.getFullYear() ? hm(row.at) : `${new Date(row.at).getFullYear() === date.getFullYear() ? '' : `${new Date(row.at).getFullYear()}/`}${md(row.at)}`);
  // The workstation holds the conversations of its own worldline; another one's are only read here.
  const goThere = talk && onGoTo && worldline === chatWorldline ? () => { onGoTo(talk.id, here?.line?.id ?? null); onCloseRef.current(); } : null;

  // On its own page the kept line is where it always was; its pin says that it is kept.
  const heldHere = Boolean(held && sitting && held.sitting === sitting.key);
  const heldBody = held && !heldHere && (
    <aside className="mh" data-testid="memory-held" aria-label={`${slot('held')} ${md(held.at)}`}>
      <button type="button" className="mh-line" onClick={() => { push(); go(held.place); focusPage(); }}>
        <span className="day"><b>{md(held.at)}</b><small>{held.entry.line?.who === 'you' ? name : 'KURISU'}</small></span>
        <span className="words">
          <span className="zh">{held.entry.line ? held.entry.line.zh || held.entry.line.text : held.entry.diary?.bodyZh}</span>
          {held.entry.line?.zh || held.entry.diary ? <span className="ja" lang="ja">{held.entry.line?.text ?? held.entry.diary?.bodyJa}</span> : null}
        </span>
      </button>
      <button type="button" className="mh-off" aria-label={slot('release')} onClick={() => setHeld(null)}>
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" /></svg>
      </button>
      {hereAt !== null ? <Between from={held.at} to={hereAt} /> : null}
    </aside>
  );

  return (
    <section
      ref={sheetRef}
      className="memory-space"
      data-testid="memory-space"
      data-worldline={worldline}
      data-wl={worldline === 'beta' ? 'beta' : 'sg'}
      data-mode={mode}
      data-state={empty ? 'empty' : state.status}
      data-choosing={choosing || undefined}
      data-reduced-motion={String(reduced)}
      aria-label="Memory Space"
      tabIndex={-1}
      onContextMenu={(event) => { if (inFar && !window.getSelection()?.toString()) { event.preventDefault(); back(); } }}
    >
      {worldline !== chatWorldline ? <div className="m-elsewhere" aria-hidden="true"><Atmosphere worldline={worldline} still /></div> : null}

      <header className="m-top">
        <button type="button" className="m-back" data-testid="memory-back" aria-label={trail.length || pile || mode !== 'near' ? '回退' : '回到对话'} onClick={() => back()}>
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M13 8H3.5M7.5 3.8 3.3 8l4.2 4.2" /></svg>
        </button>
        <span className="m-word" aria-hidden="true">AMADEUS</span>
        <span className="m-date" data-testid="memory-date">
          <Digits text={md(date.getTime())} />
          <span className="dow">({date.getFullYear() === thisYear ? WEEKDAY[date.getDay()] : date.getFullYear()})</span>
        </span>
        <span className="m-title">
          {talk ? (
            <>
              {talk.no ? <span className="no">{conversationNo(talk.no)}</span> : null}
              <span className="t">{talk.title}</span>
              {goThere && reading ? (
                <button type="button" className="go" aria-label={slot('goThere')} title={slot('goThere')} onClick={goThere}>
                  <svg viewBox="0 0 14 14" width="13" height="13" aria-hidden="true"><path d="M3.5 10.5l7-7M5 3.5h5.5V9" /></svg>
                </button>
              ) : null}
            </>
          ) : null}
        </span>
        <div className="m-booth">
          <button type="button" className="m-key" aria-label="记忆" aria-pressed="true" onClick={requestClose}>
            <span className="glyph"><Engram /><PencilRing seed="memory" /></span><span aria-hidden="true">记忆</span>
          </button>
          <div className="m-scope">
            <button type="button" data-testid="memory-scope" aria-haspopup="listbox" aria-expanded={scopeMenu} aria-label={`浏览范围 ${who(identityMode)} · ${worldline === 'beta' ? 'β' : 'SG'}`} onClick={() => setScopeMenu((open) => !open)}>
              <span className="line" aria-hidden="true">{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</span>
              <Nixie value={DIVERGENCE[worldline]} label={DIVERGENCE[worldline]} size="sm" />
              <span className="who" aria-hidden="true">{who(identityMode)}<i /></span>
            </button>
            <PresencePopover open={scopeMenu}>
              {({ presenceProps, leaving }) => (
                <div {...presenceProps} className={`m-scopes ${presenceProps.className}`} data-testid={leaving ? undefined : 'memory-scope-menu'}>
                  <ul role="listbox" aria-label="浏览范围">
                    {SCOPES.map((option) => {
                      const on = option.worldline === worldline && option.identityMode === identityMode;
                      return (
                        <li key={`${option.identityMode}-${option.worldline}`} role="option" aria-selected={on} tabIndex={leaving ? -1 : 0} data-line={option.worldline}
                          onClick={leaving ? undefined : () => pickScope(option)}
                          onKeyDown={(event) => { if (!leaving && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); pickScope(option); } }}>
                          <span>{who(option.identityMode)}</span><small>{option.worldline === 'beta' ? 'β' : 'SG'}</small>
                        </li>
                      );
                    })}
                  </ul>
                  <p>只是浏览，对话不变</p>
                </div>
              )}
            </PresencePopover>
          </div>
          <nav className="m-views" aria-label="记忆空间">
            {([['far', '图谱', 'chart'], ['archive', '档案', 'archive'], ['voices', '声音', 'voices']] as const).map(([to, label, id]) => (
              <button key={to} type="button" data-testid={`memory-tab-${id}`} aria-pressed={mode === to} onClick={() => show(to)}>{label}</button>
            ))}
          </nav>
        </div>
      </header>

      <div className="m-figure" data-testid="memory-plate" data-shown={beside && state.status === 'ready' ? true : undefined} aria-hidden={!inFar || undefined}>
        <Funnel width={size.width} height={size.height} seat={seat} far={stood} plan={plan} visit={scopeKey} here={hereKey} held={held?.sitting ?? null} kin={kin}
          hover={pointed?.key ?? hover ?? (next ? keyOf(next.place) : null)} lit={lit} worldline={worldline} reduced={reduced} onHover={hoverKey} onPick={pick} onTopic={openTopic} />
        {!stood && beside && ready ? <button type="button" className="m-step" tabIndex={-1} aria-hidden="true" style={{ left: seat.x, top: seat.y, width: seat.width, height: seat.height }} onClick={() => { if (inFar) setPile(null); else show('far'); }} /> : null}
      </div>

      <div className="m-side" data-shown={beside || undefined} inert={!beside}>
        <Finder inputRef={inputRef} value={query} onChange={type} onClear={unsearch} onKey={onFindKey} />
        {sittings.length ? (
          <Rail sittings={sittings} today={today} height={railHeight} here={sitting} day={here?.line?.at ?? sitting?.at ?? today} held={held?.at ?? null} lit={lit} open
            pointed={pointed ? { sitting: pointed, lines: lookLines(pointed) } : null} reduced={reduced} onPoint={pointAt}
            onGo={(row) => { setPointed(null); if (mode === 'voices') { push(); setMode('near'); } else if (choosing || pile) { push(); setFoundOpen(false); setPile(null); } go(placeOf(row), { turn: hereAt !== null && row.at < hereAt ? -1 : 1 }); }} />
        ) : null}
      </div>

      <main className="m-page" data-shown={near || (inFar && Boolean(pile)) || undefined} inert={!near && !pile}>
        {state.status === 'loading' ? <p className="m-say" role="status">正在读取记忆…</p> : null}
        {state.status === 'unavailable' || state.status === 'failed' ? (
          <div className="m-say" role="alert">
            <h2>{state.status === 'unavailable' ? '记忆存储暂时不可用' : '无法读取记忆。'}</h2>
            {state.status === 'failed' ? <p>记忆本身没有改动。</p> : null}
            <div><button type="button" className="m-btn" data-testid="memory-retry" onClick={() => void library.open()}>重试</button><button type="button" className="m-btn" onClick={requestClose}>返回对话</button></div>
          </div>
        ) : null}
        {empty ? <p className="m-say is-empty" data-testid="memory-empty">还没有长期记忆，聊过之后会记在这里。</p> : null}

        {choosing ? (
          <Found label={pile?.label ?? slot('results')} hits={results} cursor={cursor} name={name} status={pile ? 'ready' : searchFailed ? 'failed' : settled ? 'ready' : 'reading'}
            more={!pile && Boolean(settled?.more)} partial={!pile && Boolean(settled?.failed)} scrollRef={foundRef} onCursor={setCursor} onOpen={openHit}
            onMore={() => setPages((n) => n + 1)} onRetry={() => { setSearchFailed(false); setAgain((n) => n + 1); }} />
        ) : (
          <>
            {heldBody}
            <div className="m-leaf" data-turn={turned || undefined} key={place?.record ? loneId : sitting?.key ?? 'none'}>
              {failed ? (
                <div className="m-say" role="alert"><Words of="pageFailed" /><div><button type="button" className="m-btn" onClick={() => { if (place) { setFailed(false); go(place); } }}>重试</button></div></div>
              ) : sitting && entries ? (
                <Passage key={sitting.key} sitting={sitting} entries={entries} here={here?.id ?? null} notes={notes?.key === pageKey ? notes.notes : NO_NOTES} voices={shelf} player={voice}
                  scope={scope} name={name} find={find} reduced={reduced} scrollRef={pageRef} resume={resume} turnRef={turnRef}
                  onHere={(entry) => setPlace({ talkId: sitting.talkId, at: entry.at, lineId: entry.line?.id, diaryId: entry.diary?.diaryId })}
                  held={heldHere ? held?.entry.id ?? null : null}
                  onHold={(entry) => setHeld((now) => (now?.sitting === sitting.key && now.entry.id === entry.id ? null : {
                    place: { talkId: sitting.talkId, at: entry.at, lineId: entry.line?.id, diaryId: entry.diary?.diaryId }, entry, at: sitting.at, sitting: sitting.key,
                  }))}
                  onNote={(note) => openArchive({ kind: note.kind, recordId: note.id })}
                  onGo={(next) => { push(); go(next); focusPage(); }} />
              ) : place?.record && record?.id === loneId ? (
                <div className="mp is-record" ref={(node) => { pageRef.current = node; }}>
                  <div className="mp-record" data-here="true" tabIndex={0}>
                    <i aria-hidden="true" />
                    <p>{record.text}</p>
                    <Words of="sourceGone" />
                    <button type="button" className="m-btn" onClick={() => place.record && openArchive({ kind: place.record.kind, recordId: place.record.id })}>在档案中打开 ↗</button>
                  </div>
                </div>
              ) : null}
            </div>
            {sitting && entries ? (
              <nav className="m-turn">
                {older ? <button type="button" data-testid="memory-older" onClick={() => turn(-1)}><span aria-hidden="true">←</span>{turnLabel(older)}</button> : <span />}
                {newer ? <button type="button" data-testid="memory-newer" onClick={() => turn(1)}>{turnLabel(newer)}<span aria-hidden="true">→</span></button> : <span />}
              </nav>
            ) : null}
          </>
        )}
      </main>

      {inFar && !pile && (over || here || place?.record) ? (
        <aside className="m-caption" data-testid="memory-caption">
          <button type="button" onClick={() => { if (over) landOn(over); else land(); }}>
            <b>{md(over?.at ?? shownAt ?? today)}<small>({WEEKDAY[new Date(over?.at ?? shownAt ?? today).getDay()]})</small></b>
            {overNote ? <span className="zh">{overNote.label}</span> : pointed ? <><span className="you">{caption?.you}</span><span className="zh">{caption?.her}</span></> : <HereWords entry={here} text={record?.id === loneId ? record?.text : undefined} />}
          </button>
        </aside>
      ) : null}

      {archiveSeen ? (
        <div className="m-pane" data-shown={mode === 'archive' || undefined} inert={mode !== 'archive'}>
          <ArchiveView module={archive} scope={scope} width={size.width} reducedMotion={reduced} hidden={mode !== 'archive'}
            onGoToLine={(next) => past(() => { push(); setMode('near'); go(next); focusPage(); })} />
        </div>
      ) : null}
      {voicesSeen ? (
        <div className="m-pane is-voices" data-shown={mode === 'voices' || undefined} inert={mode !== 'voices'}>
          <VoicesView scope={scope} scopeKey={scopeKey} shown={mode === 'voices'} player={voice}
            canGo={(kept) => talks.some((row) => row.id === kept.conversation_id)}
            onGoToLine={(kept) => { push(); setMode('near'); go(voicePlace(kept)); focusPage(); }}
            onPoint={(kept) => hoverKey(kept ? keyOf(voicePlace(kept)) : null)}
            onDropped={(kept) => setVoices((now) => now && { ...now, map: new Map([...now.map].filter(([, item]) => item.id !== kept.id)) })} />
        </div>
      ) : null}
    </section>
  );
}

function HereWords({ entry, text }: { entry: Entry | null; text?: string }) {
  if (text) return <span className="zh">{text}</span>;
  const line: Line | undefined = entry?.line;
  if (line) return <><span className="zh">{line.zh || line.text}</span>{line.zh ? <span className="ja" lang="ja">{line.text}</span> : null}</>;
  return entry?.diary ? <><span className="zh">{entry.diary.bodyZh}</span><span className="ja" lang="ja">{entry.diary.bodyJa}</span></> : null;
}

/** A day per tick, a longer one each week: how long it was, seen rather than said. */
function Between({ from, to }: { from: number; to: number }) {
  const start = new Date(from).setHours(0, 0, 0, 0);
  const days = Math.round((new Date(to).setHours(0, 0, 0, 0) - start) / 86_400_000);
  const count = Math.abs(days);
  if (!count) return null;
  const weekly = count > 84;
  const ticks = weekly ? Math.min(160, Math.round(count / 7)) : count;
  const gap = weekly ? 3 : Math.min(9, 420 / count);
  let d = '';
  for (let i = 0; i <= ticks; i += 1) d += `M${(i * gap + .5).toFixed(1)} 0v${(weekly ? i % 4 : i % 7) === 0 ? 9 : 5}`;
  return <svg className="mh-days" width={ticks * gap + 1} height="10" aria-hidden="true" data-back={days < 0 || undefined}><path d={d} /></svg>;
}

/** The date's figures change one by one, in place. */
function Digits({ text }: { text: string }) {
  return <span className="d">{[...text].map((digit, i) => <span key={`${i}${digit}`} className="n">{digit}</span>)}</span>;
}
