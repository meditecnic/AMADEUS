import { cleanup, render, screen, waitFor } from '@testing-library/react';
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
      totals_by_currency: {}, unreported_calls: 0, unpriced_models: ['gemini/gemini-flash'],
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    const errors = vi.spyOn(console, 'error');

    render(<UsagePanel conversationId={null} providerName={() => 'Gemini'} />);

    await waitFor(() => expect(screen.getAllByRole('row', { name: /gemini-flash/ })).toHaveLength(2));
    expect(errors.mock.calls.flat().join(' ')).not.toMatch(/same key/);
  });
});
