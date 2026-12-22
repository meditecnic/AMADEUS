import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Profiler } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Workstation } from './Workstation';
import { BACKUP_RESIDUE_NOTE } from '../workstation/erasureCopy';
import { audioService } from '../services/AudioService';
import { chooseConnection } from '../test/modelDeck';


const wsSpies = vi.hoisted(() => ({
  reconnect: vi.fn(),
  switchConversation: vi.fn(),
  switchWorldline: vi.fn(),
  useAmadeusWS: vi.fn(),
  realHistory: false,
}));

const audioSpies = vi.hoisted(() => ({
  isPlaying: false,
  init: vi.fn(),
  playBase64: vi.fn(),
  stopAll: vi.fn(),
}));

const providerRuntimeSocket = {
  status: 'ERROR',
  messages: [],
  isThinking: false,
  isSynthesizing: false,
  emotion: 'neutral',
  sendChat: vi.fn(),
  stopVoice: vi.fn(),
  cancelTurn: vi.fn(),
  sendDebugTts: vi.fn(),
  updateConfig: vi.fn(),
  reconnect: wsSpies.reconnect,
  switchConversation: wsSpies.switchConversation,
  switchWorldline: wsSpies.switchWorldline,
  wsRef: { current: null },
};

vi.mock('../hooks/useAmadeusWS', () => ({
  getOrCreateAmadeusSessionId: () => 'session-one',
  useAmadeusWS: (params: unknown) => {
    const override = wsSpies.useAmadeusWS(params);
    return override || providerRuntimeSocket;
  },
}));

vi.mock('../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: audioSpies.isPlaying }),
  audioPlayer: {
    init: (...args: unknown[]) => audioSpies.init(...args),
    playBase64: (...args: unknown[]) => audioSpies.playBase64(...args),
    stopAll: (...args: unknown[]) => audioSpies.stopAll(...args),
  },
}));

vi.mock('../services/AudioService', () => ({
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

vi.mock('./SettingsModal', () => ({
  SettingsModal: () => null,
  DEFAULT_IDENTITY_MODE: 'okabe',
  IDENTITY_MODE_STORAGE_KEY: 'amadeus_pc_identity_mode',
  SELF_NAME_STORAGE_KEY: 'amadeus_pc_self_name',
  normalizeIdentityMode: (value: unknown) => (value === 'self' ? 'self' : 'okabe'),
  loadStoredIdentityMode: () => 'okabe' as const,
  persistIdentityMode: () => {},
  loadStoredSelfName: () => {
    try {
      return localStorage.getItem('amadeus_pc_self_name') || '';
    } catch {
      return '';
    }
  },
  persistSelfName: (name: string) => {
    try {
      localStorage.setItem('amadeus_pc_self_name', name);
    } catch {
      /* ignore */
    }
  },
}));
vi.mock('./HistorySidebar', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./HistorySidebar')>();
  return {
    HistorySidebar: (props: Parameters<typeof actual.HistorySidebar>[0]) => wsSpies.realHistory
      ? <actual.HistorySidebar {...props} />
      : (
        <div data-testid="history-rows">
          {props.conversations.map((row) => <span key={row.id}>{row.title}</span>)}
          <button type="button" onClick={props.onNew}>新建会话</button>
        </div>
      ),
  };
});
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


describe('Workstation provider runtime changes', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();
    wsSpies.realHistory = false;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const conversation = {
        id: 'conversation-one',
        title: 'Default Conversation',
        title_source: 'auto',
        is_default: true,
        is_pinned: false,
        is_selected: true,
        provider_id: 'deepseek',
        model_id: 'deepseek-v4-flash',
        last_active_at: '2026-07-16T00:00:00Z',
      };
      const providers = [
        {
          id: 'deepseek', display_name: 'DeepSeek', default_model: 'deepseek-v4-flash',
          configured: false, credential_required: true, model_discovery: true,
        },
        {
          id: 'custom', display_name: 'OpenAI-compatible', default_model: 'local-model',
          configured: true, credential_required: false, model_discovery: true,
        },
      ];

      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => providers } as Response;
      }
      if (url.startsWith('/api/providers/')) {
        return { ok: true, status: 200, json: async () => ({ models: ['local-model'] }) } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [conversation] } as Response;
      }
      if (url.startsWith('/api/conversations/conversation-one') && init?.method === 'PATCH') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ ...conversation, provider_id: 'custom', model_id: 'local-model' }),
        } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  it('drawn ahead under the login (locked) reads, connects and plays nothing until it is unlocked', async () => {
    const props = { worldline: 'steins_gate' as const, onWorldlineChange: vi.fn(), onLogout: vi.fn() };
    vi.mocked(audioService.playBGMForWorldline).mockClear();
    const fetchMock = vi.mocked(globalThis.fetch);
    const { container, rerender } = render(<Workstation {...props} entrance="locked" />);
    await act(async () => { await Promise.resolve(); });

    expect(fetchMock).not.toHaveBeenCalled();
    expect(wsSpies.useAmadeusWS).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: false }));
    expect(audioService.playBGMForWorldline).not.toHaveBeenCalled();
    const root = container.querySelector('.ws2')!;
    expect(root).toHaveAttribute('inert');
    expect(root).toHaveAttribute('aria-hidden', 'true');
    expect(root).toHaveAttribute('data-hold');
    expect(root).not.toHaveAttribute('data-entrance');

    // Unlocked by the login: the same instance, now live.
    rerender(<Workstation {...props} entrance="hold" />);
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/conversations?'))).toBe(true));
    expect(wsSpies.useAmadeusWS).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: true }));
    expect(audioService.playBGMForWorldline).toHaveBeenCalledWith('steins_gate', expect.any(Number));
    expect(container.querySelector('.ws2')).not.toHaveAttribute('aria-hidden');
  });

  it('shows a conversation list failure and recovers through retry', async () => {
    wsSpies.realHistory = true;
    const initialFetch = globalThis.fetch;
    let listRequests = 0;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).startsWith('/api/conversations?') && ++listRequests === 1) {
        return Promise.resolve({ ok: false, status: 500 } as Response);
      }
      return initialFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(screen.getAllByRole('button', { name: '展开会话列表' })[0]);
    expect(await screen.findByText('会话列表加载失败')).toBeInTheDocument();
    expect(screen.queryByText('暂无历史会话')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('Default Conversation')).toBeInTheDocument();
    expect(screen.queryByText('会话列表加载失败')).not.toBeInTheDocument();
    expect(listRequests).toBe(2);
  });

  it('shows a visible error when the selected model cannot create a conversation', async () => {
    const initialFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/conversations' && init?.method === 'POST') {
        return Promise.resolve({
          ok: false,
          status: 422,
          json: async () => ({ detail: { code: 'model_unavailable' } }),
        } as Response);
      }
      return initialFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '新建会话' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('没能新建对话：当前模型用不了，请先在下方换一个模型。');
    // B05: the status stays in the log, not on the screen.
    expect(alert).not.toHaveTextContent(/HTTP|422/);
  });

  it('says a failed new conversation in words when the server gives no reason ([427] B05)', async () => {
    const initialFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/conversations' && init?.method === 'POST') {
        return Promise.resolve({ ok: false, status: 502, json: async () => null } as unknown as Response);
      }
      return initialFetch(input, init);
    }));
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '新建会话' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('没能新建对话，请稍后再试。');
    expect(alert).not.toHaveTextContent(/HTTP|502/);
    expect(warn).toHaveBeenCalledWith('Conversation creation failed: HTTP 502');
    warn.mockRestore();
  });

  it('keeps a real provider/model selection while the workstation is still a draft', async () => {
    wsSpies.useAmadeusWS.mockReturnValue({
      ...providerRuntimeSocket,
      setRuntime: async () => ({
        ok: true, providerId: 'custom', model: 'local-model', reasoningEffort: null, effective: 'immediate',
      }),
    });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    const modelTrigger = await waitFor(() => {
      const trigger = screen.getByRole('button', { name: '模型' });
      expect(trigger).not.toBeDisabled();
      return trigger;
    });
    // Wait for initial empty-storage default-model sync (if any), then verify switching does not reconnect.
    await new Promise((resolve) => setTimeout(resolve, 10));
    wsSpies.reconnect.mockClear();
    fireEvent.click(modelTrigger);
    chooseConnection(/OpenAI-compatible/, 'local-model');

    await waitFor(() => {
      const calls = wsSpies.useAmadeusWS.mock.calls;
      const latest = calls[calls.length - 1]?.[0] as {
        providerId?: string;
        model?: string;
      };
      expect(latest.providerId).toBe('custom');
      expect(latest.model).toBe('local-model');
    });
    expect(wsSpies.reconnect).not.toHaveBeenCalled();
    expect(wsSpies.switchConversation).not.toHaveBeenCalled();
  });

  it('replaces a removed stored Kimi draft selection with DeepSeek', async () => {
    localStorage.setItem('amadeus_pc_provider', 'kimi');
    localStorage.setItem('amadeus_pc_model', 'kimi-k2.6');

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      const calls = wsSpies.useAmadeusWS.mock.calls;
      const latest = calls[calls.length - 1]?.[0] as {
        providerId?: string;
        model?: string;
      };
      expect(latest.providerId).toBe('deepseek');
      expect(latest.model).toBe('deepseek-v4-flash');
    });
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('deepseek');
    expect(localStorage.getItem('amadeus_pc_model')).toBe('deepseek-v4-flash');
  });

  it('repairs a stored model that does not belong to the stored provider', async () => {
    localStorage.setItem('amadeus_pc_provider', 'custom');
    localStorage.setItem('amadeus_pc_model', 'deepseek-v4-flash');
    const initialFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/providers') {
        const rows = await (await initialFetch(input, init)).json();
        return {
          ok: true,
          status: 200,
          json: async () => rows.map((row: { id: string; default_model: string }) => ({
            ...row,
            catalog: [{ id: row.default_model, display_name: row.default_model, callable: true }],
          })),
        } as Response;
      }
      return initialFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    await waitFor(() => expect(localStorage.getItem('amadeus_pc_model')).toBe('local-model'));
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('custom');
  });

  it('migrates a stored retiring Kimi Code draft model to the profile default on startup', async () => {
    const kimiId = 'custom:00000000-0000-4000-8000-000000000641';
    localStorage.setItem('amadeus_pc_provider', kimiId);
    localStorage.setItem('amadeus_pc_model', 'k3');
    const initialFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/providers') {
        const rows = await (await initialFetch(input, init)).json();
        return {
          ok: true,
          status: 200,
          json: async () => [
            ...rows,
            {
              ...rows[0],
              id: kimiId,
              display_name: 'Kimi Code',
              default_model: 'k3.1-pro',
              source: 'user_config',
              configured: true,
              credential_required: false,
              base_url_configurable: true,
              base_url: 'https://api.kimi.com/coding/v1',
              selector_admission: 'admitted',
              catalog_id: 'kimi-code',
              default_model_capability: {
                id: 'k3.1-pro',
                request_id: 'k3.1-pro',
                display_name: 'Kimi K3.1 Pro',
                lifecycle: 'unverified',
                callable: true,
                source: 'dynamic',
                thinking_control: null,
              },
              catalog: [
                {
                  id: 'k3.1-pro',
                  request_id: 'k3.1-pro',
                  display_name: 'Kimi K3.1 Pro',
                  lifecycle: 'unverified',
                  callable: true,
                  source: 'dynamic',
                  thinking_control: null,
                },
              ],
            },
          ],
        } as Response;
      }
      return initialFetch(input, init);
    }));

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    await waitFor(() => expect(localStorage.getItem('amadeus_pc_model')).toBe('k3.1-pro'));
    expect(localStorage.getItem('amadeus_pc_provider')).toBe(kimiId);
    const calls = wsSpies.useAmadeusWS.mock.calls;
    const latest = calls[calls.length - 1]?.[0] as { providerId?: string; model?: string };
    expect(latest.providerId).toBe(kimiId);
    expect(latest.model).toBe('k3.1-pro');
  });

  const stubTtsHealth = (ttsOk: boolean) => {
    const initialFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/health/dependencies') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ status: 'degraded', dependencies: { tts: { ok: ttsOk } } }),
        } as Response;
      }
      return initialFetch(input, init);
    }));
  };
  const latestEnableTts = () => {
    const calls = wsSpies.useAmadeusWS.mock.calls;
    return (calls[calls.length - 1]?.[0] as { enableTts?: boolean }).enableTts;
  };

  it('defaults new users to read-aloud off even when a voice service is ready', async () => {
    stubTtsHealth(true);

    const props = { onWorldlineChange: vi.fn(), onLogout: vi.fn() };
    const view = render(<Workstation worldline="steins_gate" {...props} />);
    expect(latestEnableTts()).toBe(false);
    view.unmount();
    render(<Workstation worldline="beta" {...props} />);
    expect(latestEnableTts()).toBe(false);
    expect(localStorage.getItem('amadeus_pc_enable_tts')).toBeNull();
  });

  it('shows the no-service notice without changing an explicit read-aloud choice', async () => {
    localStorage.setItem('amadeus_pc_enable_tts', 'true');
    stubTtsHealth(false);

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    expect(await screen.findByTestId('audio-error-toast')).toHaveTextContent('语音服务暂时不可用');
    expect(latestEnableTts()).toBe(true);
    expect(localStorage.getItem('amadeus_pc_enable_tts')).toBe('true');
  });

  it('keeps an explicit read-aloud choice when a voice service is ready', async () => {
    localStorage.setItem('amadeus_pc_enable_tts', 'true');
    stubTtsHealth(true);

    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);

    expect(latestEnableTts()).toBe(true);
    expect(screen.queryByTestId('audio-error-toast')).toBeNull();
  });

  it('does not repeat a notice on every reply while read-aloud is off', async () => {
    localStorage.setItem('amadeus_pc_enable_tts', 'false');
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const calls = wsSpies.useAmadeusWS.mock.calls;
    const params = calls[calls.length - 1]?.[0] as { onAudioDegraded: (reason: string) => void };

    act(() => params.onAudioDegraded('user_disabled'));

    expect(screen.queryByTestId('audio-error-toast')).toBeNull();
  });

  it('does not let a late old-provider model response overwrite the active catalog', async () => {
    let resolveDeepSeekModels!: (response: Response) => void;
    const deepSeekModels = new Promise<Response>((resolve) => {
      resolveDeepSeekModels = resolve;
    });
    const capability = (id: string) => ({
      id,
      display_name: id,
      lifecycle: 'stable' as const,
      callable: true,
      source: 'manifest' as const,
      thinking_control: null,
    });
    const providers = [
      {
        id: 'deepseek',
        display_name: 'DeepSeek',
        default_model: 'deepseek-v4-flash',
        default_model_capability: capability('deepseek-v4-flash'),
        catalog_version: 1,
        configured: true,
        credential_required: true,
        model_discovery: true,
      },
      {
        id: 'custom',
        display_name: 'OpenAI-compatible',
        default_model: 'custom-model',
        default_model_capability: capability('custom-model'),
        catalog_version: 1,
        configured: true,
        credential_required: false,
        model_discovery: true,
      },
    ];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => providers } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      if (url.startsWith('/api/providers/deepseek/models')) {
        return deepSeekModels;
      }
      if (url.startsWith('/api/providers/custom/models')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ catalog: [capability('custom-model')] }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    wsSpies.useAmadeusWS.mockReturnValue({
      ...providerRuntimeSocket,
      setRuntime: async () => ({
        ok: true, providerId: 'custom', model: 'custom-model', reasoningEffort: null, effective: 'immediate',
      }),
    });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const modelTrigger = await waitFor(() => screen.getByRole('button', { name: '模型' }));
    await waitFor(() => expect(modelTrigger).toBeEnabled());
    fireEvent.click(modelTrigger);
    chooseConnection(/OpenAI-compatible/, 'custom-model');

    await waitFor(() => expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('custom-model'));
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(await screen.findByRole('option', { name: 'custom-model' })).toBeInTheDocument();
    // Close menu so a later open re-reads options.
    fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });

    resolveDeepSeekModels({
      ok: true,
      status: 200,
      json: async () => ({ catalog: [capability('deepseek-late')] }),
    } as Response);
    await act(async () => {
      await deepSeekModels;
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('option', { name: 'custom-model' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'deepseek-late' })).toBeNull();
  });

  it('keeps a disabled custom provider selected instead of auto-switching to DeepSeek', async () => {
    // SettingsModal is mocked null in this suite; assert draft selection + disabled
    // catalog semantics directly from the provider list payload.
    const capability = (id: string, callable = true) => ({
      id,
      display_name: id,
      lifecycle: callable ? 'stable' as const : 'unavailable' as const,
      callable,
      source: 'dynamic' as const,
      thinking_control: null,
    });
    const providersPayload = [
      {
        id: 'deepseek',
        display_name: 'DeepSeek',
        default_model: 'deepseek-v4-flash',
        default_model_capability: capability('deepseek-v4-flash'),
        catalog_version: 1,
        configured: true,
        credential_required: true,
        model_discovery: true,
        source: 'builtin',
        enabled: true,
      },
      {
        id: 'custom:keep-me',
        display_name: 'Keep Me',
        default_model: 'local-keep',
        default_model_capability: capability('local-keep', false),
        catalog_version: 1,
        configured: false,
        credential_required: false,
        model_discovery: false,
        base_url_configurable: true,
        base_url: 'http://127.0.0.1:9/v1',
        source: 'user_config',
        enabled: false,
      },
    ];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => providersPayload } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    localStorage.setItem('amadeus_pc_provider', 'custom:keep-me');
    localStorage.setItem('amadeus_pc_model', 'local-keep');
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('local-keep');
    });
    // Must not auto-switch draft provider to DeepSeek.
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('custom:keep-me');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(document.querySelector('.ws2-picker-group')).toHaveTextContent('Keep Me（已停用/不可用）');
    expect(screen.getByRole('option', { name: 'local-keep（不可用）' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });

  it('keeps the initial workstation in draft mode without activating the selected history row', async () => {
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => expect(wsSpies.useAmadeusWS).toHaveBeenCalled());
    await waitFor(() => expect(wsSpies.useAmadeusWS.mock.calls.length).toBeGreaterThan(1));
    expect(wsSpies.useAmadeusWS.mock.calls.every(([params]) => (
      (params as { conversationId?: string | null }).conversationId == null
    ))).toBe(true);
  });

  it('guards composer Enter independently for composing and keyCode 229 while preserving Shift+Enter', async () => {
    const sendChat = vi.fn(() => true);
    wsSpies.useAmadeusWS.mockReturnValue({
      status: 'READY', sessionState: 'ready', messages: [], isThinking: false, isSynthesizing: false,
      emotion: 'neutral', sendChat, stopVoice: vi.fn(), cancelTurn: vi.fn(), updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
    });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const input = screen.getByLabelText('输入消息');
    fireEvent.change(input, { target: { value: '中文草稿' } });
    for (const guard of [{ isComposing: true }, { keyCode: 229 }, { shiftKey: true }]) {
      fireEvent.keyDown(input, { key: 'Enter', ...guard });
      expect(sendChat).not.toHaveBeenCalled();
      expect(input).toHaveValue('中文草稿');
    }
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(sendChat).toHaveBeenCalledExactlyOnceWith('中文草稿', undefined, expect.any(Function));
    expect(input).toHaveValue('');
  });

  it('keeps the empty-state copy and input pending until session.ready', () => {
    const state = {
      status: 'READY', sessionState: 'unknown', messages: [], isThinking: false, isSynthesizing: false,
      emotion: 'neutral', sendChat: vi.fn(), stopVoice: vi.fn(), cancelTurn: vi.fn(), updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
    };
    wsSpies.useAmadeusWS.mockImplementation(() => state);
    const h = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.getByText('正在接通')).toBeInTheDocument();
    expect(screen.queryByText('要聊点什么？')).toBeNull();
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
    state.sessionState = 'ready';
    h.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    // Once the line is up the card invites you to start; no NO DATA, no「这个会话还是空的」.
    expect(screen.getByRole('heading', { name: '要聊点什么？' })).toBeInTheDocument();
    expect(screen.getByText('随时开口就行。')).toBeInTheDocument();
    expect(screen.queryByText(/NO DATA|这个会话还是空的/)).toBeNull();
  });

  it('handles local send lifecycle without rendering removed SendSignal particles', () => {
    const state = {
      status: 'READY', messages: [{ id: 'history-1', role: 'user', content: 'loaded history', streaming: false }],
      isThinking: false, isSynthesizing: false, emotion: 'neutral',
      sendChat: vi.fn(), stopVoice: vi.fn(), cancelTurn: vi.fn(), updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
    };
    wsSpies.useAmadeusWS.mockImplementation(() => state);
    const bounds = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ width: 20, height: 20, top: 0, left: 0, right: 20 } as DOMRect);
    const h = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const signal = () => h.container.querySelector('.ws2-signal');
    expect(signal()).toBeNull();
    state.isThinking = true;
    act(() => wsSpies.useAmadeusWS.mock.lastCall![0].onLocalSend('local-1'));
    expect(signal()).toBeNull();
    act(() => wsSpies.useAmadeusWS.mock.lastCall![0].onTurnStarted('materialized'));
    expect(signal()).toBeNull();
    act(() => wsSpies.useAmadeusWS.mock.lastCall![0].onTurnCompleted());
    expect(signal()).toBeNull();
    h.unmount();
    bounds.mockRestore();
  });

  it.each(['cancel', 'delete-fails', 'refresh-fails', 'success', 'inactive'] as const)(
    'keeps deletion truth independent from refresh: %s', async (outcome) => {
      wsSpies.realHistory = true;
      const resetToDraft = vi.fn(() => { state.messages = []; });
      const state = { messages: [{ id: 'old-user', role: 'user', content: 'open transcript' }] };
      wsSpies.useAmadeusWS.mockImplementation(() => ({
        status: 'READY', messages: state.messages, isThinking: false, isSynthesizing: false,
        emotion: 'neutral', sendChat: vi.fn(), stopVoice: vi.fn(), cancelTurn: vi.fn(), updateConfig: vi.fn(),
        resetToDraft, reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
      }));
      const sourceFetch = globalThis.fetch;
      let deleted = false;
      const deleteRequest = vi.fn();
      vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'DELETE') {
          deleteRequest();
          deleted = outcome !== 'delete-fails';
          return Promise.resolve({ ok: deleted, status: deleted ? 200 : 503 } as Response);
        }
        if (String(input).startsWith('/api/conversations?') && deleted) {
          return Promise.resolve({ ok: outcome !== 'refresh-fails', status: outcome === 'refresh-fails' ? 503 : 200, json: async () => [] } as Response);
        }
        return sourceFetch(input, init);
      }));
      render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
      fireEvent.click(screen.getAllByRole('button', { name: '展开会话列表' })[0]);
      await screen.findByText('Default Conversation');
      if (outcome !== 'inactive') {
        act(() => wsSpies.useAmadeusWS.mock.lastCall![0].onConversationSwitched({ conversationId: 'conversation-one' }));
      }
      // Radix DropdownMenu opens on pointer-down or Enter, not on a synthetic click.
      fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 Default Conversation' }), { key: 'Enter' });
      fireEvent.click(screen.getByRole('menuitem', { name: '删除 Default Conversation' }));
      fireEvent.click(screen.getByRole('button', { name: outcome === 'cancel' ? '取消' : '删除会话' }));
      if (outcome === 'cancel') {
        expect(deleteRequest).not.toHaveBeenCalled();
      } else {
        await waitFor(() => expect(deleteRequest).toHaveBeenCalledTimes(1));
      }
      if (outcome === 'refresh-fails' || outcome === 'success') {
        await waitFor(() => expect(resetToDraft).toHaveBeenCalledTimes(1));
        expect(screen.queryByText('open transcript')).toBeNull();
        expect(screen.queryByText('Default Conversation')).toBeNull();
        expect(wsSpies.useAmadeusWS.mock.lastCall![0].conversationId).toBeNull();
        expect(wsSpies.switchConversation).not.toHaveBeenCalled();
        if (outcome === 'refresh-fails') {
          expect(await screen.findByText('刷新失败')).toBeInTheDocument();
          const refreshMsg = screen.getByText('会话已删除，但列表刷新失败。');
          expect(refreshMsg).toBeInTheDocument();
          const refreshToast = refreshMsg.closest('.audio-error-toast')!;
          const refreshBody = refreshToast.querySelector(':scope > .ws2-toast-body')!;
          const refreshClose = refreshToast.querySelector(':scope > button.ws2-toast-close')!;
          expect(refreshBody).not.toBeNull();
          expect(refreshClose).not.toBeNull();
          expect(refreshBody.contains(within(refreshToast as HTMLElement).getByRole('button', { name: '重试刷新' }))).toBe(true);
          expect(refreshBody.contains(refreshClose)).toBe(false);
          fireEvent.click(screen.getAllByRole('button', { name: '收起会话列表' })[0]);
          expect(screen.getByText('会话已删除，但列表刷新失败。')).toBeInTheDocument();
        }
      } else {
        expect(resetToDraft).not.toHaveBeenCalled();
        expect(screen.getByText('open transcript')).toBeInTheDocument();
        if (outcome === 'delete-fails') expect(await screen.findByRole('alert')).toHaveTextContent('会话仍然保留');
      }
    },
  );

  it.each([false, true])('the delete dialog sends forget_long_term only when its option is ticked (%s)', async (forget) => {
    wsSpies.realHistory = true;
    wsSpies.useAmadeusWS.mockImplementation(() => ({
      status: 'READY', messages: [], isThinking: false, isSynthesizing: false,
      emotion: 'neutral', sendChat: vi.fn(), stopVoice: vi.fn(), cancelTurn: vi.fn(), updateConfig: vi.fn(),
      resetToDraft: vi.fn(), reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
    }));
    const sourceFetch = globalThis.fetch;
    const deleteUrls: string[] = [];
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') {
        deleteUrls.push(String(input));
        return Promise.resolve({ ok: true, status: 200 } as Response);
      }
      return sourceFetch(input, init);
    }));
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    fireEvent.click(screen.getAllByRole('button', { name: '展开会话列表' })[0]);
    await screen.findByText('Default Conversation');
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 Default Conversation' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '删除 Default Conversation' }));
    expect(screen.getByText(BACKUP_RESIDUE_NOTE)).toBeInTheDocument();
    const option = screen.getByRole('checkbox', { name: /^同时忘掉只在这段对话里提过的事/ });
    expect(option).not.toBeChecked();
    if (forget) fireEvent.click(option);
    fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
    await waitFor(() => expect(deleteUrls).toHaveLength(1));
    expect(deleteUrls[0].includes('forget_long_term=true')).toBe(forget);
  });

  it('requests an in-place worldline draft switch when the parent worldline changes', async () => {
    const onWorldlineChange = vi.fn();
    const { rerender } = render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );

    rerender(
      <Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );

    await waitFor(() => expect(wsSpies.switchWorldline).toHaveBeenCalledWith('beta'));
  });

  it('dispatches at shift start, retains source draft, and publishes once without a prop-effect resend', async () => {
    const context = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: vi.fn() });
    const sourceFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => (
      String(input).includes('worldline=beta')
        ? new Promise<Response>(() => {})
        : sourceFetch(input, init)
    )));
    const onWorldlineChange = vi.fn();
    const { rerender, container, unmount } = render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Default Conversation')).toBeTruthy());
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: 'source draft' } });
    fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
    fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
    expect(wsSpies.switchWorldline).toHaveBeenCalledTimes(1);
    const [target, requestId] = wsSpies.switchWorldline.mock.calls[0];
    expect(target).toBe('beta');
    expect(container.querySelector('.ws2')?.getAttribute('data-wl')).toBe('sg');
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('source draft');
    expect(onWorldlineChange).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onWorldlineChange).not.toHaveBeenCalled();
    const latest = wsSpies.useAmadeusWS.mock.lastCall![0];
    await act(async () => latest.onWorldlineSwitched({ worldline: 'beta', requestId }));
    expect(onWorldlineChange).toHaveBeenCalledExactlyOnceWith('beta');
    rerender(<Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
    expect(wsSpies.switchWorldline).toHaveBeenCalledTimes(1);
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('');
    expect(screen.queryByText('Default Conversation')).toBeNull();
    unmount();
    context.mockRestore();
    Reflect.deleteProperty(HTMLElement.prototype, 'animate');
  });

  it('keeps each worldline’s unsent draft on its own line', async () => {
    const onWorldlineChange = vi.fn();
    const { rerender } = render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );
    const box = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(box(), { target: { value: 'SG 草稿' } });

    rerender(<Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
    await waitFor(() => expect(box().value).toBe(''));
    fireEvent.change(box(), { target: { value: 'β 草稿' } });

    rerender(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
    await waitFor(() => expect(box().value).toBe('SG 草稿'));
  });

  it('rolls the parent worldline back after a correlated switch failure without resending', async () => {
    const onWorldlineChange = vi.fn();
    const { rerender } = render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );
    rerender(
      <Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );
    await waitFor(() => expect(wsSpies.switchWorldline).toHaveBeenCalledTimes(1));
    const calls = wsSpies.useAmadeusWS.mock.calls;
    const latest = calls[calls.length - 1]?.[0] as {
      onWorldlineSwitchError?: (details: { worldline: 'beta'; code: string }) => void;
    };

    act(() => latest.onWorldlineSwitchError?.({ worldline: 'beta', code: 'switch_failed' }));
    expect(onWorldlineChange).toHaveBeenCalledWith('steins_gate');

    rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
    );
    expect(wsSpies.switchWorldline).toHaveBeenCalledTimes(1);
  });

  it('does not let a late old-worldline conversation response overwrite the new list', async () => {
    let resolveSg!: (value: Response) => void;
    let resolveBeta!: (value: Response) => void;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return Promise.resolve({ ok: true, json: async () => [] } as Response);
      }
      if (url.includes('/api/conversations?') && url.includes('worldline=steins_gate')) {
        return new Promise<Response>((resolve) => { resolveSg = resolve; });
      }
      if (url.includes('/api/conversations?') && url.includes('worldline=beta')) {
        return new Promise<Response>((resolve) => { resolveBeta = resolve; });
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    const { queryByText, rerender } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    await waitFor(() => expect(resolveSg).toBeTypeOf('function'));
    rerender(
      <Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    await waitFor(() => expect(resolveBeta).toBeTypeOf('function'));

    await act(async () => {
      resolveBeta({
        ok: true,
        json: async () => [{ id: 'beta-1', title: 'Beta History' }],
      } as Response);
    });
    await waitFor(() => expect(queryByText('Beta History')).not.toBeNull());

    await act(async () => {
      resolveSg({
        ok: true,
        json: async () => [{ id: 'sg-1', title: 'SG History' }],
      } as Response);
    });
    expect(queryByText('Beta History')).not.toBeNull();
    expect(queryByText('SG History')).toBeNull();
  });

  it('scrolls the transcript to the latest thinking area when sending from history', async () => {
    const sendChat = vi.fn(() => true);
    wsSpies.useAmadeusWS.mockImplementation((_params: unknown) => {
      return {
        status: 'READY',
        messages: [{ id: 'old', role: 'assistant', content: '旧消息' }],
        isThinking: false,
        isSynthesizing: false,
        emotion: 'neutral',
        sendChat,
        stopVoice: vi.fn(),
        cancelTurn: vi.fn(),
        sendDebugTts: vi.fn(),
        updateConfig: vi.fn(),
        reconnect: wsSpies.reconnect,
        switchConversation: wsSpies.switchConversation,
        switchWorldline: wsSpies.switchWorldline,
        wsRef: { current: null },
      };
    });
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const viewport = await waitFor(() => {
      const element = container.querySelector<HTMLElement>('.terminal-chat-viewport');
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    Object.defineProperty(viewport, 'scrollHeight', { configurable: true, value: 900 });
    viewport.scrollTop = 100;

    const input = container.querySelector<HTMLInputElement>('.chat-input-field');
    expect(input).not.toBeNull();
    expect(input?.disabled).toBe(false);
    fireEvent.change(input as HTMLInputElement, { target: { value: '新消息' } });
    const form = input?.closest('form');
    expect(form).not.toBeNull();
    fireEvent.submit(form as HTMLFormElement);

    expect(sendChat).toHaveBeenCalledWith('新消息', undefined, expect.any(Function));
    expect(viewport.scrollTop).toBe(900);
  });
});


function mockStreamingAssistant(overrides: {
  isThinking?: boolean;
  isTurnActive?: boolean;
  isSynthesizing?: boolean;
  activeTool?: string | null;
  activeNotice?: string | null;
  streaming?: boolean;
} = {}) {
  const {
    isThinking = false,
    isSynthesizing = false,
    activeTool = null,
    activeNotice = null,
    streaming = true,
    isTurnActive,
  } = overrides;
  const cancelTurn = vi.fn();
  // Return a concrete value so the module mock's `override || default` path uses it.
  wsSpies.useAmadeusWS.mockReturnValue({
    status: 'READY',
    messages: [{
      id: 'assist_turn',
      role: 'assistant',
      content: streaming ? '' : '完了。',
      translation: streaming ? '' : '完成。',
      streaming,
      segments: [],
    }],
    isThinking,
    isTurnActive,
    isSynthesizing,
    activeTool,
    activeNotice,
    emotion: 'neutral',
    sendChat: vi.fn(),
    stopVoice: vi.fn(),
    cancelTurn,
    sendDebugTts: vi.fn(),
    updateConfig: vi.fn(),
    reconnect: wsSpies.reconnect,
    switchConversation: wsSpies.switchConversation,
    switchWorldline: wsSpies.switchWorldline,
    wsRef: { current: null },
  });
  return { cancelTurn };
}


describe('Workstation Q14 activity operation labels', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  it('renders Title Case Web Search when activeTool is web_search', async () => {
    mockStreamingAssistant({ isThinking: true, activeTool: 'web_search' });
    const { getByTestId, queryByText } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(getByTestId('activity-operation-label')).toHaveTextContent('正在搜索网页');
    });
    expect(queryByText(/^Thinking/)).toBeNull();
  });

  it('falls back to Thinking when there is no activeTool', async () => {
    mockStreamingAssistant({ isThinking: true, activeTool: null });
    const { getByTestId } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(getByTestId('activity-operation-label')).toHaveTextContent('思考中');
    });
  });

  it('keeps the synthesizing voice label when synthesizing without thinking', async () => {
    mockStreamingAssistant({ isThinking: false, isSynthesizing: true, activeTool: null });
    const { getAllByText, queryByTestId } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(getAllByText('正在合成语音…').length).toBeGreaterThan(0);
    });
    expect(queryByTestId('activity-operation-label')).toBeNull();
  });

  it('keeps typing open, blocks send, and turns SendKey into Stop while sentences stream with TTS off', async () => {
    const { cancelTurn } = mockStreamingAssistant({ isThinking: false, isTurnActive: true, isSynthesizing: false });
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLTextAreaElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLTextAreaElement;
    });
    expect(input.disabled).toBe(false);
    expect(screen.queryByTestId('activity-operation-label')).toBeNull();
    expect(screen.queryByRole('button', { name: '停止本轮' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '停止回复（Esc）' }));
    expect(cancelTurn).toHaveBeenCalledTimes(1);
  });

  it('hides the activity label after the turn is no longer streaming', async () => {
    mockStreamingAssistant({
      isThinking: false,
      isSynthesizing: false,
      activeTool: null,
      streaming: false,
    });
    const { queryByTestId, queryAllByText } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(queryByTestId('activity-operation-label')).toBeNull();
      expect(queryAllByText('正在合成语音…')).toHaveLength(0);
    });
  });
});


function mockReadyChat(overrides: {
  isThinking?: boolean;
  isSynthesizing?: boolean;
  sendChat?: ReturnType<typeof vi.fn>;
  stopVoice?: ReturnType<typeof vi.fn>;
} = {}) {
  const sendChat = overrides.sendChat ?? vi.fn();
  const stopVoice = overrides.stopVoice ?? vi.fn();
  wsSpies.useAmadeusWS.mockReturnValue({
    status: 'READY',
    messages: [{
      id: 'assist_done',
      role: 'assistant',
      content: '完了。',
      translation: '完成。',
      streaming: false,
      segments: [],
    }],
    isThinking: overrides.isThinking ?? false,
    isSynthesizing: overrides.isSynthesizing ?? false,
    activeTool: null,
    activeNotice: null,
    emotion: 'neutral',
    sendChat,
    stopVoice,
    cancelTurn: vi.fn(),
    sendDebugTts: vi.fn(),
    updateConfig: vi.fn(),
    reconnect: wsSpies.reconnect,
    switchConversation: wsSpies.switchConversation,
    switchWorldline: wsSpies.switchWorldline,
    wsRef: { current: null },
  });
  return { sendChat, stopVoice };
}


describe('Workstation UX-PLAYBACK-SEND-01 send while voice plays', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  it.each(['click', 'Enter'])('blocks an overlong message on %s without send side effects', async (method) => {
    audioSpies.isPlaying = true;
    const { sendChat, stopVoice } = mockReadyChat();
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const input = screen.getByRole('textbox', { name: '输入消息' });
    const text = '字'.repeat(8001);
    fireEvent.change(input, { target: { value: text } });
    expect(screen.getByRole('alert')).toHaveTextContent('消息太长了，请分几次发（上限 8000 字）。');
    vi.mocked(audioService.playSFX).mockClear();

    if (method === 'click') fireEvent.click(screen.getByRole('button', { name: '发送', exact: true }));
    else fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    expect(sendChat).not.toHaveBeenCalled();
    expect(stopVoice).not.toHaveBeenCalled();
    expect(audioSpies.stopAll).not.toHaveBeenCalled();
    expect(audioService.playSFX).not.toHaveBeenCalled();
    expect(input).toHaveValue(text);
  });

  it('puts the length warning on screen in the same commit that holds the overlong text', () => {
    mockReadyChat();
    const warned: boolean[] = [];
    render(
      <Profiler
        id="workstation"
        onRender={() => {
          const field = document.querySelector<HTMLTextAreaElement>('textarea[aria-label="输入消息"]');
          if (field && [...field.value].length > 8000) warned.push(document.querySelector('[role="alert"]') !== null);
        }}
      >
        <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />
      </Profiler>,
    );
    fireEvent.change(screen.getByRole('textbox', { name: '输入消息' }), { target: { value: '字'.repeat(8001) } });
    expect(warned.length).toBeGreaterThan(0);
    expect(warned).not.toContain(false);
  });

  it.each(['字', '🙂'])('removes the length warning and sends 8000 %s code points after trimming', async (character) => {
    const sendChat = vi.fn(() => true);
    mockReadyChat({ sendChat });
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    const input = screen.getByRole('textbox', { name: '输入消息' });
    fireEvent.change(input, { target: { value: character.repeat(8001) } });
    expect(screen.getByRole('alert')).toHaveTextContent('消息太长了，请分几次发（上限 8000 字）。');
    const text = character.repeat(8000);
    fireEvent.change(input, { target: { value: `  ${text}\n ` } });
    // The warning leaves the slot at once for assistive tech; its short fade may still be on screen.
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    expect(sendChat).toHaveBeenCalledExactlyOnceWith(text, undefined, expect.any(Function));
    expect(input).toHaveValue('');
  });

  it('keeps input and SEND enabled when only previous voice is still playing', async () => {
    audioSpies.isPlaying = true;
    mockReadyChat();
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    const input = await waitFor(() => {
      const element = container.querySelector<HTMLInputElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLInputElement;
    });
    const send = container.querySelector<HTMLButtonElement>('button[aria-label="发送"]');
    expect(input.disabled).toBe(false);
    expect(send?.disabled).toBe(true); // empty input still blocks send

    fireEvent.change(input, { target: { value: '下一句' } });
    expect(send?.disabled).toBe(false);
  });

  it('stops client playback and voice then sends when submitting while playing', async () => {
    audioSpies.isPlaying = true;
    const order: string[] = [];
    const sendChat = vi.fn(() => { order.push('sendChat'); });
    const stopVoice = vi.fn(() => { order.push('stopVoice'); });
    audioSpies.stopAll.mockImplementation(() => { order.push('stopAll'); });
    mockReadyChat({ sendChat, stopVoice });

    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLInputElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLInputElement;
    });
    fireEvent.change(input, { target: { value: '新回合' } });
    fireEvent.submit(input.closest('form') as HTMLFormElement);

    expect(order).toEqual(['stopAll', 'stopVoice', 'sendChat']);
    expect(sendChat).toHaveBeenCalledWith('新回合', undefined, expect.any(Function));
  });

  it('does not stop voice or send on blank submit while playing', async () => {
    audioSpies.isPlaying = true;
    const { sendChat, stopVoice } = mockReadyChat();
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLInputElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLInputElement;
    });
    fireEvent.change(input, { target: { value: '   ' } });
    fireEvent.submit(input.closest('form') as HTMLFormElement);

    expect(audioSpies.stopAll).not.toHaveBeenCalled();
    expect(stopVoice).not.toHaveBeenCalled();
    expect(sendChat).not.toHaveBeenCalled();
  });

  it('allows drafting while thinking but blocks submission and turns SendKey into Stop', async () => {
    audioSpies.isPlaying = false;
    const { sendChat } = mockReadyChat({ isThinking: true });
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLTextAreaElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLTextAreaElement;
    });
    expect(input.disabled).toBe(false);
    fireEvent.change(input, { target: { value: '被挡住' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.submit(input.closest('form') as HTMLFormElement);
    expect(sendChat).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '停止回复（Esc）' })).toBeEnabled();
    expect(container.querySelector<HTMLButtonElement>('button[aria-label="发送"]')).toBeNull();
  });

  it('allows drafting while synthesizing but blocks submission and turns SendKey into Stop', async () => {
    audioSpies.isPlaying = false;
    const { sendChat } = mockReadyChat({ isSynthesizing: true });
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLTextAreaElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLTextAreaElement;
    });
    expect(input.disabled).toBe(false);
    fireEvent.change(input, { target: { value: '合成中' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.submit(input.closest('form') as HTMLFormElement);
    expect(sendChat).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '停止回复（Esc）' })).toBeEnabled();
    expect(container.querySelector<HTMLButtonElement>('button[aria-label="发送"]')).toBeNull();
  });

  it('sends normally without stop when nothing is playing', async () => {
    audioSpies.isPlaying = false;
    const { sendChat, stopVoice } = mockReadyChat();
    const { container } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const input = await waitFor(() => {
      const element = container.querySelector<HTMLInputElement>('.chat-input-field');
      expect(element).not.toBeNull();
      return element as HTMLInputElement;
    });
    fireEvent.change(input, { target: { value: '普通发送' } });
    fireEvent.submit(input.closest('form') as HTMLFormElement);

    expect(audioSpies.stopAll).not.toHaveBeenCalled();
    expect(stopVoice).not.toHaveBeenCalled();
    expect(sendChat).toHaveBeenCalledWith('普通发送', undefined, expect.any(Function));
  });
});


describe('Workstation UX-ERROR-SURFACE-01 switch vs TTS errors', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  function mountWithReadyCallbacks() {
    let params: {
      onConversationSwitchError?: (details: { conversationId: string; code: string }) => void;
      onWorldlineSwitchError?: (details: { worldline: 'steins_gate' | 'beta'; code: string }) => void;
      onAudioDegraded?: (reason: string) => void;
    } = {};
    wsSpies.useAmadeusWS.mockImplementation((p: unknown) => {
      params = p as typeof params;
      return {
        status: 'READY',
        messages: [],
        isThinking: false,
        isSynthesizing: false,
        activeTool: null,
        activeNotice: null,
        emotion: 'neutral',
        sendChat: vi.fn(),
        stopVoice: vi.fn(),
        cancelTurn: vi.fn(),
        sendDebugTts: vi.fn(),
        updateConfig: vi.fn(),
        reconnect: wsSpies.reconnect,
        switchConversation: wsSpies.switchConversation,
        switchWorldline: wsSpies.switchWorldline,
        wsRef: { current: null },
      };
    });
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    return { ...view, getParams: () => params };
  }

  it('shows a Session label without TTS prefix on conversation switch error', async () => {
    const { getByTestId, queryByText, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onConversationSwitchError).toBeTypeOf('function'));

    act(() => {
      getParams().onConversationSwitchError?.({
        conversationId: 'missing',
        code: 'conversation_not_found',
      });
    });

    await waitFor(() => {
      // B05: said in words, without the code.
      expect(getByTestId('session-error-toast')).toHaveTextContent('这段对话已经不在了，可能已在别处删除。');
      expect(getByTestId('session-error-toast')).not.toHaveTextContent('conversation_not_found');
    });
    expect(queryByText(/TTS ·/)).toBeNull();
    expect(queryByText(/> TTS /)).toBeNull();
  });

  it('shows a Worldline label without TTS prefix on worldline switch error', async () => {
    const { getByTestId, queryByText, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onWorldlineSwitchError).toBeTypeOf('function'));

    act(() => {
      getParams().onWorldlineSwitchError?.({
        worldline: 'beta',
        code: 'switch_failed',
      });
    });

    await waitFor(() => {
      expect(getByTestId('session-error-toast')).toHaveTextContent('世界线切换失败');
    });
    expect(getByTestId('session-error-toast')).not.toHaveTextContent('switch_failed');
    expect(queryByText(/TTS ·/)).toBeNull();
  });

  it('keeps a worldline failure until dismissed and explains a known code in plain words', async () => {
    const { getByTestId, queryByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onWorldlineSwitchError).toBeTypeOf('function'));
    vi.useFakeTimers();
    try {
      act(() => { getParams().onWorldlineSwitchError?.({ worldline: 'beta', code: 'connection_closed' }); });
      const toast = getByTestId('session-error-toast');
      expect(toast).toHaveTextContent('跃迁途中和本地服务断开了');
      expect(toast).not.toHaveTextContent('connection_closed');
      act(() => { vi.advanceTimersByTime(6000); });
      expect(queryByTestId('session-error-toast')).not.toBeNull();
      fireEvent.click(within(getByTestId('session-error-toast')).getByRole('button', { name: '知道了' }));
      expect(queryByTestId('session-error-toast')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('still shows TTS prefix for real audio degradation', async () => {
    const { getByTestId, queryByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onAudioDegraded).toBeTypeOf('function'));

    act(() => {
      getParams().onAudioDegraded?.('service_error');
    });

    await waitFor(() => {
      expect(getByTestId('audio-error-toast')).toHaveTextContent('语音服务暂时不可用');
    });
    expect(queryByTestId('session-error-toast')).toBeNull();
  });

  it('does not write switch errors into the TTS audioError surface', async () => {
    const { getByTestId, queryByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onAudioDegraded).toBeTypeOf('function'));

    act(() => {
      getParams().onAudioDegraded?.('service_error');
    });
    await waitFor(() => {
      expect(getByTestId('audio-error-toast')).toBeTruthy();
    });

    act(() => {
      getParams().onConversationSwitchError?.({
        conversationId: 'x',
        code: 'conversation_not_found',
      });
    });

    await waitFor(() => {
      expect(getByTestId('session-error-toast')).toHaveTextContent('这段对话已经不在了');
    });
    // Real TTS error remains; switch error did not replace it.
    expect(getByTestId('audio-error-toast')).toHaveTextContent('语音服务暂时不可用');
    expect(queryByTestId('session-error-toast')).not.toBeNull();
  });

  it('B07 & T32: error toasts stay until manually closed and play exit presence, while info toasts auto-dismiss at 4s with exit presence', async () => {
    const { container, getByTestId, queryByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onAudioDegraded).toBeTypeOf('function'));
    vi.useFakeTimers();
    try {
      // Trigger both a session error toast and a TTS error toast.
      act(() => {
        getParams().onConversationSwitchError?.({ conversationId: 'c1', code: 'conversation_not_found' });
        getParams().onAudioDegraded?.('service_error');
      });
      expect(getByTestId('session-error-toast')).toBeInTheDocument();
      expect(getByTestId('audio-error-toast')).toBeInTheDocument();

      // Advance well past old 5s timeout: both error toasts MUST remain visible (B07).
      act(() => { vi.advanceTimersByTime(10_000); });
      expect(queryByTestId('session-error-toast')).not.toBeNull();
      expect(queryByTestId('audio-error-toast')).not.toBeNull();

      // Manually close session error toast -> enters inert leaving presence (T32).
      fireEvent.click(within(getByTestId('session-error-toast')).getByRole('button', { name: '关闭提示' }));
      expect(queryByTestId('session-error-toast')).toBeNull();
      const leavingToast = container.querySelector('.ws2-toasts .am-toast.leaving');
      expect(leavingToast).not.toBeNull();
      expect(leavingToast).toHaveAttribute('data-presence', 'leaving');
      expect(leavingToast).toHaveAttribute('inert');
      act(() => {
        for (const type of ['animationend', 'webkitAnimationEnd']) {
          leavingToast!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'amadeus-toast-out' }));
        }
      });
      expect(container.querySelector('.ws2-toasts .am-toast.leaving')).toBeNull();

      // Manually close TTS error toast as well.
      fireEvent.click(within(getByTestId('audio-error-toast')).getByRole('button', { name: '关闭提示' }));
      expect(queryByTestId('audio-error-toast')).toBeNull();
      act(() => { vi.advanceTimersByTime(500); });

      // Info toast auto-dismisses after 4000ms and plays exit presence.
      act(() => { getParams().onAudioDegraded?.('action_only'); });
      const infoToast = getByTestId('audio-error-toast');
      expect(infoToast).toHaveClass('info');
      act(() => { vi.advanceTimersByTime(3999); });
      expect(queryByTestId('audio-error-toast')).not.toBeNull();
      act(() => { vi.advanceTimersByTime(1); });
      expect(queryByTestId('audio-error-toast')).toBeNull();
      const leavingInfo = container.querySelector('.ws2-toasts .audio-error-toast.info.leaving');
      expect(leavingInfo).not.toBeNull();
      expect(leavingInfo).toHaveAttribute('data-presence', 'leaving');
      act(() => {
        for (const type of ['animationend', 'webkitAnimationEnd']) {
          leavingInfo!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'amadeus-toast-out' }));
        }
      });
      expect(container.querySelector('.ws2-toasts .audio-error-toast.info.leaving')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('T31: cancelling unplug ConfirmDialog keeps inert leaving dialog until ws2-dialog-out ends', async () => {
    const { container } = mountWithReadyCallbacks();
    const unplugBtn = await screen.findByRole('button', { name: '断开连接' });
    fireEvent.click(unplugBtn);
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));

    expect(screen.queryByRole('alertdialog')).toBeNull();
    const scrim = container.querySelector('.ws2-dialog-scrim.leaving');
    expect(scrim).not.toBeNull();
    expect(scrim).toHaveAttribute('data-presence', 'leaving');
    expect(scrim).toHaveAttribute('inert');

    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        scrim!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'ws2-dialog-out' }));
      }
    });
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
  });

  it('P2 B07: info notices never overwrite or start an auto-dismiss timer on persistent error toasts (audio & asset-pack)', async () => {
    let deleteCount = 0;
    let packInstalledState = true;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers') {
        return new Response(JSON.stringify([{ id: 'deepseek', display_name: 'DeepSeek', default_model: 'deepseek-flash', configured: true, credential_required: true }]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.startsWith('/api/conversations') && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url === '/api/search/settings') {
        return new Response(JSON.stringify({ active_provider: 'tavily', configured: false, providers: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/data/asset-pack') && init?.method === 'DELETE') {
        deleteCount += 1;
        if (deleteCount === 1) {
          return new Response(JSON.stringify({ detail: { code: 'uninstall_failed', message: '卸载素材包失败。' } }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        packInstalledState = false;
        return new Response(JSON.stringify({
          installed: false,
          complete: false,
          movable: true,
          path: '/tmp/pack',
          source: 'data_dir',
          name: null,
          version: null,
          size_bytes: 0,
          required_count: 34,
          present_count: 0,
          missing_files: ['assets/images/kurisu_normal1.png'],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      if (url.includes('/api/data/asset-pack')) {
        return new Response(JSON.stringify({
          installed: packInstalledState,
          complete: packInstalledState,
          movable: true,
          path: '/tmp/pack',
          source: 'data_dir',
          name: packInstalledState ? 'Optional Pack' : null,
          version: packInstalledState ? '1.0.0' : null,
          size_bytes: packInstalledState ? 1024 : 0,
          required_count: 34,
          present_count: packInstalledState ? 34 : 0,
          missing_files: packInstalledState ? [] : ['assets/images/kurisu_normal1.png'],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);
    const { getByTestId, queryByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onAudioDegraded).toBeTypeOf('function'));

    // 1. Asset-pack channel: trigger persistent uninstall error, then ephemeral uninstall-success info.
    fireEvent.click(screen.getByRole('button', { name: /系统设置/ }));
    fireEvent.click(screen.getByRole('button', { name: /角色与对话/ }));
    const removeBtn = await screen.findByRole('button', { name: '卸载素材包' });
    fireEvent.click(removeBtn);
    const confirmDialog = screen.getByRole('alertdialog', { name: '卸载原版素材包' });
    fireEvent.click(within(confirmDialog).getByRole('button', { name: '确认卸载' }));
    await waitFor(() => expect(getByTestId('asset-pack-toast')).toBeInTheDocument());
    const assetErrorText = getByTestId('asset-pack-toast').textContent ?? '';

    // Retry confirm succeeds under fake timers so the 4s auto-dismiss timer is captured cleanly.
    vi.useFakeTimers();
    try {
      fireEvent.click(within(confirmDialog).getByRole('button', { name: '确认卸载' }));
      await act(async () => {
        for (let i = 0; i < 6; i += 1) await Promise.resolve();
      });
      expect(getByTestId('asset-pack-info-toast')).toHaveTextContent('原版素材包已卸载。');
      expect(getByTestId('asset-pack-toast').textContent).toBe(assetErrorText);

      // 2. Audio channel: trigger persistent service_error, then ephemeral action_only info.
      act(() => {
        getParams().onAudioDegraded?.('service_error');
      });
      expect(getByTestId('audio-error-toast')).toHaveTextContent('语音服务暂时不可用');
      expect(getByTestId('audio-error-toast')).not.toHaveTextContent('TTS');

      act(() => {
        getParams().onAudioDegraded?.('action_only');
      });
      // Persistent error stays untouched while info renders in its own ephemeral slot.
      expect(getByTestId('audio-error-toast')).not.toHaveTextContent('TTS');
      expect(getByTestId('audio-info-toast')).toHaveTextContent('这句是动作描写，不朗读。');

      // Advance past 4s: both info toasts auto-dismiss, both persistent error toasts remain!
      act(() => { vi.advanceTimersByTime(10_000); });
      expect(queryByTestId('audio-info-toast')).toBeNull();
      expect(queryByTestId('asset-pack-info-toast')).toBeNull();
      expect(getByTestId('audio-error-toast')).toHaveTextContent('语音服务暂时不可用');
      expect(getByTestId('audio-error-toast')).not.toHaveTextContent('TTS');
      expect(getByTestId('asset-pack-toast').textContent).toBe(assetErrorText);

      // Manual close dismisses both persistent error toasts.
      fireEvent.click(within(getByTestId('audio-error-toast')).getByRole('button', { name: '关闭提示' }));
      fireEvent.click(within(getByTestId('asset-pack-toast')).getByRole('button', { name: '关闭提示' }));
      expect(queryByTestId('audio-error-toast')).toBeNull();
      expect(queryByTestId('asset-pack-toast')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('P1 B07: error toasts keep their copy inside .ws2-toast-body, the code off the screen, and pin .ws2-toast-close as a right-side sibling', async () => {
    const { getByTestId, getParams } = mountWithReadyCallbacks();
    await waitFor(() => expect(getParams().onAudioDegraded).toBeTypeOf('function'));

    act(() => {
      getParams().onAudioDegraded?.('service_error');
      // A code without a sentence of its own is kept for a bug report in the sentence's hover tip, not on the screen.
      getParams().onConversationSwitchError?.({ conversationId: 'c1', code: 'history_store_locked' });
    });

    for (const testId of ['audio-error-toast', 'session-error-toast'] as const) {
      const toast = getByTestId(testId);
      const body = toast.querySelector(':scope > .ws2-toast-body');
      const closeBtn = toast.querySelector(':scope > button.ws2-toast-close');
      expect(body).not.toBeNull();
      expect(closeBtn).not.toBeNull();
      expect(body!.querySelector('.audio-error-msg')).not.toBeNull();
      expect(body!.querySelector('.ws2-toast-code, code')).toBeNull();
      expect(body!.querySelector('.audio-error-msg')).toHaveAttribute('data-code', testId === 'audio-error-toast' ? 'service_error' : 'history_store_locked');
      expect(body).not.toHaveTextContent(testId === 'audio-error-toast' ? 'service_error' : 'history_store_locked');
      expect(body!.contains(closeBtn)).toBe(false);
    }
  });
});


type ScrollMetrics = {
  scrollHeight: number;
  clientHeight: number;
  scrollTop: number;
};

function attachScrollMetrics(el: HTMLElement, metrics: ScrollMetrics) {
  Object.defineProperty(el, 'scrollHeight', {
    configurable: true,
    get: () => metrics.scrollHeight,
  });
  Object.defineProperty(el, 'clientHeight', {
    configurable: true,
    get: () => metrics.clientHeight,
  });
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => metrics.scrollTop,
    set: (value: number) => {
      metrics.scrollTop = value;
    },
  });
  el.scrollTo = vi.fn((options?: ScrollToOptions | number) => {
    if (typeof options === 'number') {
      metrics.scrollTop = options;
      return;
    }
    if (options && typeof options.top === 'number') {
      metrics.scrollTop = options.top;
    }
  }) as typeof el.scrollTo;
}

describe('Workstation UX-TRANSCRIPT-FOLLOW-01 conditional stick + jump', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  function mountFollowHarness(initialMessages: Array<Record<string, unknown>>) {
    const state = {
      messages: initialMessages,
      isThinking: false,
    };
    wsSpies.useAmadeusWS.mockImplementation(() => ({
      status: 'READY',
      messages: state.messages,
      isThinking: state.isThinking,
      isSynthesizing: false,
      activeTool: null,
      activeNotice: null,
      emotion: 'neutral',
      sendChat: vi.fn(),
      stopVoice: vi.fn(),
      cancelTurn: vi.fn(),
      sendDebugTts: vi.fn(),
      updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect,
      switchConversation: wsSpies.switchConversation,
      switchWorldline: wsSpies.switchWorldline,
      wsRef: { current: null },
    }));
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    return { ...view, state };
  }

  it('auto-follows new segments when the user is near the bottom', async () => {
    const { getByTestId, state, rerender } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 600 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);

    state.messages = [
      ...state.messages,
      { id: 'm2', role: 'assistant', content: '二段。', streaming: true, segments: [{ id: 0, ja: '二段。', zh: '二段。' }] },
    ];
    metrics.scrollHeight = 1200;
    rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(metrics.scrollTop).toBe(1200);
    });
  });

  it('does not force-follow when the user has scrolled up', async () => {
    const { getByTestId, state, rerender } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 80 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);

    state.messages = [
      ...state.messages,
      { id: 'm2', role: 'assistant', content: '二段。', streaming: true, segments: [] },
    ];
    state.isThinking = true;
    metrics.scrollHeight = 1200;
    rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(metrics.scrollTop).toBe(80);
    });
  });

  it('resumes auto-follow after the user returns to the bottom', async () => {
    const { getByTestId, state, rerender } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 40 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);

    metrics.scrollTop = 600;
    fireEvent.scroll(viewport);

    state.messages = [
      ...state.messages,
      { id: 'm2', role: 'assistant', content: '二段。', streaming: true, segments: [] },
    ];
    metrics.scrollHeight = 1100;
    rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );

    await waitFor(() => {
      expect(metrics.scrollTop).toBe(1100);
    });
  });

  it('shows the jump button when scrolled away with overflow, and hides at the bottom', async () => {
    const { getByTestId, queryByTestId } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
      { id: 'm2', role: 'assistant', content: '二段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 40 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);

    await waitFor(() => {
      expect(getByTestId('jump-to-latest')).toBeTruthy();
    });

    metrics.scrollTop = 600;
    fireEvent.scroll(viewport);
    await waitFor(() => {
      expect(queryByTestId('jump-to-latest')).toBeNull();
    });
  });

  it('jumps to latest on click and restores follow for later segments', async () => {
    const { getByTestId, state, rerender } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 20 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);
    const jump = await waitFor(() => getByTestId('jump-to-latest'));
    fireEvent.click(jump);

    await waitFor(() => {
      expect(metrics.scrollTop).toBe(900);
    });

    state.messages = [
      ...state.messages,
      { id: 'm2', role: 'assistant', content: '二段。', streaming: true, segments: [] },
    ];
    metrics.scrollHeight = 1300;
    rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    await waitFor(() => {
      expect(metrics.scrollTop).toBe(1300);
    });
  });

  it('hides jump control for empty transcripts and non-overflowing content', async () => {
    const empty = mountFollowHarness([]);
    await waitFor(() => empty.getByTestId('transcript-viewport'));
    expect(empty.queryByTestId('jump-to-latest')).toBeNull();
    empty.unmount();

    const short = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '短。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => short.getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 200, clientHeight: 300, scrollTop: 0 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);
    expect(short.queryByTestId('jump-to-latest')).toBeNull();
  });

  it('lays the composer bar out as one phrase: the model, its level beside it, then the voice key; no ability marks', async () => {
    const { getByRole, queryByRole } = mountFollowHarness([]);
    const bar = await waitFor(() => getByRole('toolbar', { name: '输入工具' }));
    await waitFor(() => expect(within(bar).getByRole('button', { name: '模型' })).toBeInTheDocument());
    const names = within(bar).getAllByRole('button').map((button) => button.getAttribute('aria-label'));
    const model = names.indexOf('模型');
    expect(names.slice(model)).toEqual(names.includes('思考') ? ['模型', '思考', '语音输入'] : ['模型', '语音输入']);
    expect(queryByRole('button', { name: '能力' })).toBeNull();
  });

  it('says nothing in words on the way down, and lights it when something new arrives below (U 12-21)', async () => {
    const { getByTestId, state, rerender } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 20 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);
    const jump = await waitFor(() => getByTestId('jump-to-latest'));
    expect(jump).toHaveAccessibleName('跳到最新');
    expect(jump).toHaveTextContent(/^$/);
    expect(jump).not.toHaveAttribute('aria-description');

    state.messages = [
      ...state.messages,
      { id: 'm2', role: 'assistant', content: '二段。', streaming: true, segments: [] },
    ];
    metrics.scrollHeight = 1300;
    rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await waitFor(() => expect(getByTestId('jump-to-latest')).toHaveAttribute('aria-description', '下面有新消息'));
    expect(metrics.scrollTop).toBe(20);

    fireEvent.click(getByTestId('jump-to-latest'));
    await waitFor(() => expect(metrics.scrollTop).toBe(1300));
    metrics.scrollTop = 40;
    fireEvent.scroll(viewport);
    await waitFor(() => expect(getByTestId('jump-to-latest')).not.toHaveAttribute('aria-description'));
  });

  it('activates jump-to-latest with Enter and Space', async () => {
    const { getByTestId } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 10 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);
    const jump = await waitFor(() => getByTestId('jump-to-latest'));
    expect(jump).toHaveAttribute('aria-label', '跳到最新');

    metrics.scrollTop = 10;
    fireEvent.keyDown(jump, { key: 'Enter' });
    await waitFor(() => expect(metrics.scrollTop).toBe(900));

    metrics.scrollTop = 10;
    fireEvent.scroll(viewport);
    const jumpAgain = await waitFor(() => getByTestId('jump-to-latest'));
    fireEvent.keyDown(jumpAgain, { key: ' ' });
    await waitFor(() => expect(metrics.scrollTop).toBe(900));
  });

  it('uses immediate scroll under reduced motion instead of smooth behavior', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('prefers-reduced-motion'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    const { getByTestId } = mountFollowHarness([
      { id: 'm1', role: 'assistant', content: '一段。', streaming: false, segments: [] },
    ]);
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 15 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);
    const jump = await waitFor(() => getByTestId('jump-to-latest'));
    fireEvent.click(jump);

    await waitFor(() => {
      expect(metrics.scrollTop).toBe(900);
    });
    const scrollToMock = viewport.scrollTo as unknown as ReturnType<typeof vi.fn>;
    const smoothCalls = scrollToMock.mock.calls.filter((call) => {
      const arg = call[0] as ScrollToOptions | undefined;
      return arg && arg.behavior === 'smooth';
    });
    expect(smoothCalls).toHaveLength(0);
  });

  it('keeps force-scroll on send so thinking area is revealed', async () => {
    const sendChat = vi.fn(() => true);
    wsSpies.useAmadeusWS.mockImplementation(() => ({
      status: 'READY',
      messages: [{ id: 'old', role: 'assistant', content: '旧消息', streaming: false, segments: [] }],
      isThinking: false,
      isSynthesizing: false,
      activeTool: null,
      activeNotice: null,
      emotion: 'neutral',
      sendChat,
      stopVoice: vi.fn(),
      cancelTurn: vi.fn(),
      sendDebugTts: vi.fn(),
      updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect,
      switchConversation: wsSpies.switchConversation,
      switchWorldline: wsSpies.switchWorldline,
      wsRef: { current: null },
    }));
    const { container, getByTestId } = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    const viewport = await waitFor(() => getByTestId('transcript-viewport'));
    const metrics: ScrollMetrics = { scrollHeight: 900, clientHeight: 300, scrollTop: 100 };
    attachScrollMetrics(viewport, metrics);
    fireEvent.scroll(viewport);

    const input = container.querySelector<HTMLInputElement>('.chat-input-field');
    expect(input).not.toBeNull();
    fireEvent.change(input as HTMLInputElement, { target: { value: '新消息' } });
    fireEvent.submit((input as HTMLInputElement).closest('form') as HTMLFormElement);

    expect(sendChat).toHaveBeenCalledWith('新消息', undefined, expect.any(Function));
    expect(metrics.scrollTop).toBe(900);
  });
});


describe('Workstation identity HUD label (backlog issue-2)', () => {
  // Q21: label follows the active conversation's immutable mode; unknown values fall back to okabe.
  const conversationRows = [
    {
      id: 'conv-okabe', title: 'Okabe 会话', title_source: 'auto', is_default: true,
      is_pinned: false, provider_id: 'deepseek', model_id: 'deepseek-v4-flash',
      identity_mode: 'okabe', last_active_at: '1',
    },
    {
      id: 'conv-self', title: 'Self 会话', title_source: 'manual', is_default: false,
      is_pinned: false, provider_id: 'deepseek', model_id: 'deepseek-v4-flash',
      identity_mode: 'self', last_active_at: '2',
    },
    {
      id: 'conv-missing', title: '缺失 mode 会话', title_source: 'auto', is_default: false,
      is_pinned: false, provider_id: 'deepseek', model_id: 'deepseek-v4-flash',
      last_active_at: '3',
    },
    {
      id: 'conv-unknown', title: '未知 mode 会话', title_source: 'auto', is_default: false,
      is_pinned: false, provider_id: 'deepseek', model_id: 'deepseek-v4-flash',
      identity_mode: 'kurisu', last_active_at: '4',
    },
  ];

  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    localStorage.clear();
    audioSpies.isPlaying = false;
    audioSpies.init.mockClear();
    audioSpies.playBase64.mockClear();
    audioSpies.stopAll.mockClear();
    wsSpies.reconnect.mockClear();
    wsSpies.switchConversation.mockClear();
    wsSpies.switchWorldline.mockClear();
    wsSpies.switchConversation.mockReturnValue(true);
    wsSpies.switchWorldline.mockReturnValue(true);
    wsSpies.useAmadeusWS.mockReset();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/providers') {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      if (url.startsWith('/api/conversations?')) {
        return { ok: true, status: 200, json: async () => conversationRows } as Response;
      }
      if (url === '/api/search/settings') {
        return {
          ok: true,
          status: 200,
          json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
        } as Response;
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));
  });

  function mountIdentityHarness() {
    let params: {
      onConversationSwitched?: (details: { conversationId: string }) => void;
    } = {};
    wsSpies.useAmadeusWS.mockImplementation((p: unknown) => {
      params = p as typeof params;
      return {
        status: 'READY',
        messages: [
          { id: 'user_turn', role: 'user', content: '身份标签检查' },
          { id: 'assist_turn', role: 'assistant', content: '完了。', translation: '完成。', streaming: false, segments: [] },
        ],
        isThinking: false,
        isSynthesizing: false,
        activeTool: null,
        activeNotice: null,
        emotion: 'neutral',
        sendChat: vi.fn(),
        stopVoice: vi.fn(),
        cancelTurn: vi.fn(),
        sendDebugTts: vi.fn(),
        updateConfig: vi.fn(),
        reconnect: wsSpies.reconnect,
        switchConversation: wsSpies.switchConversation,
        switchWorldline: wsSpies.switchWorldline,
        wsRef: { current: null },
      };
    });
    const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
    );
    return { ...view, getParams: () => params };
  }

  async function activate(
    view: ReturnType<typeof mountIdentityHarness>,
    conversationId: string,
  ) {
    await waitFor(() => expect(view.getParams().onConversationSwitched).toBeTypeOf('function'));
    act(() => view.getParams().onConversationSwitched?.({ conversationId }));
  }

  it('shows OKABE for an okabe conversation (S4-DS speaker contract)', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-okabe');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));
    expect(view.queryByText(/USER ID/i)).toBeNull();
    expect(view.queryByText('——')).toBeNull();
  });

  it('shows the blank-start placeholder for a self conversation', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-self');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('——'));
    expect(view.queryByText(/USER ID/i)).toBeNull();
    expect(view.queryByText('OKABE')).toBeNull();
  });

  it('falls back to OKABE when identity_mode is missing', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-missing');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));
    expect(view.queryByText('——')).toBeNull();
  });

  it('falls back to OKABE for unknown identity_mode values', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-unknown');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));
    expect(view.queryByText('——')).toBeNull();
  });

  it('updates the label when switching from okabe to self', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-okabe');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));

    await activate(view, 'conv-self');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('——'));
    expect(view.queryByText('OKABE')).toBeNull();
  });

  it('restores the OKABE label when switching back from self', async () => {
    const view = mountIdentityHarness();
    await activate(view, 'conv-self');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('——'));

    await activate(view, 'conv-okabe');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));
    expect(view.queryByText('——')).toBeNull();
  });

  it('shows the stored self name for a self conversation (Slice B)', async () => {
    localStorage.setItem('amadeus_pc_self_name', '阿伟');
    const view = mountIdentityHarness();
    await activate(view, 'conv-self');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('阿伟'));
    expect(view.queryByText('——')).toBeNull();
    expect(view.queryByText('OKABE')).toBeNull();
    expect(view.queryByText(/USER ID/i)).toBeNull();
  });

  it('never shows the self name on an okabe conversation (Slice B isolation)', async () => {
    localStorage.setItem('amadeus_pc_self_name', '阿伟');
    const view = mountIdentityHarness();
    await activate(view, 'conv-okabe');
    await waitFor(() => expect(view.queryByTestId('speaker-user')).toHaveTextContent('OKABE'));
    expect(view.queryByText('阿伟')).toBeNull();
  });

  it('hands the stored self name to the WS config chain on mount (reload retention)', async () => {
    localStorage.setItem('amadeus_pc_self_name', '阿伟');
    mountIdentityHarness();
    await waitFor(() => {
      const calls = wsSpies.useAmadeusWS.mock.calls;
      const latest = calls[calls.length - 1]?.[0] as { selfName?: string };
      expect(latest.selfName).toBe('阿伟');
    });
  });
});
