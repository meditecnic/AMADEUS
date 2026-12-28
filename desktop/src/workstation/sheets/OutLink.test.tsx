import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SourcesSheet } from '../stage2/types';
import { SourcesNote } from './SourcesNote';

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
});
