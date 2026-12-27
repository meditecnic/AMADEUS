import { vi } from 'vitest';
import { createMemoryStore, handleMemory } from '../dev-mock/memory';
import type { KeptVoice } from '../workstation/keptVoices';

/** A backend for tests: a few made-up talks (words of the dev-mock's own), and its memory routes with every record
 *  sourced to the line of these talks that it quotes. */

type Said = { you: string } | { her: string; zh?: string };
export type FakeTalk = { id: string; title?: string; at: string; said: Said[]; who?: 'okabe' | 'self'; world?: 'steins_gate' | 'beta'; selected?: boolean; gapHours?: number; /** The store does not say when its lines were said. */ undated?: boolean; /** Too old for the list, which stops at the newest 200. */ beyondList?: boolean };

export const TALKS: FakeTalk[] = [
  { id: 'coffee', title: '早上那杯', at: '2026-09-02T08:12:00+08:00', said: [{ you: '早上一杯美式是固定的。' }, { her: '接続は安定しているわ。', zh: '连接很稳定。' }] },
  { id: 'lab', title: '实验记录', at: '2026-10-05T21:00:00+08:00', said: [{ you: '今天的实验进展如何？' }, { her: '記録は順調よ。', zh: '记录很顺利。' }] },
  { id: 'latte', title: '换了一种', at: '2026-10-20T08:30:00+08:00', said: [{ you: '我最近不喝美式了，改喝拿铁。' }, { her: 'まず、観測したことを一つずつ記録しましょう。', zh: '先把观测到的事情逐一记下来吧。' }] },
  { id: 'cat', title: '小黑', at: '2026-10-25T22:12:00+08:00', said: [{ you: '小黑最近掉毛掉得厉害。' }, { her: '仮説から確認しましょう。', zh: '从假设开始确认吧。' }] },
  { id: 'open', title: '观测笔记', at: '2026-11-02T21:40:00+08:00', selected: true, said: [{ you: '继续上次的讨论吧。' }, { her: '結論を急がずに、次の結果を待つの。', zh: '别急着下结论，等下一次结果。' }] },
];

export const DIARY = { ja: '記録は順調よ。少しだけ落ち着くの。', zh: '记录很顺利。让人稍微安心一点。' };

const lineId = (talk: number, line: number) => (talk + 1) * 100 + line + 1;

export type Shelf = ReturnType<typeof serve>;

export function serve({ talks = TALKS, records = true, diary, voices = [], override }: {
  talks?: FakeTalk[];
  records?: boolean;
  /** Over which talk, and over which of its lines; without lines only the talk is known. */
  diary?: { talk: string; at: string; first?: number; last?: number };
  voices?: KeptVoice[];
  override?: (url: URL, method: string) => Promise<Response> | Response | null | undefined;
} = {}) {
  const store = createMemoryStore(records ? { facts: [], topics: [], preset: 'normal' } : { facts: [], topics: [] });
  const calls: string[] = [];
  const gone = new Set<string>();
  const rows = talks.map((talk, t) => ({
    ...talk,
    lines: talk.said.map((said, i) => ({
      id: lineId(t, i), role: 'you' in said ? 'user' : 'assistant', content: 'you' in said ? said.you : `[EMO:neutral] ${said.her}`,
      translation: 'her' in said ? said.zh ?? '' : null, created_at: talk.undated ? null : new Date(Date.parse(talk.at) + i * ((talk.gapHours ?? 0) * 3_600_000 + 20_000)).toISOString(),
    })),
  }));
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const mine = (url: URL) => rows.filter((row) => (row.world ?? 'steins_gate') === (url.searchParams.get('worldline') ?? 'steins_gate') && !gone.has(row.id));

  const answer = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://mock');
    const method = init?.method ?? 'GET';
    calls.push(`${method} ${url.pathname}${url.search}`);
    const hit = await override?.(url, method);
    if (hit) return hit;
    const about = (row: (typeof rows)[number]) => ({
      id: row.id, title: row.title ?? row.lines[0]?.content ?? '', title_source: 'manual', identity_mode: row.who ?? 'okabe', is_selected: row.selected ?? false, is_pinned: false,
      created_at: new Date(row.at).toISOString(), last_active_at: row.lines[row.lines.length - 1]?.created_at ?? new Date(row.at).toISOString(),
    });
    if (url.pathname === '/api/conversations') {
      const query = url.searchParams.get('query')?.toLowerCase();
      return json(mine(url)
        .filter((row) => !query || [row.title ?? '', ...row.lines.flatMap((line) => [line.content, line.translation ?? ''])].some((text) => text.toLowerCase().includes(query)))
        .filter((row) => query || !row.beyondList)
        .map(about));
    }
    const single = /^\/api\/conversations\/([^/]+)$/.exec(url.pathname);
    if (single) {
      const row = mine(url).find((talk) => talk.id === single[1]);
      return row ? json(about(row)) : json({ detail: 'not found' }, 404);
    }
    const messages = /^\/api\/conversations\/([^/]+)\/messages$/.exec(url.pathname);
    if (messages) {
      const row = mine(url).find((talk) => talk.id === messages[1]);
      return row ? json(row.lines) : json({ detail: 'not found' }, 404);
    }
    if (url.pathname === '/api/saved-voices') return json({ count: voices.length, items: voices });
    if (diary && method === 'GET' && url.pathname === '/api/memory/diaries' && url.searchParams.get('identity_mode') === 'okabe') {
      const at = rows.findIndex((row) => row.id === diary.talk);
      return json({
        scope: { session_id: url.searchParams.get('session_id'), worldline: url.searchParams.get('worldline'), identity_mode: 'okabe' }, total: 1,
        diaries: [{
          diary_id: 'd1', conversation_id: diary.talk, written_at: diary.at, source_count: 2, content_epoch: 0, body_ja: DIARY.ja, body_zh: DIARY.zh, verified_phrases_json: '[]',
          ...(diary.last === undefined ? {} : { first_message_id: lineId(at, diary.first ?? 0), last_message_id: lineId(at, diary.last) }),
        }],
      });
    }
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    const result = handleMemory(url, method, body, store);
    if (!result) throw new Error(`unexpected request ${method} ${url.pathname}`);
    const reply = structuredClone(result.body) as { provenance?: Array<{ excerpt: string | null; conversation_id: string; source_message_id: number }> };
    for (const source of reply.provenance ?? []) {
      for (const row of rows) for (const line of row.lines) if (line.content === source.excerpt) { source.conversation_id = row.id; source.source_message_id = line.id; }
    }
    return json(reply, result.status);
  };
  vi.stubGlobal('fetch', vi.fn(answer));
  return { calls, forget: (id: string) => gone.add(id), lineId: (talk: string, line: number) => lineId(talks.findIndex((row) => row.id === talk), line) };
}
