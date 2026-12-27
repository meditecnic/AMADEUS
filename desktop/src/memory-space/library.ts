import { apiFetch } from '../apiBase';
import { conversationTitle } from '../conversationTitle';
import type { ConversationSummary } from '../components/HistorySidebar';
import { stripHistoryEmotionTags } from '../workstation/emotion';
import { conversationNumbers } from '../workstation/numbering';
import type { SentAttachment } from '../workstation/stage2/types';
import { fetchDiaries, type DiaryBrowseRow } from './archiveApi';
import { parseMs } from './chartTime';
import type { ChartScope } from './fetchChart';

/** What was said, read back. A talk is a conversation; a sitting is a stretch of it without a long silence, and is
 *  what the reader turns to. Nothing here is written anywhere: it lives as long as the page is open. */

export type Talk = {
  id: string;
  title: string;
  /** Its number in the session list. */
  no: number;
  firstAt: number;
  lastAt: number;
  /** The conversation open in the workstation. */
  selected: boolean;
};

export type Line = {
  id: number;
  who: 'you' | 'her';
  /** Your words, or her Japanese. */
  text: string;
  zh: string;
  /** When it was said. Not its own hour unless `timed`: only where it goes among the others. */
  at: number;
  timed: boolean;
  attachments: SentAttachment[];
  /** Titles of the sheets that came with the line. */
  sheets: string[];
};

export type Sitting = {
  key: string;
  talkId: string;
  at: number;
  until: number;
  /** null until the conversation has been read: its start and end are all that is known of it. */
  lines: number | null;
};

/** Where the reader is. Ids only: it survives a turn of the page and a visit to the conversation, never a quit. */
export type Place = { talkId: string; at: number; lineId?: number; diaryId?: string; record?: { kind: 'fact' | 'experience'; id: string } };

export type ReadError = 'unavailable' | 'failed' | 'gone';

export type LibraryState = {
  status: 'loading' | 'ready' | 'unavailable' | 'failed';
  talks: Talk[];
  sittings: Sitting[];
  diaries: DiaryBrowseRow[];
  /** The list stops at the newest 200; what is older can be found, not leafed to. */
  cut: boolean;
};

export const LIST_LIMIT = 200;
/** A silence this long ends a sitting: the talk went on another time. */
export const SILENCE_MS = 4 * 3_600_000;

const scopeParams = (scope: ChartScope, extra: Record<string, string> = {}) => (
  new URLSearchParams({ session_id: scope.sessionId, worldline: scope.worldline, ...extra }).toString()
);

async function read(path: string, signal: AbortSignal): Promise<unknown> {
  let response: Response;
  try {
    response = await apiFetch(path, { signal });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new LibraryError('failed');
  }
  if (!response.ok) throw new LibraryError(response.status === 404 ? 'gone' : response.status === 503 ? 'unavailable' : 'failed');
  return response.json().catch(() => { throw new LibraryError('failed'); });
}

export class LibraryError extends Error {
  constructor(readonly kind: ReadError) { super(kind); }
}

const isRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown) => (typeof value === 'string' ? value : '');

/** The conversations of one identity. A row that does not say whose it is belongs to nobody. */
export function parseTalks(body: unknown, scope: ChartScope): { talks: Talk[]; rows: number } {
  if (!Array.isArray(body)) throw new LibraryError('failed');
  const rows = body.filter(isRecord).filter((row) => text(row.id));
  const numbers = conversationNumbers(rows as unknown as ConversationSummary[]);
  const talks: Talk[] = [];
  for (const row of rows) {
    if (row.identity_mode !== scope.identityMode) continue;
    const firstAt = parseMs(row.created_at);
    const lastAt = parseMs(row.last_active_at ?? row.created_at);
    if (Number.isNaN(firstAt)) continue;
    talks.push({
      id: text(row.id), title: conversationTitle(text(row.title).trim(), row.title_source), no: numbers.get(text(row.id)) ?? 0,
      firstAt, lastAt: Number.isNaN(lastAt) ? firstAt : Math.max(firstAt, lastAt), selected: row.is_selected === true,
    });
  }
  return { talks, rows: rows.length };
}

export function parseLines(body: unknown, begun: number): Line[] {
  if (!Array.isArray(body)) throw new LibraryError('failed');
  const lines: Line[] = [];
  for (const row of body) {
    if (!isRecord(row) || typeof row.id !== 'number' || (row.role !== 'user' && row.role !== 'assistant')) continue;
    const her = row.role === 'assistant';
    const said = her ? stripHistoryEmotionTags(text(row.content)).trim() : text(row.content);
    const attachments = Array.isArray(row.attachments) ? row.attachments as SentAttachment[] : [];
    const sheets = Array.isArray(row.sheets) ? row.sheets.filter(isRecord).map((sheet) => text(sheet.title)).filter(Boolean) : [];
    if (!said.trim() && !text(row.translation).trim() && !attachments.length && !sheets.length) continue;
    lines.push({
      id: row.id, who: her ? 'her' : 'you', text: said, zh: her ? text(row.translation).trim() : '',
      at: parseMs(row.created_at), timed: !Number.isNaN(parseMs(row.created_at)), attachments, sheets,
    });
  }
  // A line without a time goes with the one before it, or, when no line has one, with the beginning of its talk.
  let last = lines.find((line) => line.timed)?.at ?? begun;
  for (const line of lines) { if (!line.timed) line.at = last; last = line.at; }
  return lines;
}

/** Splits a talk where it fell silent. */
export function sittingsOf(talk: Talk, lines: readonly Line[] | undefined): Sitting[] {
  if (!lines) {
    const ends = talk.lastAt - talk.firstAt > 12 * 3_600_000 ? [talk.firstAt, talk.lastAt] : [talk.firstAt];
    return ends.map((at, i) => ({ key: `${talk.id}:${i}`, talkId: talk.id, at, until: ends.length > 1 ? at : talk.lastAt, lines: null }));
  }
  const out: Sitting[] = [];
  for (const line of lines) {
    const open = out[out.length - 1];
    if (open && line.at - open.until < SILENCE_MS) { open.until = Math.max(open.until, line.at); open.lines = (open.lines ?? 0) + 1; }
    else out.push({ key: `${talk.id}:${out.length}`, talkId: talk.id, at: line.at, until: line.at, lines: 1 });
  }
  return out;
}

export const linesIn = (sitting: Sitting, lines: readonly Line[]) => lines.filter((line) => line.at >= sitting.at && line.at <= sitting.until);

/** The sitting a place is in: the one that spans it, or else the nearest one of the same talk. */
export function sittingAt(sittings: readonly Sitting[], place: Place): Sitting | null {
  let best: Sitting | null = null;
  let gap = Infinity;
  for (const sitting of sittings) {
    if (sitting.talkId !== place.talkId) continue;
    const off = place.at < sitting.at ? sitting.at - place.at : place.at > sitting.until ? place.at - sitting.until : 0;
    if (off < gap) { best = sitting; gap = off; }
  }
  return best;
}

/** The diary written over lines of this sitting: its range says which, and a range that is not given only says the talk. */
export function diariesIn(diaries: readonly DiaryBrowseRow[], talkId: string, lines: readonly Line[], all: readonly Line[]): DiaryBrowseRow[] {
  if (!lines.length) return [];
  const [first, last] = [lines[0].id, lines[lines.length - 1].id];
  const end = all[all.length - 1]?.id;
  return diaries.filter((diary) => {
    if (diary.conversationId !== talkId) return false;
    const until = diary.lastMessageId;
    if (until === null || !all.some((line) => line.id === until)) return last === end;
    return until >= first && until <= last;
  });
}

export type Library = ReturnType<typeof createLibrary>;

export function createLibrary(scope: ChartScope) {
  const life = new AbortController();
  const lines = new Map<string, Line[]>();
  const reading = new Map<string, Promise<Line[]>>();
  const listeners = new Set<() => void>();
  const begun = new Map<string, number>();
  let state: LibraryState = { status: 'loading', talks: [], sittings: [], diaries: [], cut: false };

  const put = (next: Partial<LibraryState>) => {
    if (life.signal.aborted) return;
    state = { ...state, ...next };
    listeners.forEach((listener) => listener());
  };
  const arrange = (talks: Talk[]) => talks.flatMap((talk) => sittingsOf(talk, lines.get(talk.id))).sort((a, b) => a.at - b.at);

  async function list(): Promise<void> {
    try {
      const { talks, rows } = parseTalks(await read(`/api/conversations?${scopeParams(scope)}`, life.signal), scope);
      const cut = rows >= LIST_LIMIT;
      for (const row of talks) begun.set(row.id, row.firstAt);
      // Talks a search brought in from beyond the list stay reachable.
      const known = new Set(talks.map((talk) => talk.id));
      const all = [...talks, ...(cut ? state.talks.filter((talk) => !known.has(talk.id)) : [])];
      // A talk that was opened and never used looks like one of a single line. When there may be nothing else, look first.
      if (all.length < 4) await Promise.all(all.filter((row) => row.lastAt === row.firstAt).map((row) => talk(row.id).catch(() => null)));
      put({ status: 'ready', talks: all, sittings: arrange(all), cut });
    } catch (error) {
      if (!life.signal.aborted) put({ status: (error as LibraryError).kind === 'unavailable' ? 'unavailable' : 'failed' });
    }
  }

  async function readDiaries(): Promise<void> {
    const result = await fetchDiaries(scope, { signal: life.signal });
    if (result.type === 'ok') put({ diaries: result.payload });
  }

  /** One the list stopped short of, or that is not this scope's to show. */
  async function meet(id: string): Promise<void> {
    if (state.talks.some((row) => row.id === id)) return;
    admit([await about(id)]);
  }

  async function about(id: string): Promise<Talk> {
    const [one] = parseTalks([await read(`/api/conversations/${encodeURIComponent(id)}?${scopeParams(scope)}`, life.signal)], scope).talks;
    if (!one) throw new LibraryError('gone');
    return { ...one, no: 0 };
  }

  function admit(found: Talk[]) {
    const known = new Set(state.talks.map((row) => row.id));
    const fresh = found.filter((row) => !known.has(row.id));
    for (const row of fresh) begun.set(row.id, row.firstAt);
    if (fresh.length) { const talks = [...state.talks, ...fresh]; put({ talks, sittings: arrange(talks) }); }
  }

  /** The lines of a talk, read once. A talk that is gone leaves the library. */
  function talk(id: string): Promise<Line[]> {
    const kept = lines.get(id);
    if (kept) return Promise.resolve(kept);
    const going = reading.get(id);
    if (going) return going;
    const mine = (async () => {
      try {
        if (state.status === 'ready') await meet(id);
        const body = await read(`/api/conversations/${encodeURIComponent(id)}/messages?${scopeParams(scope)}`, life.signal);
        let got = parseLines(body, begun.get(id) ?? Number.NaN);
        if (got.some((line) => Number.isNaN(line.at))) got = parseLines(body, (await about(id)).firstAt);
        lines.set(id, got);
        put({ sittings: arrange(state.talks) });
        return got;
      } catch (error) {
        if (!life.signal.aborted && (error as LibraryError).kind === 'gone') {
          const talks = state.talks.filter((row) => row.id !== id);
          put({ talks, sittings: arrange(talks) });
        }
        throw error;
      } finally {
        reading.delete(id);
      }
    })();
    reading.set(id, mine);
    return mine;
  }

  return {
    scope,
    snapshot: () => state,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    /** What has already been read of a talk. */
    peek: (id: string) => lines.get(id),
    talk,
    open: async () => {
      put({ status: state.status === 'ready' ? 'ready' : 'loading' });
      await Promise.all([list(), readDiaries()]);
    },
    /** Everything again from the store: what was read before may be gone. */
    refresh: async () => { lines.clear(); await Promise.all([list(), readDiaries()]); },
    readDiaries,
    /** A search can reach talks the list did not. */
    admit,
    /** The talks that hold the words, newest first. Their numbers are those of the list; one from beyond it has none. */
    find: async (query: string, signal: AbortSignal) => {
      const found = parseTalks(await read(`/api/conversations?${scopeParams(scope, { query })}`, signal), scope).talks;
      const numbers = new Map(state.talks.map((row) => [row.id, row.no]));
      return found.map((row) => ({ ...row, no: numbers.get(row.id) ?? 0 })).sort((a, b) => b.lastAt - a.lastAt);
    },
    get closed() { return life.signal.aborted; },
    dispose() { life.abort(); listeners.clear(); lines.clear(); reading.clear(); },
  };
}

const RECENT_DIARY_MS = 14 * 86_400_000;

/** What a visit opens on when it was not sent anywhere: her newest diary if it is recent, else the last talk that is not
 *  the one just left, else that one. */
export function firstPlace(state: LibraryState): Place | null {
  const { sittings, talks, diaries } = state;
  if (!sittings.length) return null;
  const newest = sittings[sittings.length - 1];
  const here = new Set(talks.map((talk) => talk.id));
  const diary = diaries.filter((row) => here.has(row.conversationId))
    .map((row) => ({ row, at: parseMs(row.writtenAt) })).sort((a, b) => b.at - a.at)[0];
  if (diary && newest.at - diary.at < RECENT_DIARY_MS) return { talkId: diary.row.conversationId, at: diary.at, diaryId: diary.row.diaryId };
  const left = talks.find((talk) => talk.selected)?.id;
  const from = [...sittings].reverse().find((sitting) => sitting.talkId !== left) ?? newest;
  return { talkId: from.talkId, at: from.until };
}

/** The place a visit opens on, with its talk read. The list only knows when a talk was last touched, and its last line
 *  can be much older than that: what is read settles it. */
export async function landing(library: Library): Promise<Place | null> {
  for (let tries = 0; tries < 8; tries += 1) {
    const place = firstPlace(library.snapshot());
    if (!place) return null;
    if (library.peek(place.talkId)) return place;
    try { await library.talk(place.talkId); } catch { return place; }
  }
  return firstPlace(library.snapshot());
}
