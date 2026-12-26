// Every word the memory page shows or reads out, in one place. Each says what the control does and what the reader
// is looking at; none says more than the data holds.
import { md } from './chartFormat';
import type { IdentityMode, Worldline } from './types';

const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
const DOW = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];
/** Month and day as the workstation writes them in its header and list: 11/3, not 11/03. */
const day = (at: number) => { const d = new Date(at); return `${d.getMonth() + 1}/${d.getDate()}`; };

export const copy = {
  sheet: '记忆',
  back: '回到对话',
  backHint: 'Esc',

  scope: '浏览范围',
  scopeNote: '只是浏览，对话不变',
  wl: (worldline: Worldline) => (worldline === 'beta' ? 'β' : 'SG'),
  identity: (mode: IdentityMode) => (mode === 'okabe' ? 'OKABE' : '自己'),

  find: '找一句话',
  findHint: '记得的几个字：原话、日语或字幕',
  findClear: '清除',
  days: '说过话的日子',
  results: '找到的句子',
  month: (year: number, month: number, thisYear: boolean) => (thisYear ? `${month} 月` : `${year} 年 ${month} 月`),
  monthUnit: (year: number, thisYear: boolean) => (thisYear ? '月' : `月 · ${year}`),
  found: (n: number) => `${n} 句`,
  titled: (n: number) => `${n} 段标题`,
  finding: (left: number) => `还在读 ${left} 段对话`,
  nothing: '没有找到这几个字。换个说法，或者用日语试试。',
  missed: (n: number) => `有 ${n} 段对话没读出来，那里也许还有。`,
  findFailed: '这次没能找。记忆没有任何改动。',
  retry: '重试',
  hitYou: (mode: IdentityMode) => (mode === 'okabe' ? '冈部说' : '你说'),
  hitHer: '她说',
  hitSub: '字幕',
  hitTitle: '标题',

  her: '她',
  you: (mode: IdentityMode) => (mode === 'okabe' ? '冈部' : '你'),
  date: (at: number) => day(at),
  /** The header's way: three letters, as the date beside the wordmark has them. */
  dow: (at: number) => DOW[new Date(at).getDay()],
  spoken: (at: number) => { const d = new Date(at); return `${d.getMonth() + 1} 月 ${d.getDate()} 日，周${WEEK[d.getDay()]}`; },
  year: (at: number) => String(new Date(at).getFullYear()),
  /** How long ago, by calendar days: what a date alone does not say at a glance. */
  ago: (at: number, now: number) => {
    const day = (t: number) => { const d = new Date(t); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86_400_000; };
    const n = Math.round(day(now) - day(at));
    return n <= 0 ? '今天' : n === 1 ? '昨天' : n === 2 ? '前天' : `${n} 天前`;
  },

  reading: '正在读这一段…',
  pageFailed: '这一段没读出来。其他日子不受影响，记忆没有改动。',
  pageGone: '这段对话已经删除，原话不在了。',
  lineGone: '要找的那句已经不在这段对话里了。',
  empty: '这里还没有说过的话。聊过之后，每一天都会留在这里。',
  unavailable: '记忆暂时读不出来。',
  loading: '正在翻…',

  earlier: '更早',
  later: '更晚',
  earlierTo: (at: number) => `更早的一段：${day(at)}`,
  laterTo: (at: number) => `更晚的一段：${day(at)}`,
  linesBefore: (n: number) => `前面还有 ${n} 句`,
  linesAfter: (n: number) => `后面还有 ${n} 句`,

  open: '原处',
  openAt: (who: string, at: string) => `看原处：${who}，${at}`,
  source: '原处',
  readOnly: '只读',
  sourceNote: '那次对话本来的样子',
  sourceBack: '回到记忆',
  sourceLines: (n: number) => `共 ${n} 句`,
  turnNo: (n: number) => String(n).padStart(2, '0'),

  far: '退远看',
  near: '回到这一页',
  shape: '时间的形状',
  shapeSpan: (from: number, to: number, n: number) => `${new Date(from).getFullYear()}.${md(from).replace('/', '.')} — ${md(to).replace('/', '.')}  ·  ${n} 段`,
  shapeHow: '圆盘是今天，越往下越早；一个点是一段对话',
  shapeNone: '还没有说过话，漏斗是空的。',
  point: (at: number, words: string) => ({ text: words, meta: `${day(at)} · ${new Date(at).toTimeString().slice(0, 5)}` }),

  archive: '档案',
  voices: '声音',
  words: '原话',
  pages: '记忆里的几页',

  turnedTo: (at: number) => `翻到 ${day(at)} 的一段`,
  linkRecorded: '这句话记下的',
  linkRefs: '这一轮参照的',
} as const;
