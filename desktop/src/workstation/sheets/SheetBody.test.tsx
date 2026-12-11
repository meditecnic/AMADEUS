import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { CodeSheet, MathSheet, TableSheet } from '../stage2/types';
import { SheetBody, sheetMeta, sheetText } from './SheetBody';

/*
 * [511] What a sheet shows once it is drawn (Streamdown, loaded on first use): formulas as real mathematics a screen
 * reader can speak, tables whose cells keep their bold and code, code whose folded head stops where the slip does.
 */

const code: CodeSheet = {
  kind: 'code', id: 's1', no: 1, title: '找出跳变', language: 'Python',
  text: 'import re\nimport sys\n\ndef jumps(rows):\n    return [r for r in rows if r]\n',
};

const table: TableSheet = {
  kind: 'table', id: 's2', no: 2, title: '两台候选', columns: ['候选', '功耗', '结论'], align: ['left', 'right', 'left'],
  rows: [['A', '31 W', '够用'], ['B', '38 W', '**首选**，用 `HDR` 模式']],
};

const math: MathSheet = {
  kind: 'math', id: 's3', no: 3, title: '跳变的判据',
  tex: '\\left| x_t - x_{t-1} \\right| \\ge \\varepsilon\n\n\\sigma_k = \\sqrt{\\frac{1}{k-1}\\sum_{i=1}^{k}(x_i-\\bar{x}_k)^2}',
  note: 'k 取最近 30 个读数。',
};

describe('[511] SheetBody drawn by Streamdown', () => {
  it('sets each formula of a math sheet as mathematics, and says how many there are', async () => {
    render(<SheetBody sheet={math} />);
    const group = screen.getByRole('group', { name: '公式：跳变的判据' });
    expect(await within(group).findAllByRole('math')).toHaveLength(2);
    expect(screen.getByText('k 取最近 30 个读数。')).toBeInTheDocument();
    expect(sheetMeta(math)).toBe('公式 · 2 条');
    expect(sheetText(math)).toBe(math.tex);
  });

  it('names a table by its title and each row by its first cell, and keeps the bold and code inside its cells', async () => {
    render(<SheetBody sheet={table} />);
    const grid = await screen.findByRole('table', { name: '两台候选' });
    expect(within(grid).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual(['候选', '功耗', '结论']);
    // Each row is named by its first cell, so a number is read out with the row it belongs to.
    expect(within(grid).getAllByRole('rowheader').map((cell) => cell.textContent)).toEqual(['A', 'B']);
    const verdict = within(grid).getByText('首选');
    expect(verdict.closest('td')?.textContent).toBe('首选，用 HDR 模式');
    expect(within(grid).queryByText(/\*\*/)).toBeNull();
  });

  it('shows the whole of the code in the sheet window and only its head on a folded slip', async () => {
    const { unmount } = render(<SheetBody sheet={code} />);
    const full = screen.getByRole('group', { name: '代码：找出跳变' });
    expect(await within(full).findByText(/return \[r for r in rows if r\]/)).toBeInTheDocument();
    unmount();

    render(<SheetBody sheet={code} limit={2} />);
    const head = screen.getByRole('group', { name: '代码：找出跳变' });
    expect(await within(head).findByText(/import sys/)).toBeInTheDocument();
    expect(within(head).queryByText(/def jumps/)).toBeNull();
  });
});
