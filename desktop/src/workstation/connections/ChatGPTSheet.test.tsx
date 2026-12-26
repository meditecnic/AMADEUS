import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ChatGPTAccount } from '../connectApi';
import { catalogEntry } from '../providerCatalog';
import { ChatGPTSheet } from './ChatGPTSheet';

const signedOut: ChatGPTAccount = { state: 'signed_out', email: null, known: false, problem: null };
const calls: string[] = [];

function open(answers: Record<string, ChatGPTAccount>) {
  calls.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const call = `${init?.method ?? 'GET'} ${String(input).replace('/api/providers/chatgpt/', '')}`;
    calls.push(init?.body ? `${call} ${String(init.body)}` : call);
    return new Response(JSON.stringify(answers[call]), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
  return render(
    <ChatGPTSheet
      anchor={{ current: null }}
      entry={catalogEntry('chatgpt')!}
      providers={[]} activeProviderId="deepseek" activeModelId="m" locked={false}
      checkFor={() => undefined} onCheck={async () => null} onUse={vi.fn()} onAdmit={async () => {}}
      onReload={async () => []} onConfigChanged={vi.fn()} onClose={vi.fn()}
    />,
  );
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('signing in with ChatGPT', () => {
  it.each<[ChatGPTAccount['problem'], RegExp]>([
    ['denied', /选了不同意/], ['plan_not_allowed', /没有允许使用套餐/], ['ended', /请重新登录/], ['not_revoked', /ChatGPT 没有确认/],
  ])('says what went wrong the last time: %s', async (problem, words) => {
    open({ 'GET account': { ...signedOut, problem } });
    expect(await screen.findByRole('alert')).toHaveTextContent(words);
  });

  it('goes back to the last account, or asks for another one', async () => {
    open({
      'GET account': { ...signedOut, email: 'one@example.invalid', known: true },
      'POST sign-in': { ...signedOut, state: 'waiting' },
    });
    fireEvent.click(await screen.findByRole('button', { name: '换一个账号' }));
    fireEvent.click(await screen.findByRole('button', { name: '重新打开网页' }));
    await waitFor(() => expect(calls.filter((call) => call === 'POST sign-in {"another":true}')).toHaveLength(2));
  });

  it('gives the sign-in up when it is closed while the browser is still at it', async () => {
    const { unmount } = open({
      'GET account': signedOut, 'POST sign-in': { ...signedOut, state: 'waiting' }, 'DELETE sign-in': signedOut,
    });
    await waitFor(() => expect(screen.getByRole('button', { name: '用 ChatGPT 登录' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '用 ChatGPT 登录' }));
    await screen.findByText(/在浏览器里登录并同意/);
    unmount();
    expect(calls.at(-1)).toBe('DELETE sign-in');
  });
});
