import { describe, expect, it, vi } from 'vitest';

import { byNewest, hitsIn, pieceOf, results, type Hit } from './find';
import { createLibrary, type Search } from './library';
import { byMonth, neighbours, turnsOf, windowOf } from './page';
import { fetchLines, fetchTalks, parseLines, parseTalk, plainReply, type Line, type Talk } from './talks';

const SG_SELF = { sessionId: 's1', worldline: 'steins_gate' as const, identityMode: 'self' as const };

const row = (over: Record<string, unknown> = {}) => ({
  id: 'c1', title: '两张相纸', identity_mode: 'self', worldline: 'steins_gate',
  created_at: '2026-10-27T17:00:00+08:00', last_active_at: '2026-10-27T17:04:20+08:00', ...over,
});

const msg = (id: number, role: 'user' | 'assistant', content: string, translation: string | null = null, turn = `t${Math.ceil(id / 2)}`) => ({
  id, conversation_id: 'c1', role, content, translation, created_at: '2026-10-27T17:00:00+08:00', turn_id: turn,
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

describe('reading the conversations of one scope', () => {
  it('keeps only conversations of the scope it asked for: another identity or worldline never reaches the page', () => {
    expect(parseTalk(row(), SG_SELF)).toMatchObject({ id: 'c1', title: '两张相纸' });
    expect(parseTalk(row({ identity_mode: 'okabe' }), SG_SELF)).toBeNull();
    expect(parseTalk(row({ worldline: 'beta' }), SG_SELF)).toBeNull();
    expect(parseTalk(row({ created_at: 'yesterday' }), SG_SELF)).toBeNull();
    expect(parseTalk({ title: 'x' }, SG_SELF)).toBeNull();
  });

  it('reads her reply without the emotion tags her voice reads, and keeps her subtitle beside it', () => {
    expect(plainReply('[EMO:neutral] 一枚だけなら甲。 [EMO:smile]乙なら')).toBe('一枚だけなら甲。 乙なら');
    const lines = parseLines([
      msg(1, 'user', '给我挑一张洗出来。'),
      msg(2, 'assistant', '[EMO:neutral] 一枚だけなら甲。', '只洗一张就选甲。'),
      { id: 3, role: 'system', content: 'x' },
      msg(4, 'assistant', '[EMO:neutral]', ''),
    ], 'c1')!;
    expect(lines.map((line) => [line.id, line.who, line.said, line.zh])).toEqual([
      [1, 'you', '给我挑一张洗出来。', null],
      [2, 'her', '一枚だけなら甲。', '只洗一张就选甲。'],
    ]);
  });

  it('drops a line that names another conversation rather than guess where it belongs', () => {
    expect(parseLines([{ ...msg(1, 'user', 'a'), conversation_id: 'c2' }], 'c1')).toEqual([]);
  });

  it('asks the store for this scope only, and tells gone, unavailable and failed apart', async () => {
    const fetcher = vi.fn(async (url: RequestInfo | URL) => {
      const path = String(url);
      if (path.includes('/messages')) return json({ detail: { code: 'conversation_not_found' } }, 404);
      if (path.includes('query=')) return json({}, 503);
      return json([row(), row({ id: 'c0', created_at: '2026-10-20T09:00:00+08:00' }), row({ id: 'c9', identity_mode: 'okabe' })]);
    }) as unknown as typeof fetch;
    const listed = await fetchTalks(SG_SELF, { fetcher });
    expect(listed.ok && listed.value.map((talk) => talk.id)).toEqual(['c0', 'c1']);
    expect(String((fetcher as unknown as ReturnType<typeof vi.fn>).mock.calls[0][0])).toMatch(/session_id=s1&worldline=steins_gate$/);
    expect(await fetchTalks(SG_SELF, { query: '左下角', fetcher })).toEqual({ ok: false, error: { kind: 'unavailable' } });
    expect(await fetchLines(SG_SELF, 'c1', { fetcher })).toEqual({ ok: false, error: { kind: 'gone' } });
  });
});

const line = (id: number, who: Line['who'], said: string, zh: string | null = null, turnId: string | null = `t${Math.ceil(id / 2)}`): Line => ({
  id, talkId: 'c1', turnId, who, said, zh, at: Date.parse('2026-10-27T09:00:00Z') + id * 1000,
});

describe('finding a line by a few words', () => {
  const photo = [
    line(1, 'you', '给我挑一张洗出来。甲，只有海。乙，伸进来半只手，画面也斜了。'),
    line(2, 'her', '一枚だけなら甲。乙なら、左下は切るわね。', '只洗一张就选甲。换成乙的话，我会把左下角裁掉。'),
    line(3, 'you', '行了，晚饭吃什么。'),
    line(4, 'her', 'カレーでしょ。甘口は却下。', '当然是咖喱。甜口的不行。'),
  ];

  it('lands on the line itself, by its own id, in your words, her Japanese or her subtitle', () => {
    expect(hitsIn(photo, '左下角', 0)).toEqual([expect.objectContaining({ lineId: 2, who: 'her', field: 'zh', both: false })]);
    expect(hitsIn(photo, '半只手', 0)).toEqual([expect.objectContaining({ lineId: 1, who: 'you', field: 'said' })]);
    expect(hitsIn(photo, 'カレー', 0)).toEqual([expect.objectContaining({ lineId: 4, field: 'said' })]);
    expect(hitsIn(photo, '咖喱', 0)).toEqual([expect.objectContaining({ lineId: 4, field: 'zh' })]);
  });

  it('counts a line once when its Japanese and its subtitle both hold the words', () => {
    const both = [line(1, 'her', '甲がいい。', '甲比较好。')];
    expect(hitsIn(both, '甲', 0)).toEqual([expect.objectContaining({ lineId: 1, field: 'said', both: true })]);
  });

  it('ignores case and width, and finds nothing for blank words', () => {
    const latin = [line(1, 'you', 'Rosemary 还活着')];
    expect(hitsIn(latin, 'ｒｏｓｅｍａｒｙ', 0)).toHaveLength(1);
    expect(hitsIn(latin, '   ', 0)).toEqual([]);
  });

  it('cuts a short piece round the words, marked, with an ellipsis where it was cut', () => {
    expect(pieceOf('一二三四五六七八九十', 4, 2, 2)).toEqual(['…三四', '五六', '七八九十']);
    expect(pieceOf('五六', 0, 2, 4)).toEqual(['', '五六', '']);
  });

  it('puts a conversation whose title holds the words before its lines, newest conversation first', () => {
    const talks: Talk[] = [
      { id: 'old', title: '两张相纸', at: 1000, lastAt: 1000 },
      { id: 'new', title: '十二月的雨', at: 5000, lastAt: 5000 },
    ];
    const hit = (talkId: string, lineId: number, talkAt: number) => ({ talkId, lineId, talkAt }) as Hit;
    expect(results([hit('old', 12, 1000), hit('new', 21, 5000)], talks, '相纸').map((row) => (
      row.kind === 'title' ? `title:${row.talk.id}` : `line:${row.hit.talkId}:${row.hit.lineId}`
    ))).toEqual(['line:new:21', 'title:old', 'line:old:12']);
    expect(results([], talks, ' ')).toEqual([]);
  });

  it('reads the newest conversation first, and the lines of one conversation in the order said', () => {
    const at = (talkAt: number, talkId: string, lineId: number) => ({ talkAt, talkId, lineId }) as Parameters<typeof byNewest>[0];
    const sorted = [at(1, 'a', 2), at(5, 'b', 9), at(1, 'a', 1)].sort(byNewest);
    expect(sorted.map((hit) => `${hit.talkId}${hit.lineId}`)).toEqual(['b9', 'a1', 'a2']);
  });
});

describe('a page of a conversation', () => {
  const many = Array.from({ length: 20 }, (_, i) => line(i + 1, i % 2 ? 'her' : 'you', `第 ${i + 1} 句`));

  it('groups what you said with what she answered, by turn, and without one by who opened it', () => {
    expect(turnsOf(many).map((turn) => turn.map((l) => l.id))).toEqual(
      Array.from({ length: 10 }, (_, i) => [i * 2 + 1, i * 2 + 2]),
    );
    const loose = [line(1, 'you', 'a', null, null), line(2, 'her', 'b', null, null), line(3, 'you', 'c', null, null)];
    expect(turnsOf(loose).map((turn) => turn.map((l) => l.id))).toEqual([[1, 2], [3]]);
  });

  it('shows a short conversation whole, and a long one around the line it was opened for', () => {
    expect(windowOf(many.slice(0, 12), null)).toEqual({ lines: many.slice(0, 12), before: 0, after: 0 });
    const around = windowOf(many, 11);
    expect(around.lines.map((l) => l.id)).toEqual([7, 8, 9, 10, 11, 12, 13, 14, 15, 16]);
    expect([around.before, around.after]).toEqual([6, 4]);
    expect(windowOf(many, null).lines[0].id).toBe(1);
    expect(windowOf(many, null, true).lines.at(-1)?.id).toBe(20);
  });

  it('knows the conversations either side, and the months newest first', () => {
    const talks: Talk[] = [
      { id: 'a', title: 'a', at: Date.parse('2026-10-27T09:00:00Z'), lastAt: 0 },
      { id: 'b', title: 'b', at: Date.parse('2026-11-03T09:00:00Z'), lastAt: 0 },
      { id: 'c', title: 'c', at: Date.parse('2026-11-20T09:00:00Z'), lastAt: 0 },
    ];
    expect(neighbours(talks, 'b')).toEqual({ earlier: talks[0], later: talks[2] });
    expect(neighbours(talks, 'x')).toEqual({ earlier: null, later: null });
    expect(byMonth(talks).map((month) => [month.key, month.talks.map((t) => t.id)])).toEqual([['2026-11', ['c', 'b']], ['2026-10', ['a']]]);
  });
});

describe('a library for one visit to one scope', () => {
  const talks: Talk[] = [
    { id: 'old', title: 'old', at: 1000, lastAt: 1000 },
    { id: 'new', title: 'new', at: 5000, lastAt: 5000 },
  ];

  it('reads the conversations the store names for the words, newest first, and collects every line that holds them', async () => {
    const asked: string[] = [];
    const library = createLibrary(SG_SELF, {
      fetchTalks: vi.fn(async () => ({ ok: true as const, value: talks })),
      fetchLines: vi.fn(async (_scope, id: string) => {
        asked.push(id);
        return { ok: true as const, value: [{ ...line(1, 'her', `${id} 的甲`), talkId: id }] };
      }),
    });
    const seen: Search[] = [];
    library.search('甲', (search) => seen.push(search));
    await vi.waitFor(() => expect(seen.at(-1)?.done).toBe(true));
    expect(asked).toEqual(['new', 'old']);
    expect(seen.at(-1)!.hits.map((hit) => hit.talkId)).toEqual(['new', 'old']);
    expect(seen.at(-1)).toMatchObject({ pending: 0, missed: 0, error: null });
  });

  it('says how many conversations could not be read, so a missing result is not read as none', async () => {
    const library = createLibrary(SG_SELF, {
      fetchTalks: vi.fn(async () => ({ ok: true as const, value: talks })),
      fetchLines: vi.fn(async (_scope, id: string) => (id === 'old'
        ? { ok: false as const, error: { kind: 'failed' as const } }
        : { ok: true as const, value: [{ ...line(1, 'you', '甲'), talkId: id }] })),
    });
    let last: Search | null = null;
    library.search('甲', (search) => { last = search; });
    await vi.waitFor(() => expect(last?.done).toBe(true));
    expect(last).toMatchObject({ missed: 1, hits: [expect.objectContaining({ talkId: 'new' })] });
  });

  it('paints nothing after it is closed: a scope switched away from cannot answer late', async () => {
    let release: () => void = () => undefined;
    const library = createLibrary(SG_SELF, {
      fetchTalks: vi.fn(() => new Promise<{ ok: true; value: Talk[] }>((resolve) => { release = () => resolve({ ok: true, value: talks }); })),
      fetchLines: vi.fn(async () => ({ ok: true as const, value: [line(1, 'you', '甲')] })),
    });
    const onUpdate = vi.fn();
    library.search('甲', onUpdate);
    library.dispose();
    release();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it('lets a newer search stop the older one', async () => {
    const library = createLibrary(SG_SELF, {
      fetchTalks: vi.fn(async () => ({ ok: true as const, value: talks })),
      fetchLines: vi.fn(async (_scope, id: string) => ({ ok: true as const, value: [{ ...line(1, 'you', '甲乙'), talkId: id }] })),
    });
    const first = vi.fn();
    const second = vi.fn();
    library.search('甲', first);
    library.search('乙', second);
    await vi.waitFor(() => expect(second).toHaveBeenLastCalledWith(expect.objectContaining({ term: '乙', done: true })));
    expect(first).not.toHaveBeenCalled();
  });

  it('keeps what it read for the visit, and reads again when asked fresh', async () => {
    const fetchLinesMock = vi.fn(async () => ({ ok: true as const, value: [line(1, 'you', 'a')] }));
    const library = createLibrary(SG_SELF, { fetchTalks: vi.fn(async () => ({ ok: true as const, value: talks })), fetchLines: fetchLinesMock });
    await library.lines('new');
    await library.lines('new');
    expect(fetchLinesMock).toHaveBeenCalledTimes(1);
    await library.lines('new', true);
    expect(fetchLinesMock).toHaveBeenCalledTimes(2);
  });
});
