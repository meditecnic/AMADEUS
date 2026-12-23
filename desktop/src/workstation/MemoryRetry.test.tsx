import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { UserLine } from './WorkstationTranscript';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('retries only the failed memory job and keeps the button when the retry fails', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response('', { status: 503 }))
    .mockResolvedValueOnce(Response.json({ job_id: 'j1', state: 'pending' }));
  vi.stubGlobal('fetch', fetch);
  const memoryFailure = { job_id: 'j1', identity_mode: 'self' as const, retryable: true };
  render(<UserLine
    message={{ id: 'u', role: 'user', content: '我喜欢茶', memoryFailure }}
    thumbnailScope={{ sessionId: 's', conversationId: 'c', worldline: 'beta' }}
    replay={null} disabled={false} speaker="我" extras={undefined}
    onCopy={vi.fn()} onTruncateRequest={vi.fn()} onOpenMemory={vi.fn()}
  />);
  expect(screen.getByText('这句没记下来')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '再试' }));
  await screen.findByText('没能重试，请稍后再试。');
  fireEvent.click(screen.getByRole('button', { name: '再试' }));
  await waitFor(() => expect(screen.queryByText('这句没记下来')).toBeNull());
  const [url, init] = fetch.mock.calls[1];
  expect(String(url)).toContain('/api/memory/jobs/j1/retry?');
  expect(Object.fromEntries(new URL(String(url), 'http://localhost').searchParams))
    .toEqual({ session_id: 's', identity_mode: 'self', worldline: 'beta' });
  expect(init.method).toBe('POST');
});
