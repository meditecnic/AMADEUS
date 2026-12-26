// Finding a line by a few words you remember: in your words, her Japanese or its Chinese subtitle.
import type { Line, Talk } from './talks';

export type Field = 'said' | 'zh';

/** One line that holds the words. A line counts once, however many times and in however many of its texts. */
export type Hit = {
  talkId: string;
  lineId: number;
  who: Line['who'];
  at: number;
  /** When its conversation began: results read newest conversation first, and in the order said within one. */
  talkAt: number;
  /** Where the words were found first: what was said (yours, or her Japanese), else her subtitle. */
  field: Field;
  /** Both of her texts hold them. */
  both: boolean;
  /** A short piece of that text around the first match, marked as [before, match, after]. */
  piece: [string, string, string];
};

/** Case is ignored for Latin letters; Chinese and Japanese match as typed. Full-width and half-width forms are one. */
export function fold(text: string): string {
  return text.normalize('NFKC').toLowerCase();
}

/** Positions only shift under NFKC for a few compatibility characters; the piece is cut from the original text. */
function locate(text: string, needle: string): number {
  if (!needle) return -1;
  const folded = fold(text);
  if (folded.length === text.length) return folded.indexOf(needle);
  // Rare: folding changed the length. Walk the original text and compare piecewise.
  for (let i = 0; i < text.length; i += 1) {
    if (fold(text.slice(i, i + needle.length + 4)).startsWith(needle)) return i;
  }
  return -1;
}

export function pieceOf(text: string, at: number, length: number, room = 16): [string, string, string] {
  const start = Math.max(0, at - room);
  const end = Math.min(text.length, at + length + room * 2);
  return [
    (start > 0 ? '…' : '') + text.slice(start, at),
    text.slice(at, at + length),
    text.slice(at + length, end) + (end < text.length ? '…' : ''),
  ];
}

/** The lines of one conversation that hold `term`, in the order they were said. */
export function hitsIn(lines: readonly Line[], term: string, talkAt: number): Hit[] {
  const needle = fold(term.trim());
  if (!needle) return [];
  const out: Hit[] = [];
  for (const line of lines) {
    const inSaid = locate(line.said, needle);
    const inZh = line.zh ? locate(line.zh, needle) : -1;
    if (inSaid < 0 && inZh < 0) continue;
    const field: Field = inSaid >= 0 ? 'said' : 'zh';
    const source = field === 'said' ? line.said : line.zh!;
    const at = field === 'said' ? inSaid : inZh;
    out.push({
      talkId: line.talkId, lineId: line.id, who: line.who, at: line.at, talkAt, field, both: inSaid >= 0 && inZh >= 0,
      piece: pieceOf(source, at, needle.length),
    });
  }
  return out;
}

/** Newest conversation first, as the list of days is; within one conversation, in the order said. */
export function byNewest(a: Hit, b: Hit): number {
  if (a.talkId === b.talkId) return a.lineId - b.lineId;
  return (b.talkAt - a.talkAt) || (a.talkId < b.talkId ? -1 : 1);
}

/** What a search shows: a conversation whose title holds the words, or a line that does. */
export type Result = { kind: 'title'; talk: Talk } | { kind: 'line'; hit: Hit };

/**
 * The lines that hold the words, and the conversations whose titles do, read like the list of days: newest
 * conversation first, its title before its lines. A title is matched here too, as the store matches it, so words
 * remembered from a title never read as found nowhere.
 */
export function results(hits: readonly Hit[], talks: readonly Talk[], term: string): Result[] {
  const needle = fold(term.trim());
  if (!needle) return [];
  const rows = [
    ...talks.filter((talk) => fold(talk.title).includes(needle))
      .map((talk) => ({ row: { kind: 'title', talk } as Result, at: talk.at, talkId: talk.id, order: -1 })),
    ...hits.map((hit) => ({ row: { kind: 'line', hit } as Result, at: hit.talkAt, talkId: hit.talkId, order: hit.lineId })),
  ];
  rows.sort((a, b) => (b.at - a.at) || (a.talkId < b.talkId ? -1 : a.talkId > b.talkId ? 1 : a.order - b.order));
  return rows.map(({ row }) => row);
}
