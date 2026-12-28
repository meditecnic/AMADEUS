import { fixedTime, model, searchSettings, takes } from './fixtures';
import type { Sheet, SourcesSheet } from '../workstation/stage2/types';

const steps = (values: string[], fallback: string, mode: string) => ({
  kind: 'effort', label: '推理强度', native: true, default: fallback, request_mode: mode,
  options: values.map((value) => ({ value, label: value === 'disabled' ? 'OFF' : value.toUpperCase() })),
});

const reasoner = {
  ...model,
  id: 'mock-reasoner',
  request_id: 'mock-reasoner',
  ...takes('mock-reasoner'),
  display_name: 'Mock Reasoner',
  thinking_control: {
    kind: 'effort', label: '推理强度', native: true, default: 'medium', request_mode: 'openai_reasoning_effort',
    options: ['low', 'medium', 'high'].map((value) => ({ value, label: value.toUpperCase() })),
  },
};

export const composerModels = [
  { ...model, context_window: 128_000, thinking_control: steps(['disabled', 'low', 'high', 'max'], 'high', 'thinking_and_effort') },
  { ...model, id: 'mock-vision', request_id: 'mock-vision', ...takes('mock-vision'), display_name: 'Mock Vision', context_window: 64_000, thinking_control: steps(['low', 'medium', 'high'], 'medium', 'openai_reasoning_effort') },
  { ...reasoner, context_window: 128_000 },
];

/** A second connection with its key, so the model deck's rail and its one-step switch can be touched. The IDs are
 *  the dev-mock's own Gemini placeholders (providers.ts); nothing here is a real model's name or figure. */
const levels = (values: string[], fallback: string) => ({
  kind: 'level', label: '思考等级', native: true, default: fallback, request_mode: 'gemini_thinking_level',
  options: values.map((value) => ({ value, label: value.toUpperCase() })),
});
export const composerGemini = [
  { ...model, id: 'gemini-4-hydrogen', request_id: 'gemini-4-hydrogen', ...takes('gemini-4-hydrogen'), display_name: 'Gemini Hydrogen', context_window: 1_000_000, thinking_control: levels(['minimal', 'low', 'medium', 'high', 'xhigh', 'max'], 'high') },
  { ...model, id: 'gemini-4-neon', request_id: 'gemini-4-neon', ...takes('gemini-4-neon'), display_name: 'Gemini Neon', context_window: 1_000_000, thinking_control: levels(['low', 'medium', 'high'], 'medium') },
];

/** The search settings a composer session starts with: one service in use, one spent, one without a key. */
export function composerSearch(): typeof searchSettings {
  const search = structuredClone(searchSettings);
  const { tinyfish, exa, firecrawl } = search.providers;
  for (const row of [tinyfish, exa, firecrawl]) row.configured = true;
  tinyfish.search!.used_local = 3_140;
  exa.search!.used_local = exa.search!.quota;
  exa.search!.exhausted_until = new Date(Date.parse(fixedTime) + 86_400_000).toISOString();
  firecrawl.search!.used_local = 120;
  search.active_provider = search.provider = 'firecrawl';
  search.configured = true;
  return search;
}
/** What a lookup line asks about: 「查一下时间晶体最近的公开报道」→「时间晶体」. */
export function topicOf(line: string): string {
  const rest = line.replace(/^\s*(帮我|请|麻烦你?)?\s*(联网)?\s*(再)?\s*(查一下|查一次|查查|搜一下|搜搜|查找|搜索|查|搜|找找|找一下)\s*/, '')
    .replace(/^(最近|最新|近期)?的?(关于|有关)?/, '');
  const cut = rest.search(/(最近|最新|近期|的公开|公开|的资料|的新闻|相关|的报道|报道|的出处|[，。？！,.?!、])/);
  const topic = (cut > 0 ? rest.slice(0, cut) : rest).trim().replace(/[。？！.?!]+$/, '').replace(/[的之]$/, '');
  return (topic || line.trim()).slice(0, 24);
}

export function sourcesSheet(no: number, query: string, via?: string, id = `sheet-${no}`): SourcesSheet {
  const topic = topicOf(query);
  return {
    kind: 'sources', id, no, title: `检索：${topic}`, query: topic, ...(via ? { via } : {}), untrusted: true,
    items: [
      {
        title: `${topic}：本月公开报道汇总`, site: 'physics-digest.example', url: 'https://physics-digest.example/2026/11/briefing',
        date: '2026-11-21', excerpt: '汇总了三家实验室在本月公开的结果，并附原始论文与数据集的链接；其中两项已完成同行评审。',
      },
      {
        title: `一文读懂${topic}`, site: 'science-weekly.example', url: 'https://science-weekly.example/explainers/0302',
        date: '2025-03-02', excerpt: '面向一般读者的导读，不含公式。文中引用的测量数据仍是 2024 年的版本。',
      },
      {
        title: `预印本：${topic}的新测量`, site: 'preprints.example', url: 'https://preprints.example/abs/2612.00417',
        date: '2026-12-01', excerpt: '尚未经过同行评审。作者给出了完整的测量条件，便于复核。',
      },
    ],
  };
}

/** Lookup sources in the seeded histories, by conversation and turn. */
export const composerSeed: Record<string, Record<string, Sheet[]>> = {
  'composer-beta': {
    'composer-beta-t1': [sourcesSheet(1, '查一下时间晶体最近的公开报道', undefined, 'beta-sheet-1')],
  },
};
