// How much of a conversation one page shows, and which conversation is before or after it.
import type { Line, Talk } from './talks';

/** A turn: what you said and what she answered to it. Lines of one turn share its id; without one, your line opens a turn. */
export function turnsOf(lines: readonly Line[]): Line[][] {
  const turns: Line[][] = [];
  for (const line of lines) {
    const last = turns[turns.length - 1];
    const sameTurn = last && (line.turnId !== null
      ? last[0].turnId === line.turnId
      : line.who === 'her' && last.every((l) => l.turnId === null));
    if (sameTurn) last.push(line); else turns.push([line]);
  }
  return turns;
}

export type Window = { lines: Line[]; before: number; after: number };

/** A page short enough to read at a glance; a longer conversation is shown around the line you came for. */
export const PAGE_TURNS = 6;

/**
 * The lines one page shows. With `anchor`, the turns around it (two before, two after when there are); without,
 * the beginning, or the end when `fromEnd`. `before` and `after` count the lines left out on either side.
 */
export function windowOf(lines: readonly Line[], anchor: number | null, fromEnd = false): Window {
  const turns = turnsOf(lines);
  if (turns.length <= PAGE_TURNS) return { lines: [...lines], before: 0, after: 0 };
  const at = anchor === null ? -1 : turns.findIndex((turn) => turn.some((line) => line.id === anchor));
  let start: number;
  if (at >= 0) start = Math.max(0, Math.min(at - 2, turns.length - 5));
  else start = fromEnd ? turns.length - 4 : 0;
  const end = Math.min(turns.length, start + (at >= 0 ? 5 : 4));
  const count = (list: Line[][]) => list.reduce((n, turn) => n + turn.length, 0);
  return { lines: turns.slice(start, end).flat(), before: count(turns.slice(0, start)), after: count(turns.slice(end)) };
}

/** The conversations either side of this one in time, of the same scope. */
export function neighbours(talks: readonly Talk[], talkId: string): { earlier: Talk | null; later: Talk | null } {
  const at = talks.findIndex((talk) => talk.id === talkId);
  if (at < 0) return { earlier: null, later: null };
  return { earlier: talks[at - 1] ?? null, later: talks[at + 1] ?? null };
}

/** Talks grouped by month, newest month first and newest talk first within it, as the conversation list reads. */
export function byMonth(talks: readonly Talk[]): Array<{ key: string; year: number; month: number; talks: Talk[] }> {
  const groups = new Map<string, { key: string; year: number; month: number; talks: Talk[] }>();
  for (const talk of [...talks].sort((a, b) => b.at - a.at)) {
    const d = new Date(talk.at);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    let group = groups.get(key);
    if (!group) { group = { key, year: d.getFullYear(), month: d.getMonth() + 1, talks: [] }; groups.set(key, group); }
    group.talks.push(talk);
  }
  return [...groups.values()];
}
