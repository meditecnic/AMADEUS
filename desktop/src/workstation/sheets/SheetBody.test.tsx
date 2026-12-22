import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { TextSheet } from '../stage2/types';
import { SheetBody, fitsSlip, sheetMeta, sheetText } from './SheetBody';

/*
 * [511] What a sheet shows once it is drawn (Streamdown, loaded on first use): formulas as real mathematics a screen
 * reader can speak, tables whose rows are named, half-written marks closed for her; and what 复制 takes from it.
 */

const page = (text: string, more: Partial<TextSheet> = {}): TextSheet => ({
  kind: 'text', id: 's1', no: 1, title: '两台候选', text, original: false, ...more,
});
afterEach(cleanup);
const body = () => screen.getByRole('group', { name: '图纸内容：两台候选' });

describe('[511] a sheet drawn by Streamdown', () => {
  it('names a table by the sheet and each row by its first cell, and keeps the bold and code inside its cells', async () => {
    render(<SheetBody sheet={page('| 候选 | 功耗 | 结论 |\n|:--|--:|:--|\n| A | 31 W | 够用 |\n| B | 38 W | **首选**，用 `HDR` 模式 |')} />);
    const grid = await screen.findByRole('table', { name: '两台候选' }, { timeout: 5000 });
    expect(within(grid).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['候选', '功耗', '结论']);
    expect(within(grid).getAllByRole('rowheader').map((cell) => cell.textContent)).toEqual(['A', 'B']);
    expect(within(grid).getByText('首选').closest('td')?.textContent).toBe('首选，用 HDR 模式');
  });

  it('sets headings, a checklist and formulas, and gives a block of code its own 复制', async () => {
    render(<SheetBody sheet={page('## 判据\n\n- [x] 校准\n- [ ] 读数\n\n$$\n\\sigma_k > 3\n$$\n\n```python\nprint(1)\n```')} />);
    expect(await screen.findByRole('heading', { name: '判据' })).toBeInTheDocument();
    expect(screen.getAllByRole('checkbox').map((box) => (box as HTMLInputElement).checked)).toEqual([true, false]);
    expect(screen.getAllByRole('math')).toHaveLength(1);
    expect(await screen.findByRole('button', { name: '复制这段代码' })).toBeInTheDocument();
  });

  it('closes the marks of a line she is still writing', async () => {
    render(<SheetBody sheet={page('先**校准五分', { drawing: true })} />);
    expect((await screen.findByText('校准五分')).textContent).toBe('校准五分');
    expect(body().textContent).toBe('先校准五分');
  });

  it('shows the words you asked to keep exactly as they are', () => {
    const words = '# 不是标题\n\n**别**加粗，  两个空格';
    render(<SheetBody sheet={page(words, { original: true })} />);
    expect(body().textContent).toBe(words);
    expect(screen.queryByRole('heading')).toBeNull();
  });
});

describe('what the tag and 复制 say about a sheet', () => {
  it('counts what is on it, and says when it is the original or still being written', () => {
    expect(sheetMeta(page('一二 三'))).toBe('3 字');
    expect(sheetMeta(page('一二', { original: true }))).toBe('原文 · 2 字');
    expect(sheetMeta(page('一二', { drawing: true }))).toBe('正在写');
  });

  it('copies only the code of a sheet that is one block of it, and the text as written otherwise', () => {
    expect(sheetText(page('```python\nprint(1)\n```\n'))).toBe('print(1)');
    for (const text of ['```\na\n```\n\n```\nb\n```', '先看：\n```\na\n```', '- 一']) expect(sheetText(page(text))).toBe(text);
    expect(sheetText(page('```\na\n```', { original: true }))).toBe('```\na\n```');
  });

  it('folds a long sheet and any diagram', () => {
    expect(fitsSlip(page('一\n二'))).toBe(true);
    expect(fitsSlip(page('一\n二\n三\n四\n五\n六\n七'))).toBe(false);
    expect(fitsSlip(page('```mermaid\nflowchart TD\n  A --> B\n```'))).toBe(false);
  });
});
