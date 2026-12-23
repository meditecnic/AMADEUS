import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SearchPool, SearchServiceId } from '../stage2/types';
import { SearchSettingsContext, type SearchSettingsController } from '../useSearchSettings';
import { LookupMissNote } from './LookupMissNote';

const service = (id: SearchServiceId, configured: boolean) => ({
  id, label: id, configured, period: 'month' as const, quota: 1000, used: 1000, renews_at: '2027-01-01T00:00:00',
});
const pool = (extra: Partial<SearchPool> = {}, configured = false): SearchPool => ({
  enabled: true, order: ['tavily'], paid_fallback: false, paid_open: false, keyless_fallback: false, deepseek_fallback: false,
  services: { tavily: service('tavily', configured) } as SearchPool['services'], ...extra,
});

function show(state: SearchPool, updatePool = vi.fn(async () => true)) {
  render(
    <SearchSettingsContext.Provider value={{ pool: state, updatePool } as unknown as SearchSettingsController}>
      <LookupMissNote missed={[{ tool: 'web_search', reason: 'add_search_key' }]} />
    </SearchSettingsContext.Provider>,
  );
  return updatePool;
}

afterEach(cleanup);

describe('a lookup that had nowhere to go', () => {
  it('offers each source with where the words go and what it costs, and turns nothing on by itself', async () => {
    const updatePool = show(pool());
    const keyless = screen.getByRole('button', { name: '开启 Tavily 免密钥搜索' });
    expect(keyless).toHaveAccessibleDescription(/免费.*发给 Tavily.*训练模型/);
    expect(screen.getByRole('button', { name: '开启 DeepSeek 搜索' })).toHaveAccessibleDescription(/发给 DeepSeek.*按次计费/);
    expect(updatePool).not.toHaveBeenCalled();

    fireEvent.click(keyless);
    expect(updatePool).toHaveBeenCalledExactlyOnceWith({ keyless_fallback: true });
    expect(await screen.findByText('已经开启，再问她一次就会去查。')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('offers only what would work', () => {
    show(pool({ deepseek_fallback: undefined }));
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['开启 Tavily 免密钥搜索']);
    cleanup();
    show(pool({ keyless_fallback: true })); // It is on and has reached its limit.
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['开启 DeepSeek 搜索']);
    cleanup();
    show(pool({}, true));
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['开启 DeepSeek 搜索']);
  });

  it('says so when turning it on did not work', async () => {
    show(pool(), vi.fn(async () => false));
    fireEvent.click(screen.getByRole('button', { name: '开启 DeepSeek 搜索' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('没有成功，稍后再试。');
  });
});
