import { checklist, codeSheet, draftingAbilities, flowSheet, mathSheet, monitorTable, readingsTable, sourcesSheet } from './drafting-fixture';
import type { Reply } from './data';
import type { ComposeRequest, SearchPool, SearchPoolChange, SearchService, SearchServiceId, SentAttachment, Sheet, TurnExtras } from '../workstation/stage2/types';
import { SEARCH_SERVICE_IDS, routeLookup } from '../workstation/stage2/searchPool';

/*
 * The Stage 2 prototype's side channel: attachments and the web switch as the prototype's composer has them.
 * It never touches /ws/chat or /api/*: the turn itself, with the sheets she draws, still goes out and comes back as
 * contract frames (runtime.ts), and what goes beside your line travels on /__mock/stage2/* (vite-plugin-mock.ts, served by `vite` only, never by a build):
 *
 *   GET  /__mock/stage2/state                  → { enabled, abilities }   capabilities per model
 *   POST /__mock/stage2/compose                → { ok }                   what goes with the next chat.send
 *   GET  /__mock/stage2/turns?conversation_id= → { turns }                attachments and web per turn_id
 *   GET  /__mock/stage2/search                 → { pool }                 the lookup pool (stage2/types.ts)
 *   POST /__mock/stage2/search                 → { pool }                 one change to it; a key is kept as "saved" only
 *
 * Only scenarios that set `stage2: true` (drafting) answer; elsewhere the page shows today's composer.
 */

export type Sentence = { ja: string; zh: string; emotion: string; delayMs: number };
/** `acts`: what she does before her first line, in order (status frames naming a tool; none for plain thinking). */
export type Script = { sentences: Sentence[]; searchMs: number; sheets?: Sheet[]; acts?: Array<{ tool?: string; query?: string; ms: number }> };

type Kept = { extras: TurnExtras; sheets: Sheet[] };

const MAX_ATTACHMENTS = 8;
const NAME_LIMIT = 120;

const s = (ja: string, zh: string, emotion: string, delayMs: number): Sentence => ({ ja, zh, emotion, delayMs });

const CODE = /代码|脚本|程序|函数|正则|报错|bug|code|python|shell|crontab|定时|写个|写一个/i;
const TABLE = /表格|列个表|列表|对比|比较|参数|整理成表/;
const CHECKLIST = /清单|安排|步骤/;
const LOOKUP = /查|搜|最新|最近|新闻|报道|出处|资料|网上|官网/;
const LONG_THOUGHT = /慢慢想|仔细想|好好想|想清楚|想一想/;
const MATH = /公式|推导|方程|判据|数学/;
const DIAGRAM = /流程图|示意图|画个图|画张图|画一下|关系图|时序图/;

/** The pool a fresh drafting session starts with: every state a row can be in, on made-up usage. */
export function seedSearchPool(now = new Date()): SearchPool {
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1).toISOString();
  const nextMonth = new Date(now.getFullYear(), now.getMonth() + 1, 1).toISOString();
  const row = (id: SearchServiceId, label: string, period: 'day' | 'month', quota: number, used: number, configured: boolean, docs: string): SearchService => ({
    id, label, configured, period, quota, used, renews_at: period === 'day' ? tomorrow : nextMonth, docs_url: docs,
  });
  return {
    enabled: true,
    order: [...SEARCH_SERVICE_IDS],
    services: {
      tinyfish: row('tinyfish', 'TinyFish', 'day', 12_000, 3_140, true, 'https://www.tinyfish.ai/'),
      exa: row('exa', 'Exa', 'month', 2_500, 2_500, true, 'https://exa.ai/'),
      tavily: row('tavily', 'Tavily', 'month', 1_000, 0, false, 'https://tavily.com/'),
      firecrawl: row('firecrawl', 'Firecrawl', 'month', 500, 120, true, 'https://www.firecrawl.dev/'),
    },
    paid_fallback: false,
    keyless_fallback: false,
  };
}

export function createStage2Store(seed: Record<string, Record<string, TurnExtras & { sheets: Sheet[] }>> = {}) {
  let pending: ComposeRequest | null = null;
  const pool = seedSearchPool();
  const conversations = new Map<string, Map<string, Kept>>();
  let codeTurns = 0;

  const turnsOf = (conversationId: string) => {
    let rows = conversations.get(conversationId);
    if (!rows) {
      rows = new Map(Object.entries(structuredClone(seed[conversationId] ?? {})).map(([turnId, { sheets, ...extras }]) => [turnId, { extras, sheets }]));
      conversations.set(conversationId, rows);
    }
    return rows;
  };
  const nextNo = (conversationId: string, kind: Sheet['kind']) => 1 + Math.max(0, ...[...turnsOf(conversationId).values()]
    .flatMap((kept) => kept.sheets.filter((sheet) => sheet.kind === kind).map((sheet) => sheet.no)));

  /** chat.send arrived: take what was composed for it and decide her reply. */
  function begin(conversationId: string, turnId: string, content: string): Script {
    const composed = pending ?? { attachments: [], web: false };
    pending = null;
    const no = nextNo(conversationId, 'text');
    const image = composed.attachments.find((item) => item.kind === 'image');
    const file = composed.attachments.find((item) => item.kind === 'file');
    const paste = composed.attachments.find((item) => item.kind === 'paste');
    let sheets: Sheet[] = [];
    let script: Script;
    const route = composed.web && LOOKUP.test(content) ? routeLookup(pool) : { kind: 'none' as const };
    if (route.kind === 'service') route.service.used += 1;
    if (route.kind !== 'none') {
      const via = route.kind === 'service' ? route.service.label : route.kind === 'keyless' ? 'Tavily 免密钥' : '模型自带搜索';
      sheets = [sourcesSheet(nextNo(conversationId, 'sources'), content, via, `sources-${turnId}`)];
      script = { searchMs: 1800, acts: [{ tool: 'web_search', query: content, ms: 1500 }, { tool: 'web_fetch', query: 'https://example.com/notes', ms: 1300 }, { ms: 700 }], sentences: [
        s('調べてきたわ。出典はこの下に。', '查过了，出处在这句下面。', 'intellectual', 500),
        s('一次資料に近いものを選んだけど、日付には気をつけて。', '尽量挑了接近一手的资料，不过要留意日期。', 'neutral', 1100),
        s('二つ目の記事は、数字が少し古いわ。', '第二篇的数字有点旧了。', 'annoyed', 1100),
      ] };
    } else if (composed.web && LOOKUP.test(content) && !CODE.test(content) && !TABLE.test(content) && !file && !pool.enabled) {
      script = { searchMs: 0, sentences: [
        s('ネット検索は切ってあるわね。', '联网搜索是关着的。', 'neutral', 650),
        s('設定の「接続」で開けば、自分で調べるわ。', '在设置的「连接」里打开，我就会自己去查。', 'intellectual', 1100),
      ] };
    } else if (composed.web && LOOKUP.test(content) && !CODE.test(content) && !TABLE.test(content) && !file
      && pool.order.some((id) => pool.services[id].configured)) {
      script = { searchMs: 0, sentences: [
        s('今日の無料枠は使い切ったわ。', '免费额度用完了。', 'annoyed', 650),
        s('リセットされたらまた調べに行ける。待てないなら、設定で有料の検索を許可して。', '重置后就能再查。等不及的话，可以在设置里允许按次计费的搜索。', 'neutral', 1300),
      ] };
    } else if (LOOKUP.test(content) && !CODE.test(content) && !TABLE.test(content) && !file) {
      script = { searchMs: 0, sentences: [
        s('今は調べに行けないわ。検索サービスがつながってないもの。', '现在没法去查——还没接上搜索服务。', 'annoyed', 650),
        s('記憶にあることなら話せるけど、出典は付けられない。', '凭记得的可以说，但给不了出处。', 'neutral', 1200),
        s('設定の「接続」で検索を入れてくれたら、自分で調べるわ。', '在设置的「连接」里接上搜索，我就会自己去查。', 'intellectual', 1100),
      ] };
    } else if (file) {
      sheets = [readingsTable(no, file.name)];
      script = { searchMs: 0, acts: [{ ms: 1300 }, { tool: 'draw_sheet', ms: 1000 }], sentences: [
        s('ファイルは読んだわ。数字だけ表に起こしておいた。', '文件读过了，把数字整理成表了。', 'intellectual', 700),
        s('二十三時半に一度跳ねて、零時半に戻ってる。', '二十三点半跳了一次，零点半又回落了。', 'surprised', 1200),
        s('気温の下がり方とは関係なさそうね。', '看起来和气温下降没有关系。', 'neutral', 1100),
      ] };
    } else if (DIAGRAM.test(content)) {
      sheets = [flowSheet(no)];
      script = { searchMs: 0, acts: [{ ms: 900 }, { tool: 'draw_sheet', ms: 1400 }], sentences: [
        s('流れを図にしたわ。', '把流程画成图了。', 'intellectual', 650),
        s('二段目の判定で、ほとんどの跳ねは落ちるはず。', '大多数跳变到第二道判断就会被筛掉。', 'neutral', 1200),
      ] };
    } else if (MATH.test(content)) {
      sheets = [mathSheet(no)];
      script = { searchMs: 0, acts: [{ ms: 1100 }, { tool: 'draw_sheet', ms: 1200 }], sentences: [
        s('判定の式を書いておいたわ。', '把判断用的式子写下来了。', 'intellectual', 650),
        s('閾値だけだと拾いすぎるから、三シグマで絞るの。', '只靠阈值会拣太多，所以再用三倍标准差筛一遍。', 'neutral', 1300),
      ] };
    } else if (CODE.test(content)) {
      codeTurns += 1;
      const short = codeTurns % 2 === 0;
      sheets = [codeSheet(no, short)];
      script = { searchMs: 0, acts: [{ ms: 900 }, { tool: 'draw_sheet', ms: 2500 }], sentences: short ? [
        s('二行で済むわ。下の図面をそのまま crontab に貼って。', '两行就够了，把下面这张直接贴进 crontab。', 'neutral', 650),
        s('古い方から消すから、四十八個より増えないの。', '从旧的删起，所以不会超过四十八份。', 'intellectual', 1100),
      ] : [
        s('書いておいたわ。下の図面を見て。', '写好了，看下面那张图纸。', 'intellectual', 650),
        s('ログを時刻ごとに読んで、読み値が跳ねた行だけ拾うの。', '按时刻读日志，只挑出读数跳变的那几行。', 'neutral', 1200),
        s('閾値は引数で変えられるから、まず 0.000001 で試して。', '阈值是参数，先用 0.000001 跑一遍。', 'happy', 1100),
      ] };
    } else if (CHECKLIST.test(content)) {
      sheets = [checklist(no)];
      script = { searchMs: 0, acts: [{ tool: 'draw_sheet', ms: 1200 }], sentences: [
        s('段取りは図面にしておいたわ。', '安排写在图纸上了。', 'intellectual', 650),
        s('鍵の時間だけは先に確かめて。', '只有拿钥匙的时间，要先确认一下。', 'neutral', 1100),
      ] };
    } else if (TABLE.test(content)) {
      sheets = [monitorTable(no)];
      script = { searchMs: 0, acts: [{ tool: 'recall_memory', ms: 1200 }, { tool: 'draw_sheet', ms: 1000 }], sentences: [
        s('比較表にまとめたわ。', '整理成对比表了。', 'intellectual', 650),
        s('消費電力は実測、価格は先週の見積もりよ。', '功耗是实测的，价格是上周的报价。', 'neutral', 1100),
        s('結論だけ言うなら、B で十分。', '只说结论的话，B 就够了。', 'happy', 1100),
      ] };
    } else if (LONG_THOUGHT.test(content)) {
      // A long think, so the thinking can be watched deepening (ActGlyph.tsx).
      script = { searchMs: 0, acts: [{ ms: 24_000 }], sentences: [
        s('……待たせたわね。考え直したら、前提が一つ違ってた。', '……久等了。重新想了一遍，有一个前提不对。', 'intellectual', 700),
        s('順番に話すわ。', '我按顺序说。', 'neutral', 900),
      ] };
    } else if (image) {
      script = { searchMs: 0, sentences: [
        s('画像は見たわ。', '图我看过了。', 'neutral', 650),
        s('左上の目盛りが少し傾いてる。撮り直した方がいいわね。', '左上角的刻度有点歪，最好重拍一张。', 'intellectual', 1200),
      ] };
    } else if (paste) {
      script = { searchMs: 0, sentences: [
        s('貼ってくれた分は全部読んだわ。', '贴过来的那段我全读完了。', 'neutral', 650),
        s('要点は三つ。順番に話すから、違ったら止めて。', '要点有三个。我按顺序说，不对就打断我。', 'intellectual', 1200),
      ] };
    } else {
      script = { searchMs: 0, sentences: [
        s('ええ、聞いてるわ。', '嗯，听着呢。', 'neutral', 650),
        s('それで、今日は何を確かめたいの？', '那么，今天想确认什么？', 'intellectual', 1200),
      ] };
    }
    turnsOf(conversationId).set(turnId, { extras: { attachments: composed.attachments, web: composed.web }, sheets });
    return { ...script, sheets };
  }

  /** What a stopped reply still leaves: the sheets it had finished. */
  function stopped(conversationId: string, turnId: string, finished: boolean): Sheet[] {
    const kept = turnsOf(conversationId).get(turnId);
    if (!kept) return [];
    if (!finished) kept.sheets = [];
    return kept.sheets;
  }

  const sheetsOf = (conversationId: string, turnId: string | undefined): Sheet[] =>
    (turnId ? turnsOf(conversationId).get(turnId)?.sheets : undefined) ?? [];

  function handle(url: URL, method: string, body: unknown, enabled: boolean): Reply {
    const route = url.pathname.replace(/^\/__mock\/stage2\/?/, '');
    if (route === 'state' && method === 'GET') {
      return { status: 200, body: { enabled, abilities: enabled ? draftingAbilities : {} } };
    }
    if (!enabled) return { status: 404, body: { detail: { code: 'stage2_preview_off' } } };
    if (route === 'compose' && method === 'POST') {
      const request = readCompose(body);
      if (!request) return { status: 422, body: { detail: { code: 'invalid_compose' } } };
      pending = request;
      return { status: 200, body: { ok: true } };
    }
    if (route === 'turns' && method === 'GET') {
      const conversationId = url.searchParams.get('conversation_id') ?? '';
      const turns = Object.fromEntries([...turnsOf(conversationId).entries()].map(([turnId, kept]) => [turnId, kept.extras]));
      return { status: 200, body: { turns } };
    }
    if (route === 'search' && method === 'GET') return { status: 200, body: { pool } };
    if (route === 'search' && method === 'POST') {
      const change = readPoolChange(body);
      if (!change) return { status: 422, body: { detail: { code: 'invalid_search_change' } } };
      applyPoolChange(pool, change);
      return { status: 200, body: { pool } };
    }
    return { status: 404, body: { detail: { code: 'not_found' } } };
  }

  return { begin, stopped, sheetsOf, handle };
}

const KEY_LIMIT = 400;
const isServiceId = (value: unknown): value is SearchServiceId => typeof value === 'string' && (SEARCH_SERVICE_IDS as string[]).includes(value);

function readPoolChange(body: unknown): SearchPoolChange | null {
  if (!body || typeof body !== 'object') return null;
  const row = body as Record<string, unknown>;
  const keys = Object.keys(row);
  if (keys.length !== 1) return null;
  if (typeof row.enabled === 'boolean') return { enabled: row.enabled };
  if (typeof row.paid_fallback === 'boolean') return { paid_fallback: row.paid_fallback };
  if (typeof row.keyless_fallback === 'boolean') return { keyless_fallback: row.keyless_fallback };
  if (typeof row.deepseek_fallback === 'boolean') return { deepseek_fallback: row.deepseek_fallback };
  if (Array.isArray(row.order)) {
    const order = row.order;
    if (order.length !== SEARCH_SERVICE_IDS.length || !order.every(isServiceId) || new Set(order).size !== order.length) return null;
    return { order };
  }
  if (row.key && typeof row.key === 'object') {
    const { id, value } = row.key as Record<string, unknown>;
    if (!isServiceId(id)) return null;
    if (value === null) return { key: { id, value: null } };
    return typeof value === 'string' && value.trim() && value.length <= KEY_LIMIT ? { key: { id, value: value.trim() } } : null;
  }
  return null;
}

function applyPoolChange(pool: SearchPool, change: SearchPoolChange) {
  if ('enabled' in change) pool.enabled = change.enabled;
  else if ('paid_fallback' in change) pool.paid_fallback = change.paid_fallback;
  else if ('keyless_fallback' in change) pool.keyless_fallback = change.keyless_fallback;
  else if ('deepseek_fallback' in change) pool.deepseek_fallback = change.deepseek_fallback;
  else if ('order' in change) pool.order = [...change.order];
  // The mock keeps no key, only that one was saved: nothing it was given is ever sent back.
  else pool.services[change.key.id].configured = change.key.value !== null;
}

function readCompose(body: unknown): ComposeRequest | null {
  if (!body || typeof body !== 'object') return null;
  const { attachments, web } = body as Record<string, unknown>;
  if (typeof web !== 'boolean' || !Array.isArray(attachments) || attachments.length > MAX_ATTACHMENTS) return null;
  const rows: SentAttachment[] = [];
  for (const row of attachments) {
    if (!row || typeof row !== 'object') return null;
    const { kind, name, size, chars } = row as Record<string, unknown>;
    if ((kind !== 'image' && kind !== 'file' && kind !== 'paste') || typeof name !== 'string' || !name || name.length > NAME_LIMIT) return null;
    if (typeof size !== 'number' || !Number.isFinite(size) || size < 0) return null;
    rows.push({ kind, name, size, ...(typeof chars === 'number' && chars >= 0 ? { chars } : {}) });
  }
  return { attachments: rows, web };
}

export type Stage2Store = ReturnType<typeof createStage2Store>;
