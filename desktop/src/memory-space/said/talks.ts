// What was said, read back as it was stored: the conversations of one scope and their lines.
// Read-only. Every row is checked against the scope it was asked for; anything else never reaches the page.
import { apiFetch } from '../../apiBase';
import { parseMs } from '../chartTime';
import type { ChartScope } from '../scope';

/** One conversation, as the list gives it. */
export type Talk = {
  id: string;
  title: string;
  /** When its first line was said. */
  at: number;
  /** When its last line was said. */
  lastAt: number;
};

/** One stored line. `id` is the message's id in the store; with `talkId` it is the line's stable address. */
export type Line = {
  id: number;
  talkId: string;
  turnId: string | null;
  who: 'you' | 'her';
  /** Your words as typed, or her Japanese without its emotion tags. */
  said: string;
  /** Her line's Chinese subtitle, when one was kept. */
  zh: string | null;
  at: number;
};

export type ReadError = { kind: 'gone' | 'unavailable' | 'failed' };
export type Read<T> = { ok: true; value: T } | { ok: false; error: ReadError };

const EMO = /\[EMO:[^\]]*\]/gi;

/** Her stored reply without the emotion tags the voice reads. */
export function plainReply(text: string): string {
  return text.replace(EMO, '').replace(/\s{2,}/g, ' ').trim();
}

const text = (value: unknown): value is string => typeof value === 'string';

function scopeParams(scope: ChartScope, extra: Record<string, string> = {}): string {
  return new URLSearchParams({ session_id: scope.sessionId, worldline: scope.worldline, ...extra }).toString();
}

async function getJson(path: string, signal?: AbortSignal, fetcher?: typeof fetch): Promise<Read<unknown>> {
  let response: Response;
  try {
    response = await apiFetch(path, signal ? { signal } : {}, fetcher ?? fetch);
  } catch (error) {
    if (signal?.aborted) throw error;
    return { ok: false, error: { kind: 'failed' } };
  }
  if (response.status === 404) return { ok: false, error: { kind: 'gone' } };
  if (response.status === 503) return { ok: false, error: { kind: 'unavailable' } };
  if (!response.ok) return { ok: false, error: { kind: 'failed' } };
  try {
    return { ok: true, value: await response.json() };
  } catch {
    return { ok: false, error: { kind: 'failed' } };
  }
}

/** A conversation row of this scope's identity, or null: a row of the other identity, or a malformed one, is never shown. */
export function parseTalk(row: unknown, scope: ChartScope): Talk | null {
  if (!row || typeof row !== 'object') return null;
  const r = row as Record<string, unknown>;
  if (!text(r.id) || !text(r.title) || r.identity_mode !== scope.identityMode) return null;
  if (r.worldline !== undefined && r.worldline !== scope.worldline) return null;
  const at = parseMs(r.created_at);
  const lastAt = parseMs(r.last_active_at);
  if (!Number.isFinite(at)) return null;
  return { id: r.id, title: r.title.trim(), at, lastAt: Number.isFinite(lastAt) ? Math.max(at, lastAt) : at };
}

/** The stored lines a person can read back: what you said and what she answered. Anything else is left out. */
export function parseLines(rows: unknown, talkId: string): Line[] | null {
  if (!Array.isArray(rows)) return null;
  const out: Line[] = [];
  for (const row of rows) {
    if (!row || typeof row !== 'object') continue;
    const r = row as Record<string, unknown>;
    if (typeof r.id !== 'number' || !Number.isInteger(r.id) || !text(r.content)) continue;
    if (r.conversation_id !== undefined && String(r.conversation_id) !== talkId) continue;
    if (r.role !== 'user' && r.role !== 'assistant') continue;
    const at = parseMs(r.created_at);
    const said = r.role === 'assistant' ? plainReply(r.content) : r.content.trim();
    const zh = r.role === 'assistant' && text(r.translation) && r.translation.trim() ? r.translation.trim() : null;
    if (!said && !zh) continue;
    out.push({
      id: r.id, talkId, turnId: text(r.turn_id) ? r.turn_id : null, who: r.role === 'user' ? 'you' : 'her',
      said, zh, at: Number.isFinite(at) ? at : Number.NaN,
    });
  }
  return out.sort((a, b) => a.id - b.id);
}

/** This scope's conversations, oldest first. With `query`, only those whose words or title hold it. */
export async function fetchTalks(
  scope: ChartScope,
  options: { query?: string; signal?: AbortSignal; fetcher?: typeof fetch } = {},
): Promise<Read<Talk[]>> {
  const query = options.query?.trim();
  const read = await getJson(`/api/conversations?${scopeParams(scope, query ? { query } : {})}`, options.signal, options.fetcher);
  if (!read.ok) return read;
  if (!Array.isArray(read.value)) return { ok: false, error: { kind: 'failed' } };
  const talks = read.value.map((row) => parseTalk(row, scope)).filter((talk): talk is Talk => talk !== null);
  return { ok: true, value: talks.sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1)) };
}

export async function fetchLines(
  scope: ChartScope,
  talkId: string,
  options: { signal?: AbortSignal; fetcher?: typeof fetch } = {},
): Promise<Read<Line[]>> {
  const read = await getJson(
    `/api/conversations/${encodeURIComponent(talkId)}/messages?${scopeParams(scope)}`, options.signal, options.fetcher,
  );
  if (!read.ok) return read;
  const lines = parseLines(read.value, talkId);
  return lines ? { ok: true, value: lines } : { ok: false, error: { kind: 'failed' } };
}
