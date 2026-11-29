import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from './Workstation';

// Keep the real Workstation, ProviderControls, ModelPicker, SendKey, HistorySidebar and useAmadeusWS.
const playback = vi.hoisted(() => ({ playing: false }));
vi.mock('../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: playback.playing }),
  audioPlayer: {
    init: vi.fn(),
    playBase64: vi.fn(),
    stopAll: vi.fn(),
    hasPendingPlayback: () => false,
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
  normalizeIdentityMode: (v: unknown) => (v === 'self' ? 'self' : 'okabe'),
  loadStoredIdentityMode: () => localStorage.getItem('amadeus_pc_identity_mode') || 'okabe',
  persistIdentityMode: () => {},
  loadStoredSelfName: () => '',
  persistSelfName: () => {},
}));
vi.mock('./TtsDebugPanel', () => ({ TtsDebugPanel: () => null }));
vi.mock('./AvatarViewer', () => ({
  default: ({ emotion }: { emotion?: string }) => <div data-testid="avatar-stage" data-emotion={emotion} />,
}));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({
  BilingualMessage: ({ fallbackJa }: { fallbackJa: string }) => <span>{fallbackJa}</span>,
}));
vi.mock('./ForgetConversationModal', () => ({ ForgetConversationModal: () => null }));
vi.mock('../memory-space/MemorySpace', () => ({ MemorySpace: () => null }));

type Frame = Record<string, any>;

const DEEPSEEK_THINKING = {
  kind: 'effort',
  label: '推理强度',
  native: true,
  default: 'high',
  request_mode: 'thinking_and_effort',
  options: [
    { value: 'disabled', label: 'OFF' },
    { value: 'low', label: 'LOW' },
    { value: 'high', label: 'HIGH' },
    { value: 'max', label: 'MAX' },
  ],
  aliases: { xhigh: 'max' },
};

const OPENAI_THINKING = {
  kind: 'effort',
  label: '推理强度',
  native: true,
  default: 'medium',
  request_mode: 'openai_reasoning_effort',
  options: [
    { value: 'low', label: 'LOW' },
    { value: 'medium', label: 'MEDIUM' },
    { value: 'high', label: 'HIGH' },
  ],
};

const FLASH_MODEL = {
  id: 'deepseek-flash',
  request_id: 'deepseek-flash',
  display_name: 'DeepSeek Flash',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: DEEPSEEK_THINKING,
};

const PRO_MODEL = {
  id: 'deepseek-pro',
  request_id: 'deepseek-pro',
  display_name: 'DeepSeek Pro',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: null,
};

const LOCAL_MODEL = {
  id: 'local-default',
  request_id: 'local-default',
  display_name: 'Local Default',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: OPENAI_THINKING,
};

const OPENAI_MODEL = {
  id: 'gpt-5.6',
  request_id: 'gpt-5.6',
  display_name: 'GPT-5.6',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: OPENAI_THINKING,
};

const json = (body: unknown, status = 200) => ({
  ok: status < 400,
  status,
  clone() { return this; },
  json: async () => body,
} as Response);

interface ConvRow {
  id: string;
  title: string;
  title_source: string;
  is_default: boolean;
  is_pinned: boolean;
  is_selected: boolean;
  provider_id: string;
  model_id: string;
  identity_mode: string;
  last_active_at: string;
}

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  static autoReady = true;
  static autoSwitch = true;
  static autoRuntime = true;
  static runtimeHandler: ((ws: FakeWebSocket, frame: Frame) => void) | null = null;
  static switchReasoningEffort: string | null | undefined = undefined;
  readyState = 0;
  sent: Frame[] = [];
  conversationId: string | null = null;
  worldline: 'steins_gate' | 'beta' = 'steins_gate';
  providerId = 'deepseek';
  model = 'deepseek-flash';
  reasoningEffort: string | null = 'high';
  turnRunning = false;
  onopen: (() => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  emit(frame: Frame) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }

  close(code = 1000) {
    this.readyState = 3;
    this.onclose?.({ code });
  }

  ready(overrides: Frame = {}) {
    const auth = this.sent.find((f) => f.type === 'auth')!;
    this.emit({
      type: 'session.ready',
      conversation_id: this.conversationId,
      conversation_mode: auth.conversation_mode,
      worldline: this.worldline,
      generation: 1,
      ...overrides,
    });
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      this.conversationId = frame.conversation_id ?? null;
      this.worldline = frame.worldline ?? 'steins_gate';
      this.providerId = frame.provider_id ?? 'deepseek';
      this.model = frame.model ?? 'deepseek-flash';
      this.reasoningEffort = frame.reasoning_effort ?? null;
      if (FakeWebSocket.autoReady) queueMicrotask(() => this.ready());
      return;
    }
    if (frame.type === 'conversation.switch') {
      this.conversationId = frame.conversation_id;
      const row = rows.find((r) => r.id === frame.conversation_id);
      if (row) {
        this.providerId = row.provider_id;
        this.model = row.model_id;
      }
      if (FakeWebSocket.autoSwitch) {
        const ackEffort = FakeWebSocket.switchReasoningEffort !== undefined
          ? FakeWebSocket.switchReasoningEffort
          : (frame.reasoning_effort ?? (this.model === 'deepseek-flash' ? 'high' : null));
        queueMicrotask(() => this.emit({
          type: 'conversation.switched',
          request_id: frame.request_id,
          conversation_id: this.conversationId,
          worldline: this.worldline,
          generation: 2,
          reasoning_effort: ackEffort,
        }));
      }
      return;
    }
    if (frame.type === 'worldline.switch') {
      this.worldline = frame.target_worldline;
      this.conversationId = null;
      const ackEffort = FakeWebSocket.switchReasoningEffort !== undefined
        ? FakeWebSocket.switchReasoningEffort
        : (frame.reasoning_effort ?? 'high');
      queueMicrotask(() => this.emit({
        type: 'worldline.switched',
        request_id: frame.request_id,
        worldline: frame.target_worldline,
        generation: 3,
        reasoning_effort: ackEffort,
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      if (FakeWebSocket.runtimeHandler) {
        FakeWebSocket.runtimeHandler(this, frame);
        return;
      }
      if (!FakeWebSocket.autoRuntime) return;
      const nextProvider = frame.provider_id ?? this.providerId;
      const providerChanged = nextProvider !== this.providerId;
      if (this.turnRunning && providerChanged) {
        queueMicrotask(() => this.emit({
          type: 'session.runtime_error',
          request_id: frame.request_id,
          code: 'provider_busy',
          message: '回复进行中暂时不能切换服务商。',
        }));
        return;
      }
      if (nextProvider === 'openai') {
        queueMicrotask(() => this.emit({
          type: 'session.runtime_error',
          request_id: frame.request_id,
          code: 'missing_credential',
          message: '缺失 OpenAI API Key。',
        }));
        return;
      }
      const nextModel = frame.model ?? (nextProvider === 'local' ? 'local-default' : 'deepseek-flash');
      const nextEffort = nextModel === 'deepseek-pro'
        ? null
        : (frame.reasoning_effort ?? (nextProvider === 'local' ? 'medium' : 'high'));
      this.providerId = nextProvider;
      this.model = nextModel;
      this.reasoningEffort = nextEffort;
      if (this.conversationId) {
        rows = rows.map((r) => (
          r.id === this.conversationId
            ? { ...r, provider_id: nextProvider, model_id: nextModel }
            : r
        ));
      }
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: nextProvider,
        model: nextModel,
        reasoning_effort: nextEffort,
        effective: this.turnRunning ? 'next_turn' : 'immediate',
      }));
    }
  }
}

let rows: ConvRow[];
let fetchLog: Array<{ method: string; url: string; body?: Record<string, unknown> }>;
let patchFail: boolean;
let postCount: number;

const makeRow = (id: string, title: string, extra: Partial<ConvRow> = {}): ConvRow => ({
  id,
  title,
  title_source: 'user',
  is_default: false,
  is_pinned: false,
  is_selected: false,
  provider_id: 'deepseek',
  model_id: 'deepseek-flash',
  identity_mode: 'okabe',
  last_active_at: '2026-11-29T00:00:00Z',
  ...extra,
});

const latest = () => FakeWebSocket.instances[FakeWebSocket.instances.length - 1];

const flush = async (ms = 50) => {
  await act(async () => {
    vi.advanceTimersByTime(ms);
    await Promise.resolve();
    await Promise.resolve();
  });
};

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'] });
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem('amadeus_pc_session_id', 'c2a-session');
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });

  playback.playing = false;
  FakeWebSocket.instances = [];
  FakeWebSocket.autoReady = true;
  FakeWebSocket.autoSwitch = true;
  FakeWebSocket.autoRuntime = true;
  FakeWebSocket.runtimeHandler = null;
  FakeWebSocket.switchReasoningEffort = undefined;

  rows = [
    makeRow('conv-a', '会话 A', { model_id: 'deepseek-flash' }),
    makeRow('conv-b', '会话 B', { model_id: 'deepseek-pro' }),
  ];
  fetchLog = [];
  patchFail = false;
  postCount = 0;

  vi.stubGlobal('WebSocket', FakeWebSocket);
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 16));
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id));
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('prefers-reduced-motion'),
    media: query,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
  }));

  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    fetchLog.push({ method, url, body });

    if (url === '/api/providers') {
      return json([
        {
          id: 'deepseek',
          display_name: 'DeepSeek',
          default_model: 'deepseek-flash',
          configured: true,
          credential_required: true,
          model_discovery: true,
          catalog_version: 1,
          catalog_verified_at: '2026-11-29T00:00:00Z',
          default_model_capability: FLASH_MODEL,
          catalog: [FLASH_MODEL, PRO_MODEL],
          enabled: true,
          selector_admission: 'admitted',
          source: 'builtin',
        },
        {
          id: 'local',
          display_name: 'Local',
          default_model: 'local-default',
          configured: true,
          credential_required: false,
          model_discovery: true,
          catalog_version: 1,
          catalog_verified_at: '2026-11-29T00:00:00Z',
          default_model_capability: LOCAL_MODEL,
          catalog: [LOCAL_MODEL],
          enabled: true,
          selector_admission: 'admitted',
          source: 'builtin',
        },
        {
          id: 'openai',
          display_name: 'OpenAI',
          default_model: 'gpt-5.6',
          configured: false,
          credential_required: true,
          model_discovery: true,
          catalog_version: 1,
          catalog_verified_at: '2026-11-29T00:00:00Z',
          default_model_capability: OPENAI_MODEL,
          catalog: [OPENAI_MODEL],
          enabled: true,
          selector_admission: 'admitted',
          source: 'builtin',
        },
      ]);
    }
    if (url.startsWith('/api/providers/deepseek/models')) {
      return json({ catalog: [FLASH_MODEL, PRO_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/providers/local/models')) {
      return json({ catalog: [LOCAL_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/providers/openai/models')) {
      return json({}, 409);
    }
    if (url.startsWith('/api/conversations?')) {
      return json(rows.map((r) => ({ ...r })));
    }
    if (url === '/api/conversations' && method === 'POST') {
      postCount += 1;
      const created = makeRow(`created-${postCount}`, 'New Self Conv', {
        identity_mode: String(body?.identity_mode || 'okabe'),
        provider_id: String(body?.provider_id || 'deepseek'),
        model_id: String(body?.model_id || 'deepseek-flash'),
      });
      rows = [created, ...rows];
      return json(created, 201);
    }
    if (url.startsWith('/api/conversations/') && url.includes('/messages?')) {
      return json([]);
    }
    if (url.startsWith('/api/conversations/') && method === 'PATCH') {
      if (patchFail) return json({ detail: 'boom' }, 500);
      const id = url.split('/')[3].split('?')[0];
      rows = rows.map((r) => (r.id === id ? { ...r, ...(body as Partial<ConvRow>) } : r));
      return json(rows.find((r) => r.id === id));
    }
    if (url === '/api/search/settings') {
      return json({ active_provider: 'tavily', configured: false, providers: {} });
    }
    if (url.startsWith('/api/data/restore/status')) {
      return json({ pending: false });
    }
    return json({});
  }));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function mountReady(worldline: 'steins_gate' | 'beta' = 'steins_gate') {
  const onWorldlineChange = vi.fn();
  const view = render(
    <Workstation worldline={worldline} onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />,
  );
  await flush(50);
  await act(async () => {
    latest().open();
  });
  await flush(50);
  return { view, onWorldlineChange };
}

async function openHistory(id: string) {
  const btn = document.querySelector<HTMLButtonElement>(`[data-conversation-id="${id}"] .conversation-select`);
  expect(btn).not.toBeNull();
  fireEvent.click(btn!);
  await flush(50);
}

describe('[400] v0.1.1 C2a: zero-twitch runtime switch and C1 protocol', () => {
  it('item 1+2: same-provider model switch makes 0 /models, 0 /api/providers, 0 PATCH, 0 reconnects, no connecting flash, and no duplicate provider dropdown', async () => {
    const { view } = await mountReady();
    await openHistory('conv-a');

    // No duplicate provider select at 1920px wide screen.
    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    expect(view.container.querySelector('.provider-select-root')).toBeNull();
    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent('推理强度 · HIGH');

    const socketBefore = latest();
    const socketCountBefore = FakeWebSocket.instances.length;
    fetchLog = [];

    // Switch same-provider model deepseek-flash -> deepseek-pro (no thinking control).
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);

    // Sent session.set_runtime over the same socket; zero HTTP fetches, zero reconnects.
    expect(FakeWebSocket.instances).toHaveLength(socketCountBefore);
    expect(latest()).toBe(socketBefore);
    expect(socketBefore.sent.at(-1)).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-pro',
      reasoning_effort: null,
    });
    expect(fetchLog.filter((f) => f.url.includes('/models'))).toHaveLength(0);
    expect(fetchLog.filter((f) => f.url === '/api/providers')).toHaveLength(0);
    expect(fetchLog.filter((f) => f.method === 'PATCH')).toHaveLength(0);

    // No connecting flash, no 刷新中 text, thinking control removed synchronously.
    expect(view.container.querySelector('.ws2')).toHaveAttribute('data-link', 'up');
    expect(screen.queryByText('刷新中')).toBeNull();
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
    expect(screen.queryByRole('button', { name: '推理强度' })).toBeNull();

    // Switching provider triggers exactly 1 /models fetch (for new provider), 0 /api/providers, 0 reconnects.
    fetchLog = [];
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('button', { name: /Local/ }));
    await flush(50);

    expect(FakeWebSocket.instances).toHaveLength(socketCountBefore);
    expect(socketBefore.sent.at(-1)).toMatchObject({
      type: 'session.set_runtime',
      provider_id: 'local',
      reasoning_effort: null,
    });
    expect(socketBefore.sent.at(-1)).not.toHaveProperty('model');
    expect(fetchLog.filter((f) => f.url.startsWith('/api/providers/local/models'))).toHaveLength(1);
    expect(fetchLog.filter((f) => f.url === '/api/providers')).toHaveLength(0);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('Local Default');
    // Thinking control appears synchronously for Local Default.
    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent('推理强度 · MEDIUM');
  });

  it('item 2: mid-reply rejects provider switch with provider_busy while model and thinking switch succeed for next_turn', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();

    act(() => {
      socket.turnRunning = true;
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't1', generation: 2 });
    });
    await flush(20);

    // Mid-reply provider switch -> provider_busy error, original provider kept.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('button', { name: /Local/ }));
    await flush(50);
    expect(screen.getByRole('alert')).toHaveTextContent('当前正在回复，暂时不能切换服务商');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');

    // Mid-reply thinking switch -> next_turn notice.
    fireEvent.click(screen.getByRole('button', { name: '推理强度' }));
    fireEvent.click(screen.getByRole('option', { name: 'LOW' }));
    await flush(50);
    expect(screen.getByText(/下一轮生效：思考档 LOW/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent('推理强度 · LOW');

    // Mid-reply model switch -> next_turn notice referencing original & new model.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);
    expect(screen.getByText(/下一轮生效：DeepSeek Pro（本轮仍用 DeepSeek Flash）/)).toBeInTheDocument();

    // Completing the turn clears the next_turn notice.
    act(() => {
      socket.turnRunning = false;
      socket.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 't1', generation: 2 });
    });
    await flush(50);
    expect(screen.queryByText(/下一轮生效/)).toBeNull();
  });

  it('item 2: treats pending session.set_runtime on socket close (4409) as failed, preserves selection, and resyncs from server truth on reconnect', async () => {
    await mountReady();
    await openHistory('conv-a');
    const firstSocket = latest();
    FakeWebSocket.autoRuntime = false;

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(20);
    expect(firstSocket.sent.at(-1)).toMatchObject({ type: 'session.set_runtime', model: 'deepseek-pro' });

    // Server already committed deepseek-pro before dropping/replacing the socket with 4409 (no ACK reached client).
    rows = rows.map((r) => (r.id === 'conv-a' ? { ...r, model_id: 'deepseek-pro' } : r));
    act(() => {
      firstSocket.close(4409);
    });
    await flush(50);

    // Before reconnect, UI preserves original selection (DeepSeek Flash) and warns the user.
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');
    expect(screen.getByRole('alert')).toHaveTextContent('切换途中连接断开，已保留原配置');

    // User clicks reconnect -> on session.ready, Workstation fetches /api/conversations and aligns to server truth (DeepSeek Pro).
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    await flush(20);
    await act(async () => {
      latest().open();
    });
    await flush(50);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
  });

  it('item 2: uses PATCH+reconnect when sessionState is rejected, and PATCH without reconnect when socket is closed', async () => {
    await mountReady();
    await openHistory('conv-a');

    // 1. Socket closed (not rejected) -> fallback PATCH without calling reconnect().
    const closedSocket = latest();
    const countAfterFirst = FakeWebSocket.instances.length;
    act(() => {
      closedSocket.readyState = 3;
    });
    fetchLog = [];
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);
    expect(fetchLog.filter((f) => f.method === 'PATCH')).toHaveLength(1);
    expect(FakeWebSocket.instances).toHaveLength(countAfterFirst);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');

    // 2. Rejected session (unauthenticated auth error) -> fallback PATCH + reconnect().
    FakeWebSocket.autoReady = false;
    await openHistory('conv-b');
    const authSocket = latest();
    act(() => {
      authSocket.readyState = FakeWebSocket.OPEN;
      authSocket.onopen?.();
      authSocket.emit({ type: 'error', code: 'model_unavailable', recoverable: false, message: '模型不可用' });
    });
    await flush(50);
    const countBeforeRejected = FakeWebSocket.instances.length;
    fetchLog = [];
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Flash' }));
    await flush(50);
    expect(fetchLog.filter((f) => f.method === 'PATCH')).toHaveLength(1);
    expect(FakeWebSocket.instances).toHaveLength(countBeforeRejected + 1);
  });

  it('item 2: conversation.switch sends stored reasoning_effort and syncs UI to ACK reasoning_effort', async () => {
    localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
    await mountReady();
    const socket = latest();
    FakeWebSocket.switchReasoningEffort = 'max';

    await openHistory('conv-a');
    const switchFrame = socket.sent.find((f) => f.type === 'conversation.switch');
    expect(switchFrame).toMatchObject({
      type: 'conversation.switch',
      conversation_id: 'conv-a',
      reasoning_effort: 'low',
    });
    // UI aligns with ACK's normalized value ('max') immediately.
    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent('推理强度 · MAX');
  });
});

describe('[400] v0.1.1 C2a: mid-reply typing, in-place SendKey Stop, and Esc', () => {
  it('item 3: allows typing during reply, TTS synthesis, and queued turns while blocking Enter and handleSend (including draft self mode)', async () => {
    localStorage.setItem('amadeus_pc_identity_mode', 'self');
    localStorage.setItem('amadeus_pc_enable_tts', 'true');
    await mountReady();
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    const form = input.closest('form')!;

    // Draft mode while turn is actively running and synthesizing voice (segment.ready sets isSynthesizing=true when enableTts=true).
    act(() => {
      socket.emit({ type: 'turn.started', turn_id: 'draft-turn', generation: 1 });
      socket.emit({
        type: 'segment.ready',
        turn_id: 'draft-turn',
        generation: 1,
        segment_id: 0,
        ja: 'テスト',
        zh: '测试',
      });
    });
    await flush(20);

    expect(input).toBeEnabled();
    expect(screen.getByText('正在合成语音…')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '草稿中起草下一句' } });
    expect(input.value).toBe('草稿中起草下一句');

    // Enter and direct form submit must NOT send chat.send or POST /api/conversations during turnActive + isSynthesizing.
    const sentBefore = socket.sent.length;
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.submit(form);
    await flush(30);
    expect(socket.sent.slice(sentBefore).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(postCount).toBe(0);

    // Shift+Enter does not submit either and keeps the draft editable.
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(socket.sent.slice(sentBefore).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(postCount).toBe(0);
  });

  it('item 4: SendKey switches in place to Stop in SG and β, removes duplicate 停止本轮, keeps 停止本句 & 她还在回复。, and handles Esc with IME/overlay guards', async () => {
    localStorage.setItem('amadeus_pc_enable_tts', 'true');
    const { view } = await mountReady('steins_gate');
    await openHistory('conv-a');
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    // Idle state: SendKey in send mode (SG clock).
    expect(view.container.querySelector('.ws2-key.is-clock')).toHaveAttribute('data-mode', 'send');
    expect(screen.getByRole('button', { name: '发送' })).toBeInTheDocument();

    // Active reply with TTS synthesis: SendKey turns in-place into Stop, no duplicate 停止本轮, 停止本句 preserved.
    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't1', generation: 2 });
      socket.emit({
        type: 'segment.ready',
        conversation_id: 'conv-a',
        turn_id: 't1',
        generation: 2,
        segment_id: 0,
        ja: 'おはよう',
        zh: '早上好',
      });
    });
    await flush(20);

    const stopBtn = screen.getByRole('button', { name: '停止回复（Esc）' });
    expect(stopBtn).toHaveClass('ws2-send', 'is-stop');
    expect(stopBtn.querySelector('.ws2-key.is-clock')).toHaveAttribute('data-mode', 'stop');
    expect(stopBtn.querySelector('.stop-square')).not.toBeNull();
    expect(screen.queryByRole('button', { name: '停止本轮' })).toBeNull();
    expect(screen.getByRole('button', { name: '停止本句' })).toBeInTheDocument();

    // Draft while replying.
    fireEvent.change(input, { target: { value: '保留这句草稿' } });

    // Esc while IME is composing (isComposing or keyCode 229) must NOT cancel the turn (on textarea or window).
    const sentBeforeEsc = socket.sent.length;
    fireEvent.keyDown(input, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(input, { key: 'Escape', keyCode: 229 });
    fireEvent.keyDown(window, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(window, { key: 'Escape', keyCode: 229 });
    expect(socket.sent.slice(sentBeforeEsc).filter((f) => f.type === 'turn.cancel')).toHaveLength(0);

    // Esc while ModelPicker is open closes picker without cancelling the turn.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(document.querySelector('.ws2-picker.open')).not.toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(socket.sent.slice(sentBeforeEsc).filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });

    // Plain Esc cancels the reply and preserves typed draft!
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(socket.sent.slice(sentBeforeEsc).filter((f) => f.type === 'turn.cancel')).toHaveLength(1);
    expect(input.value).toBe('保留这句草稿');

    // Background running notice (`showRunningNotice`): keeps「她还在回复。」, removes duplicate 停止本轮, SendKey stops it.
    act(() => {
      socket.emit({ type: 'conversation.turn_state', conversation_id: 'conv-a', running: true, queued: [] });
    });
    await flush(20);
    expect(screen.getByText('她还在回复。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '停止本轮' })).toBeNull();
    const bgStop = screen.getByRole('button', { name: '停止回复（Esc）' });
    const cancelsBeforeClick = socket.sent.filter((f) => f.type === 'turn.cancel').length;
    fireEvent.click(bgStop);
    expect(socket.sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(cancelsBeforeClick + 1);

    // Verify β worldline Stop mode renders Nixie amber ring + stop square.
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    act(() => {
      latest().emit({ type: 'turn.started', turn_id: 't-beta', generation: 3 });
    });
    await flush(20);
    const betaStop = screen.getByRole('button', { name: '停止回复（Esc）' });
    expect(betaStop.querySelector('.ws2-key.is-tube')).toHaveAttribute('data-mode', 'stop');
    expect(betaStop.querySelector('.stop-ring.hot')).not.toBeNull();
    expect(betaStop.querySelector('.stop-square.hot')).not.toBeNull();
  });
});

describe('[400] v0.1.1 C2a: per-conversation drafts (B04) and pin rollback (B06)', () => {
  it('item 5 (B04): isolates drafts across conversations and blank draft on the same worldline, and moves draft on materialization', async () => {
    await mountReady();
    const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    // 1. Blank draft has its own text.
    fireEvent.change(input(), { target: { value: '空白会话草稿' } });

    // 2. Switch to conv-a -> clean composer, type conv-a draft.
    await openHistory('conv-a');
    expect(input().value).toBe('');
    fireEvent.change(input(), { target: { value: '会话 A 的草稿' } });

    // 3. Switch to conv-b -> clean composer, type conv-b draft.
    await openHistory('conv-b');
    expect(input().value).toBe('');
    fireEvent.change(input(), { target: { value: '会话 B 的草稿' } });

    // 4. Switch back to conv-a -> conv-a draft restored intact!
    await openHistory('conv-a');
    expect(input().value).toBe('会话 A 的草稿');

    // 5. Switch back to conv-b -> conv-b draft restored intact!
    await openHistory('conv-b');
    expect(input().value).toBe('会话 B 的草稿');

    // 6. Send on conv-b clears conv-b draft without disturbing conv-a draft.
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(20);
    expect(input().value).toBe('');
    await openHistory('conv-a');
    expect(input().value).toBe('会话 A 的草稿');
  });

  it('item 5 (B04): moves in-progress draft text cleanly when blank draft materializes via okabe onTurnStarted', async () => {
    await mountReady();
    const socket = latest();
    const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    fireEvent.change(input(), { target: { value: '第一句' } });
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(10);
    expect(input().value).toBe('');

    // User immediately drafts a follow-up before turn.started arrives with the new conversation id.
    fireEvent.change(input(), { target: { value: '首轮回复中写的草稿' } });
    rows = [makeRow('conv-mat', '新会话'), ...rows];
    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-mat', turn_id: 't-mat', generation: 1 });
    });
    // Allow scheduleConversationRefresh (250ms debounce) to populate the sidebar with conv-mat.
    await flush(300);

    // Draft stays on conv-mat, does not get wiped.
    expect(input().value).toBe('首轮回复中写的草稿');
    // Switching away and back keeps it on conv-mat.
    await openHistory('conv-a');
    expect(input().value).toBe('');
    await openHistory('conv-mat');
    expect(input().value).toBe('首轮回复中写的草稿');
  });

  it('item 6 (B06): rolls back optimistic pin/unpin on PATCH failure and shows persistent error in message-action-toast', async () => {
    await mountReady();
    const rowA = () => document.querySelector<HTMLElement>('[data-conversation-id="conv-a"]')!;
    expect(within(rowA()).queryByLabelText('已置顶')).toBeNull();

    patchFail = true;
    // Open conversation A action menu and click「置顶」.
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '置顶 会话 A' }));

    // Immediately shown optimistically before PATCH resolves, then rolled back on 500 failure.
    await flush(50);
    expect(within(rowA()).queryByLabelText('已置顶')).toBeNull();

    const toast = screen.getByTestId('message-action-toast');
    expect(toast).toHaveAttribute('role', 'alert');
    expect(toast).toHaveTextContent('置顶「会话 A」失败，已恢复原状态');

    // Persistent error notice does not auto-dismiss after 6 seconds.
    await flush(6000);
    expect(screen.getByTestId('message-action-toast')).toBeInTheDocument();

    // Closes only when user dismisses it.
    fireEvent.click(within(toast).getByRole('button', { name: '关闭提示' }));
    await flush(300);
    expect(screen.queryByTestId('message-action-toast')).toBeNull();

    // Unpin failure also rolls back to pinned state.
    patchFail = false;
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '置顶 会话 A' }));
    await flush(50);
    expect(within(rowA()).getByLabelText('已置顶')).toBeInTheDocument();

    patchFail = true;
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '取消置顶 会话 A' }));
    await flush(50);
    expect(within(rowA()).getByLabelText('已置顶')).toBeInTheDocument();
    expect(screen.getByTestId('message-action-toast')).toHaveTextContent('取消置顶「会话 A」失败，已恢复原状态');
  });
});
