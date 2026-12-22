import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Workstation } from './Workstation';
import type { SetRuntimeResult } from '../hooks/useAmadeusWS';
import { chooseConnection, deckConnections } from '../test/modelDeck';

/* Failure modes guarded here (slice 3):
 * 1. A newly created connection whose first chat-check fails must stay out of the chat selector
 *    and must not replace the current selection.
 * 2. A passing check admits and selects it (admission is written to the backend).
 * 2b. A pass for a configuration that changed meanwhile (409) must not admit or select it.
 * 3. A model chosen mid-turn whose update fails after the turn must say so and keep the old model. */

const hoisted = vi.hoisted(() => ({
  reconnect: vi.fn(),
  useAmadeusWS: vi.fn(),
  settingsProps: { current: null as null | Record<string, unknown> },
  sidebarProps: { current: null as null | Record<string, unknown> },
}));

vi.mock('../hooks/useAmadeusWS', () => ({
  getOrCreateAmadeusSessionId: () => 'session-one',
  useAmadeusWS: (params: unknown) => hoisted.useAmadeusWS(params),
}));
vi.mock('../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: false }),
  audioPlayer: { init: vi.fn(), playBase64: vi.fn(), stopAll: vi.fn() },
}));
vi.mock('../services/AudioService', () => ({
  audioService: {
    setEnableBGM: vi.fn(), setBGMVolume: vi.fn(), setEnableSFX: vi.fn(), setSFXVolume: vi.fn(),
    playBGMForWorldline: vi.fn(), stopBGM: vi.fn(), playSFX: vi.fn(),
  },
}));
vi.mock('./SettingsModal', async (importOriginal) => ({
  ...await importOriginal<typeof import('./SettingsModal')>(),
  SettingsModal: (props: Record<string, unknown>) => { hoisted.settingsProps.current = props; return null; },
}));
vi.mock('./HistorySidebar', () => ({
  HistorySidebar: (props: Record<string, unknown>) => { hoisted.sidebarProps.current = props; return null; },
}));
vi.mock('./TtsDebugPanel', () => ({ TtsDebugPanel: () => null }));
vi.mock('./AvatarViewer', () => ({ default: () => null }));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({ BilingualMessage: () => null }));
vi.mock('./ForgetConversationModal', () => ({ ForgetConversationModal: () => null }));
vi.mock('../memory-space/MemorySpace', () => ({ MemorySpace: () => null }));
vi.mock('../workstation/SideGrip', async (importOriginal) => ({
  ...await importOriginal<typeof import('../workstation/SideGrip')>(),
  SideGrip: () => null,
}));
vi.mock('../workstation/Atmosphere', () => ({ Atmosphere: () => null }));
vi.mock('../workstation/Nixie', async (importOriginal) => ({
  ...await importOriginal<typeof import('../workstation/Nixie')>(),
  // Keep the reading and its accessible name; skip the decorative tubes and their tuning RAF.
  Nixie: ({ value, label, ariaLabel }: { value: string; label?: string; ariaLabel?: string }) => (
    <div role="img" aria-label={ariaLabel ?? `World line divergence ${label ?? value}%`} />
  ),
  useTunedValue: (value: string) => ({
    text: value, locked: Array(8).fill(true), volt: Array(8).fill(1), run: 0, tuning: false,
  }),
}));
vi.mock('../workstation/Tip', async (importOriginal) => ({
  ...await importOriginal<typeof import('../workstation/Tip')>(),
  TipProvider: ({ children }: { children: unknown }) => children,
  Tip: ({ children }: { children: unknown }) => children,
}));
// jsdom has no layout engine; skip framer-motion layout projection & decorative keystroke springs in integration tests.
vi.mock('motion/react', () => import('../test/lightMotion'));

const capability = (id: string) => ({
  id, display_name: id, lifecycle: 'stable' as const, callable: true, source: 'manifest' as const, thinking_control: null,
});
const provider = (id: string, name: string, model: string, extra: Record<string, unknown> = {}) => ({
  id, display_name: name, default_model: model, default_model_capability: capability(model),
  catalog_version: 1, configured: true, credential_required: false, model_discovery: true, enabled: true, ...extra,
});

let providers: ReturnType<typeof provider>[];
let chatCheck: () => Response;
let runtimeResponse: () => SetRuntimeResult;
const runtimeFailure = { ok: false, requestId: 'test-runtime', code: 'runtime_update_failed' } as const;
const runtimeApplied = (providerId: string, model: string): SetRuntimeResult => ({
  ok: true, requestId: 'test-runtime', providerId, model, reasoningEffort: null, effective: 'immediate',
});
const json = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body } as Response);

function wsState(overrides: Record<string, unknown> = {}) {
  return {
    status: 'READY', messages: [], isThinking: false, isSynthesizing: false, emotion: 'neutral',
    sendChat: vi.fn(), stopVoice: vi.fn(), cancelTurn: vi.fn(), sendDebugTts: vi.fn(), updateConfig: vi.fn(),
    setRuntime: vi.fn(async () => runtimeResponse()),
    reconnect: hoisted.reconnect, switchConversation: vi.fn(() => true), switchWorldline: vi.fn(() => true),
    wsRef: { current: null }, ...overrides,
  };
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('amadeus_pc_model', 'deepseek-v4-flash');
  hoisted.reconnect.mockClear();
  hoisted.settingsProps.current = null;
  hoisted.useAmadeusWS.mockReset();
  hoisted.useAmadeusWS.mockImplementation(() => wsState());
  providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true })];
  chatCheck = () => json(200, { ok: true, provider_id: 'custom:new', model_id: 'm1' });
  runtimeResponse = () => runtimeFailure;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === '/api/providers') return json(200, providers);
    if (url === '/api/providers/custom-profiles' && init?.method === 'POST') {
      providers = [...providers, provider('custom:new', 'New One', 'm1', {
        source: 'user_config', selector_admission: 'pending', configuration_version: 'v1',
      })];
      return json(200, { provider_id: 'custom:new', default_model: 'm1', enabled: true, selector_admission: 'pending', configuration_version: 'v1' });
    }
    if (decodeURIComponent(url) === '/api/providers/custom-profiles/custom:new' && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body)) as { selector_admission: string; expected_configuration_version: string };
      const row = providers.find((p) => p.id === 'custom:new')!;
      if (body.expected_configuration_version !== (row as { configuration_version?: string }).configuration_version) {
        return json(409, { detail: { code: 'configuration_changed' } });
      }
      providers = providers.map((p) => (p.id === 'custom:new' ? { ...p, selector_admission: body.selector_admission } : p));
      return json(200, { provider_id: 'custom:new', selector_admission: body.selector_admission });
    }
    if (url.endsWith('/chat-check')) return chatCheck();
    if (url.startsWith('/api/providers/deepseek/models')) {
      return json(200, { catalog: [capability('deepseek-v4-flash'), capability('deepseek-v4-pro')] });
    }
    if (decodeURIComponent(url).startsWith('/api/providers/custom:new/models')) return json(200, { catalog: [capability('m1')] });
    if (url.startsWith('/api/providers/local/models')) return json(200, { catalog: [capability('l1')] });
    if (url.startsWith('/api/conversations?')) {
      return json(200, [{
        id: 'conversation-one', title: 'One', title_source: 'auto', is_default: false, is_pinned: false,
        provider_id: 'deepseek', model_id: 'deepseek-v4-flash', last_active_at: '2026-09-28T00:00:00Z',
      }]);
    }
    if (url.startsWith('/api/conversations/conversation-one/messages')) return json(200, []);
    if (url === '/api/search/settings') return json(200, { provider: 'tavily', configured: false });
    throw new Error(`unexpected fetch: ${url}`);
  }));
});

afterEach(() => cleanup());

async function createConnection() {
  // The system page's sections are built when it first opens.
  if (!hoisted.settingsProps.current) fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
  await waitFor(() => expect(hoisted.settingsProps.current?.onCreateCustomProfile).toBeTypeOf('function'));
  const create = hoisted.settingsProps.current!.onCreateCustomProfile as (input: unknown) => Promise<void>;
  await act(async () => {
    await create({ display_name: 'New One', base_url: 'http://127.0.0.1:9/v1', default_model: 'm1' });
  });
}

/** The connections on the model deck's rail that are in use or can be switched to, the one in use first (by name). */
function providerOptions() {
  fireEvent.click(screen.getByRole('button', { name: '模型' }));
  const tiles = deckConnections();
  const current = tiles.filter((tile) => tile.note === '正在使用').map((tile) => tile.name);
  const others = tiles.filter((tile) => !tile.note).map((tile) => tile.name);
  fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });
  return [...current, ...others];
}

/** The connection in use, as the model deck's rail says. */
function activeProviderLabel() {
  fireEvent.click(screen.getByRole('button', { name: '模型' }));
  const current = deckConnections().find((tile) => tile.note === '正在使用')?.name ?? '';
  fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });
  return current;
}

describe('Workstation stopped reconnection', () => {
  it.each([
    ['unauthorized', '本地服务认证失败，已停止自动重连。', 'steins_gate', true],
    ['unauthorized', '本地服务认证失败，已停止自动重连。', 'beta', false],
    ['forbidden', '后端拒绝了连接，已停止自动重连。', 'steins_gate', true],
    ['replaced', '连接已被另一个窗口接管，已停止自动重连。', 'beta', true],
    ['forbidden', '后端拒绝了连接，已停止自动重连。', 'steins_gate', false],
    ['replaced', '连接已被另一个窗口接管，已停止自动重连。', 'beta', false],
  ] as const)('shows %s in empty and populated conversations: %s (%s, configured=%s)', async (reason, message, worldline, configured) => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured })];
    let state = wsState({ status: 'CLOSED', sessionState: 'unknown', reconnectStopReason: reason });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const view = render(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByRole('button', { name: '重新连接' })).toBeInTheDocument();
    if (!configured) await screen.findByRole('button', { name: '填写密钥' });
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.getByText('未连接 · 已停止重连')).toBeInTheDocument();
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    const before = hoisted.reconnect.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    expect(hoisted.reconnect).toHaveBeenCalledTimes(before + 1);

    state = wsState({
      status: 'CLOSED', sessionState: 'unknown', reconnectStopReason: reason,
      messages: [{ id: 'user-one', role: 'user', content: '已发送的消息' }],
    });
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('已发送的消息')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-link-state')).toHaveTextContent(message);
    expect(screen.queryByText(/系统将尝试重新连接|自动重连没有成功|正在自动重连/)).toBeNull();
    expect(screen.getByRole('button', { name: '重新连接' })).toBeInTheDocument();
  });

  it('keeps n/5 visible after transport open while session.ready is pending', async () => {
    hoisted.useAmadeusWS.mockImplementation(() => wsState({
      status: 'READY', sessionState: 'unknown', retry: { attempt: 3, max: 5, exhausted: false },
    }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByText('重连中… 3/5')).toBeInTheDocument();
    expect(screen.getByText('连接中断，正在自动重连（3/5）。')).toBeInTheDocument();
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    expect(screen.queryByText('ONLINE')).toBeNull();
  });

  it('stops showing automatic reconnection when the open session is rejected', async () => {
    let state = wsState({
      status: 'CLOSED', sessionState: 'unknown', retry: { attempt: 1, max: 5, exhausted: false },
      messages: [{ id: 'user-one', role: 'user', content: '已发送的消息' }],
    });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByText('连接中断，正在自动重连（1/5）。')).toBeInTheDocument();
    state = { ...state, status: 'READY' };
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('重连中… 1/5')).toBeInTheDocument();

    state = wsState({
      status: 'ERROR', sessionState: 'rejected', retry: null,
      messages: [{ id: 'user-one', role: 'user', content: '已发送的消息' }],
    });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('未连接 · 会话被拒绝')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: /正在自动重连/ })).toBeNull();
    // The notice leaves the slot with a short fade.
    await waitFor(() => expect(view.container.querySelector('.ws2-link-state')).toBeNull());
    expect(screen.queryByText(/正在自动重连/)).toBeNull();
  });

  it('keeps the missing-key action available in stopped empty and populated conversations', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: false })];
    let state = wsState({ status: 'CLOSED', sessionState: 'unknown', reconnectStopReason: 'forbidden' });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByRole('button', { name: '填写密钥' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '重新连接' })).toBeEnabled();

    state = wsState({
      status: 'CLOSED', sessionState: 'unknown', reconnectStopReason: 'forbidden',
      messages: [{ id: 'user-one', role: 'user', content: '已发送的消息' }],
    });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('已发送的消息')).toBeInTheDocument();
    // The notice slot says the stopped link (it stands higher); the key stays one click away beside the model.
    expect(screen.getByRole('button', { name: '填写密钥（DeepSeek）' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '重新连接' })).toBeEnabled();
  });
});

describe('[427] one notice slot over the composer', () => {
  it('says only the highest notice: the link, then the missing key, then a too-long message', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: false })];
    const messages = [{ id: 'user-one', role: 'user', content: '已发送的消息' }];
    let state = wsState({ status: 'CLOSED', sessionState: 'unknown', retry: { attempt: 2, max: 5, exhausted: false }, messages });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await screen.findByRole('button', { name: '填写密钥（DeepSeek）' });
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '字'.repeat(8001) } });
    const slots = () => view.container.querySelectorAll('.ws2-notice-slot:not(.leaving)');
    // Three candidates at once (reconnecting, no key, too long): one line, the link.
    expect(slots()).toHaveLength(1);
    expect(slots()[0]).toHaveAttribute('data-notice', 'link');
    expect(screen.getByText('连接中断，正在自动重连（2/5）。')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();

    // The link is back: the missing key stands highest; the key also stays beside the model.
    state = wsState({ status: 'CLOSED', sessionState: 'unknown', retry: null, messages });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(slots()).toHaveLength(1);
    expect(slots()[0]).toHaveAttribute('data-notice', 'key-missing');
    expect(screen.getByText('「DeepSeek」还没有密钥，她现在听不到你。')).toBeInTheDocument();

    // With a key the too-long message is said.
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: true })];
    state = wsState({ status: 'READY', sessionState: 'ready', retry: null, messages });
    view.unmount();
    const next = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.queryByRole('button', { name: /^填写密钥/ })).toBeNull());
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '字'.repeat(8001) } });
    expect(next.container.querySelectorAll('.ws2-notice-slot:not(.leaving)')).toHaveLength(1);
    expect(screen.getByRole('alert')).toHaveTextContent('消息太长了，请分几次发（上限 8000 字）。');
  });
});

describe('[427] rework: a missing key lands on its own connection, found by provider ID', () => {
  /** A connection without its key on the deck's rail, by name (the nth, when two share one), then its way forward. */
  async function chooseNeedsKey(name: string, nth = 0) {
    fireEvent.click(await screen.findByRole('button', { name: '模型' }));
    const needsKey = deckConnections().filter((tile) => tile.name === name && tile.note === '缺密钥');
    fireEvent.click(needsKey[nth].tile);
    fireEvent.click(screen.getByRole('button', { name: '填写密钥' }));
  }

  it('a built-in service without its key, not in use, opens its connect window at the key field', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true }),
      provider('openai', 'OpenAI', 'gpt-5.5', { credential_required: true, configured: false }),
    ];
    const setRuntime = vi.fn(async () => runtimeResponse());
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ setRuntime }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    await chooseNeedsKey('OpenAI');
    // OpenAI is listed under 添加, not 已接入: its entry opens the connect window, focus on the key.
    const sheet = await screen.findByRole('dialog', { name: '接入 OpenAI' });
    await waitFor(() => expect(document.activeElement).toBe(within(sheet).getByLabelText('API 密钥')));
    expect(setRuntime).not.toHaveBeenCalled();
  });

  function twoRelaysWithOneName() {
    const relay = (id: string, host: string) => provider(id, 'Relay', 'm1', {
      source: 'user_config', base_url: `https://${host}/v1`, credential_required: true, configured: false,
    });
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true }),
      relay('custom:a', 'a.example.com'),
      relay('custom:b', 'b.example.com'),
    ];
  }
  const row = (id: string) => document.querySelector<HTMLElement>(`.ws2-cx-row[data-provider-id="${id}"]`);

  it('two custom connections with one name: the second one unfolds, not the first', async () => {
    twoRelaysWithOneName();
    const setRuntime = vi.fn(async () => runtimeResponse());
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ setRuntime }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    await chooseNeedsKey('Relay', 1);
    await waitFor(() => expect(row('custom:b')?.querySelector('.main')).toHaveAttribute('aria-expanded', 'true'));
    expect(row('custom:a')?.querySelector('.main')).toHaveAttribute('aria-expanded', 'false');
    await waitFor(() => expect(document.activeElement).toBe(within(row('custom:b')!).getByRole('button', { name: '填写' })));
    expect(setRuntime).not.toHaveBeenCalled();
  });

  it('moves focus to 填写 only after the unfolding is committed, as a browser needs', async () => {
    // A browser will not focus inside an inert subtree (a folded detail is inert); jsdom would. Refuse it here too,
    // so focusing before React has committed the unfolding leaves the focus where it was, as it does in Chromium.
    const focus = HTMLElement.prototype.focus;
    const refuseInert = vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (this: HTMLElement, options?: FocusOptions) {
      if (!this.closest('[inert]')) focus.call(this, options);
    });
    try {
      twoRelaysWithOneName();
      render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
      await chooseNeedsKey('Relay', 1);
      await waitFor(() => expect(row('custom:b')?.querySelector('.main')).toHaveAttribute('aria-expanded', 'true'));
      // One attempt only: the focus lands on the committed, no longer inert detail, or not at all.
      expect(row('custom:b')?.querySelector('.ws2-fold')).not.toHaveAttribute('inert');
      await waitFor(() => expect(document.activeElement).toBe(within(row('custom:b')!).getByRole('button', { name: '填写' })));
      expect(row('custom:a')?.querySelector('.ws2-fold')).toHaveAttribute('inert');
    } finally {
      refuseInert.mockRestore();
    }
  });
});

describe('Workstation missing-key reconnection', () => {
  it.each([
    ['steins_gate', false],
    ['steins_gate', true],
    ['beta', false],
    ['beta', true],
  ] as const)('prioritizes link state and restores setup after recovery (%s, populated=%s)', async (worldline, populated) => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: false })];
    const messages = populated ? [{ id: 'user-one', role: 'user', content: '已发送的消息' }] : [];
    let state = wsState({
      status: 'CLOSED', sessionState: 'unknown', retry: { attempt: 2, max: 5, exhausted: false }, messages,
    });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const view = render(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await screen.findByRole('button', { name: '填写密钥（DeepSeek）' });
    expect(screen.getByText('重连中… 2/5')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'CLOSED');
    expect(screen.getByText('连接中断，正在自动重连（2/5）。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重新连接' })).toBeNull();
    expect(screen.queryByText('未连接 · 待配置')).toBeNull();
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    if (!populated) expect(screen.getByRole('heading', { name: '正在接通' })).toBeInTheDocument();

    // A transport open without a server session is still the same retry.
    state = { ...state, status: 'READY' };
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('重连中… 2/5')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'READY');
    expect(screen.getByText('连接中断，正在自动重连（2/5）。')).toBeInTheDocument();

    state = wsState({ status: 'ERROR', sessionState: 'unknown', retry: { attempt: 5, max: 5, exhausted: true }, messages });
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('未连接 · 重连失败')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'ERROR');
    expect(screen.getByText(populated ? '自动重连没有成功。' : '自动重连 5 次都没有接通。请确认后端服务已启动，再重新连接。')).toBeInTheDocument();
    if (!populated) expect(screen.getByRole('heading', { name: '暂时无法接通' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    expect(hoisted.reconnect).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '填写密钥（DeepSeek）' })).toBeEnabled();

    state = wsState({ status: 'CONNECTING', sessionState: 'unknown', retry: null, messages });
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('连接中…')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'CONNECTING');
    expect(screen.queryByRole('button', { name: '重新连接' })).toBeNull();

    state = wsState({ status: 'CLOSED', sessionState: 'unknown', retry: null, messages });
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('未连接 · 待配置')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'SETUP');
    if (!populated) expect(screen.getByRole('heading', { name: '尚未接通' })).toBeInTheDocument();

    state = wsState({
      status: 'ERROR', sessionState: 'rejected', retry: null, messages: [
        ...messages, { id: 'auth-error', role: 'assistant', content: 'SYSTEM ERROR: 未认证。请打开设置并配置您的 API Key。', systemError: true },
      ],
    });
    view.rerender(<Workstation worldline={worldline} onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('未连接 · 待配置')).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'SETUP');
    expect(screen.queryByText(/正在自动重连|自动重连没有成功|自动重连 5 次/)).toBeNull();
    expect(view.container.querySelector('.ws2-link-state')).toBeNull();
    expect(screen.queryByRole('button', { name: '重新连接' })).toBeNull();
    expect(screen.queryByText(/请打开设置/)).toBeNull();
    if (!populated) expect(screen.getByRole('heading', { name: '尚未接通' })).toBeInTheDocument();
  });
});

describe('Workstation connection admission and next-turn model', () => {
  it('keeps a new connection out of the selector when its first chat-check fails', async () => {
    chatCheck = () => json(502, { detail: { code: 'provider_unavailable' } });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash'));
    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    const reconnectsBefore = hoisted.reconnect.mock.calls.length;

    await createConnection();

    expect(localStorage.getItem('amadeus_pc_provider')).not.toBe('custom:new');
    expect(hoisted.reconnect.mock.calls.length).toBe(reconnectsBefore);
    // Still the one connection, and its model: no rail to switch from on the model deck.
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(deckConnections()).toEqual([]);
    fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });
    expect(providerOptions().some((name) => name.includes('New One'))).toBe(false);
    expect(providers.find((p) => p.id === 'custom:new')).toMatchObject({ selector_admission: 'pending' });
  });

  it('does not admit a connection whose configuration changed while its check ran', async () => {
    chatCheck = () => {
      // The user saved a new address mid-check; the backend version moved on.
      providers = providers.map((p) => (p.id === 'custom:new' ? { ...p, configuration_version: 'v2' } : p));
      return json(200, { ok: true, provider_id: 'custom:new', model_id: 'm1' });
    };
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash'));

    await createConnection();

    expect(localStorage.getItem('amadeus_pc_provider')).not.toBe('custom:new');
    expect(providers.find((p) => p.id === 'custom:new')).toMatchObject({ selector_admission: 'pending' });
    expect(providerOptions().some((name) => name.includes('New One'))).toBe(false);
  });

  it('admits and selects a new connection once its chat-check passes', async () => {
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash'));

    await createConnection();

    await waitFor(() => expect(localStorage.getItem('amadeus_pc_provider')).toBe('custom:new'));
    expect(hoisted.reconnect).toHaveBeenCalled();
    expect(providers.find((p) => p.id === 'custom:new')).toMatchObject({ selector_admission: 'admitted' });
    expect(providerOptions().some((name) => name.includes('New One'))).toBe(true);
  });

  it('remembers the provider together with the model when a conversation switches connection', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash'),
      provider('local', 'Local', 'l1'),
    ];
    runtimeResponse = () => runtimeApplied('local', 'l1');
    let params: { onTurnStarted?: (id: string) => void } = {};
    hoisted.useAmadeusWS.mockImplementation((p: typeof params) => { params = p; return wsState(); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    await act(async () => { params.onTurnStarted?.('conversation-one'); });

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'l1');

    // A restart starts from these two keys; a mismatched pair is rejected by the backend.
    await waitFor(() => expect(localStorage.getItem('amadeus_pc_model')).toBe('l1'));
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('local');
  });

  it('remembers the provider together with the model when opening a conversation', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash'),
      provider('local', 'Local', 'l1'),
    ];
    localStorage.setItem('amadeus_pc_provider', 'local');
    localStorage.setItem('amadeus_pc_model', 'l1');
    let params: {
      pendingConversation?: { requestEpoch: number };
      onConversationSwitched?: (event: { conversationId: string; worldline: 'steins_gate'; requestEpoch: number }) => void;
    } = {};
    hoisted.useAmadeusWS.mockImplementation((p: typeof params) => { params = p; return wsState(); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect((hoisted.sidebarProps.current?.conversations as unknown[] | undefined)?.length).toBe(1));

    const sidebar = hoisted.sidebarProps.current!;
    await act(async () => {
      (sidebar.onSelect as (row: unknown) => void)((sidebar.conversations as unknown[])[0]);
    });
    await act(async () => { params.onConversationSwitched?.({
      conversationId: 'conversation-one', worldline: 'steins_gate',
      requestEpoch: params.pendingConversation!.requestEpoch,
    }); });

    // The next draft (new conversation, other worldline, restart) starts from these two keys.
    expect(localStorage.getItem('amadeus_pc_model')).toBe('deepseek-v4-flash');
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('deepseek');
  });

  it('keeps a connection switch when an older conversation list arrives after it', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash'),
      provider('local', 'Local', 'l1'),
    ];
    const row = (providerId: string, modelId: string) => ({
      id: 'conversation-one', title: 'One', title_source: 'auto', is_default: false, is_pinned: false, is_selected: true,
      provider_id: providerId, model_id: modelId, last_active_at: '2026-09-28T00:00:00Z',
    });
    const baseFetch = globalThis.fetch;
    let releaseList: (() => void) | null = null;
    let holdList = false;
    let applied = false;
    runtimeResponse = () => {
      applied = true;
      return runtimeApplied('local', 'l1');
    };
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (holdList && url.startsWith('/api/conversations?')) {
        holdList = false;
        return new Promise<Response>((resolve) => { releaseList = () => resolve(json(200, [row('deepseek', 'deepseek-v4-flash')])); });
      }
      // Lists requested after the write see the stored change, as the backend would.
      if (applied && url.startsWith('/api/conversations?')) return Promise.resolve(json(200, [row('local', 'l1')]));
      return baseFetch(input, init);
    }));
    let params: { onTurnStarted?: (id: string) => void; onTurnCompleted?: () => void } = {};
    hoisted.useAmadeusWS.mockImplementation((p: typeof params) => { params = p; return wsState(); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    const listCalls = () => vi.mocked(globalThis.fetch).mock.calls.filter(([url]) => String(url).startsWith('/api/conversations?')).length;
    const listsBeforeTurn = listCalls();
    await act(async () => { params.onTurnStarted?.('conversation-one'); });
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash'));
    // Wait until the delayed refresh scheduled by turn start has been issued, so it cannot take the held request below.
    await waitFor(() => expect(listCalls()).toBeGreaterThan(listsBeforeTurn));

    // The end of the turn starts a list refresh that is still in flight when the user switches.
    holdList = true;
    await act(async () => { params.onTurnCompleted?.(); });
    await waitFor(() => expect(releaseList).not.toBeNull());
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'l1');
    await waitFor(() => expect(localStorage.getItem('amadeus_pc_provider')).toBe('local'));

    await act(async () => { releaseList?.(); });
    expect(activeProviderLabel()).toContain('Local');
  });

  it('does not refetch /api/providers or /models after a same-provider model switch', async () => {
    let applied = false;
    let providersRefetched = 0;
    runtimeResponse = () => {
      applied = true;
      return runtimeApplied('deepseek', 'deepseek-v4-pro');
    };
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/providers' && applied) providersRefetched += 1;
      return baseFetch(input, init);
    }));
    let params: { onConversationSwitched?: (payload: { conversationId: string }) => void } = {};
    hoisted.useAmadeusWS.mockImplementation((p: typeof params) => { params = p; return wsState(); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(hoisted.sidebarProps.current?.conversations).toEqual(
      expect.arrayContaining([expect.objectContaining({ id: 'conversation-one' })]),
    ));
    await act(async () => { params.onConversationSwitched?.({ conversationId: 'conversation-one' }); });
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(await screen.findByRole('option', { name: 'deepseek-v4-pro' }));

    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-pro'));
    expect(providersRefetched).toBe(0);
    expect(screen.queryByText(/没能切换到/)).toBeNull();
  });

  it('reports a failed mid-turn model update via session.set_runtime and keeps the old model', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash')];
    const setRuntime = vi.fn().mockResolvedValue({
      ok: false,
      requestId: 'runtime-1',
      code: 'runtime_update_failed',
    });
    let params: { onTurnStarted?: (id: string) => void } = {};
    hoisted.useAmadeusWS.mockImplementation((p: typeof params) => {
      params = p;
      return wsState({
        isThinking: true,
        setRuntime,
        wsRef: { current: { readyState: WebSocket.OPEN } },
      });
    });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    // The running turn materialises the conversation.
    await act(async () => { params.onTurnStarted?.('conversation-one'); });

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(await screen.findByRole('option', { name: 'deepseek-v4-pro' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: 'deepseek-v4-pro' }));

    expect(await screen.findByText('没能切换到 deepseek-v4-pro，这段对话仍在使用 deepseek-v4-flash。请稍后再试。')).toBeInTheDocument();
    expect(setRuntime).toHaveBeenCalledWith({
      worldline: 'steins_gate',
      conversationId: 'conversation-one',
      providerId: 'deepseek',
      model: 'deepseek-v4-pro',
      reasoningEffort: null,
    });
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash');
  });
});

describe('PR #16 follow-ups (dispatch 61)', () => {
  const row = (id: string) => ({
    id, title: id, title_source: 'auto', is_default: false, is_pinned: false, is_selected: true,
    provider_id: 'deepseek', model_id: 'deepseek-v4-flash', last_active_at: '2026-09-28T00:00:00Z',
  });
  type Params = { onTurnStarted?: (id: string) => void };

  async function openConversationOne(extra: Record<string, unknown> = {}) {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash'), provider('local', 'Local', 'l1')];
    let params: Params = {};
    hoisted.useAmadeusWS.mockImplementation((p: Params) => { params = p; return wsState(extra); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    // The running turn materialises the conversation as the active one.
    await act(async () => { params.onTurnStarted?.('conversation-one'); });
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-flash'));
  }
  const chooseProvider = async (name: string) => {
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(new RegExp(name), 'l1');
  };

  it('3b: a failed connection change says so in the apply-error slot, with display names, and can be dismissed', async () => {
    await openConversationOne();
    runtimeResponse = () => runtimeFailure;
    await chooseProvider('Local');
    const note = await screen.findByText('没能切换到 Local，这段对话仍在使用 DeepSeek。请稍后再试。');
    expect(note.closest('.ws2-apply-error')).toHaveAttribute('role', 'alert');
    expect(hoisted.reconnect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(screen.queryByRole('alert')).toBeNull();
    await waitFor(() => expect(screen.queryByText(/没能切换到/)).toBeNull());
  });

  it('3b: model and connection failures share one slot; the later one replaces the earlier', async () => {
    await openConversationOne();
    runtimeResponse = () => runtimeFailure;
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(await screen.findByRole('option', { name: 'deepseek-v4-pro' }));
    await screen.findByText('没能切换到 deepseek-v4-pro，这段对话仍在使用 deepseek-v4-flash。请稍后再试。');
    await chooseProvider('Local');
    await screen.findByText('没能切换到 Local，这段对话仍在使用 DeepSeek。请稍后再试。');
    // The later failure replaced the earlier one instead of stacking a second notice.
    expect(document.querySelectorAll('.ws2-apply-error')).toHaveLength(1);
    expect(screen.queryByText(/deepseek-v4-pro，这段对话/)).toBeNull();
  });

  it('3b: falls back to the connection id when the target has no display name', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-v4-flash'), provider('local', '', 'l1')];
    let params: Params = {};
    hoisted.useAmadeusWS.mockImplementation((p: Params) => { params = p; return wsState(); });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    await act(async () => { params.onTurnStarted?.('conversation-one'); });
    runtimeResponse = () => runtimeFailure;
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/local/, 'l1');
    await screen.findByText('没能切换到 local，这段对话仍在使用 DeepSeek。请稍后再试。');
  });

  it.each(['connection', 'model'] as const)(
    '4: clears the rejected-entry notice once the %s change is confirmed', async kind => {
      const clear = vi.fn();
      await openConversationOne({ sessionState: 'rejected', clearConversationEntryErrors: clear });
      runtimeResponse = () => kind === 'connection' ? runtimeApplied('local', 'l1')
        : runtimeApplied('deepseek', 'deepseek-v4-pro');
      if (kind === 'connection') await chooseProvider('Local');
      else {
        fireEvent.click(screen.getByRole('button', { name: '模型' }));
        fireEvent.click(await screen.findByRole('option', { name: 'deepseek-v4-pro' }));
      }
      await waitFor(() => expect(clear).toHaveBeenCalledTimes(1));
      expect(hoisted.reconnect).not.toHaveBeenCalled();
    },
  );

  it('4: a failed change keeps the notice (nothing is cleared, nothing reconnects)', async () => {
    const clear = vi.fn();
    await openConversationOne({ clearConversationEntryErrors: clear });
    runtimeResponse = () => runtimeFailure;
    await chooseProvider('Local');
    await screen.findByText(/没能切换到 Local/);
    expect(clear).not.toHaveBeenCalled();
    expect(hoisted.reconnect).not.toHaveBeenCalled();
  });

  it('3a: only the newest history request reports; a replaced one stays silent even if it fails later', async () => {
    let releaseSlow!: () => void;
    const slowDone = new Promise<void>((resolve) => { releaseSlow = resolve; });
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith('/api/conversations/slow/messages')) { await slowDone; return json(500, {}); }
      if (url.startsWith('/api/conversations/fast/messages')) return json(404, {});
      return baseFetch(input, init);
    }));
    hoisted.useAmadeusWS.mockImplementation(() => wsState());
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect((hoisted.sidebarProps.current?.conversations as unknown[] | undefined)?.length).toBe(1));
    const onSelect = hoisted.sidebarProps.current!.onSelect as (conversation: unknown) => void;
    // Both clicks reach the workstation in one tick, so the second replaces the first before it answers.
    await act(async () => { onSelect(row('slow')); onSelect(row('fast')); });
    const failure = () => screen.getByTestId('conversation-open-error-toast').querySelector('[data-code]');
    expect(await screen.findByTestId('conversation-open-error-toast')).toHaveTextContent('这段对话已经不在了，可能已在别处删除。');
    expect(failure()).toHaveAttribute('data-code', 'HTTP 404');
    await act(async () => { releaseSlow(); });
    expect(failure()).toHaveAttribute('data-code', 'HTTP 404');
    expect(screen.getByTestId('conversation-open-error-toast')).not.toHaveTextContent('HTTP 500');
  });
});

describe('ConnectionsPanel inline credential rekey (Fix #5)', () => {
  it('routes built-in provider inline key replacement through POST /api/providers/connect and shows truthful copy', async () => {
    const connectBodies: unknown[] = [];
    let legacyCredCalls = 0;
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        connectBodies.push(JSON.parse(String(init.body)));
        return json(200, { provider_id: 'deepseek', configuration_version: 'v2', default_model: 'deepseek-v4-flash' });
      }
      if (url.endsWith('/credentials') && init?.method === 'POST') {
        legacyCredCalls += 1;
        return json(200, { configured: true });
      }
      return baseFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    expect(await screen.findByText('密钥仅存本机，只在请求对应服务商时发送。')).toBeInTheDocument();

    const rowToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (rowToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(rowToggle);
    fireEvent.click(screen.getByRole('button', { name: '更换' }));

    const keyInput = screen.getByLabelText('DeepSeek 的新密钥');
    fireEvent.change(keyInput, { target: { value: 'sk-new-deepseek' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(connectBodies).toHaveLength(1));
    expect(connectBodies[0]).toEqual({ provider_id: 'deepseek', api_key: 'sk-new-deepseek' });
    expect(legacyCredCalls).toBe(0);
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
  });

  it('routes custom user_config profile inline rekey through connect() and keeps input open on credential_rejected', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: true }),
      provider('custom:relay', 'Relay Custom', 'gpt-4o', {
        source: 'user_config',
        base_url: 'https://relay.example.com/v1',
        catalog_id: 'openai',
        credential_required: true,
        configured: true,
      }),
    ];
    const connectBodies: unknown[] = [];
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        connectBodies.push(JSON.parse(String(init.body)));
        return json(401, { detail: { code: 'credential_rejected', step: 'check', message: 'bad key' } });
      }
      return baseFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    const relayToggle = await screen.findByRole('button', { name: /Relay Custom/ });
    if (relayToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(relayToggle);
    fireEvent.click(screen.getAllByRole('button', { name: '更换' })[0]);

    const keyInput = screen.getByLabelText('Relay Custom 的新密钥');
    fireEvent.change(keyInput, { target: { value: 'sk-bad-custom' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(connectBodies).toHaveLength(1));
    expect(connectBodies[0]).toEqual({
      provider_id: 'custom:relay',
      api_key: 'sk-bad-custom',
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('密钥被拒绝了');
    expect(screen.getByLabelText('Relay Custom 的新密钥')).toHaveValue('sk-bad-custom');
  });

  it('rekeys the exact custom profile by provider_id when two profiles share base_url and null catalog_id', async () => {
    const idA = 'custom:11111111-1111-1111-1111-111111111111';
    const idB = 'custom:22222222-2222-2222-2222-222222222222';
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-v4-flash', { credential_required: true, configured: true }),
      provider(idA, 'Relay A', 'gpt-4o', {
        source: 'user_config',
        base_url: 'https://relay.example.com/v1',
        catalog_id: null,
        credential_required: true,
        configured: true,
      }),
      provider(idB, 'Relay B', 'gpt-4o', {
        source: 'user_config',
        base_url: 'https://relay.example.com/v1',
        catalog_id: null,
        credential_required: true,
        configured: true,
      }),
    ];
    const connectBodies: Array<Record<string, unknown>> = [];
    let callCount = 0;
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        callCount += 1;
        connectBodies.push(JSON.parse(String(init.body)));
        if (callCount === 1) {
          return json(200, { provider_id: idB, configuration_version: 'v2', default_model: 'gpt-4o' });
        }
        return json(401, { detail: { code: 'credential_rejected', step: 'check', message: 'bad key' } });
      }
      if (decodeURIComponent(url).startsWith(`/api/providers/${idA}/models`)
        || decodeURIComponent(url).startsWith(`/api/providers/${idB}/models`)) {
        return json(200, { catalog: [capability('gpt-4o')] });
      }
      return baseFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    const relayBToggle = await screen.findByRole('button', { name: /Relay B/ });
    if (relayBToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(relayBToggle);
    const relayBRow = relayBToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(relayBRow).getByRole('button', { name: '更换' }));

    fireEvent.change(screen.getByLabelText('Relay B 的新密钥'), { target: { value: 'sk-new-b' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(connectBodies).toHaveLength(1));
    expect(connectBodies[0]).toEqual({ provider_id: idB, api_key: 'sk-new-b' });
    expect('base_url' in connectBodies[0]).toBe(false);
    await waitFor(() => expect(screen.queryByLabelText('Relay B 的新密钥')).toBeNull());

    fireEvent.click(within(relayBRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('Relay B 的新密钥'), { target: { value: 'sk-bad-b' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(connectBodies).toHaveLength(2));
    expect(connectBodies[1]).toEqual({ provider_id: idB, api_key: 'sk-bad-b' });
    expect(await screen.findByRole('alert')).toHaveTextContent('密钥被拒绝了');
    expect(screen.getByLabelText('Relay B 的新密钥')).toHaveValue('sk-bad-b');
  });
});

describe('Workstation data relocation restart lock across panels (Fix #6)', () => {
  it('keeps restart banner and read-only lock across tab switches and closing back to chat without doomed remount fetches', async () => {
    let moveDone = false;
    const postMoveUrls: string[] = [];
    const baseFetch = globalThis.fetch;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (moveDone && (
        url === '/api/auth/state'
        || url === '/api/data/status'
        || url === '/api/data/location'
        || url === '/api/data/disk'
        || url.startsWith('/api/worldlines/summary')
        || url.startsWith('/api/conversations')
        || url.startsWith('/api/memory/chart')
        || url.startsWith('/api/data/usage')
        || url.startsWith('/api/data/asset-pack')
        || url.startsWith('/api/asset-pack')
        || (url.startsWith('/api/providers/') && url.endsWith('/models'))
        || url === '/health/dependencies'
      )) {
        postMoveUrls.push(url);
      }
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') return json(200, { status: 'ok', detail: null, backups: [] });
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          default_path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/disk' && method === 'GET') {
        return json(200, { categories: { conversations_memory: 1024 }, total_bytes: 1024 });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, { ok: true, errors: [], warnings: [], needed_bytes: 1024, free_bytes: 10_000_000 });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        moveDone = true;
        return json(200, { restart_required: true, path: '/mnt/amadeus-next' });
      }
      return baseFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());
    expect(screen.getByLabelText('输入消息')).not.toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));

    fireEvent.click(await screen.findByRole('button', { name: '更改位置' }));
    const targetInput = screen.getByLabelText('目标数据目录');
    fireEvent.change(targetInput, { target: { value: '/mnt/amadeus-next' } });
    fireEvent.click(screen.getByRole('button', { name: '检查目标目录' }));
    await screen.findByTestId('location-check-result');
    fireEvent.click(screen.getByRole('button', { name: '开始迁移并重启' }));

    await waitFor(() => expect(screen.getAllByTestId('location-restart-required')).toHaveLength(1));
    expect(within(screen.getByTestId('location-restart-required')).getByRole('button', { name: '立即重启' })).toBeInTheDocument();

    // Switch to 关于 tab: banner stays visible (1 instance), bundle button disabled with relocating note.
    fireEvent.click(within(nav).getByRole('button', { name: /关于/ }));
    expect(screen.getAllByTestId('location-restart-required')).toHaveLength(1);
    expect(screen.getByTestId('about-relocating-note')).toHaveTextContent('数据已迁移至新位置，重启后才能生成反馈包。');
    expect(screen.getByRole('button', { name: '生成反馈包' })).toBeDisabled();

    // Switch to 世界线, 用量, and 角色与对话 tabs: zero post-move fetches, read-only notes visible.
    fireEvent.click(within(nav).getByRole('button', { name: /世界线/ }));
    await Promise.resolve();
    await Promise.resolve();
    expect(postMoveUrls).toEqual([]);

    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    await Promise.resolve();
    await Promise.resolve();
    expect(postMoveUrls).toEqual([]);
    expect(screen.getByTestId('usage-relocating-note')).toHaveTextContent('数据已迁移至新位置，重启后才能查看用量。');
    expect(screen.getByRole('radio', { name: '本月' })).toBeDisabled();
    expect(screen.getByRole('radio', { name: '这个会话' })).toBeDisabled();
    expect(screen.getByRole('radio', { name: '全部' })).toBeDisabled();

    fireEvent.click(within(nav).getByRole('button', { name: /角色与对话/ }));
    await Promise.resolve();
    await Promise.resolve();
    expect(postMoveUrls).toEqual([]);
    expect(screen.getByTestId('pack-relocating-note')).toHaveTextContent('数据已迁移至新位置，重启后才能管理素材包。');
    expect(screen.getByText('待重启后读取')).toBeInTheDocument();

    // Switch back to 数据 tab: no doomed remount fetches, controls remain locked, still only 1 banner.
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    await Promise.resolve();
    await Promise.resolve();
    expect(postMoveUrls).toEqual([]);
    expect(screen.getAllByTestId('location-restart-required')).toHaveLength(1);
    const locationSec = screen.getByRole('region', { name: '数据位置' });
    expect(within(locationSec).getByText('/mnt/amadeus-next')).toBeInTheDocument();
    expect(screen.getByLabelText('目标数据目录')).toBeDisabled();
    expect(screen.getByText('数据已迁移，重启 AMADEUS 后可查看或修改。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '立即备份' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '导出' })).toBeDisabled();

    // Close menu back to chat: banner stays visible above composer and chat controls stay locked.
    fireEvent.click(screen.getByRole('button', { name: '回到对话' }));
    expect(screen.getByTestId('location-restart-required')).toBeInTheDocument();
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '模型' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'MEMORY' })).toBeDisabled();
  });

  it('rework 1 #2: clears already-loaded usage report, backups, and disk breakdown when relocating from 05 after visiting 06', async () => {
    let moveDone = false;
    const postMoveUrls: string[] = [];
    const baseFetch = globalThis.fetch;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (moveDone && (
        url === '/api/auth/state'
        || url === '/api/data/status'
        || url === '/api/data/location'
        || url === '/api/data/disk'
        || url.startsWith('/api/data/usage')
      )) {
        postMoveUrls.push(url);
      }
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') {
        return json(200, {
          status: 'ok',
          detail: null,
          backups: [
            {
              id: '20261129T040000000000Z-manual',
              time: '2026-11-29T04:00:00+00:00',
              reason: 'manual',
              size: 4_096,
              app_version: '0.1.1',
              can_restore: true,
            },
          ],
        });
      }
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          default_path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/disk' && method === 'GET') {
        return json(200, { categories: { conversations_memory: 2048 }, total_bytes: 2048 });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, { ok: true, errors: [], warnings: [], needed_bytes: 2048, free_bytes: 10_000_000 });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        moveDone = true;
        return json(200, { restart_required: true, path: '/mnt/amadeus-next' });
      }
      if (url.startsWith('/api/data/usage?')) {
        return json(200, {
          estimate: true,
          range: 'month',
          tz: -300,
          groups: [
            {
              provider_id: 'deepseek',
              model_id: 'pre-move-model',
              calls: 5,
              input_tokens: 500,
              output_tokens: 250,
              cached_tokens: 0,
              unreported_calls: 0,
              unestimated_calls: 0,
              pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
              estimated_cost: 3.88,
            },
          ],
          totals_by_currency: { CNY: 3.88 },
          unreported_calls: 0,
          unpriced_models: [],
        });
      }
      return baseFetch(input, init);
    }));

    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).not.toBeDisabled());

    fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });

    // 1. Load 06 用量 first so its report is populated and kept alive.
    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    expect(await screen.findByText('pre-move-model')).toBeInTheDocument();
    expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥3.88');

    // 2. Switch to 05 数据, verify source backups & disk are loaded, then relocate.
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    const backupsSec = screen.getByRole('region', { name: '备份' });
    const locationSec = await screen.findByRole('region', { name: '数据位置' });
    await waitFor(() => expect(within(backupsSec).getByRole('list', { name: '备份' })).toBeInTheDocument());
    expect(within(locationSec).getByRole('list', { name: '占用' })).toBeInTheDocument();

    fireEvent.click(within(locationSec).getByRole('button', { name: '更改位置' }));
    fireEvent.change(within(locationSec).getByLabelText('目标数据目录'), { target: { value: '/mnt/amadeus-next' } });
    fireEvent.click(within(locationSec).getByRole('button', { name: '检查目标目录' }));
    await within(locationSec).findByTestId('location-check-result');
    fireEvent.click(within(locationSec).getByRole('button', { name: '开始迁移并重启' }));

    await waitFor(() => expect(within(locationSec).getByText('/mnt/amadeus-next')).toBeInTheDocument());
    expect(within(backupsSec).queryByRole('list', { name: '备份' })).toBeNull();
    expect(within(backupsSec).getByText('数据已迁移，重启 AMADEUS 后可查看与操作备份。')).toBeInTheDocument();
    expect(within(locationSec).queryByRole('list', { name: '占用' })).toBeNull();
    expect(within(locationSec).getByText('重启 AMADEUS 后再统计新位置占用。')).toBeInTheDocument();

    // 3. Return to 06 用量: restart notice appears without the pre-relocation table or totals, and zero post-move fetches occur.
    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    await Promise.resolve();
    await Promise.resolve();
    expect(postMoveUrls).toEqual([]);
    expect(screen.getByTestId('usage-relocating-note')).toHaveTextContent('数据已迁移至新位置，重启后才能查看用量。');
    expect(screen.queryByText('pre-move-model')).toBeNull();
    expect(container.querySelector('.ws2-usage-table')).toBeNull();
    expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('—');
  });

  it('rework 1 #1: visiting 06 usage in conversation scope then shifting to β drops SG table and falls back to month without 422', async () => {
    const context = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: vi.fn() });
    const switchWorldline = vi.fn(() => true);
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ switchWorldline }));

    const usageRequests: string[] = [];
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith('/api/worldlines/summary')) {
        return json(200, { worldlines: [] });
      }
      if (url.startsWith('/api/conversations?worldline=beta')) {
        return json(200, []);
      }
      if (url.startsWith('/api/data/usage?')) {
        usageRequests.push(url);
        const parsed = new URL(url, 'http://localhost');
        const range = parsed.searchParams.get('range');
        const convId = parsed.searchParams.get('conversation_id');
        if (range === 'conversation' && !convId) {
          return json(422, { detail: { code: 'conversation_id_required' } });
        }
        if (range === 'conversation') {
          return json(200, {
            estimate: true,
            range: 'conversation',
            tz: -300,
            groups: [
              {
                provider_id: 'deepseek',
                model_id: 'sg-conv-model',
                calls: 4,
                input_tokens: 400,
                output_tokens: 200,
                cached_tokens: 0,
                unreported_calls: 0,
                unestimated_calls: 0,
                pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
                estimated_cost: 6.66,
              },
            ],
            totals_by_currency: { CNY: 6.66 },
            unreported_calls: 0,
            unpriced_models: [],
          });
        }
        return json(200, {
          estimate: true,
          range: 'month',
          tz: -300,
          groups: [
            {
              provider_id: 'deepseek',
              model_id: 'all-month-model',
              calls: 1,
              input_tokens: 100,
              output_tokens: 50,
              cached_tokens: 0,
              unreported_calls: 0,
              unestimated_calls: 0,
              pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
              estimated_cost: 0.55,
            },
          ],
          totals_by_currency: { CNY: 0.55 },
          unreported_calls: 0,
          unpriced_models: [],
        });
      }
      return baseFetch(input, init);
    }));

    try {
      const onWorldlineChange = vi.fn();
      const { container, rerender } = render(
        <Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
      );

      // Activate the SG conversation so activeConversationId is set.
      await waitFor(() => expect(hoisted.useAmadeusWS.mock.lastCall).toBeTruthy());
      const wsParams = hoisted.useAmadeusWS.mock.lastCall![0] as {
        onConversationSwitched: (payload: { conversationId: string; worldline: string }) => void;
        onWorldlineSwitched: (payload: { worldline: string; requestId: string }) => void;
      };
      await act(async () => {
        wsParams.onConversationSwitched({ conversationId: 'conversation-one', worldline: 'steins_gate' });
      });

      // Open 06 用量 and switch scope to "这个会话".
      fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
      const nav = screen.getByRole('navigation', { name: '系统菜单' });
      fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
      await waitFor(() => expect(screen.getByText('all-month-model')).toBeInTheDocument());
      await waitFor(() => expect(screen.getByRole('radio', { name: '这个会话' })).toBeEnabled());

      fireEvent.click(screen.getByRole('radio', { name: '这个会话' }));
      expect(await screen.findByText('sg-conv-model')).toBeInTheDocument();

      // Switch to 01 世界线 and shift to β.
      fireEvent.click(within(nav).getByRole('button', { name: /世界线/ }));
      fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
      expect(switchWorldline).toHaveBeenCalledTimes(1);
      const [, requestId] = switchWorldline.mock.calls[0] as unknown as [string, string];
      const latestWsParams = hoisted.useAmadeusWS.mock.lastCall![0] as {
        onWorldlineSwitched: (payload: { worldline: string; requestId: string }) => void;
      };
      await act(async () => {
        latestWsParams.onWorldlineSwitched({ worldline: 'beta', requestId });
      });
      await waitFor(() => expect(onWorldlineChange).toHaveBeenCalledWith('beta'));
      rerender(<Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);

      // Reopen 06 用量 on β after WorldlineShift's onCovered closes the menu:
      // SG conversation table must be gone, range must fall back to 本月, and zero 422 requests were sent.
      await waitFor(
        () => expect(container.querySelector('.ws2-sysmenu')).toHaveAttribute('aria-hidden', 'true'),
        { timeout: 3000 },
      );
      fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
      const reopenedNav = await screen.findByRole('navigation', { name: '系统菜单' });
      expect(container.querySelector('.ws2-sysmenu')).toHaveClass('open');
      fireEvent.click(within(reopenedNav).getByRole('button', { name: /用量/ }));
      await waitFor(() => expect(screen.getByText('all-month-model')).toBeInTheDocument());
      expect(screen.queryByText('sg-conv-model')).toBeNull();
      expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥0.55');
      expect(screen.getByRole('radio', { name: '本月' })).toHaveAttribute('aria-checked', 'true');
      const convRadio = screen.getByRole('radio', { name: '这个会话' });
      expect(convRadio).toBeDisabled();
      expect(convRadio).toHaveAttribute('aria-checked', 'false');

      const badConvRequests = usageRequests.filter((u) => {
        const parsed = new URL(u, 'http://localhost');
        return parsed.searchParams.get('range') === 'conversation' && !parsed.searchParams.get('conversation_id');
      });
      expect(badConvRequests).toEqual([]);
    } finally {
      context.mockRestore();
      Reflect.deleteProperty(HTMLElement.prototype, 'animate');
    }
  }, 15_000);
});

describe('Workstation embedded settings', () => {
  it('applies an embedded patch over live connection, search and reasoning state without sending temperature', async () => {
    providers = [provider('custom:new', 'New One', 'm1', {
      source: 'user_config', base_url: 'http://127.0.0.1:2222/v1', base_url_configurable: true,
    })];
    localStorage.setItem('amadeus_pc_provider', 'custom:new');
    localStorage.setItem('amadeus_pc_model', 'm1');
    const updateConfig = vi.fn();
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ updateConfig }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(hoisted.useAmadeusWS.mock.lastCall?.[0]).not.toHaveProperty('temperature');
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    await waitFor(() => expect(hoisted.settingsProps.current?.onSaveSettings).toBeTypeOf('function'));
    expect(hoisted.settingsProps.current?.variant).toBe('embedded');
    const fetchMock = vi.mocked(fetch);
    const before = fetchMock.mock.calls.length;
    const save = hoisted.settingsProps.current!.onSaveSettings as (patch: unknown) => Promise<void>;
    await act(async () => { await save({ identityMode: 'self' }); });
    const writes = fetchMock.mock.calls.slice(before)
      .filter(([, init]) => init?.method && init.method !== 'GET')
      .map(([url, init]) => `${init!.method} ${String(url)}`);
    expect(writes).toEqual([]);
    expect(updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      identityMode: 'self',
    }));
    expect(updateConfig.mock.lastCall?.[0]).not.toHaveProperty('systemPrompt');
    expect(updateConfig.mock.lastCall?.[0]).not.toHaveProperty('temperature');
    expect(updateConfig.mock.lastCall?.[0]).not.toHaveProperty('reasoningEffort');
  });

  it('turns her voice on with one switch, which also lifts the mute and is remembered', async () => {
    localStorage.setItem('amadeus_pc_voice_muted', 'true');
    const updateConfig = vi.fn();
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ updateConfig }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    fireEvent.click(await screen.findByRole('button', { name: /^声音/ }));
    const voice = await screen.findByRole('button', { name: '启用角色语音' });
    expect(voice).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(voice);
    expect(voice).toHaveAttribute('aria-pressed', 'true');
    expect(updateConfig).toHaveBeenLastCalledWith({ enableTts: true });
    expect(localStorage.getItem('amadeus_pc_enable_tts')).toBe('true');
    expect(localStorage.getItem('amadeus_pc_voice_muted')).toBe('false');
  });
});

describe('Workstation first-run key save reconnection ([358])', () => {
  it('reconnects to ONLINE and hides stale missing-key / unauthenticated notices after first-run key save', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: false })];
    localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
    const priorMessages = [
      {
        id: 'err-missing',
        role: 'assistant',
        content: 'SYSTEM ERROR: 缺失 deepseek API Key。请打开设置保存供应商凭据后重新连接。',
        systemError: true,
      },
      {
        id: 'err-unauth',
        role: 'assistant',
        content: 'SYSTEM ERROR: 未认证。请打开设置并配置您的 API Key。',
        systemError: true,
      },
    ];
    let state = wsState({ status: 'ERROR', sessionState: 'rejected', retry: null, messages: priorMessages });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    hoisted.reconnect.mockImplementationOnce(() => {
      // Real useAmadeusWS keeps prior messages across reconnect and updates status/sessionState on session.ready.
      state = wsState({ status: 'READY', sessionState: 'ready', retry: null, messages: priorMessages });
    });

    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        providers = providers.map((row) => (
          row.id === 'deepseek' ? { ...row, configured: true, configuration_version: 'v1' } : row
        ));
        return json(200, {
          provider_id: 'deepseek',
          models: ['deepseek-flash'],
          models_listed: true,
          model_id: 'deepseek-flash',
          check: { ok: true, code: 'ok' },
          configuration_version: 'v1',
        });
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        return json(200, { catalog: [capability('deepseek-flash')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByRole('heading', { name: '尚未接通' })).toBeInTheDocument();
    expect(view.container.querySelector('.ws2-online')).toHaveTextContent('未连接 · 待配置');
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    expect(screen.queryByText(/请打开设置/)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '填写密钥' }));
    const keyInput = await screen.findByLabelText('DeepSeek 的新密钥');
    fireEvent.change(keyInput, { target: { value: 'sk-first-run' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(hoisted.reconnect).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: '回到对话' }));

    await waitFor(() => expect(view.container.querySelector('.ws2-online')).toHaveTextContent('ONLINE'));
    expect(view.container.querySelector('.ws2-online')).toHaveAttribute('data-status', 'READY');
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
    expect(screen.queryByText(/请打开设置/)).toBeNull();
    expect(screen.getByRole('heading', { name: '要聊点什么？' })).toBeInTheDocument();
    expect(screen.getByText('随时开口就行。')).toBeInTheDocument();
  });

  it('does not reconnect when editing an inactive provider or while a reply turn is active', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true }),
      provider('custom:relay', 'Relay Custom', 'gpt-4o', {
        source: 'user_config',
        base_url: 'https://relay.example.com/v1',
        credential_required: true,
        configured: true,
      }),
    ];
    let thinking = false;
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ status: 'READY', sessionState: 'ready', isThinking: thinking }));
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { provider_id: string };
        return json(200, { provider_id: body.provider_id, configuration_version: 'v2', model_id: 'gpt-4o' });
      }
      if (decodeURIComponent(url).startsWith('/api/providers/custom:relay/models')) {
        return json(200, { catalog: [capability('gpt-4o')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    // 1. Rekeying an inactive provider leaves the active WebSocket alone.
    const relayToggle = await screen.findByRole('button', { name: /Relay Custom/ });
    if (relayToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(relayToggle);
    const relayRow = relayToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(relayRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('Relay Custom 的新密钥'), { target: { value: 'sk-other' } });
    fireEvent.click(within(relayRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.queryByLabelText('Relay Custom 的新密钥')).toBeNull());
    expect(hoisted.reconnect).not.toHaveBeenCalled();

    // 2. Rekeying the active provider mid-turn must not abort the active turn.
    thinking = true;
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const dsToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (dsToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(dsToggle);
    const dsRow = dsToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(dsRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('DeepSeek 的新密钥'), { target: { value: 'sk-mid-turn' } });
    fireEvent.click(within(dsRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
    expect(hoisted.reconnect).not.toHaveBeenCalled();
  });

  it('uses live turn state when an in-flight save settles: skips during a newly started turn and reconnects once idle', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true })];
    let state = wsState({ status: 'READY', sessionState: 'ready', isThinking: false });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    let releaseConnect!: () => void;
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        await new Promise<void>((resolve) => { releaseConnect = resolve; });
        return json(200, { provider_id: 'deepseek', configuration_version: 'v2', model_id: 'deepseek-flash' });
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        return json(200, { catalog: [capability('deepseek-flash')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    const dsToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (dsToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(dsToggle);
    const dsRow = dsToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(dsRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('DeepSeek 的新密钥'), { target: { value: 'sk-race-forward' } });
    fireEvent.click(within(dsRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(releaseConnect).toBeTypeOf('function'));

    // Before the save resolves, the user starts a reply turn.
    state = wsState({ status: 'READY', sessionState: 'ready', isThinking: true, isTurnActive: true });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await act(async () => { releaseConnect(); });
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
    expect(hoisted.reconnect).not.toHaveBeenCalled();

    // Once the active turn settles, the deferred reconnect applies the saved credentials.
    state = wsState({ status: 'READY', sessionState: 'ready', isThinking: false, isTurnActive: false });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(hoisted.reconnect).toHaveBeenCalledTimes(1));
  });

  it('recovers a session that became rejected while a mid-turn save was in flight', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true })];
    let state = wsState({ status: 'READY', sessionState: 'ready', isThinking: true, isTurnActive: true });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    hoisted.reconnect.mockImplementationOnce(() => {
      state = wsState({ status: 'READY', sessionState: 'ready', isThinking: false, isTurnActive: false });
    });
    let releaseConnect!: () => void;
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        await new Promise<void>((resolve) => { releaseConnect = resolve; });
        return json(200, { provider_id: 'deepseek', configuration_version: 'v2', model_id: 'deepseek-flash' });
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        return json(200, { catalog: [capability('deepseek-flash')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    const dsToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (dsToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(dsToggle);
    const dsRow = dsToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(dsRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('DeepSeek 的新密钥'), { target: { value: 'sk-race-reverse' } });
    fireEvent.click(within(dsRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(releaseConnect).toBeTypeOf('function'));

    // Before the save resolves, the turn ends and the open session drops to rejected.
    state = wsState({ status: 'ERROR', sessionState: 'rejected', isThinking: false, isTurnActive: false });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await act(async () => { releaseConnect(); });

    await waitFor(() => expect(hoisted.reconnect).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
    fireEvent.click(screen.getByRole('button', { name: '回到对话' }));
    await waitFor(() => expect(view.container.querySelector('.ws2-online')).toHaveTextContent('ONLINE'));
  });

  it('defers reconnect while another conversation has running or queued turns on the same connection', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true })];
    let state = wsState({
      status: 'READY',
      sessionState: 'ready',
      isThinking: false,
      isTurnActive: false,
      conversationTurns: { 'conv-other': { running: true, queued: ['task-1'] } },
    });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        return json(200, { provider_id: 'deepseek', configuration_version: 'v2', model_id: 'deepseek-flash' });
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        return json(200, { catalog: [capability('deepseek-flash')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    const dsToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (dsToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(dsToggle);
    const dsRow = dsToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(dsRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('DeepSeek 的新密钥'), { target: { value: 'sk-bg-turn' } });
    fireEvent.click(within(dsRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());
    expect(hoisted.reconnect).not.toHaveBeenCalled();

    // Still queued (not running) on the other conversation: must still wait.
    state = wsState({
      status: 'READY',
      sessionState: 'ready',
      conversationTurns: { 'conv-other': { running: false, queued: ['task-1'] } },
    });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(hoisted.reconnect).not.toHaveBeenCalled();

    // Once all background turns finish, reconnect runs once.
    state = wsState({ status: 'READY', sessionState: 'ready', conversationTurns: {} });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(hoisted.reconnect).toHaveBeenCalledTimes(1));
  });

  it('keeps the active provider pending reconnect when an inactive provider is saved before background turns end', async () => {
    providers = [
      provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true }),
      provider('custom:relay', 'Relay Custom', 'gpt-4o', {
        source: 'user_config',
        base_url: 'https://relay.example.com/v1',
        credential_required: true,
        configured: true,
      }),
    ];
    let state = wsState({
      status: 'READY',
      sessionState: 'ready',
      conversationTurns: { 'conv-other': { running: true, queued: [] } },
    });
    hoisted.useAmadeusWS.mockImplementation(() => state);
    const refreshUrls: string[] = [];
    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as { provider_id: string };
        return json(200, { provider_id: body.provider_id, configuration_version: 'v2', model_id: 'deepseek-flash' });
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        if (url.includes('refresh=true')) refreshUrls.push(url);
        return json(200, { catalog: [capability('deepseek-flash')] });
      }
      if (decodeURIComponent(url).startsWith('/api/providers/custom:relay/models')) {
        return json(200, { catalog: [capability('gpt-4o')] });
      }
      return baseFetch(input, init);
    }));

    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));

    // 1. Save active provider DeepSeek while another conversation is running.
    const dsToggle = screen.getAllByRole('button', { name: /DeepSeek/ }).find((el) => el.hasAttribute('aria-expanded'))!;
    if (dsToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(dsToggle);
    const dsRow = dsToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(dsRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('DeepSeek 的新密钥'), { target: { value: 'sk-ds-first' } });
    fireEvent.click(within(dsRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.queryByLabelText('DeepSeek 的新密钥')).toBeNull());

    // 2. Before the background turn finishes, save an inactive provider Relay.
    const relayToggle = await screen.findByRole('button', { name: /Relay Custom/ });
    if (relayToggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(relayToggle);
    const relayRow = relayToggle.closest('.ws2-cx-row') as HTMLElement;
    fireEvent.click(within(relayRow).getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('Relay Custom 的新密钥'), { target: { value: 'sk-relay-second' } });
    fireEvent.click(within(relayRow).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.queryByLabelText('Relay Custom 的新密钥')).toBeNull());
    expect(hoisted.reconnect).not.toHaveBeenCalled();

    // 3. Background turn finishes: DeepSeek's deferred reconnect and forced model refresh still run once.
    const refreshesBefore = refreshUrls.length;
    state = wsState({ status: 'READY', sessionState: 'ready', conversationTurns: {} });
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(hoisted.reconnect).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(refreshUrls.length).toBe(refreshesBefore + 1));
  });

  it('keeps normal chat messages mentioning missing-key text and real upstream errors visible', async () => {
    providers = [provider('deepseek', 'DeepSeek', 'deepseek-flash', { credential_required: true, configured: true })];
    const messages = [
      { id: 'user-mention', role: 'user' as const, content: '刚才看到缺失 deepseek API Key。该怎么处理？' },
      { id: 'err-upstream', role: 'assistant' as const, content: 'SYSTEM ERROR: Invalid API Key', systemError: true },
      {
        id: 'err-stale-missing',
        role: 'assistant' as const,
        content: 'SYSTEM ERROR: 缺失 deepseek API Key。请打开设置保存供应商凭据后重新连接。',
        systemError: true,
      },
      {
        id: 'err-stale-unauth',
        role: 'assistant' as const,
        content: 'SYSTEM ERROR: 未认证。请打开设置并配置您的 API Key。',
        systemError: true,
      },
    ];
    hoisted.useAmadeusWS.mockImplementation(() => wsState({ status: 'READY', sessionState: 'ready', messages }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByText('刚才看到缺失 deepseek API Key。该怎么处理？')).toBeInTheDocument();
    // A real upstream failure keeps its line, said in words (the original goes to the line's hover tip).
    expect(screen.getByText('这一轮没有完成，请再发一次。一直这样的话，到「系统 → 02 连接」测一下当前连接。')).toBeInTheDocument();
    expect(screen.queryByText(/Invalid API Key|SYSTEM ERROR/)).toBeNull();
    expect(screen.queryByText(/请打开设置保存供应商凭据后重新连接/)).toBeNull();
    expect(screen.queryByText(/请打开设置并配置您的 API Key/)).toBeNull();
  });

  it('T28: switching system menu sections keeps DataPanel and UsagePanel mounted without refetching', async () => {
    const baseFetch = globalThis.fetch;
    let dataStatusFetches = 0;
    let usageFetches = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') {
        dataStatusFetches += 1;
        return json(200, { status: 'ok', detail: null, backups: [] });
      }
      if (url === '/api/data/location' || url === '/api/data/disk') return json(404, { detail: 'Not Found' });
      if (url.startsWith('/api/data/usage?')) {
        usageFetches += 1;
        return json(200, {
          estimate: true,
          range: 'month',
          tz: -300,
          groups: [],
          totals_by_currency: { CNY: 1.25 },
          unreported_calls: 0,
          unpriced_models: [],
        });
      }
      return baseFetch(input, init);
    }));

    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: '系统设置' }));
    const nav = screen.getByRole('navigation', { name: '系统菜单' });

    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    expect(await screen.findByText('未启用')).toBeInTheDocument();
    const fetchesAfterFirstDataVisit = dataStatusFetches;
    expect(fetchesAfterFirstDataVisit).toBeGreaterThanOrEqual(1);
    const dataNode = container.querySelector('.ws2-data');
    expect(dataNode).not.toBeNull();

    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    expect(await screen.findByText('¥1.25')).toBeInTheDocument();
    expect(usageFetches).toBe(1);
    const usageNode = container.querySelector('.ws2-usage');
    expect(usageNode).not.toBeNull();

    // Switch back and forth: same DOM instances stay mounted, zero extra fetches.
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    expect(container.querySelector('.ws2-data')).toBe(dataNode);
    expect(dataStatusFetches).toBe(fetchesAfterFirstDataVisit);

    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    expect(container.querySelector('.ws2-usage')).toBe(usageNode);
    expect(usageFetches).toBe(1);
    expect(screen.getByText('¥1.25')).toBeInTheDocument();
  });
});
