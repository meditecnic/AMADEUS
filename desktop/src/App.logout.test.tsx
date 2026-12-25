import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./assetPack', () => ({
  loadAssetPack: vi.fn(async () => false),
  hasAssetPack: vi.fn(() => false),
  hasPackFile: vi.fn(() => false),
  packAsset: vi.fn(() => null),
  subscribeAssetPack: vi.fn(() => () => {}),
  getAssetPackRevision: vi.fn(() => 0),
}));

vi.mock('./components/SalieriLogin', () => ({
  SalieriLogin: ({ onLoginSuccess }: { onLoginSuccess?: () => void }) => (
    <div data-testid="salieri-login">
      <button type="button" onClick={() => onLoginSuccess?.()}>enter-workstation</button>
    </div>
  ),
}));

vi.mock('./services/AudioService', () => ({
  audioService: {
    setEnableBGM: vi.fn(),
    setBGMVolume: vi.fn(),
    setEnableSFX: vi.fn(),
    setSFXVolume: vi.fn(),
    playBGMForWorldline: vi.fn(),
    stopBGM: vi.fn(),
    playSFX: vi.fn(),
  },
}));

vi.mock('./hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ isPlaying: false }),
  audioPlayer: {
    playBase64: vi.fn(),
    stopAll: vi.fn(),
    hasPendingPlayback: vi.fn(() => false),
    setVoiceVolume: vi.fn(),
    setMuted: vi.fn(),
  },
}));

import App from './App';

class FakeWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.OPEN;
  url: string;
  events: string[] = [];
  sentPayloads: Array<Record<string, unknown>> = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(raw: string) {
    try {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      this.sentPayloads.push(parsed);
      this.events.push(typeof parsed.type === 'string' ? parsed.type : raw);
    } catch {
      this.events.push(raw);
    }
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.events.push('close');
  }
}

const jsonResponse = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  FakeWebSocket.instances = [];
  localStorage.clear();
});

describe('App + Workstation real logout teardown (P2)', () => {
  it('closes WebSocket immediately on logout confirm with zero heartbeat ping, ignores late fetch updates, and fades login in', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: query.includes('prefers-reduced-motion') ? false : false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    let resolveLateConversations!: (response: Response) => void;
    let conversationCalls = 0;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers')) {
        return Promise.resolve(jsonResponse([
          {
            id: 'deepseek',
            display_name: 'DeepSeek',
            default_model: 'deepseek-flash',
            configured: true,
            credential_required: true,
          },
        ]));
      }
      if (url.includes('/api/conversations')) {
        conversationCalls += 1;
        // Keep the conversation list fetch pending until after logout completes.
        return new Promise<Response>((resolve) => {
          resolveLateConversations = resolve;
        });
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    const { container } = render(<App />);

    // Flush startup probe -> SalieriLogin renders.
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await vi.dynamicImportSettled(); await Promise.resolve(); await Promise.resolve(); });

    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket = FakeWebSocket.instances[0];

    // Open socket and authenticate so the 30s heartbeat interval begins.
    act(() => {
      socket.onopen?.(new Event('open'));
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'session.ready', conversation_mode: 'draft', worldline: 'steins_gate' }),
      }));
    });
    expect(socket.events).toEqual(['auth']);
    expect(conversationCalls).toBeGreaterThanOrEqual(1);

    // Advance to 1ms before the 30s heartbeat ping fires.
    act(() => { vi.advanceTimersByTime(29_999); });
    expect(socket.events).toEqual(['auth']);

    // Open unplug confirm dialog and confirm logout right before heartbeat expires.
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));

    // Socket MUST send voice.stop and close immediately on confirm, Workstation unmounts, and login fades in.
    expect(socket.events).toEqual(['auth', 'voice.stop', 'close']);
    expect(socket.readyState).toBe(FakeWebSocket.CLOSED);
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(container.querySelector('.app-login-layer')).toHaveClass('app-view-enter');

    // Advance past the 30s heartbeat boundary -> ZERO ping frames sent.
    act(() => { vi.advanceTimersByTime(50); });
    expect(socket.events).toEqual(['auth', 'voice.stop', 'close']);

    // Resolve the pending /api/conversations fetch -> unmounted Workstation cannot mutate the UI.
    await act(async () => {
      resolveLateConversations(jsonResponse([
        { id: 'late-conv', title: '迟到的会话标题', worldline: 'steins_gate', is_selected: false },
      ]));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.textContent).not.toContain('迟到的会话标题');
  });

  it('P1 (online): in-flight session.set_runtime during logout opens no new socket, sends no frames after close, keeps stored model, and does not fall back to PATCH', async () => {
    vi.useFakeTimers();
    localStorage.setItem('amadeus_pc_history_collapsed', 'false');
    localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    const conv1 = {
      id: 'conv-1',
      title: '实验记录',
      worldline: 'steins_gate',
      provider_id: 'deepseek',
      model_id: 'deepseek-flash',
      identity_mode: 'okabe',
      is_selected: false,
      created_at: '2026-11-29T00:00:00Z',
      updated_at: '2026-11-29T00:00:00Z',
    };
    const modelCatalog = [
      { id: 'deepseek-flash', display_name: 'DeepSeek Flash', callable: true, capability_source: 'catalog' },
      { id: 'deepseek-pro', display_name: 'DeepSeek Pro', callable: true, capability_source: 'catalog' },
    ];
    const providers = [
      {
        id: 'deepseek',
        display_name: 'DeepSeek',
        default_model: 'deepseek-flash',
        configured: true,
        credential_required: true,
        catalog: modelCatalog,
      },
    ];

    let patchCalls = 0;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers/deepseek/models')) {
        return Promise.resolve(jsonResponse({
          provider_id: 'deepseek',
          models: modelCatalog,
          status: 'ok',
        }));
      }
      if (url.includes('/api/providers')) {
        return Promise.resolve(jsonResponse(providers));
      }
      if (url.includes('/api/conversations/conv-1/messages')) {
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('/api/conversations/conv-1') && init?.method === 'PATCH') {
        patchCalls += 1;
        return Promise.resolve(jsonResponse({ ...conv1, model_id: 'deepseek-pro' }));
      }
      if (url.includes('/api/conversations')) {
        return Promise.resolve(jsonResponse([conv1]));
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    render(<App />);
    await act(async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await vi.dynamicImportSettled(); for (let i = 0; i < 8; i += 1) await Promise.resolve(); });

    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.(new Event('open'));
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'session.ready', conversation_mode: 'draft', worldline: 'steins_gate' }),
      }));
    });

    const expandBtns = screen.queryAllByRole('button', { name: '展开会话列表' });
    if (expandBtns.length > 0) fireEvent.click(expandBtns[0]);
    fireEvent.click(screen.getByText('实验记录').closest('button')!);
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    const switchPayload = socket.sentPayloads.find((p) => p.type === 'conversation.switch');
    expect(switchPayload).toBeDefined();
    act(() => {
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({
          type: 'conversation.switched',
          request_id: switchPayload!.request_id,
          conversation_id: 'conv-1',
          worldline: 'steins_gate',
        }),
      }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });

    // Switch model on authenticated OPEN socket -> sends session.set_runtime (0 PATCH).
    const savedOnMessage = socket.onmessage;
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: /DeepSeek Pro/i }));
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    const runtimePayload = socket.sentPayloads.find((p) => p.type === 'session.set_runtime');
    expect(runtimePayload).toMatchObject({ type: 'session.set_runtime', model: 'deepseek-pro' });
    expect(patchCalls).toBe(0);

    // Confirm logout while session.set_runtime is still in flight.
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(socket.readyState).toBe(FakeWebSocket.CLOSED);
    expect(FakeWebSocket.instances).toHaveLength(1);
    const eventsAfterClose = [...socket.events];

    // Deliver late runtime ACK to old socket handler after logout -> ignored completely.
    await act(async () => {
      savedOnMessage?.(new MessageEvent('message', {
        data: JSON.stringify({
          type: 'session.runtime_updated',
          request_id: runtimePayload!.request_id,
          provider_id: 'deepseek',
          model: 'deepseek-pro',
          reasoning_effort: null,
          effective: 'immediate',
        }),
      }));
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    });
    act(() => { vi.advanceTimersByTime(35_000); });
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(socket.events).toEqual(eventsAfterClose);
    expect(localStorage.getItem('amadeus_pc_model')).toBe('deepseek-flash');
    expect(patchCalls).toBe(0);
  });

  it('P1 recovery: late ready after logout cannot reopen the socket or change the stored runtime', async () => {
    vi.useFakeTimers();
    localStorage.setItem('amadeus_pc_history_collapsed', 'false');
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    const conv1 = {
      id: 'conv-1',
      title: '实验记录',
      worldline: 'steins_gate',
      provider_id: 'deepseek',
      model_id: 'deepseek-flash',
      identity_mode: 'okabe',
      is_selected: false,
      created_at: '2026-11-29T00:00:00Z',
      updated_at: '2026-11-29T00:00:00Z',
    };
    const modelCatalog = [
      { id: 'deepseek-flash', display_name: 'DeepSeek Flash', callable: true, capability_source: 'catalog' },
      { id: 'deepseek-pro', display_name: 'DeepSeek Pro', callable: true, capability_source: 'catalog' },
    ];
    const providers = [
      {
        id: 'deepseek',
        display_name: 'DeepSeek',
        default_model: 'deepseek-flash',
        configured: true,
        credential_required: true,
        catalog: modelCatalog,
      },
    ];

    let patchCalls = 0;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers/deepseek/models')) {
        return Promise.resolve(jsonResponse({
          provider_id: 'deepseek',
          models: modelCatalog,
          status: 'ok',
        }));
      }
      if (url.includes('/api/providers')) {
        return Promise.resolve(jsonResponse(providers));
      }
      if (url.includes('/api/conversations/conv-1/messages')) {
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('/api/conversations/conv-1') && init?.method === 'PATCH') {
        patchCalls += 1;
        return Promise.resolve(jsonResponse(conv1));
      }
      if (url.includes('/api/conversations')) {
        return Promise.resolve(jsonResponse([conv1]));
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    render(<App />);
    await act(async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await vi.dynamicImportSettled(); for (let i = 0; i < 8; i += 1) await Promise.resolve(); });

    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket1 = FakeWebSocket.instances[0];
    act(() => {
      socket1.onopen?.(new Event('open'));
      socket1.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'session.ready', conversation_mode: 'draft', worldline: 'steins_gate' }),
      }));
    });

    const expandBtns = screen.queryAllByRole('button', { name: '展开会话列表' });
    if (expandBtns.length > 0) fireEvent.click(expandBtns[0]);
    fireEvent.click(screen.getByText('实验记录').closest('button')!);
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    const switchPayload = socket1.sentPayloads.find((p) => p.type === 'conversation.switch');
    expect(switchPayload).toBeDefined();
    act(() => {
      socket1.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({
          type: 'conversation.switched',
          request_id: switchPayload!.request_id,
          conversation_id: 'conv-1',
          worldline: 'steins_gate',
        }),
      }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });

    // Drop socket 1 (1006) -> auto-reconnect opens socket 2 -> error before session.ready puts sessionState in 'rejected'.
    act(() => {
      socket1.readyState = FakeWebSocket.CLOSED;
      socket1.onclose?.(new CloseEvent('close', { code: 1006 }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(1_100); });
    expect(FakeWebSocket.instances).toHaveLength(2);
    const socket2 = FakeWebSocket.instances[1];
    act(() => {
      socket2.onopen?.(new Event('open'));
      socket2.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'error', code: 'model_unavailable', recoverable: false, message: '模型不可用' }),
      }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });

    // Select a model while rejected, then hold the ready for the scoped auth.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: /DeepSeek Pro/i }));
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    expect(patchCalls).toBe(0);
    expect(socket2.sentPayloads.at(-1)).toMatchObject({
      type: 'auth', runtime_update: { conversation_id: 'conv-1', model: 'deepseek-pro' },
    });
    const lateReady = socket2.onmessage;

    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(socket2.readyState).toBe(FakeWebSocket.CLOSED);
    expect(FakeWebSocket.instances).toHaveLength(2);

    await act(async () => {
      lateReady?.(new MessageEvent('message', {
        data: JSON.stringify({
          type: 'session.ready', conversation_mode: 'history', worldline: 'steins_gate',
          conversation_id: 'conv-1', provider_id: 'deepseek', model: 'deepseek-pro', reasoning_effort: null,
        }),
      }));
    });
    act(() => { vi.advanceTimersByTime(35_000); });
    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(localStorage.getItem('amadeus_pc_model')).toBe('deepseek-flash');
  });

  it('P1: late legacy credential-migration loadProviders resolving after logout cannot open a new WebSocket', async () => {
    vi.useFakeTimers();
    localStorage.setItem('amadeus_pc_api_key', 'legacy-sk-test');
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    let resolveProviders!: (response: Response) => void;
    let providersRequestedAfterCred = false;
    let credPosted = false;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers/deepseek/credentials') && init?.method === 'POST') {
        credPosted = true;
        return Promise.resolve(jsonResponse({ configured: true }));
      }
      if (url === '/api/providers' || url.endsWith('/api/providers')) {
        if (credPosted) {
          providersRequestedAfterCred = true;
          return new Promise<Response>((resolve) => {
            resolveProviders = resolve;
          });
        }
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('/api/conversations')) {
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    render(<App />);
    await act(async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await vi.dynamicImportSettled(); for (let i = 0; i < 8; i += 1) await Promise.resolve(); });

    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(credPosted).toBe(true);
    expect(providersRequestedAfterCred).toBe(true);

    // Confirm logout while post-migration loadProviders() is still in flight.
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(FakeWebSocket.instances[0].readyState).toBe(FakeWebSocket.CLOSED);

    // Late loadProviders resolves -> line 1103 reconnect() MUST be blocked after unmount.
    await act(async () => {
      resolveProviders(jsonResponse([
        { id: 'deepseek', display_name: 'DeepSeek', default_model: 'deepseek-flash', configured: true, credential_required: true },
      ]));
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    });
    act(() => { vi.advanceTimersByTime(35_000); });
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it('P2: queued 250ms conversation-list refresh after turn.started is cancelled on logout', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    let conversationListGets = 0;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers')) {
        return Promise.resolve(jsonResponse([
          { id: 'deepseek', display_name: 'DeepSeek', default_model: 'deepseek-flash', configured: true, credential_required: true },
        ]));
      }
      if (/\/api\/conversations(\?|$)/.test(url) && (!init?.method || init.method === 'GET')) {
        conversationListGets += 1;
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    render(<App />);
    await act(async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await vi.dynamicImportSettled(); for (let i = 0; i < 8; i += 1) await Promise.resolve(); });

    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.(new Event('open'));
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'session.ready', conversation_mode: 'draft', worldline: 'steins_gate' }),
      }));
    });
    const getsBeforeTurn = conversationListGets;

    // Server signals turn.started -> Workstation schedules a 250ms conversation-list refresh.
    act(() => {
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'turn.started', conversation_id: 'conv-fresh', turn_id: 't1' }),
      }));
    });

    // Confirm logout immediately before the 250ms timer fires.
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));
    expect(socket.events).toEqual(['auth', 'turn.cancel', 'close']);
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();

    // Advance well past 250ms -> queued refresh MUST NOT fire any extra GET /api/conversations.
    await act(async () => {
      vi.advanceTimersByTime(1000);
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
    expect(conversationListGets).toBe(getsBeforeTurn);
  });
});
