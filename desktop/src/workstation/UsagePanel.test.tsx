import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { UsagePanel } from './UsagePanel';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const group = (billing_tier: 'free_pool' | 'paid', calls: number) => ({
  provider_id: 'gemini', model_id: 'gemini-flash', purpose: 'search', billing_tier, calls,
  input_tokens: null, output_tokens: null, cached_tokens: null, pages: null, duration_seconds: null,
  unreported_calls: 0, unestimated_calls: calls, pricing: null, estimated_cost: null,
});

describe('UsagePanel', () => {
  it('shows the free-pool and paid rows of one model and purpose side by side', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      estimate: true, range: 'month', tz: 0, groups: [group('free_pool', 3), group('paid', 5)],
      plan: [], totals_by_currency: {}, unreported_calls: 0, unpriced_models: ['gemini/gemini-flash'],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    const errors = vi.spyOn(console, 'error');

    render(<UsagePanel conversationId={null} providerName={() => 'Gemini'} />);

    await waitFor(() => expect(screen.getAllByRole('row', { name: /gemini-flash/ })).toHaveLength(2));
    expect(errors.mock.calls.flat().join(' ')).not.toMatch(/same key/);
  });

  it('shows OCR page count and marks unpriced OCR rows as 未估算 instead of 0 or 无价格', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      estimate: true,
      range: 'all',
      tz: 0,
      groups: [{
        provider_id: 'deepseek',
        model_id: 'deepseek-ocr',
        purpose: 'ocr',
        billing_tier: 'paid',
        calls: 1,
        input_tokens: 120,
        output_tokens: 80,
        cached_tokens: null,
        pages: 3,
        duration_seconds: null,
        unreported_calls: 0,
        unestimated_calls: 1,
        pricing: null,
        estimated_cost: null,
      }],
      plan: [], totals_by_currency: {},
      unreported_calls: 0,
      unpriced_models: [{ provider_id: 'deepseek', model_id: 'deepseek-ocr' }],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));

    render(<UsagePanel conversationId={null} providerName={() => 'DeepSeek'} />);

    const row = await screen.findByRole('row', { name: /deepseek-ocr/ });
    expect(row.textContent).toContain('3 页');
    expect(row.textContent).toContain('未估算');
    expect(row.textContent).not.toContain('无价格');
    expect(row.textContent).not.toMatch(/[¥$€]0(\.0+)?/);
  });

  it('[661] shows how many seconds were sent for speech recognition and what they cost', async () => {
    const asr = (model_id: string, duration_seconds: number, pricing: object | null, estimated_cost: number | null) => ({
      provider_id: 'deepseek', model_id, purpose: 'asr', billing_tier: 'paid', calls: 2,
      input_tokens: null, output_tokens: null, cached_tokens: null, pages: null, duration_seconds,
      unreported_calls: 0, unestimated_calls: estimated_cost === null ? 2 : 0, pricing, estimated_cost,
    });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      estimate: true, range: 'all', tz: 0,
      groups: [asr('deepseek-asr', 12.5, { currency: 'CNY', per_second: 0.002 }, 0.025), asr('deepseek-asr-unpriced', 95, null, null)],
      plan: [], totals_by_currency: { CNY: 0.025 }, unreported_calls: 0,
      unpriced_models: [{ provider_id: 'deepseek', model_id: 'deepseek-asr-unpriced' }],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));

    render(<UsagePanel conversationId={null} providerName={() => 'DeepSeek'} />);

    const [priced, unpriced] = await screen.findAllByRole('row', { name: /deepseek-asr/ });
    expect(priced.textContent).toContain('语音识别');
    expect(priced.textContent).toContain('12.5 秒');
    expect(priced.textContent).toContain('¥0.03');
    expect(unpriced.textContent).toContain('deepseek-asr-unpriced');
    expect(unpriced.textContent).toContain('1 分 35 秒');
    expect(unpriced.textContent).toContain('无价格');
  });

  it('[674] marks ASR rows with token-only or non-numeric pricing as 无价格 instead of 未估算', async () => {
    const asr = (model_id: string, pricing: object) => ({
      provider_id: 'deepseek', model_id, purpose: 'asr', billing_tier: 'paid', calls: 1,
      input_tokens: null, output_tokens: null, cached_tokens: null, pages: null, duration_seconds: 8.5,
      unreported_calls: 0, unestimated_calls: 1, pricing, estimated_cost: null,
    });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      estimate: true, range: 'all', tz: 0,
      groups: [
        asr('deepseek-asr-token-only', { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 }),
        asr('deepseek-asr-bad-rate', { currency: 'CNY', per_second: 'free' }),
      ],
      plan: [], totals_by_currency: {}, unreported_calls: 0, unpriced_models: [],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));

    render(<UsagePanel conversationId={null} providerName={() => 'DeepSeek'} />);

    const [badRate, tokenOnly] = await screen.findAllByRole('row', { name: /deepseek-asr-/ });
    for (const row of [badRate, tokenOnly]) {
      expect(row.textContent).toContain('无价格');
      expect(row.textContent).not.toContain('未估算');
    }
  });

  it('counts a ChatGPT plan by purpose, without a price, and says that what is left is not known', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      estimate: true, range: 'month', tz: 0, groups: [],
      plan: [{ purpose: 'chat', calls: 12, input_tokens: 34_000, output_tokens: 900 }, { purpose: 'translation', calls: 11, input_tokens: null, output_tokens: null }],
      totals_by_currency: {}, unreported_calls: 0, unpriced_models: [],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    const open = vi.spyOn(window, 'open').mockReturnValue(null);

    render(<UsagePanel conversationId={null} providerName={() => 'ChatGPT'} />);

    const plan = await screen.findByRole('region', { name: 'ChatGPT 套餐' });
    expect(within(plan).getByRole('row', { name: '她的话 12 34.0K 900' })).toBeVisible();
    expect(within(plan).getByRole('row', { name: '字幕 11 — —' })).toBeVisible();
    expect(plan).toHaveTextContent('看不到套餐还剩多少');
    expect(document.body).not.toHaveTextContent(/估算|无价格|没有调用/);
    fireEvent.click(within(plan).getByRole('button', { name: '管理用量' }));
    expect(open).toHaveBeenCalledWith('https://chatgpt.com/settings/usage', '_blank', expect.anything());
  });
});
