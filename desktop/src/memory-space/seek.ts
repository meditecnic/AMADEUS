import { fetchExperiencesPage, fetchFactsPage, type DiaryBrowseRow } from './archiveApi';
import { parseMs } from './chartTime';
import type { Library, Line, Place, Talk } from './library';

/** Looking for a line by a few words of it. Reads what the store already keeps, for the person at the screen: nothing is
 *  indexed, saved or handed to a model, and the words are gone with the page. */

export type Excerpt = { before: string; match: string; after: string };

export type Hit = {
  key: string;
  at: number;
  place: Place;
  /** Whose words matched; a record is what was noted down, a title only names the talk. */
  kind: 'you' | 'her' | 'diary' | 'record' | 'talk';
  /** The words where they matched. */
  zh: Excerpt | null;
  ja: Excerpt | null;
  talk: Talk | null;
};

const LEAD = 16;
const TAIL = 64;
/** Talks opened at a time, and per page of results. */
const ABREAST = 6;
export const TALKS_PER_PAGE = 40;

const fold = (value: string) => value.toLowerCase();

/** The words around a match, or the start of the text when the match is in its other language. */
export function excerpt(text: string, query: string): Excerpt | null {
  const flat = text.replace(/\s+/g, ' ');
  const at = fold(flat).indexOf(fold(query.replace(/\s+/g, ' ')));
  if (at < 0) return null;
  const from = Math.max(0, at - LEAD);
  const end = at + query.length;
  return {
    before: `${from ? '…' : ''}${flat.slice(from, at)}`,
    match: flat.slice(at, end),
    after: `${flat.slice(end, end + TAIL)}${flat.length > end + TAIL ? '…' : ''}`,
  };
}

const opening = (text: string): Excerpt | null => {
  const flat = text.replace(/\s+/g, ' ').trim();
  return flat ? { before: '', match: '', after: flat.length > LEAD + TAIL ? `${flat.slice(0, LEAD + TAIL)}…` : flat } : null;
};

/** One hit per line: her words and their translation are the same line. */
export function hitsInTalk(talk: Talk, lines: readonly Line[], query: string): Hit[] {
  const hits: Hit[] = [];
  for (const line of lines) {
    const said = excerpt(line.text, query);
    const zh = line.who === 'her' ? excerpt(line.zh, query) : null;
    if (!said && !zh) continue;
    hits.push({
      key: `line:${talk.id}:${line.id}`, at: line.at, kind: line.who, talk, place: { talkId: talk.id, at: line.at, lineId: line.id },
      ja: line.who === 'her' ? said ?? opening(line.text) : null,
      zh: line.who === 'her' ? zh ?? opening(line.zh) : said,
    });
  }
  if (!hits.length && lines.length && excerpt(talk.title, query)) {
    hits.push({ key: `talk:${talk.id}`, at: talk.firstAt, kind: 'talk', talk, place: { talkId: talk.id, at: lines[0].at, lineId: lines[0].id }, ja: null, zh: excerpt(talk.title, query) });
  }
  return hits;
}

export function hitsInDiaries(diaries: readonly DiaryBrowseRow[], talks: readonly Talk[], query: string): Hit[] {
  return diaries.flatMap((diary): Hit[] => {
    const ja = excerpt(diary.bodyJa, query);
    const zh = excerpt(diary.bodyZh, query);
    if (!ja && !zh) return [];
    const at = parseMs(diary.writtenAt);
    return [{
      key: `diary:${diary.diaryId}`, at, kind: 'diary', talk: talks.find((talk) => talk.id === diary.conversationId) ?? null,
      place: { talkId: diary.conversationId, at, diaryId: diary.diaryId }, ja: ja ?? opening(diary.bodyJa), zh: zh ?? opening(diary.bodyZh),
    }];
  });
}

async function hitsInRecords(library: Library, query: string, signal: AbortSignal): Promise<Hit[]> {
  const filters = { query, limit: 20, offset: 0 };
  const [facts, experiences] = await Promise.all([
    fetchFactsPage(library.scope, filters, { signal }), fetchExperiencesPage(library.scope, filters, { signal }),
  ]);
  const hit = (kind: 'fact' | 'experience', id: string, text: string, at: number): Hit => (
    { key: `${kind}:${id}`, at, kind: 'record', talk: null, place: { talkId: '', at, record: { kind, id } }, ja: null, zh: excerpt(text, query) ?? opening(text) }
  );
  return [
    ...(facts.type === 'ok' ? facts.payload.rows.map((row) => hit('fact', row.factId, row.displayText, parseMs(row.updatedAt))) : []),
    ...(experiences.type === 'ok' ? experiences.payload.rows.map((row) => hit('experience', row.experienceId, row.displayText, parseMs(row.createdAt))) : []),
  ];
}

export type Search = { hits: Hit[]; more: boolean; failed: boolean };

/** Newest first. `pages` opens that many pages of talks; the rest wait until they are asked for. */
export async function seek(library: Library, query: string, pages: number, signal: AbortSignal): Promise<Search> {
  const [talks, records] = await Promise.all([library.find(query, signal), hitsInRecords(library, query, signal)]);
  const open = talks.slice(0, pages * TALKS_PER_PAGE);
  if (signal.aborted) throw new DOMException('superseded', 'AbortError');
  library.admit(open);
  let failed = false;
  const found: Hit[][] = new Array(open.length);
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(ABREAST, open.length) }, async () => {
    while (next < open.length && !signal.aborted) {
      const mine = next;
      next += 1;
      try {
        found[mine] = hitsInTalk(open[mine], await library.talk(open[mine].id), query);
      } catch { found[mine] = []; failed = true; }
    }
  }));
  if (signal.aborted) throw new DOMException('superseded', 'AbortError');
  const lines = found.flat();
  // Noted down word for word, the line itself says it better.
  const full = (hit: Hit) => (hit.zh ? `${hit.zh.before}${hit.zh.match}${hit.zh.after}` : '');
  const said = new Set(lines.map(full));
  const hits = [...lines, ...hitsInDiaries(library.snapshot().diaries, library.snapshot().talks, query), ...records.filter((hit) => !said.has(full(hit)))]
    .sort((a, b) => b.at - a.at);
  return { hits, more: talks.length > open.length, failed };
}
