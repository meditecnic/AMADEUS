import { useState } from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SearchPoolGroup } from './SearchPool';
import type { SearchPool, SearchPoolChange, SearchService, SearchServiceId } from './stage2/types';

/* [511] 02 连接 · 联网搜索 as the lookup pool: what a person sees and can do with it, by role and name. */

const service = (id: SearchServiceId, label: string, extra: Partial<SearchService> = {}): SearchService => ({
  id, label, configured: true, period: 'month', quota: 1000, used: 0, renews_at: '2027-01-01T00:00:00', ...extra,
});

const seed = (): SearchPool => ({
  enabled: true,
  order: ['tinyfish', 'exa', 'tavily', 'firecrawl'],
  services: {
    tinyfish: service('tinyfish', 'TinyFish', { period: 'day', quota: 12_000, used: 3_140, renews_at: '2026-12-10T00:00:00' }),
    exa: service('exa', 'Exa', { quota: 2_500, used: 2_500 }),
    tavily: service('tavily', 'Tavily', { configured: false, docs_url: 'https://tavily.com/' }),
    firecrawl: service('firecrawl', 'Firecrawl', { quota: 500, used: 120 }),
  },
  paid_fallback: false,
  keyless_fallback: false,
});

/** A stand-in for the side channel: applies a change to its own copy and answers with it, unless told to refuse. */
function Harness({ refuse = false, onChange, start }: {
  refuse?: boolean;
  onChange: (change: SearchPoolChange) => void;
  start?: Partial<SearchPool>;
}) {
  const [pool, setPool] = useState(() => ({ ...seed(), ...start }));
  const update = async (change: SearchPoolChange) => {
    onChange(change);
    if (refuse) return false;
    setPool((was) => {
      const next = structuredClone(was);
      if ('order' in change) next.order = change.order;
      if ('enabled' in change) next.enabled = change.enabled;
      if ('paid_fallback' in change) next.paid_fallback = change.paid_fallback;
      if ('keyless_fallback' in change) next.keyless_fallback = change.keyless_fallback;
      if ('deepseek_fallback' in change) next.deepseek_fallback = change.deepseek_fallback;
      if ('key' in change) next.services[change.key.id].configured = change.key.value !== null;
      return next;
    });
    return true;
  };
  return <SearchPoolGroup pool={pool} update={update} />;
}

const names = () => within(screen.getByRole('list', { name: '搜索服务（按顺序使用）' }))
  .getAllByRole('listitem').map((row) => within(row).getByRole('button', { name: /^调整顺序：/ }).getAttribute('aria-label'));
const current = () => screen.getAllByRole('listitem').find((row) => row.getAttribute('aria-current') === 'true');

afterEach(cleanup);

describe('search pool', () => {
  it('lists the services in order with what each has left, and marks the one the next lookup will use', () => {
    render(<Harness onChange={vi.fn()} />);
    expect(names()).toEqual([
      '调整顺序：TinyFish，第 1 位', '调整顺序：Exa，第 2 位', '调整顺序：Tavily，第 3 位', '调整顺序：Firecrawl，第 4 位',
    ]);
    expect(screen.getByRole('meter', { name: 'TinyFish 今天剩余免费次数' })).toHaveAttribute('aria-valuetext', '剩 8,860 次，共 12,000 次');
    expect(screen.getByRole('meter', { name: 'Exa 本月剩余免费次数' })).toHaveAttribute('aria-valuetext', '剩 0 次，共 2,500 次');
    expect(screen.getByRole('meter', { name: 'Tavily 本月剩余免费次数' })).toHaveAttribute('aria-valuetext', '没有密钥');
    expect(within(current()!).getByText('TinyFish')).toBeInTheDocument();
  });

  it('moves a service with the arrow keys on its grip, says where it went, and keeps the grip in hand', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const grip = screen.getByRole('button', { name: /^调整顺序：Firecrawl/ });
    grip.focus();
    fireEvent.keyDown(grip, { key: 'Home' });
    expect(onChange).toHaveBeenLastCalledWith({ order: ['firecrawl', 'tinyfish', 'exa', 'tavily'] });
    await waitFor(() => expect(names()[0]).toBe('调整顺序：Firecrawl，第 1 位'));
    expect(screen.getByRole('status')).toHaveTextContent('Firecrawl 移到第 1 位');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /^调整顺序：Firecrawl/ }));
    expect(within(current()!).getByText('Firecrawl')).toBeInTheDocument();
  });

  it('puts the order back when the change is refused', async () => {
    render(<Harness refuse onChange={vi.fn()} />);
    fireEvent.keyDown(screen.getByRole('button', { name: /^调整顺序：Exa/ }), { key: 'ArrowUp' });
    expect(await screen.findByRole('alert')).toHaveTextContent('没有成功，稍后再试。');
    expect(names()[0]).toBe('调整顺序：TinyFish，第 1 位');
  });

  it('takes a key for a service that has none, without showing it again', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: '填写密钥' }));
    const field = screen.getByLabelText('Tavily 密钥');
    expect(field).toHaveAttribute('type', 'password');
    fireEvent.change(field, { target: { value: '  tvly-key  ' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    expect(onChange).toHaveBeenLastCalledWith({ key: { id: 'tavily', value: 'tvly-key' } });
    expect(await screen.findByText('密钥已保存。')).toBeInTheDocument();
    expect(screen.queryByLabelText('Tavily 密钥')).toBeNull();
    expect(screen.getByRole('meter', { name: 'Tavily 本月剩余免费次数' })).toHaveAttribute('aria-valuetext', '剩 1,000 次，共 1,000 次');
  });

  it('keeps Tavily\'s keyless mode off until you turn it on, and says beside the switch where the search words go', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const keyless = screen.getByRole('button', { name: '没有密钥时用 Tavily 免密钥搜索' });
    expect(keyless).toHaveAttribute('aria-pressed', 'false');
    expect(keyless).toHaveAccessibleDescription('搜索词会发给 Tavily，Tavily 可能保留这些搜索词，用于改进服务和训练模型。');
    fireEvent.click(keyless);
    expect(onChange).toHaveBeenLastCalledWith({ keyless_fallback: true });
    await waitFor(() => expect(keyless).toHaveAttribute('aria-pressed', 'true'));
  });

  it('does not say it is on while nothing can take a lookup, and does once a source is turned on', async () => {
    const services = Object.fromEntries(Object.entries(seed().services).map(([id, row]) => [id, { ...row, configured: false }])) as SearchPool['services'];
    render(<Harness onChange={vi.fn()} start={{ services, deepseek_fallback: false, paid_open: false }} />);
    const web = screen.getByRole('button', { name: '联网搜索' });
    expect(web).toHaveTextContent('还不能用');
    expect(web).toHaveAccessibleDescription(/现在没有能用的搜索服务/);
    fireEvent.click(screen.getByRole('button', { name: '没有密钥时用 Tavily 免密钥搜索' }));
    await waitFor(() => expect(web).toHaveTextContent('开启'));
    expect(screen.queryByText(/现在没有能用的搜索服务/)).toBeNull();
  });

  it('switches lookups off, after which the route ends at no lookup; the paid fallback is a choice of its own', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const paid = screen.getByRole('button', { name: '免费额度用完后用模型自带搜索（按次计费）' });
    expect(paid).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(paid);
    expect(onChange).toHaveBeenLastCalledWith({ paid_fallback: true });
    await waitFor(() => expect(paid).toHaveAttribute('aria-pressed', 'true'));

    fireEvent.click(screen.getByRole('button', { name: '联网搜索' }));
    expect(onChange).toHaveBeenLastCalledWith({ enabled: false });
    await waitFor(() => expect(screen.getByText('不联网').closest('[aria-current="true"]')).not.toBeNull());
    expect(current()).toBeUndefined();
  });
  it('shows DeepSeek search only with a DeepSeek key, off until turned on, and hides the model\'s own search while it is not open', async () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} start={{ deepseek_fallback: false, paid_open: false }} />);
    expect(screen.queryByRole('button', { name: '免费额度用完后用模型自带搜索（按次计费）' })).toBeNull();
    const deepseek = screen.getByRole('button', { name: '免费额度用完后用 DeepSeek 搜索（按次计费）' });
    expect(deepseek).toHaveAttribute('aria-pressed', 'false');
    expect(deepseek).toHaveAccessibleDescription('搜索词和要读的网址会发给 DeepSeek，用你的 DeepSeek 密钥按次计费。');
    fireEvent.click(deepseek);
    expect(onChange).toHaveBeenLastCalledWith({ deepseek_fallback: true });
    await waitFor(() => expect(deepseek).toHaveAttribute('aria-pressed', 'true'));
  });

  it('passes over a service that said its allowance is gone until it renews, and hands the lookup on to DeepSeek last', () => {
    const spent = seed();
    spent.services.tinyfish.spent_until = '2026-12-10T00:00:00';
    spent.services.firecrawl.used = 500;
    render(<Harness onChange={vi.fn()} start={{ ...spent, deepseek_fallback: true, paid_open: false }} />);
    const tinyfish = screen.getAllByRole('listitem').find((row) => within(row).queryByText('TinyFish'))!;
    expect(within(tinyfish).getByText('用完')).toBeInTheDocument();
    expect(current()).toBeUndefined();
    expect(screen.getByText('DeepSeek 搜索').closest('[aria-current="true"]')).not.toBeNull();
  });
});
