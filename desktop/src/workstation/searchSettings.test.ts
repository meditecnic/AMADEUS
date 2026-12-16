import { describe, expect, it } from 'vitest';
import { searchSettings, withUsage } from '../dev-mock/fixtures';
import { poolFromSettings, settingsRequest } from './searchSettings';

/* 02 连接 · 联网搜索 read from the backend's settings (contract `search_settings_snapshot`), and written back. */

const snapshot = () => {
  const settings = withUsage(searchSettings);
  settings.providers.exa.configured = true;
  settings.providers.exa.search!.used_local = 1400;
  settings.providers.tinyfish.configured = true;
  settings.providers.tinyfish.search!.exhausted_until = '2026-10-18T00:00:00+00:00';
  return settings;
};

describe('search settings as the pool', () => {
  it('reads each service\'s allowance this period, its spent mark, and which switches there are', () => {
    const pool = poolFromSettings(snapshot())!;
    expect(pool.order).toEqual(['tinyfish', 'exa', 'tavily', 'firecrawl']);
    expect(pool.services.tinyfish).toMatchObject({ configured: true, period: 'day', quota: 12000, used: 0, spent_until: '2026-10-18T00:00:00+00:00' });
    expect(pool.services.exa).toMatchObject({ configured: true, period: 'month', quota: 1400, used: 1400 });
    expect(pool).toMatchObject({ keyless_fallback: false, deepseek_fallback: false, paid_open: false });

    const noDeepSeek = snapshot();
    noDeepSeek.deepseek_search_fallback.visible = false;
    expect(poolFromSettings(noDeepSeek)!.deepseek_fallback).toBeUndefined();
    expect(poolFromSettings({ provider: 'tavily', configured: false })).toBeNull();
  });

  it('writes each change as the request that makes it, keeping services the page does not draw in the order', () => {
    const order = ['tinyfish', 'exa', 'tavily', 'firecrawl', 'gemini_native'];
    const body = (change: Parameters<typeof settingsRequest>[0]) => {
      const { path, init } = settingsRequest(change, order);
      return [init.method, path, init.body ? JSON.parse(String(init.body)) : null];
    };
    expect(body({ order: ['firecrawl', 'tinyfish', 'exa', 'tavily'] }))
      .toEqual(['PATCH', '/api/search/settings', { order: ['firecrawl', 'tinyfish', 'exa', 'tavily', 'gemini_native'] }]);
    expect(body({ deepseek_fallback: true })).toEqual(['PATCH', '/api/search/settings', { deepseek_search_fallback: true }]);
    expect(body({ keyless_fallback: true })).toEqual(['PATCH', '/api/search/settings', { keyless_fallback: true }]);
    expect(body({ enabled: false })).toEqual(['PATCH', '/api/search/settings', { enabled: false }]);
    expect(body({ key: { id: 'exa', value: 'exa-key' } })).toEqual(['PUT', '/api/search/credential', { provider: 'exa', api_key: 'exa-key' }]);
    expect(body({ key: { id: 'exa', value: null } })).toEqual(['DELETE', '/api/search/credential?provider=exa', null]);
  });
});
