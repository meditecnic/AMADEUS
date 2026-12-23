import { fixedTime, model, searchSettings, takes } from './fixtures';
import type { Sheet, SourcesSheet, TextSheet } from '../workstation/stage2/types';

/*
 * The `drafting` scenario: the v0.2 composer and drafting sheets to touch in the dev-mock. Three models on the
 * one mock connection, so every state of the composer's capability switches can be reached without a key: Mock Chat
 * (text), Mock Vision (sees images) and Mock Reasoner
 * (text only, takes no tools). All three think, as the models people actually pick do: Mock Chat has DeepSeek's four steps
 * from off to max (the capability manifest's deepseek-flash shape), so the composer's normal state shows its level.
 * The sheets below are invented samples: the code is written here, the figures and the sites (.example, a reserved
 * domain) are made up.
 */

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

export const draftingModels = [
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
export const draftingGemini = [
  { ...model, id: 'gemini-4-hydrogen', request_id: 'gemini-4-hydrogen', ...takes('gemini-4-hydrogen'), display_name: 'Gemini Hydrogen', context_window: 1_000_000, thinking_control: levels(['minimal', 'low', 'medium', 'high', 'xhigh', 'max'], 'high') },
  { ...model, id: 'gemini-4-neon', request_id: 'gemini-4-neon', ...takes('gemini-4-neon'), display_name: 'Gemini Neon', context_window: 1_000_000, thinking_control: levels(['low', 'medium', 'high'], 'medium') },
];

/** The search settings a drafting session starts with: one service in use, one spent, one without a key. */
export function draftingSearch(): typeof searchSettings {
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

const JUMPS_PY = `"""Find the moments a lab log's divergence reading jumps."""
import re
import sys
from datetime import datetime

LINE = re.compile(r"^(\\S+)\\s+(\\d\\.\\d{6})$")


def readings(path):
    with open(path, encoding="utf-8") as log:
        for raw in log:
            match = LINE.match(raw.strip())
            if match:
                stamp, value = match.groups()
                yield datetime.fromisoformat(stamp), float(value)


def jumps(rows, threshold=0.000001):
    previous = None
    for stamp, value in rows:
        if previous is not None and abs(value - previous) >= threshold:
            yield stamp, previous, value
        previous = value


if __name__ == "__main__":
    limit = float(sys.argv[2]) if len(sys.argv) > 2 else 0.000001
    for stamp, before, after in jumps(readings(sys.argv[1]), limit):
        print(f"{stamp:%H:%M:%S}  {before:.6f} -> {after:.6f}")
`;

const ARCHIVE_CRON = `# 每小时把读数日志打包一次，只留最近 48 份
0 * * * * tar -czf ~/lab/archive/readings-$(date +\\%Y\\%m\\%d-\\%H).tgz -C ~/lab/logs .
5 * * * * ls -1t ~/lab/archive/*.tgz | tail -n +49 | xargs -r rm --
`;

const page = (id: string, no: number, title: string, text: string): TextSheet => ({ kind: 'text', id, no, title, text, original: false });

export function codeSheet(no: number, short: boolean, id = `sheet-${no}`): TextSheet {
  return short
    ? page(id, no, '每小时归档读数日志', `\`\`\`crontab\n${ARCHIVE_CRON}\`\`\``)
    : page(id, no, '找出读数跳变的时刻', `\`\`\`python\n${JUMPS_PY}\`\`\``);
}

export function monitorTable(no: number, id = `sheet-${no}`): TextSheet {
  return page(id, no, '四台候选显示器对比', `| 候选 | 尺寸 | 分辨率 | 刷新率 | 响应 | 功耗（实测） | 参考价 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 27″ | 2560×1440 | 170 Hz | 1 ms | 31 W | ¥1,899 |
| B | 27″ | 3840×2160 | 144 Hz | 4 ms | 38 W | ¥2,499 |
| C | 32″ | 3840×2160 | 60 Hz | 5 ms | 46 W | ¥2,999 |
| D | 24″ | 1920×1080 | 75 Hz | 5 ms | 19 W | ¥899 |

功耗为同一亮度下的实测；价格是上周的报价。`);
}

export function checklist(no: number, id = `sheet-${no}`): TextSheet {
  return page(id, no, '明早的安排', `## 出门前

- [x] 读数日志已经归档
- [ ] 带上备用探头

## 到了之后

1. **先校准**，等五分钟再读数
2. 每半小时记一次，写明气压
3. 跳变时别碰接线，先记下时刻

> 钥匙要八点半以后才借得到，提前跟楼管说一声。`);
}

const JUMP_TEX = String.raw`\left| x_t - x_{t-1} \right| \ge \varepsilon, \qquad \varepsilon = 10^{-6}

\bar{x}_k = \frac{1}{k}\sum_{i=1}^{k} x_i, \qquad
\sigma_k = \sqrt{\frac{1}{k-1}\sum_{i=1}^{k}\left(x_i - \bar{x}_k\right)^2}

\text{跳变可信} \iff \left| x_t - \bar{x}_k \right| > 3\,\sigma_k`;

export function mathSheet(no: number, id = `sheet-${no}`): TextSheet {
  const formulas = JUMP_TEX.split('\n\n').map((formula) => `$$\n${formula}\n$$`).join('\n\n');
  return page(id, no, '读数跳变的判据', `${formulas}\n\nk 取跳变前最近 30 个读数。`);
}

const JUMP_FLOW = `flowchart TD
  A[按时刻读日志] --> B{和上一行相差 ≥ ε？}
  B -- 否 --> A
  B -- 是 --> C[记下时刻和前后读数]
  C --> D{超出 3σ？}
  D -- 否 --> E[当作噪声]
  D -- 是 --> F[对照气温和气压]
  F --> G[写进读数表]`;

export function flowSheet(no: number, id = `sheet-${no}`): TextSheet {
  return page(id, no, '跳变排查的流程', `\`\`\`mermaid\n${JUMP_FLOW}\n\`\`\``);
}

export function readingsTable(no: number, name = 'readings.csv', id = `sheet-${no}`): TextSheet {
  return page(id, no, `${name} 摘录 · 22:00–01:30`, `| 时刻 | 温度 ℃ | 气压 hPa | 读数 | 备注 |
| :--- | ---: | ---: | ---: | :--- |
| 22:00 | 21.4 | 1012.6 | 1.048596 | |
| 22:30 | 21.1 | 1012.4 | 1.048596 | |
| 23:00 | 20.8 | 1012.1 | 1.048596 | |
| 23:30 | 20.6 | 1011.9 | 1.048599 | 跳变 |
| 00:00 | 20.5 | 1011.8 | 1.048599 | |
| 00:30 | 20.3 | 1011.6 | 1.048596 | 回落 |
| 01:00 | 20.2 | 1011.5 | 1.048596 | |
| 01:30 | 20.0 | 1011.3 | 1.048596 | |

只留了整点和半点；原表每分钟一行。`);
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

/** Sheets already in the seeded histories, by conversation and turn. */
export const draftingSeed: Record<string, Record<string, Sheet[]>> = {
  'drafting-sg': {
    'drafting-sg-t2': [codeSheet(1, false, 'sg-sheet-1')],
    'drafting-sg-t3': [monitorTable(2, 'sg-sheet-2')],
  },
  'drafting-beta': {
    'drafting-beta-t1': [sourcesSheet(1, '查一下时间晶体最近的公开报道', undefined, 'beta-sheet-1')],
    'drafting-beta-t2': [readingsTable(1, 'readings.csv', 'beta-sheet-2')],
  },
};
