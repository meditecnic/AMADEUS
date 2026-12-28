import { sourcesSheet } from './composer-fixture';
import { takes, withUsage, type searchSettings } from './fixtures';
import type { MockAttachment } from './attachments';
import type { Sheet } from '../workstation/stage2/types';
import { poolFromSettings } from '../workstation/searchSettings';
import { routeLookup } from '../workstation/stage2/searchPool';

export type Sentence = { ja: string; zh: string; emotion: string; delayMs: number };
/** `acts`: what she does before her first line, in order (status frames naming a tool; none for plain thinking). */
export type Script = { sentences: Sentence[]; searchMs: number; sheets?: Sheet[]; acts?: Array<{ tool?: string; query?: string; ms: number }> };

export interface Asked {
  content: string;
  modelId: string;
  attachments: MockAttachment[];
  /** The client's own search settings: a look-up spends from them. */
  search: typeof searchSettings;
}

const s = (ja: string, zh: string, emotion: string, delayMs: number): Sentence => ({ ja, zh, emotion, delayMs });

const LOOKUP = /查|搜|最新|最近|新闻|报道|出处|资料|网上|官网/;
const LONG_THOUGHT = /慢慢想|仔细想|好好想|想清楚|想一想/;

export function createComposerStore(seed: Record<string, Record<string, Sheet[]>> = {}) {
  const conversations = new Map<string, Map<string, Sheet[]>>();

  const turnsOf = (conversationId: string) => {
    let rows = conversations.get(conversationId);
    if (!rows) {
      rows = new Map(Object.entries(structuredClone(seed[conversationId] ?? {})));
      conversations.set(conversationId, rows);
    }
    return rows;
  };
  const nextNo = (conversationId: string, kind: Sheet['kind']) => 1 + Math.max(0, ...[...turnsOf(conversationId).values()]
    .flatMap((sheets) => sheets.filter((sheet) => sheet.kind === kind).map((sheet) => sheet.no)));

  /** chat.send arrived: decide her reply. */
  function begin(conversationId: string, turnId: string, { content, modelId, attachments, search }: Asked): Script {
    const image = attachments.find((item) => item.kind === 'image');
    const file = attachments.find((item) => item.kind === 'file');
    const paste = attachments.find((item) => item.kind === 'paste');
    const asksUp = takes(modelId).takes_tools && LOOKUP.test(content);
    let sheets: Sheet[] = [];
    let script: Script;
    const route = asksUp ? routeLookup(poolFromSettings(withUsage(search))!) : { kind: 'none' as const };
    if (route.kind === 'service') {
      const spent = search.providers[route.service.id].search!;
      spent.used_local = (spent.used_local ?? 0) + spent.cost_per_call;
    }
    if (route.kind !== 'none') {
      const via = route.kind === 'service' ? route.service.label : route.kind === 'keyless' ? 'Tavily 免密钥' : 'DeepSeek';
      sheets = [sourcesSheet(nextNo(conversationId, 'sources'), content, via, `sources-${turnId}`)];
      script = { searchMs: 1800, acts: [{ tool: 'web_search', query: content, ms: 1500 }, { tool: 'web_fetch', query: 'https://example.com/notes', ms: 1300 }, { ms: 700 }], sentences: [
        s('調べてきたわ。出典はこの下に。', '查过了，出处在这句下面。', 'intellectual', 500),
        s('一次資料に近いものを選んだけど、日付には気をつけて。', '尽量挑了接近一手的资料，不过要留意日期。', 'neutral', 1100),
        s('二つ目の記事は、数字が少し古いわ。', '第二篇的数字有点旧了。', 'annoyed', 1100),
      ] };
    } else if (asksUp && !file && !search.enabled) {
      script = { searchMs: 0, sentences: [
        s('ネット検索は切ってあるわね。', '联网搜索是关着的。', 'neutral', 650),
        s('設定の「接続」で開けば、自分で調べるわ。', '在设置的「连接」里打开，我就会自己去查。', 'intellectual', 1100),
      ] };
    } else if (asksUp && !file && search.configured) {
      script = { searchMs: 0, sentences: [
        s('今日の無料枠は使い切ったわ。', '免费额度用完了。', 'annoyed', 650),
        s('リセットされたらまた調べに行ける。待てないなら、設定で DeepSeek の検索を開いて。', '重置后就能再查。等不及的话，可以在设置里打开 DeepSeek 搜索。', 'neutral', 1300),
      ] };
    } else if (LOOKUP.test(content) && !file) {
      script = { searchMs: 0, sentences: [
        s('今は調べに行けないわ。検索サービスがつながってないもの。', '现在没法去查——还没接上搜索服务。', 'annoyed', 650),
        s('記憶にあることなら話せるけど、出典は付けられない。', '凭记得的可以说，但给不了出处。', 'neutral', 1200),
        s('設定の「接続」で検索を入れてくれたら、自分で調べるわ。', '在设置的「连接」里接上搜索，我就会自己去查。', 'intellectual', 1100),
      ] };
    } else if (file) {
      script = { searchMs: 0, acts: [{ ms: 1300 }], sentences: [
        s('二十三時半に一度跳ねて、零時半に戻ってる。', '二十三点半跳了一次，零点半又回落了。', 'surprised', 1200),
        s('気温の下がり方とは関係なさそうね。', '看起来和气温下降没有关系。', 'neutral', 1100),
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
    turnsOf(conversationId).set(turnId, sheets);
    return { ...script, sheets };
  }

  const sheetsOf = (conversationId: string, turnId: string | undefined): Sheet[] =>
    (turnId ? turnsOf(conversationId).get(turnId) : undefined) ?? [];

  return { begin, sheetsOf };
}
