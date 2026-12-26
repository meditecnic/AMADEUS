import { copy } from './copy';

/** Places that need words nobody has written yet. A slot says where it stands, when it shows, what can be done there,
 *  what that does, and how long it may be; `copy.ts` fills it. Unfilled ones must never ship. */
const SLOTS = {
  rail: '〔待写：左侧日期边栏的读屏名字｜焦点落到边栏时｜上下键预览某一天，回车翻过去｜只在回车或点下时换页｜10 字〕',
  hold: '〔待写：某一句旁的别针键｜指到或读到这一句时｜把这一句留在页顶，再去翻别的日子｜留到按「放开」或离开记忆，不保存｜6 字〕',
  release: '〔待写：页顶留住的那句右侧的关闭键｜留着一句时｜放开它｜那句从页顶消失，原处不变｜6 字〕',
  held: '〔待写：页顶留住的那句的读屏名字，前面接日期｜留着一句时｜点它翻回那一句｜当前页换成那一句所在的页｜8 字〕',
  goThere: '〔待写：页头会话名旁的箭头｜读旧会话时｜离开记忆，打开这段会话并停在这一句｜主界面切到那段会话，输入框里的草稿按会话各自保留｜8 字〕',
  later: '〔待写：某句旁指向更晚日期的箭头，后面接日期｜这句记下的事后来被改过时｜翻到改它的那句话｜翻页，返回键回到这里｜6 字〕',
  earlier: '〔待写：某句旁指向更早日期的箭头，后面接日期｜这句改掉了以前记下的事时｜翻到以前那句话｜翻页，返回键回到这里｜6 字〕',
  results: '〔待写：找到的句子列表的读屏名字｜搜索有结果时｜上下键选，回车翻到那一句｜翻页，返回键回到列表｜8 字〕',
  more: '〔待写：结果列表末尾的键｜还有更早的会话没有打开时｜接着往更早找｜列表变长，已有的不动｜6 字〕',
  partial: '〔待写：结果列表上方一行｜有会话没读出来时｜重试或照用已有结果｜没读出来的会话里可能还有｜18 字〕',
  overlap: '〔待写：图上叠在一起的几段的列表名字｜点中的位置有不止一段时｜逐个选一段翻过去｜图和当前页不变，选了才翻｜8 字〕',
  sourceGone: '〔待写：一条记录单独成页时，正文下面一行｜它的出处已删或从来没有时｜只能看这条记录和去档案｜没有原话可看｜16 字〕',
  goLine: '〔待写：档案里一条来源后面的箭头｜来源那句还在时｜翻到说这句话的那一页｜离开档案，返回键回到这条记录｜6 字〕',
  pageFailed: '〔待写：翻到的这一页没读出来｜读取失败时｜重试｜其他页不受影响，记忆没有改动｜12 字〕',
} as const;

export type Slot = keyof typeof SLOTS;

export const slot = (name: Slot): string => copy[name] ?? SLOTS[name];
/** Something visible still has no words: it keeps their room instead. */
export const written = (name: Slot): boolean => name in copy;
export const roomOf = (name: Slot): number => Number(/(\d+) 字〕$/.exec(SLOTS[name])?.[1] ?? 6);
