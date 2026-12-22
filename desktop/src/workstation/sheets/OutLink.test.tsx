import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SourcesSheet, TextSheet } from '../stage2/types';
import { SheetBody } from './SheetBody';
import { SourcesNote } from './SourcesNote';

/*
 * Addresses in a sheet or a reply's sources come from web pages: only an http(s) one is a link, it opens in the
 * browser outside the app, and a sheet loads no image from anywhere.
 */

const openExternal = vi.hoisted(() => vi.fn(() => Promise.resolve()));
vi.mock('../shell', () => ({ openExternal }));

const sources: SourcesSheet = {
  kind: 'sources', id: 'src1', no: 1, title: '科技动态', query: '科技动态', via: 'Exa', untrusted: true,
  items: [
    { title: '一条正常的来源', site: 'news.example', url: 'https://news.example/a', excerpt: '摘录一。', date: '2026-12-01' },
    { title: '藏着脚本的来源', site: 'evil.example', url: 'javascript:alert(1)', excerpt: '摘录二。' },
    { title: '本机文件', site: 'local', url: 'file:///etc/passwd', excerpt: '摘录三。' },
  ],
};

afterEach(() => {
  cleanup();
  openExternal.mockClear();
});

describe('links out of what she looked up', () => {
  it('the footnote says which service looked it up; only the http(s) source is a link, and it opens outside', () => {
    render(<SourcesNote sheets={[sources]} />);
    fireEvent.click(screen.getByRole('button', { name: /^查了 3 个来源.*经 Exa/ }));
    const list = screen.getByRole('list', { name: '查到的来源：科技动态' });
    const links = within(list).getAllByRole('link');
    expect(links.map((link) => link.textContent)).toEqual(['一条正常的来源']);
    expect(within(list).getByText('藏着脚本的来源').closest('a')).toBeNull();
    expect(within(list).getByText('本机文件').closest('a')).toBeNull();

    const opened = fireEvent.click(links[0]);
    expect(opened).toBe(false);
    expect(openExternal).toHaveBeenCalledWith('https://news.example/a');
  });

  it('two look-ups for one reply make one line, a page found twice counts once, and each search keeps its own list', () => {
    const again: SourcesSheet = {
      ...sources, id: 'src2', no: 2, query: '黎曼猜想 进展',
      items: [sources.items[0], { title: '第二次查到的', site: 'math.example', url: 'https://math.example/b', excerpt: '摘录四。' }],
    };
    render(<SourcesNote sheets={[sources, again]} />);
    fireEvent.click(screen.getByRole('button', { name: /^查了 4 个来源经 Exa/ }));
    expect(within(screen.getByRole('list', { name: '查到的来源：科技动态' })).getAllByRole('listitem')).toHaveLength(3);
    const second = within(screen.getByRole('list', { name: '查到的来源：黎曼猜想 进展' })).getAllByRole('listitem');
    expect(second.map((row) => within(row).getByRole('link').textContent)).toEqual(['第二次查到的']);
  });

  it('a drawn sheet shows no image and links only to http(s), opened outside', async () => {
    const table: TextSheet = {
      kind: 'text', id: 't1', no: 2, title: '链接', original: false,
      text: '| 名 | 地址 |\n|---|---|\n| 好 | [正常](https://ok.example/page) |\n| 坏 | [脚本](javascript:alert(1)) |\n| 图 | ![追踪像素](https://tracker.example/p.png) |',
    };
    render(<SheetBody sheet={table} />);
    await screen.findByRole('link', { name: '正常' }, { timeout: 5000 });
    const grid = screen.getByRole('table', { name: '链接' });
    expect(within(grid).getAllByRole('link').map((link) => link.textContent)).toEqual(['正常']);
    expect(within(grid).getByText(/脚本/).closest('a')).toBeNull();
    expect(grid.querySelector('img')).toBeNull();
    expect(within(grid).getByText(/追踪像素/)).toBeInTheDocument();

    fireEvent.click(within(grid).getByRole('link', { name: '正常' }));
    expect(openExternal).toHaveBeenCalledWith('https://ok.example/page');
  });
});
