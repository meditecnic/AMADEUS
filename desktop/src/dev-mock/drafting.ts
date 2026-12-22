import { checklist, codeSheet, flowSheet, mathSheet, monitorTable, readingsTable, sourcesSheet } from './drafting-fixture';
import { takes, withUsage, type searchSettings } from './fixtures';
import type { MockAttachment } from './attachments';
import type { Sheet } from '../workstation/stage2/types';
import { poolFromSettings } from '../workstation/searchSettings';
import { routeLookup } from '../workstation/stage2/searchPool';

/*
 * What she answers in the scenarios that set `drafting: true`: a script picked from the words of your line, what is
 * attached to it and the search settings as they stand, with the sheets it brings. The line, the attachments and the
 * settings all arrive over /ws/chat and /api, as in the shipped app; runtime.ts plays the script as contract frames.
 */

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

const CODE = /代码|脚本|程序|函数|正则|报错|bug|code|python|shell|crontab|定时|写个|写一个/i;
const TABLE = /表格|列个表|列表|对比|比较|参数|整理成表/;
const CHECKLIST = /清单|安排|步骤/;
const LOOKUP = /查|搜|最新|最近|新闻|报道|出处|资料|网上|官网/;
const LONG_THOUGHT = /慢慢想|仔细想|好好想|想清楚|想一想/;
const MATH = /公式|推导|方程|判据|数学/;
const DIAGRAM = /流程图|示意图|画个图|画张图|画一下|关系图|时序图/;

export function createDraftingStore(seed: Record<string, Record<string, Sheet[]>> = {}) {
  const conversations = new Map<string, Map<string, Sheet[]>>();
  let codeTurns = 0;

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
    const no = nextNo(conversationId, 'text');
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
    } else if (asksUp && !CODE.test(content) && !TABLE.test(content) && !file && !search.enabled) {
      script = { searchMs: 0, sentences: [
        s('ネット検索は切ってあるわね。', '联网搜索是关着的。', 'neutral', 650),
        s('設定の「接続」で開けば、自分で調べるわ。', '在设置的「连接」里打开，我就会自己去查。', 'intellectual', 1100),
      ] };
    } else if (asksUp && !CODE.test(content) && !TABLE.test(content) && !file && search.configured) {
      script = { searchMs: 0, sentences: [
        s('今日の無料枠は使い切ったわ。', '免费额度用完了。', 'annoyed', 650),
        s('リセットされたらまた調べに行ける。待てないなら、設定で DeepSeek の検索を開いて。', '重置后就能再查。等不及的话，可以在设置里打开 DeepSeek 搜索。', 'neutral', 1300),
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
    turnsOf(conversationId).set(turnId, sheets);
    return { ...script, sheets };
  }

  /** What a stopped reply still leaves: the sheets it had finished. */
  function stopped(conversationId: string, turnId: string, finished: boolean): Sheet[] {
    if (!finished) turnsOf(conversationId).set(turnId, []);
    return sheetsOf(conversationId, turnId);
  }

  const sheetsOf = (conversationId: string, turnId: string | undefined): Sheet[] =>
    (turnId ? turnsOf(conversationId).get(turnId) : undefined) ?? [];

  return { begin, stopped, sheetsOf };
}
