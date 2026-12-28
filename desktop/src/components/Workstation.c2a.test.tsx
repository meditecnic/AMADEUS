import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from './Workstation';
import { chooseConnection } from '../test/modelDeck';
import { setTranscriber, socketTranscriber } from '../workstation/composer/voice';
import { audioPlayer } from '../hooks/useAudioPlayer';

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
vi.mock('./AvatarViewer', () => ({
  default: ({ emotion }: { emotion?: string }) => <div data-testid="avatar-stage" data-emotion={emotion} />,
}));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({
  BilingualMessage: ({ fallbackJa, tail }: { fallbackJa: string; tail?: React.ReactNode }) => <span>{fallbackJa}{tail}</span>,
}));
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
  static worldlineSwitchTarget: { providerId: string; model: string; reasoningEffort?: string | null } | null = null;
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
    const auth = this.sent.findLast((f) => f.type === 'auth')!;
    this.emit({
      type: 'session.ready',
      conversation_id: this.conversationId,
      conversation_mode: auth.conversation_mode,
      worldline: this.worldline,
      generation: 1,
      provider_id: this.providerId,
      model: this.model,
      reasoning_effort: this.reasoningEffort,
      ...overrides,
    });
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      this.conversationId = frame.conversation_id ?? null;
      this.worldline = frame.worldline ?? 'steins_gate';
      const row = rows.find((r) => r.id === this.conversationId);
      const update = frame.runtime_update;
      this.providerId = update?.provider_id ?? row?.provider_id ?? frame.provider_id ?? 'deepseek';
      this.model = update?.model ?? row?.model_id ?? frame.model ?? 'deepseek-flash';
      this.reasoningEffort = (update || (frame.provider_id === this.providerId && frame.model === this.model)
        ? (update ?? frame).reasoning_effort : null) ?? ({
          'deepseek-flash': 'high', 'local-default': 'medium',
        } as Record<string, string>)[this.model] ?? null;
      if (update && row) {
        row.provider_id = this.providerId;
        row.model_id = this.model;
      }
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
        this.reasoningEffort = ackEffort;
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
      const target = FakeWebSocket.worldlineSwitchTarget;
      if (target) {
        this.providerId = target.providerId;
        this.model = target.model;
      }
      const ackEffort = target && 'reasoningEffort' in target
        ? target.reasoningEffort
        : FakeWebSocket.switchReasoningEffort !== undefined
          ? FakeWebSocket.switchReasoningEffort
          : (frame.reasoning_effort ?? (this.providerId === 'local' ? 'medium' : 'high'));
      this.reasoningEffort = ackEffort ?? null;
      queueMicrotask(() => this.emit({
        type: 'worldline.switched',
        request_id: frame.request_id,
        worldline: frame.target_worldline,
        generation: 3,
        provider_id: this.providerId,
        model: this.model,
        reasoning_effort: ackEffort,
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      if (frame.read_only) {
        queueMicrotask(() => this.emit({
          type: 'session.runtime_updated', request_id: frame.request_id,
          provider_id: this.providerId, model: this.model, reasoning_effort: this.reasoningEffort,
        }));
        return;
      }
      if (FakeWebSocket.runtimeHandler) {
        FakeWebSocket.runtimeHandler(this, frame);
        return;
      }
      if (!FakeWebSocket.autoRuntime) return;
      if (
        ('worldline' in frame && frame.worldline !== this.worldline)
        || ('conversation_id' in frame && frame.conversation_id !== this.conversationId)
      ) {
        queueMicrotask(() => this.emit({
          type: 'session.runtime_error',
          request_id: frame.request_id,
          code: 'runtime_scope_mismatch',
          message: '当前会话或世界线已切换，本次模型设置未生效。',
        }));
        return;
      }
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
let patchHandler: ((id: string, body: Record<string, unknown> | undefined) => Promise<Response> | Response) | null;
let modelHandler: (() => Promise<Response> | Response) | null;
/** Whether the OpenAI fixture reports a saved key (a keyless connection is not switched to from the picker). */
let openaiConfigured = false;
let listHandler: ((url: string) => Promise<Response> | Response) | null;
let postCount: number;
let voiceInputHandler: (method: string, url: string, body?: Record<string, unknown>) => Response | Promise<Response>;

const voiceSettings = (model: Record<string, unknown> = {}, fallback: Record<string, unknown> = {}) => ({
  local_model: {
    id: 'sensevoice-small-int8', state: 'absent', runtime: 'available', size_bytes: 163_002_883, downloaded_bytes: 0, error: null,
    manual_path: 'C:\\Amadeus\\models\\speech\\sherpa-onnx-sense-voice', ...model,
  },
  deepseek_asr_fallback: { enabled: false, visible: true, available: true, sends_to: 'deepseek', ...fallback },
});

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
  FakeWebSocket.worldlineSwitchTarget = null;

  rows = [
    makeRow('conv-a', '会话 A', { model_id: 'deepseek-flash' }),
    makeRow('conv-b', '会话 B', { model_id: 'deepseek-pro' }),
  ];
  fetchLog = [];
  patchFail = false;
  patchHandler = null;
  listHandler = null;
  modelHandler = null;
  openaiConfigured = false;
  postCount = 0;
  voiceInputHandler = () => json(voiceSettings({ state: 'ready' }));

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
          configured: openaiConfigured,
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
      return modelHandler ? modelHandler() : json({ catalog: [FLASH_MODEL, PRO_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/providers/local/models')) {
      return json({ catalog: [LOCAL_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/providers/openai/models')) {
      return json({}, 409);
    }
    if (url.startsWith('/api/conversations?')) {
      if (listHandler) return listHandler(url);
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
      const id = url.split('/')[3].split('?')[0];
      if (patchHandler) return patchHandler(id, body);
      if (patchFail) return json({ detail: 'boom' }, 500);
      const patch = { ...(body as Partial<ConvRow>) };
      if (patch.provider_id && !patch.model_id) {
        patch.model_id = patch.provider_id === 'local'
          ? 'local-default'
          : patch.provider_id === 'openai'
            ? 'gpt-5.6'
            : 'deepseek-flash';
      }
      rows = rows.map((r) => (r.id === id ? { ...r, ...patch } : r));
      return json(rows.find((r) => r.id === id));
    }
    if (url === '/api/search/settings') {
      return json({ active_provider: 'tavily', configured: false, providers: {} });
    }
    if (url.startsWith('/api/data/restore/status')) {
      return json({ pending: false });
    }
    if (url.startsWith('/api/voice/input')) return voiceInputHandler(method, url, body);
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

function selectModel(name: string) {
  fireEvent.click(screen.getByRole('button', { name: '模型' }));
  fireEvent.click(screen.getByRole('option', { name }));
}

function selectLocal() {
  fireEvent.click(screen.getByRole('button', { name: '模型' }));
  chooseConnection(/Local/, 'Local Default');
}

function expectModel(name: string) {
  expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent(name);
}

async function openHistory(id: string) {
  const btn = document.querySelector<HTMLButtonElement>(`[data-conversation-id="${id}"] .conversation-select`);
  expect(btn).not.toBeNull();
  fireEvent.click(btn!);
  await flush(50);
}

describe('[400] v0.1.1 C2a: zero-twitch runtime switch and C1 protocol', () => {
  it('keeps a discovered model selectable and reports a failed refresh of an ID-only list', async () => {
    modelHandler = () => json({
      catalog: [FLASH_MODEL, {
        id: 'deepseek-next', display_name: 'deepseek-next', display_source: 'request_id',
        lifecycle: 'unverified', callable: true, source: 'dynamic', thinking_control: null,
      }],
      discovery_status: 'failed_using_cache',
      id_only: true,
    });
    await mountReady();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByText('模型列表刷新失败，先用上次的')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: 'deepseek-next' }));
    await flush(50);
    expectModel('deepseek-next');
    expect(latest().sent.at(-1)).toMatchObject({
      type: 'session.set_runtime', model: 'deepseek-next', reasoning_effort: null,
    });
  });

  it('item 1+2: same-provider model switch makes 0 /models, 0 /api/providers, 0 PATCH, 0 reconnects, no connecting flash, and no duplicate provider dropdown', async () => {
    const { view } = await mountReady();
    await openHistory('conv-a');

    // No duplicate provider select at 1920px wide screen.
    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    expect(view.container.querySelector('.provider-select-root')).toBeNull();
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');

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
    expect(screen.queryByRole('button', { name: '思考' })).toBeNull();

    // Switching provider triggers exactly 1 /models fetch (for new provider), 0 /api/providers, 0 reconnects.
    fetchLog = [];
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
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
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');
  });

  it('the last thinking level picked wins: 中 → 高 → 中 before the server answers ends on 中 (Sol on #178)', async () => {
    await mountReady();
    const socket = latest();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(50);
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');

    // The server answers only when told to.
    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => { pending.push({ ws, frame }); };
    const answer = (i: number) => act(() => {
      const { ws, frame } = pending[i];
      ws.reasoningEffort = frame.reasoning_effort ?? null;
      ws.emit({
        type: 'session.runtime_updated', request_id: frame.request_id,
        provider_id: ws.providerId, model: ws.model, reasoning_effort: frame.reasoning_effort, effective: 'immediate',
      });
    });
    const efforts = () => socket.sent.filter((f) => f.type === 'session.set_runtime' && !f.read_only).map((f) => f.reasoning_effort);
    const before = efforts().length;

    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'high' }));
    await flush(10);
    // The pick shows at once, while the server has yet to answer; then back to 中 before it does.
    expect(screen.getByRole('option', { name: 'high' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByRole('option', { name: 'medium' }));
    await flush(10);
    expect(screen.getByRole('option', { name: 'medium' })).toHaveAttribute('aria-selected', 'true');
    expect(efforts().slice(before)).toEqual(['high']);

    // 高 is answered: 中, picked since, goes out next.
    answer(0);
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high', 'medium']);
    answer(1);
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high', 'medium']);
    expect(socket.reasoningEffort).toBe('medium');
    expect(screen.getByRole('option', { name: 'medium' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');
  });

  it('picking a level and then another before the server answers sends only what is still wanted', async () => {
    await mountReady();
    const socket = latest();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(50);
    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => { pending.push({ ws, frame }); };
    const efforts = () => socket.sent.filter((f) => f.type === 'session.set_runtime' && !f.read_only).map((f) => f.reasoning_effort);
    const before = efforts().length;

    // 中 → 高 → 中 → 高 while 高 is out: nothing more needs sending once it is answered.
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'high' }));
    await flush(10);
    fireEvent.click(screen.getByRole('option', { name: 'medium' }));
    fireEvent.click(screen.getByRole('option', { name: 'high' }));
    await flush(10);
    act(() => {
      const { ws, frame } = pending[0];
      ws.reasoningEffort = frame.reasoning_effort;
      ws.emit({ type: 'session.runtime_updated', request_id: frame.request_id, provider_id: ws.providerId, model: ws.model, reasoning_effort: frame.reasoning_effort, effective: 'immediate' });
    });
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high']);
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');
  });

  it('a thinking level still waiting to go out never takes the conversation back from a model chosen since (Sol on #178)', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');

    // The server answers only when told to, in the order it was asked.
    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => { pending.push({ ws, frame }); };
    const answer = (i: number) => act(() => {
      const { ws, frame } = pending[i];
      ws.providerId = frame.provider_id ?? ws.providerId;
      ws.model = frame.model ?? ws.model;
      ws.reasoningEffort = frame.reasoning_effort ?? null;
      ws.emit({
        type: 'session.runtime_updated', request_id: frame.request_id,
        provider_id: ws.providerId, model: ws.model, reasoning_effort: ws.reasoningEffort, effective: 'immediate',
      });
    });
    const asked = () => socket.sent
      .filter((f) => f.type === 'session.set_runtime' && !f.read_only)
      .map((f) => `${f.model}/${f.reasoning_effort ?? 'none'}`);
    const before = asked().length;

    // 高 → 低, then back to 高 before 低 is answered: 高 waits its turn.
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'low' }));
    await flush(10);
    fireEvent.click(screen.getByRole('option', { name: 'high' }));
    await flush(10);
    expect(asked().slice(before)).toEqual(['deepseek-flash/low']);

    // Then DeepSeek Pro is chosen. 低 is answered first, as the server took it first, then the switch.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/DeepSeek/, 'DeepSeek Pro');
    await flush(10);
    expect(asked().slice(before)).toHaveLength(2);
    expect(asked().slice(before)[1]).toMatch(/^deepseek-pro\//);
    answer(0);
    await flush(20);
    answer(1);
    await flush(20);

    // The 高 picked for Flash is not sent after the switch, so the conversation stays on Pro.
    expect(asked().slice(before)).toHaveLength(2);
    expect(socket.model).toBe('deepseek-pro');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');

    // And the next line goes out on Pro, with no runtime change after it.
    const sentBefore = socket.sent.length;
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '现在用的是哪个模型' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await flush(30);
    const after = socket.sent.slice(sentBefore);
    expect(after.find((f) => f.type === 'chat.send')).toMatchObject({ content: '现在用的是哪个模型' });
    expect(after.filter((f) => f.type === 'session.set_runtime' && !f.read_only)).toHaveLength(0);
    expect(socket.model).toBe('deepseek-pro');
  });

  it('a thinking level picked while a model switch is out waits for it: dropped if the switch lands, sent if it fails', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => { pending.push({ ws, frame }); };
    const confirm = (i: number) => act(() => {
      const { ws, frame } = pending[i];
      ws.providerId = frame.provider_id ?? ws.providerId;
      ws.model = frame.model ?? ws.model;
      ws.reasoningEffort = frame.reasoning_effort ?? null;
      ws.emit({
        type: 'session.runtime_updated', request_id: frame.request_id,
        provider_id: ws.providerId, model: ws.model, reasoning_effort: ws.reasoningEffort, effective: 'immediate',
      });
    });
    const refuse = (i: number) => act(() => {
      pending[i].ws.emit({
        type: 'session.runtime_error', request_id: pending[i].frame.request_id,
        code: 'runtime_update_failed', message: '无法更新会话设置，请稍后再试。',
      });
    });
    const asked = () => socket.sent
      .filter((f) => f.type === 'session.set_runtime' && !f.read_only)
      .map((f) => `${f.model}/${f.reasoning_effort ?? 'none'}`);
    const before = asked().length;
    const pickThinking = (name: string) => {
      if (!screen.queryByRole('listbox', { name: '思考' })) fireEvent.click(screen.getByRole('button', { name: '思考' }));
      fireEvent.click(screen.getByRole('option', { name }));
    };

    // Pro is asked for; before the answer, 低 is picked on Flash, still the model in use. It is held.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/DeepSeek/, 'DeepSeek Pro');
    await flush(10);
    pickThinking('low');
    await flush(10);
    expect(asked().slice(before)).toHaveLength(1);

    // The switch fails, so Flash stays in use and 低 goes out for it.
    refuse(0);
    await flush(20);
    expect(asked().slice(before).slice(1)).toEqual(['deepseek-flash/low']);
    confirm(1);
    await flush(20);
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');

    // Pro again; this time the switch lands, and 高, picked for Flash while it was out, is dropped.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/DeepSeek/, 'DeepSeek Pro');
    await flush(10);
    pickThinking('high');
    await flush(10);
    confirm(2);
    await flush(20);
    expect(asked().slice(before)).toHaveLength(3);
    expect(socket.model).toBe('deepseek-pro');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
  });

  it('when a thinking change fails on its own, the level picked since still goes out (Sol on #178)', async () => {
    await mountReady();
    const socket = latest();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(50);
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');

    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => { pending.push({ ws, frame }); };
    const confirm = (i: number) => act(() => {
      const { ws, frame } = pending[i];
      ws.reasoningEffort = frame.reasoning_effort ?? null;
      ws.emit({
        type: 'session.runtime_updated', request_id: frame.request_id,
        provider_id: ws.providerId, model: ws.model, reasoning_effort: ws.reasoningEffort, effective: 'immediate',
      });
    });
    const refuse = (i: number, code: string) => act(() => {
      pending[i].ws.emit({ type: 'session.runtime_error', request_id: pending[i].frame.request_id, code, message: '无法更新会话设置。' });
    });
    const efforts = () => socket.sent.filter((f) => f.type === 'session.set_runtime' && !f.read_only).map((f) => f.reasoning_effort);
    const pickThinking = (name: string) => {
      if (!screen.queryByRole('listbox', { name: '思考' })) fireEvent.click(screen.getByRole('button', { name: '思考' }));
      fireEvent.click(screen.getByRole('option', { name }));
    };
    let before = efforts().length;

    // 中 → 高, then 低 before 高 is answered. 高 fails on its own: 低 goes out next, and only its answer is told.
    pickThinking('high');
    await flush(10);
    pickThinking('low');
    await flush(10);
    expect(efforts().slice(before)).toEqual(['high']);
    refuse(0, 'runtime_update_failed');
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high', 'low']);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'low' })).toHaveAttribute('aria-selected', 'true');
    confirm(1);
    await flush(20);
    expect(socket.reasoningEffort).toBe('low');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');

    // 低 → 高 → 低 with 高 failing: 低 is already in effect, so nothing more is sent and nothing is wrong.
    before = efforts().length;
    pickThinking('high');
    await flush(10);
    pickThinking('low');
    await flush(10);
    refuse(2, 'invalid_request');
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high']);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');

    // A failure about the model itself stops there: the newer pick is not sent, and the failure is said.
    before = efforts().length;
    pickThinking('high');
    await flush(10);
    pickThinking('medium');
    await flush(10);
    refuse(3, 'model_unavailable');
    await flush(20);
    expect(efforts().slice(before)).toEqual(['high']);
    expect(screen.getByRole('alert')).toHaveTextContent('没能切换思考档');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');
  });

  it('another connection\'s non-default model goes out as that pair, and the next line is sent on it (Sol on #178)', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(50);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('Local Default');
    const before = socket.sent.length;
    const runtimeFrames = (frames: Frame[]) => frames.filter((f) => f.type === 'session.set_runtime' && !f.read_only);

    // From Local to DeepSeek's Pro, which is not DeepSeek's default (Flash): one frame naming both.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/DeepSeek/, 'DeepSeek Pro');
    await flush(50);
    expect(runtimeFrames(socket.sent.slice(before))).toEqual([
      expect.objectContaining({ conversation_id: 'conv-a', provider_id: 'deepseek', model: 'deepseek-pro' }),
    ]);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');

    // The next line goes out with no other change in between, so on DeepSeek Pro.
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '换个模型试试' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await flush(30);
    const after = socket.sent.slice(before);
    const send = after.findIndex((f) => f.type === 'chat.send');
    expect(after[send]).toMatchObject({ type: 'chat.send', content: '换个模型试试' });
    expect(runtimeFrames(after.slice(0, send)).at(-1)).toMatchObject({ provider_id: 'deepseek', model: 'deepseek-pro' });
    expect(runtimeFrames(after.slice(send))).toHaveLength(0);
    expect({ provider: socket.providerId, model: socket.model }).toEqual({ provider: 'deepseek', model: 'deepseek-pro' });
  });

  it('item 2: mid-reply disables other providers in picker, handles racing provider_busy, and keeps accurate next_turn notice across double switch', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();

    act(() => {
      socket.turnRunning = true;
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't1', generation: 2 });
    });
    await flush(20);

    // Mid-reply provider buttons in ModelPicker are directly disabled (no doomed set_runtime sent).
    const sentBeforeLockedClick = socket.sent.length;
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    // Its models can be looked at on the rail, not chosen.
    fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name: /Local/ }));
    const localModel = within(screen.getByRole('listbox', { name: '模型' })).getAllByRole('option')[0];
    expect(localModel).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByText('回复中暂不可切换')).toBeInTheDocument();
    fireEvent.click(localModel);
    await flush(50);
    expect(socket.sent.slice(sentBeforeLockedClick).filter((f) => f.type === 'session.set_runtime' && !f.read_only)).toHaveLength(0);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');
    // Close picker before switching thinking effort.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));

    // Mid-reply thinking switch -> next_turn notice.
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'low' }));
    await flush(50);
    expect(screen.getByText(/下一轮生效：思考 low/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');

    // Mid-reply double model switch Flash -> Pro -> Flash: notice never falsely claims "本轮仍用 DeepSeek Pro".
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);
    expect(screen.getByText('下一轮生效：DeepSeek Pro（本轮仍用原配置）')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Flash' }));
    await flush(50);
    expect(screen.getByText('下一轮生效：DeepSeek Flash（本轮仍用原配置）')).toBeInTheDocument();
    expect(screen.queryByText(/本轮仍用 DeepSeek Pro/)).toBeNull();

    // Completing the turn clears the next_turn notice.
    act(() => {
      socket.turnRunning = false;
      socket.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 't1', generation: 2 });
    });
    await flush(50);
    // The notice leaves the slot at once for assistive tech and finishes its short fade on screen.
    expect(screen.queryByRole('status', { name: /下一轮生效/ })).toBeNull();
    await flush(300);
    expect(screen.queryByText(/下一轮生效/)).toBeNull();

    // Racing provider_busy from backend (clicked right as a turn started on server) still surfaces busy notice and keeps provider.
    FakeWebSocket.runtimeHandler = (ws, frame) => {
      queueMicrotask(() => ws.emit({
        type: 'session.runtime_error',
        request_id: frame.request_id,
        code: 'provider_busy',
        message: '请等当前回复结束后再切换供应商。',
      }));
    };
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(50);
    expect(screen.getByRole('alert')).toHaveTextContent('当前正在回复，暂时不能切换服务商');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');
  });

  it('A1 (4409): adopts the persisted runtime from ready even when the reconnect auth still names Flash', async () => {
    await mountReady();
    await openHistory('conv-a');
    const firstSocket = latest();
    FakeWebSocket.autoRuntime = false;
    selectModel('DeepSeek Pro');
    await flush(20);
    expect(firstSocket.sent.at(-1)).toMatchObject({ type: 'session.set_runtime', model: 'deepseek-pro' });
    rows.find(row => row.id === 'conv-a')!.model_id = 'deepseek-pro';
    act(() => firstSocket.close(4409));
    await flush(50);
    expectModel('DeepSeek Flash');
    expect(screen.getByRole('alert')).toHaveTextContent('切换途中连接断开，已保留原配置');

    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    await flush(50);
    const socket = latest();
    expect(socket).not.toBe(firstSocket);
    await act(async () => socket.open());
    expect(socket.sent[0]).toMatchObject({ type: 'auth', conversation_id: 'conv-a', model: 'deepseek-flash' });
    expect(socket.model).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');
    expect(socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only)).toHaveLength(0);
  });

  it('recovers a rejected session through scoped auth on the same socket without PATCH', async () => {
    await mountReady();
    await openHistory('conv-b');
    act(() => latest().close(1006));
    await flush(1100);
    const socket = latest();
    FakeWebSocket.autoReady = false;
    act(() => {
      socket.open();
      socket.emit({ type: 'error', code: 'model_unavailable', message: '模型不可用' });
    });
    FakeWebSocket.autoReady = true;
    const socketCount = FakeWebSocket.instances.length;
    selectModel('DeepSeek Flash');
    await flush();
    expect(fetchLog.filter(frame => frame.method === 'PATCH')).toHaveLength(0);
    expect(FakeWebSocket.instances).toHaveLength(socketCount);
    expect(socket.sent.at(-1)).toMatchObject({
      type: 'auth',
      runtime_update: { worldline: 'steins_gate', conversation_id: 'conv-b', provider_id: 'deepseek', model: 'deepseek-flash' },
    });
    expect(rows.find(row => row.id === 'conv-b')?.model_id).toBe('deepseek-flash');
    expectModel('DeepSeek Flash');
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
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
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：max');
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
      });
    });
    await flush(20);

    expect(input).toBeEnabled();
    expect(screen.getByText('准备语音')).toBeInTheDocument();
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
      });
    });
    await flush(20);

    const stopBtn = screen.getByRole('button', { name: '停止回复（Esc）' });
    expect(stopBtn).toHaveClass('ws2-send', 'is-stop');
    expect(stopBtn.querySelector('.ws2-key.is-clock')).toHaveAttribute('data-mode', 'stop');
    expect(stopBtn.querySelector('.stop-square')).not.toBeNull();
    expect(screen.queryByRole('button', { name: '停止本轮' })).toBeNull();
    expect(screen.getByRole('button', { name: '停止本句' })).toBeInTheDocument();

    // Something written: the key would send it into her reply. Esc is still the way to stop her.
    fireEvent.change(input, { target: { value: '保留这句草稿' } });
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();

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
    fireEvent.change(input, { target: { value: '' } });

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

    // β has the same key in the same place: it stops her while she replies.
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    act(() => {
      latest().emit({ type: 'turn.started', turn_id: 't-beta', generation: 3 });
    });
    await flush(20);
    const betaStop = screen.getByRole('button', { name: '停止回复（Esc）' });
    expect(screen.queryByRole('button', { name: '发送' })).toBeNull();
    const betaCancels = latest().sent.filter((f) => f.type === 'turn.cancel').length;
    fireEvent.click(betaStop);
    expect(latest().sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(betaCancels + 1);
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

  it.each(['in_front', 'switched_away'])('P1-6: a queued line that fails before it starts comes back to its composer (%s)', async (where) => {
    await mountReady();
    const socket = latest();
    const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: 'B の原文' } });
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(20);
    expect(socket.sent.findLast((f) => f.type === 'chat.send')).toMatchObject({ content: 'B の原文', conversation_id: 'conv-b' });
    expect(input().value).toBe('');
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 'b1', queued: true, conversation_id: 'conv-b', worldline: 'steins_gate' });
      socket.emit({ type: 'conversation.turn_state', worldline: 'steins_gate', conversation_id: 'conv-b', running: false, queued: ['b1'] });
    });
    await flush(20);
    if (where === 'switched_away') {
      await openHistory('conv-a');
      fireEvent.change(input(), { target: { value: 'A の下書き' } });
    }
    act(() => {
      if (where === 'in_front') socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'Server error' });
      socket.emit({ type: 'turn.cancelled', turn_id: 'b1', conversation_id: 'conv-b', generation: 2, reason: 'failed' });
      socket.emit({ type: 'conversation.turn_state', worldline: 'steins_gate', conversation_id: 'conv-b', running: false, queued: [] });
    });
    await flush(20);
    if (where === 'switched_away') {
      expect(input().value).toBe('A の下書き');
      await openHistory('conv-b');
    }
    expect(input().value).toBe('B の原文');
    const sends = socket.sent.filter((f) => f.type === 'chat.send').length;
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(20);
    expect(socket.sent.filter((f) => f.type === 'chat.send')).toHaveLength(sends + 1);
    expect(socket.sent.findLast((f) => f.type === 'chat.send')).toMatchObject({ content: 'B の原文', conversation_id: 'conv-b' });
  });

  it('restores sent message into empty composer without error banner or phantom bubbles on pre-start Stop', async () => {
    await mountReady();
    const socket = latest();
    const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: '开始前停止的消息' } });
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(20);
    expect(input().value).toBe('');
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 'pre-stop-1', queued: false, conversation_id: 'conv-b', worldline: 'steins_gate' });
    });
    await flush(20);
    fireEvent.click(screen.getByRole('button', { name: '停止回复（Esc）' }));
    act(() => {
      socket.emit({ type: 'turn.cancelled', turn_id: 'pre-stop-1', conversation_id: 'conv-b', generation: 2, reason: 'stopped' });
      socket.emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' });
    });
    await flush(20);
    expect(screen.queryByText(/这条消息没有发出/)).toBeNull();
    expect(screen.getAllByText('开始前停止的消息')).toEqual([input()]);
    expect(input().value).toBe('开始前停止的消息');
  });

  it('preserves newly typed composer text on pre-start Stop without overwriting it', async () => {
    await mountReady();
    const socket = latest();
    const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: '原来的消息' } });
    fireEvent.keyDown(input(), { key: 'Enter' });
    await flush(20);
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 'pre-stop-2', queued: false, conversation_id: 'conv-b', worldline: 'steins_gate' });
    });
    await flush(20);
    fireEvent.change(input(), { target: { value: '刚输入的新草稿' } });
    fireEvent.keyDown(window, { key: 'Escape' });
    act(() => {
      socket.emit({ type: 'turn.cancelled', turn_id: 'pre-stop-2', conversation_id: 'conv-b', generation: 2, reason: 'stopped' });
      socket.emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' });
    });
    await flush(20);
    expect(screen.queryByText(/这条消息没有发出/)).toBeNull();
    expect(screen.getAllByText(/原来的消息/)).toEqual([input()]);
    expect(input().value).toContain('刚输入的新草稿');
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

describe('[411] rework 1: runtime/connection alignment, worldline effort, pin serialization, and SendKey guards', () => {
  it.each(['pending', '503'] as const)('P1 reconnect: 1006 backoff continues with a %s conversation GET', async (result) => {
    const { view } = await mountReady();
    await openHistory('conv-a');
    const first = latest();
    let releaseList!: (response: Response) => void;
    const listResponse = new Promise<Response>(resolve => { releaseList = resolve; });
    listHandler = vi.fn(() => listResponse);
    act(() => {
      first.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 'during-list', generation: 2 });
      first.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 'during-list', generation: 2 });
    });
    await flush(800);
    expect(listHandler).toHaveBeenCalled();
    FakeWebSocket.autoRuntime = false;
    selectModel('DeepSeek Pro');
    await flush(20);
    rows.find(row => row.id === 'conv-a')!.model_id = 'deepseek-pro';
    act(() => first.close(1006));

    if (result === '503') await act(async () => releaseList(json({}, 503)));
    await flush(999);
    expect(latest()).toBe(first);
    await flush(1);
    const replacement = latest();
    expect(replacement).not.toBe(first);
    await act(async () => replacement.open());
    expect(replacement.sent[0]).toMatchObject({ type: 'auth', conversation_id: 'conv-a', model: 'deepseek-flash' });
    expect(replacement.model).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
    expect(replacement.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only)).toHaveLength(0);
    if (result === 'pending') {
      const count = FakeWebSocket.instances.length;
      view.unmount();
      await act(async () => releaseList(json([{ ...rows[0], model_id: 'deepseek-flash' }])));
      await flush(60000);
      expect(FakeWebSocket.instances).toHaveLength(count);
      expect(localStorage.getItem('amadeus_pc_model')).toBe('deepseek-pro');
    }
  });

  it('A2: model switch while socket is OPEN with auth in flight (unknown) flushes session.set_runtime on session.ready and aligns both UI and socket', async () => {
    FakeWebSocket.autoReady = false;
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    const socket = latest();
    await act(async () => {
      socket.open();
    });
    await flush(20);
    expect(socket.sent.find((f) => f.type === 'auth')).toMatchObject({ model: 'deepseek-flash' });

    // Switch model while sessionState is still 'unknown' (before session.ready arrives).
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(20);
    expect(socket.sent.filter((f) => f.type === 'session.set_runtime' && !f.read_only)).toHaveLength(0);

    // Release session.ready -> queued session.set_runtime fires immediately on the same socket.
    act(() => {
      socket.ready();
    });
    await flush(50);
    expect(socket.sent.find((f) => f.type === 'session.set_runtime')).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-pro',
      reasoning_effort: null,
    });
    expect(socket.model).toBe('deepseek-pro');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
  });

  it('A3: authenticated OPEN socket after a non-recoverable error (status ERROR) still uses session.set_runtime instead of PATCH', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();

    act(() => {
      socket.emit({ type: 'error', message: 'Server error' });
    });
    await flush(20);

    fetchLog = [];
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);

    expect(fetchLog.filter((f) => f.method === 'PATCH')).toHaveLength(0);
    expect(socket.sent.at(-1)).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-pro',
      reasoning_effort: null,
    });
    expect(socket.model).toBe('deepseek-pro');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
  });

  it('A4: a Local selection during backoff sends one scoped WS request after ready with its saved effort', async () => {
    localStorage.setItem('amadeus_pc_reasoning_effort_local_local-default', 'low');
    await mountReady();
    await openHistory('conv-b');
    const first = latest();
    act(() => first.close(1006));
    selectLocal();
    expectModel('DeepSeek Pro');
    expect(FakeWebSocket.instances).toHaveLength(1);
    await flush(1000);
    const socket = latest();
    await act(async () => socket.open());
    expect(socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only)).toEqual([
      expect.objectContaining({ worldline: 'steins_gate', conversation_id: 'conv-b', provider_id: 'local', reasoning_effort: 'low' }),
    ]);
    expect(socket.reasoningEffort).toBe('low');
    expectModel('Local Default');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');
    expect(fetchLog.filter(frame => frame.method === 'PATCH')).toHaveLength(0);
  });

  it('B: worldline.switch does not leak source reasoning_effort, adopts target runtime from ACK, and applies target stored reasoning_effort via session.set_runtime', async () => {
    localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
    localStorage.setItem('amadeus_pc_reasoning_effort_local_local-default', 'high');
    FakeWebSocket.worldlineSwitchTarget = {
      providerId: 'local',
      model: 'local-default',
      reasoningEffort: 'medium',
    };

    const { view } = await mountReady('steins_gate');
    await openHistory('conv-a');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');
    const socket = latest();

    // Trigger worldline switch to beta via prop change (or shift).
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);

    const wlFrame = socket.sent.find((f) => f.type === 'worldline.switch');
    expect(wlFrame).toMatchObject({
      type: 'worldline.switch',
      target_worldline: 'beta',
      reasoning_effort: null,
    });
    // Follow-up session.set_runtime applies beta target model's stored effort ('high') instead of source's ('low').
    const followUp = socket.sent.find((f) => f.type === 'session.set_runtime' && !f.read_only);
    expect(followUp).toMatchObject({
      type: 'session.set_runtime',
      reasoning_effort: 'high',
    });
    expect(socket.providerId).toBe('local');
    expect(socket.model).toBe('local-default');
    expect(socket.reasoningEffort).toBe('high');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('Local Default');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');
  });

  it('C: outdated successful session.set_runtime in draft still updates UI when a subsequent switch fails', async () => {
    // The key is listed as saved, so the picker switches to OpenAI; the server still refuses it (missing_credential).
    openaiConfigured = true;
    await mountReady();
    const socket = latest();
    const pending: Array<{ ws: FakeWebSocket; frame: Frame }> = [];
    FakeWebSocket.runtimeHandler = (ws, frame) => {
      pending.push({ ws, frame });
    };

    // Rapidly switch draft deepseek -> local (req1), then before ACK -> openai (req2).
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/Local/, 'Local Default');
    await flush(10);
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection(/OpenAI/, 'GPT-5.6');
    await flush(10);
    expect(pending).toHaveLength(2);

    // req1 succeeds (socket is now local/local-default), req2 fails (missing_credential).
    act(() => {
      pending[0].ws.emit({
        type: 'session.runtime_updated',
        request_id: pending[0].frame.request_id,
        provider_id: 'local',
        model: 'local-default',
        reasoning_effort: 'medium',
        effective: 'immediate',
      });
      pending[1].ws.emit({
        type: 'session.runtime_error',
        request_id: pending[1].frame.request_id,
        code: 'missing_credential',
        message: '缺失 OpenAI API Key。',
      });
    });
    await flush(50);

    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('Local Default');
    expect(localStorage.getItem('amadeus_pc_provider')).toBe('local');
    expect(localStorage.getItem('amadeus_pc_model')).toBe('local-default');
    expect(socket.sent.filter((f) => f.type === 'session.set_runtime' && !f.read_only)).toHaveLength(2);
  });

  it('D: serializes rapid pin/unpin failures back to committed state and ignores stale model snapshot on late pin response', async () => {
    await mountReady();
    await openHistory('conv-a');
    const rowA = () => document.querySelector<HTMLElement>('[data-conversation-id="conv-a"]')!;
    expect(within(rowA()).queryByLabelText('已置顶')).toBeNull();

    // 1. Rapid pin -> unpin where BOTH PATCHes fail 500: must serialize and roll back to false (not optimistic true).
    const patchResolvers: Array<(res: Response) => void> = [];
    let inflightPatches = 0;
    let maxConcurrentPatches = 0;
    patchHandler = () => {
      inflightPatches += 1;
      maxConcurrentPatches = Math.max(maxConcurrentPatches, inflightPatches);
      return new Promise<Response>((resolve) => {
        patchResolvers.push((res) => {
          inflightPatches -= 1;
          resolve(res);
        });
      });
    };

    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '置顶 会话 A' }));
    await flush(10);
    expect(within(rowA()).getByLabelText('已置顶')).toBeInTheDocument();

    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '取消置顶 会话 A' }));
    await flush(10);
    // Serialized: second PATCH has NOT started while first is still pending.
    expect(patchResolvers).toHaveLength(1);
    expect(maxConcurrentPatches).toBe(1);

    await act(async () => {
      patchResolvers[0](json({ detail: 'boom1' }, 500));
    });
    await flush(20);
    expect(patchResolvers).toHaveLength(2);
    await act(async () => {
      patchResolvers[1](json({ detail: 'boom2' }, 500));
    });
    await flush(50);
    expect(within(rowA()).queryByLabelText('已置顶')).toBeNull();

    // 2. Late pin response carrying old model_id ('deepseek-flash') must NOT overwrite newly switched 'deepseek-pro'.
    patchResolvers.length = 0;
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 会话 A' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '置顶 会话 A' }));
    await flush(10);
    expect(patchResolvers).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');

    // Release stale pin response with old model_id: 'deepseek-flash'.
    await act(async () => {
      patchResolvers[0](json(makeRow('conv-a', '会话 A', { is_pinned: true, model_id: 'deepseek-flash' })));
    });
    await flush(50);
    expect(within(rowA()).getByLabelText('已置顶')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Pro');
  });

  it('F: clicking the Send button returns focus to the composer textarea instead of leaving it on the Stop button', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    fireEvent.change(input, { target: { value: '鼠标点发送测试' } });
    const sendBtn = screen.getByRole('button', { name: '发送' });
    sendBtn.focus();
    expect(document.activeElement).toBe(sendBtn);
    fireEvent.click(sendBtn);
    await flush(20);

    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't-focus', generation: 2 });
    });
    await flush(20);

    expect(screen.getByRole('button', { name: '停止回复（Esc）' })).toBeInTheDocument();
    expect(document.activeElement).toBe(input);
  });

  it('G: pressing on the Stop button and releasing after turn.completed flips it to Send does not accidentally submit the draft', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't-race', generation: 2 });
    });
    await flush(20);

    const btn = screen.getByRole('button', { name: '停止回复（Esc）' });
    const sentBefore = socket.sent.length;
    fireEvent.mouseDown(btn);
    // Words can land in the field during the press: speech that was just recognised.
    fireEvent.change(input, { target: { value: '还没写完的半句' } });

    // Reply completes before the user releases the mouse button -> button flips to Send while staying type="button".
    act(() => {
      socket.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 't-race', generation: 2 });
    });
    await flush(20);
    expect(btn).toHaveAttribute('type', 'button');
    expect(btn).toHaveAccessibleName('发送');

    fireEvent.mouseUp(btn);
    fireEvent.click(btn);
    await flush(30);

    // Neither chat.send nor turn.cancel may fire; draft stays intact.
    expect(socket.sent.slice(sentBefore).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(socket.sent.slice(sentBefore).filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    expect(input.value).toBe('还没写完的半句');

    // A fresh deliberate click in send mode still submits normally.
    fireEvent.mouseDown(btn);
    fireEvent.mouseUp(btn);
    fireEvent.click(btn);
    await flush(30);
    expect(socket.sent.slice(sentBefore).filter((f) => f.type === 'chat.send')).toHaveLength(1);
    expect(input.value).toBe('');
  });

  it('I (B05): says runtime_error codes in words and falls back to the backend message only for an unknown code', async () => {
    await mountReady();
    await openHistory('conv-a');
    let code = 'model_unavailable';
    FakeWebSocket.runtimeHandler = (ws, frame) => {
      queueMicrotask(() => ws.emit({
        type: 'session.runtime_error',
        request_id: frame.request_id,
        code,
        message: '后端提示：该模型暂时下线维护。',
      }));
    };

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);

    expect(screen.getByRole('alert')).toHaveTextContent('「DeepSeek Pro」现在用不了，这段对话仍在使用 DeepSeek Flash。换一个模型试试。');
    expect(screen.getByRole('alert')).not.toHaveTextContent('后端提示');
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek Flash');

    code = 'quota_paused';
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek Pro' }));
    await flush(50);
    expect(screen.getByRole('alert')).toHaveTextContent('后端提示：该模型暂时下线维护。');
  });
});

describe('[420] rework 2: stop-key never submits draft; reconnect & offline PATCH stay scope- and socket-aligned', () => {
  it('G (direct Stop): mouse click, Enter (including autorepeat), Space, and touch tap on Stop send turn.cancel and never submit words that land during the press', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    const triggerReply = async (turnId: string) => {
      act(() => {
        socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: turnId, generation: 2 });
      });
      await flush(20);
    };

    const draft = '鼠标点停止时的半句草稿';
    const write = (value: string) => fireEvent.change(input, { target: { value } });

    // 1. Mouse click directly on Stop.
    await triggerReply('t-mouse');
    const stopBtn = screen.getByRole('button', { name: '停止回复（Esc）' });
    expect(stopBtn).toHaveAttribute('type', 'button');
    const beforeMouse = socket.sent.length;
    fireEvent.pointerDown(stopBtn, { pointerType: 'mouse' });
    fireEvent.mouseDown(stopBtn);
    fireEvent.pointerUp(stopBtn, { pointerType: 'mouse' });
    fireEvent.mouseUp(stopBtn);
    fireEvent.click(stopBtn);
    await flush(30);
    expect(socket.sent.slice(beforeMouse).filter((f) => f.type === 'turn.cancel')).toHaveLength(1);
    expect(socket.sent.slice(beforeMouse).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(stopBtn).toHaveAttribute('type', 'button');

    // 2. Focused Stop button + Enter (and held autorepeat) -> cancels once, never submits draft.
    write('');
    await triggerReply('t-enter');
    stopBtn.focus();
    const beforeEnter = socket.sent.length;
    fireEvent.keyDown(stopBtn, { key: 'Enter', repeat: false });
    fireEvent.click(stopBtn);
    write(draft);
    // Held Enter autorepeat arriving after Stop flipped to Send must be prevented and not submit.
    const repeatEnter = new KeyboardEvent('keydown', { key: 'Enter', repeat: true, bubbles: true, cancelable: true });
    stopBtn.dispatchEvent(repeatEnter);
    expect(repeatEnter.defaultPrevented).toBe(true);
    await flush(30);
    expect(socket.sent.slice(beforeEnter).filter((f) => f.type === 'turn.cancel')).toHaveLength(1);
    expect(socket.sent.slice(beforeEnter).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(input.value).toBe(draft);
    expect(stopBtn).toHaveAttribute('type', 'button');

    // 3. Focused Stop button + Space -> cancels once, never submits draft.
    write('');
    await triggerReply('t-space');
    stopBtn.focus();
    const beforeSpace = socket.sent.length;
    fireEvent.keyDown(stopBtn, { key: ' ', repeat: false });
    fireEvent.keyUp(stopBtn, { key: ' ' });
    fireEvent.click(stopBtn);
    await flush(30);
    expect(socket.sent.slice(beforeSpace).filter((f) => f.type === 'turn.cancel')).toHaveLength(1);
    expect(socket.sent.slice(beforeSpace).filter((f) => f.type === 'chat.send')).toHaveLength(0);

    // 4. Touch tap directly on Stop -> cancels once, never submits draft.
    write('');
    await triggerReply('t-touch');
    const beforeTouch = socket.sent.length;
    fireEvent.pointerDown(stopBtn, { pointerType: 'touch' });
    fireEvent.pointerUp(stopBtn, { pointerType: 'touch' });
    fireEvent.mouseDown(stopBtn);
    fireEvent.mouseUp(stopBtn);
    fireEvent.click(stopBtn);
    await flush(30);
    expect(socket.sent.slice(beforeTouch).filter((f) => f.type === 'turn.cancel')).toHaveLength(1);
    expect(socket.sent.slice(beforeTouch).filter((f) => f.type === 'chat.send')).toHaveLength(0);
  });

  it('G (touch & Space cross-state): late compat mousedown after touch pointerdown or Space key-repeat across turn.completed never submits draft', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;

    // 1. Touch cross-state: pointerdown(touch) in Stop -> turn.completed flips to Send -> pointerup -> compat mousedown(Send!) -> mouseup -> click.
    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't-touch-race', generation: 2 });
    });
    await flush(20);
    const btn = screen.getByRole('button', { name: '停止回复（Esc）' });
    const beforeTouchRace = socket.sent.length;
    fireEvent.pointerDown(btn, { pointerType: 'touch' });
    fireEvent.change(input, { target: { value: '触屏还没写完' } });

    act(() => {
      socket.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 't-touch-race', generation: 2 });
    });
    await flush(20);
    expect(btn).toHaveAccessibleName('发送');

    fireEvent.pointerUp(btn, { pointerType: 'touch' });
    // Chromium emits compatibility mousedown AFTER turn.completed flipped the button to Send.
    fireEvent.mouseDown(btn);
    fireEvent.mouseUp(btn);
    fireEvent.click(btn);
    await flush(30);
    expect(socket.sent.slice(beforeTouchRace).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(socket.sent.slice(beforeTouchRace).filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    expect(input.value).toBe('触屏还没写完');

    // 2. Space hold cross-state with autorepeat: keydown(' ') in Stop -> turn.completed -> repeat keydown(' ') -> keyup -> click.
    fireEvent.change(input, { target: { value: '' } });
    act(() => {
      socket.emit({ type: 'turn.started', conversation_id: 'conv-a', turn_id: 't-space-race', generation: 2 });
    });
    await flush(20);
    btn.focus();
    const beforeSpaceRace = socket.sent.length;
    fireEvent.keyDown(btn, { key: ' ', repeat: false });
    fireEvent.change(input, { target: { value: '触屏还没写完' } });
    act(() => {
      socket.emit({ type: 'turn.completed', conversation_id: 'conv-a', turn_id: 't-space-race', generation: 2 });
    });
    await flush(20);
    fireEvent.keyDown(btn, { key: ' ', repeat: true });
    fireEvent.keyUp(btn, { key: ' ' });
    fireEvent.click(btn);
    await flush(30);
    expect(socket.sent.slice(beforeSpaceRace).filter((f) => f.type === 'chat.send')).toHaveLength(0);
    expect(socket.sent.slice(beforeSpaceRace).filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    expect(input.value).toBe('触屏还没写完');

    // 3. Fresh deliberate touch tap in Send mode submits normally and returns focus to composer.
    const beforeDeliberate = socket.sent.length;
    fireEvent.pointerDown(btn, { pointerType: 'touch' });
    fireEvent.pointerUp(btn, { pointerType: 'touch' });
    fireEvent.mouseDown(btn);
    fireEvent.mouseUp(btn);
    fireEvent.click(btn);
    await flush(30);
    expect(socket.sent.slice(beforeDeliberate).filter((f) => f.type === 'chat.send')).toHaveLength(1);
    expect(input.value).toBe('');
    expect(document.activeElement).toBe(input);
  });

  it('does not send a queued A selection into B when entry overtakes the A reconnect', async () => {
    await mountReady();
    await openHistory('conv-a');
    const first = latest();
    act(() => first.close(1006));
    selectLocal();
    await openHistory('conv-b');
    const socket = latest();
    expect(socket).not.toBe(first);
    await act(async () => socket.open());
    expect(socket.sent[0]).toMatchObject({ type: 'auth', conversation_id: 'conv-b' });
    expect(socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only)).toHaveLength(0);
    expect(rows.find(row => row.id === 'conv-a')?.provider_id).toBe('deepseek');
    expect(rows.find(row => row.id === 'conv-b')?.provider_id).toBe('deepseek');
    expectModel('DeepSeek Pro');

    // The sidebar still knows A as Flash. The switched runtime is read from the socket.
    rows.find(row => row.id === 'conv-a')!.model_id = 'deepseek-pro';
    await openHistory('conv-a');
    expect(socket.sent.findLast(frame => frame.type === 'session.set_runtime')).toMatchObject({
      read_only: true, worldline: 'steins_gate', conversation_id: 'conv-a',
    });
    expect(socket.model).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');
  });

  it('P1 offline write: a rejected older selection performs no PATCH and cannot overwrite a newer choice', async () => {
    await mountReady();
    await openHistory('conv-a');
    const first = latest();
    act(() => first.close(1006));
    let pendingPatch: (() => void) | undefined;
    patchHandler = (_id, patch) => new Promise(resolve => {
      pendingPatch = () => {
        rows[0] = { ...rows[0], ...(patch as Partial<ConvRow>) };
        resolve(json(rows[0]));
      };
    });
    selectLocal();
    FakeWebSocket.runtimeHandler = (socket, frame) => {
      if (frame.provider_id !== 'local') throw new Error('unexpected first runtime');
      queueMicrotask(() => socket.emit({
        type: 'session.runtime_error', request_id: frame.request_id, code: 'provider_busy',
      }));
    };
    await flush(1000);
    const socket = latest();
    await act(async () => socket.open());
    expect(socket.model).toBe('deepseek-flash');
    expectModel('DeepSeek Flash');
    expect(rows[0].provider_id).toBe('deepseek');
    FakeWebSocket.runtimeHandler = null;
    selectModel('DeepSeek Pro');
    await flush(20);
    await act(async () => pendingPatch?.());
    expect(fetchLog.filter(frame => frame.method === 'PATCH')).toHaveLength(0);
    expect(socket.model).toBe('deepseek-pro');
    expect(rows[0].model_id).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');
    expect(socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only).map(frame => frame.model ?? frame.provider_id))
      .toEqual(['local', 'deepseek-pro']);
  });

  it('keeps the later model selection when an older provider choice was queued in backoff', async () => {
    await mountReady();
    await openHistory('conv-a');
    act(() => latest().close(1006));
    selectLocal();
    selectModel('DeepSeek Pro');
    await flush(1000);
    const socket = latest();
    await act(async () => socket.open());
    const writes = socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only);
    expect(writes).toEqual([
      expect.objectContaining({ provider_id: 'local', conversation_id: 'conv-a' }),
      expect.objectContaining({ provider_id: 'deepseek', model: 'deepseek-pro', conversation_id: 'conv-a' }),
    ]);
    expect(rows[0]).toMatchObject({ provider_id: 'deepseek', model_id: 'deepseek-pro' });
    expect(socket.providerId).toBe('deepseek');
    expectModel('DeepSeek Pro');
  });

  it('a late rename applies the title while retaining the confirmed runtime for display and later entry', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    const oldRow = { ...rows[0], title: '新标题' };
    localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
    let releaseRename!: (response: Response) => void;
    patchHandler = () => new Promise(resolve => { releaseRename = resolve; });
    const row = document.querySelector<HTMLElement>('[data-conversation-id="conv-a"]')!;
    fireEvent.contextMenu(row);
    fireEvent.click(screen.getByRole('menuitem', { name: '重命名 会话 A' }));
    await flush(50);
    const rename = screen.getByRole('textbox', { name: '会话标题' });
    fireEvent.change(rename, { target: { value: '新标题' } });
    fireEvent.keyDown(rename, { key: 'Enter' });
    await flush(20);
    selectModel('DeepSeek Pro');
    await flush(20);
    await act(async () => releaseRename(json(oldRow)));
    await flush(50);
    expect(document.querySelector('[data-conversation-id="conv-a"] .conversation-title')).toHaveTextContent('新标题');
    expect(socket.model).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');

    await openHistory('conv-b');
    await openHistory('conv-a');
    expect(socket.sent.findLast(frame => frame.type === 'conversation.switch')).toMatchObject({
      conversation_id: 'conv-a', reasoning_effort: null,
    });
    expect(socket.model).toBe('deepseek-pro');
    expectModel('DeepSeek Pro');
  });

  it('a late catalog with another default or option set cannot replace the confirmed thinking effort', async () => {
    await mountReady();
    await openHistory('conv-a');
    const socket = latest();
    let releaseModels!: (response: Response) => void;
    modelHandler = () => new Promise(resolve => { releaseModels = resolve; });
    // The catalog refresh is at the end of the picker's search row.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('button', { name: '刷新模型列表' }));
    fireEvent.keyDown(screen.getByRole('listbox', { name: '模型' }), { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'low' }));
    await flush(20);
    await act(async () => releaseModels(json({ catalog: [{
      ...FLASH_MODEL, thinking_control: { ...DEEPSEEK_THINKING, options: [{ value: 'high', label: 'HIGH' }] },
    }, PRO_MODEL] })));
    expect(socket.reasoningEffort).toBe('low');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');
    expect(socket.sent.filter(frame => frame.type === 'session.set_runtime' && !frame.read_only)).toHaveLength(1);
  });

  it('turn.started carries the draft runtime past materialization and a stale first history row', async () => {
    await mountReady();
    const socket = latest();
    selectLocal();
    await flush(20);
    expectModel('Local Default');
    listHandler = () => json([makeRow('materialized', '首轮')]);
    socket.conversationId = 'materialized';
    act(() => socket.emit({
      type: 'turn.started', turn_id: 'first-turn', generation: 1, conversation_id: 'materialized',
    }));
    await flush(800);
    expect(document.querySelector('[data-conversation-id="materialized"] .conversation-title')).toHaveTextContent('首轮');
    expect(socket.model).toBe('local-default');
    expectModel('Local Default');
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');
  });

});

const microphone = {
  held: false,
  refused: false,
  tapBroken: false,
  asked: 0,
  tracks: [] as { live: boolean }[],
  contexts: [] as { closed: boolean }[],
  waiting: [] as (() => void)[],
  open: () => microphone.tracks.filter((track) => track.live).length,
  sounding: () => microphone.contexts.filter((context) => !context.closed).length,
  allow() { microphone.held = false; microphone.waiting.splice(0).forEach((grant) => grant()); },
};

class FakeAudioContext {
  sampleRate = 48000;
  closed = false;
  audioWorklet = {
    addModule: async () => { if (microphone.tapBroken) throw new Error('worklet failed to load'); },
  };
  constructor() { microphone.contexts.push(this); }
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createAnalyser() { return { fftSize: 0, smoothingTimeConstant: 0, connect() {} }; }
  close() { this.closed = true; return Promise.resolve(); }
}

class FakeAudioWorkletNode {
  port = { onmessage: null as unknown };
}

function installMicrophone() {
  Object.assign(microphone, { held: false, refused: false, tapBroken: false, asked: 0, tracks: [], contexts: [], waiting: [] });
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('AudioWorkletNode', FakeAudioWorkletNode);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: () => {
        microphone.asked += 1;
        if (microphone.refused) return Promise.reject(new DOMException('Permission denied', 'NotAllowedError'));
        const track = { live: true, stop() { track.live = false; } };
        microphone.tracks.push(track);
        const stream = { getTracks: () => [track] };
        return new Promise((resolve) => {
          if (microphone.held) microphone.waiting.push(() => resolve(stream));
          else resolve(stream);
        });
      },
    },
  });
}

describe('[622] voice input: the spoken line is a preview until it is sent', () => {
  beforeEach(() => {
    setTranscriber(socketTranscriber);
    installMicrophone();
  });
  afterEach(() => {
    setTranscriber(undefined);
    Reflect.deleteProperty(navigator, 'mediaDevices');
  });

  const voiceSockets = () => FakeWebSocket.instances.filter((ws) => ws.url.includes('/ws/voice'));
  const mic = () => screen.getByRole('button', { name: '语音输入' });

  async function startSpeaking() {
    const before = voiceSockets().length;
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(before + 1);
    const voice = voiceSockets()[before];
    await act(async () => { voice.open(); });
    expect(voice.sent.at(-1)).toEqual({ type: 'auth' });
    act(() => { voice.emit({ type: 'voice.ready', worldline: 'steins_gate', vad_silence_ms: 600 }); });
    expect(voice.sent.at(-1)).toEqual({ type: 'voice.start', sample_rate: 16000, channels: 1 });
    expect(mic()).toHaveAttribute('aria-pressed', 'true');
    return voice;
  }

  async function finishSpeaking(voice: FakeWebSocket, text: string, previewId = 'preview-1') {
    await act(async () => { fireEvent.click(mic()); });
    expect(voice.sent.slice(-2)).toEqual([{ type: 'voice.commit' }, { type: 'ping' }]);
    act(() => {
      voice.emit({ type: 'stt.status', state: 'transcribing', reason: 'manual_commit' });
      voice.emit({ type: 'stt.final', content: text, emotion: 'NEUTRAL', confidence: 0.9, preview_id: previewId });
      voice.emit({ type: 'pong' });
    });
    await flush(50);
    expect(mic()).toHaveAttribute('aria-pressed', 'false');
  }

  it('puts the line in the field, sends nothing until Send, and the edited line carries its preview id', async () => {
    await mountReady();
    const chat = latest();
    const voice = await startSpeaking();
    await finishSpeaking(voice, '帮我查一下最近的报道');

    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    expect(input.value).toBe('帮我查一下最近的报道');
    expect(chat.sent.filter((f) => f.type === 'chat.send')).toHaveLength(0);

    fireEvent.change(input, { target: { value: '帮我查一下最新的报道' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(chat.sent.filter((f) => f.type === 'chat.send')).toEqual([
      { type: 'chat.send', content: '帮我查一下最新的报道', voice_preview_id: 'preview-1' },
    ]);
  });

  it('a spoken line goes out together with the file on the tray', async () => {
    const answer = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => (
      String(input).includes('/attachments?') && init?.method === 'POST'
        ? json({ id: 'att-1', kind: 'file', name: 'notes.txt', mime: 'text/plain', size: 12, chars: 12, thumbnail: false, available: true }, 201)
        : answer(input, init)
    ) as Response);
    await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    const file = new File(['实验记录：第三组温度偏高'], 'notes.txt', { type: 'text/plain' });
    await act(async () => { fireEvent.paste(input, { clipboardData: { files: [file], getData: () => '' } }); });
    await flush(50);

    const voice = await startSpeaking();
    await finishSpeaking(voice, '这份笔记帮我看看');
    expect(input.value).toBe('这份笔记帮我看看');
    expect(screen.getByText('notes.txt')).toBeInTheDocument();

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(chat.sent.filter((f) => f.type === 'chat.send')).toEqual([
      expect.objectContaining({ content: '这份笔记帮我看看', attachment_ids: ['att-1'], voice_preview_id: 'preview-1' }),
    ]);
  });

  it('a typed line after a sent voice line carries no preview id', async () => {
    await mountReady();
    const chat = latest();
    const voice = await startSpeaking();
    await finishSpeaking(voice, 'Check the readings');
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '' } });
    fireEvent.change(input, { target: { value: 'typed instead' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(chat.sent.filter((f) => f.type === 'chat.send')).toEqual([{ type: 'chat.send', content: 'typed instead' }]);
  });

  it('previews continuous speech, corrects it and appends only the final to the edited draft', async () => {
    await mountReady();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '先保留，' } });
    const voice = await startSpeaking();
    act(() => voice.emit({ type: 'stt.partial', content: '聊聊嵌入式电。' }));
    expect(screen.getByText('聊聊嵌入式')).toBeInTheDocument();
    act(() => voice.emit({ type: 'stt.partial', content: '请查一下天汽预报。还有' }));
    expect(screen.getByText('请查一下天汽预报。')).toBeInTheDocument();
    act(() => voice.emit({ type: 'stt.partial', content: '请查一下天气预报。还有' }));
    expect(screen.getByText('请查一下天气预报。')).toBeInTheDocument();
    expect(screen.queryByText('请查一下天汽预报。')).toBeNull();
    await finishSpeaking(voice, '查明天的天气。');
    expect(input.value).toBe('先保留，查明天的天气。');
  });

  it('keeps the words that arrive in the same burst as the end of the line', async () => {
    await mountReady();
    const voice = await startSpeaking();
    act(() => { voice.emit({ type: 'stt.final', content: '帮我查一下', emotion: 'NEUTRAL', confidence: 0.9, preview_id: 'preview-1' }); });
    await act(async () => { fireEvent.click(mic()); });
    voice.emit({ type: 'stt.final', content: '最近的报道', emotion: 'NEUTRAL', confidence: 0.9, preview_id: 'preview-2' });
    voice.emit({ type: 'pong' });
    await flush(50);
    expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('帮我查一下最近的报道');
  });

  it('speaking over a draft adds the line after it', async () => {
    await mountReady();
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'Please check' } });
    let voice = await startSpeaking();
    await finishSpeaking(voice, 'the readings from last night');
    expect(input.value).toBe('Please check the readings from last night');

    fireEvent.change(input, { target: { value: '先看日志，' } });
    voice = await startSpeaking();
    await finishSpeaking(voice, '再整理成表格', 'preview-2');
    expect(input.value).toBe('先看日志，再整理成表格');
  });

  it('speaking with attachments on the tray leaves them there', async () => {
    await mountReady();
    await flush(20);
    const input = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    const long = '读数记录 '.repeat(400);
    fireEvent.paste(input, { clipboardData: { files: [], getData: () => long } });
    await flush(20);
    const tray = screen.getByRole('list', { name: '附件' });
    const chips = within(tray).getAllByRole('listitem').map((chip) => chip.textContent);
    expect(chips).toHaveLength(1);

    const voice = await startSpeaking();
    await finishSpeaking(voice, '把这份读数整理成表格');
    expect(input.value).toBe('把这份读数整理成表格');
    expect(within(screen.getByRole('list', { name: '附件' })).getAllByRole('listitem').map((chip) => chip.textContent))
      .toEqual(chips);
  });

  it('pressing the mic while she replies stops her before it listens', async () => {
    await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    act(() => {
      chat.emit({ type: 'turn.started', turn_id: 'turn-1', generation: 1, conversation_id: 'conv-a' });
      chat.emit({ type: 'segment.ready', turn_id: 'turn-1', generation: 1, segment_id: 0, ja: 'まだ話してる' });
    });
    await flush(20);
    expect(screen.getByRole('button', { name: '停止回复（Esc）' })).toBeInTheDocument();

    const cancelsBefore = chat.sent.filter((f) => f.type === 'turn.cancel').length;
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(chat.sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(cancelsBefore + 1);
    expect(voiceSockets()).toHaveLength(1);
    expect(mic()).toHaveAttribute('aria-pressed', 'true');
  });

  it.each(['Escape', 'settings', 'disconnect'])('dismisses voice setup on %s', async (action) => {
    voiceInputHandler = () => json(voiceSettings({ state: 'absent' }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const dialog = screen.getByRole('dialog', { name: '语音识别设置' });
    if (action === 'Escape') {
      fireEvent.keyDown(window, { key: 'Escape', isComposing: true });
      expect(dialog).toBeInTheDocument();
      fireEvent.keyDown(window, { key: 'Escape' });
    } else if (action === 'settings') {
      fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
    } else {
      act(() => latest().close(1006));
    }
    await flush(50);
    expect(dialog).not.toBeInTheDocument();
    expect(microphone.asked).toBe(0);
  });

  it('puts voice setup away when you turn to the line, and not when you use it', async () => {
    voiceInputHandler = (method) => json(voiceSettings({ state: 'absent' }, { enabled: method === 'PATCH' }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    await act(async () => { fireEvent.click(within(setup).getByRole('checkbox', { name: /改用 DeepSeek 转写/ })); });
    await flush(20);
    expect(screen.getByRole('dialog', { name: '语音识别设置' })).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('输入消息'));
    expect(screen.queryByRole('dialog', { name: '语音识别设置' })).toBeNull();
  });

  it('keeps voice setup closed when a download request returns after dismissal', async () => {
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    voiceInputHandler = (method) => method === 'POST'
      ? pending.then(() => json(voiceSettings({ state: 'downloading' }), 202))
      : json(voiceSettings({ state: 'absent' }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const dialog = screen.getByRole('dialog', { name: '语音识别设置' });
    fireEvent.click(within(dialog).getByRole('button', { name: '下载模型' }));
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }));
    await act(async () => { finish(); });
    await flush(50);
    expect(screen.queryByRole('dialog', { name: '语音识别设置' })).toBeNull();
  });

  it('without the model or the fallback the mic opens the setup instead of listening; the download shows its progress', async () => {
    let state = 'absent';
    let downloaded = 0;
    voiceInputHandler = (method, url) => {
      if (method === 'POST' && url.endsWith('/model/download')) state = 'downloading';
      return json(voiceSettings({ state, downloaded_bytes: downloaded }), method === 'POST' ? 202 : 200);
    };
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    expect(within(setup).getByText(/C:\\Amadeus\\models/)).toBeInTheDocument();

    await act(async () => { fireEvent.click(within(setup).getByRole('button', { name: '下载模型' })); });
    await flush(20);
    downloaded = 163_002_883 / 2;
    await flush(800);
    expect(within(setup).getByRole('progressbar', { name: '模型下载进度' })).toHaveAttribute('value', '50');
    state = 'ready';
    await flush(800);
    expect(within(setup).getByText('语音识别可以用了，再按一下麦克风就能说。')).toBeInTheDocument();
    expect(fetchLog.filter((call) => call.url === '/api/voice/input/model/download')).toEqual([
      { method: 'POST', url: '/api/voice/input/model/download', body: undefined },
    ]);
  });

  it('a failed download says why and where the files can go by hand', async () => {
    voiceInputHandler = () => json(voiceSettings({
      state: 'failed', error: '所有下载源都失败了（GitHub：SHA-256 校验不符；ModelScope：HTTP 404）。',
    }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    expect(within(setup).getByRole('alert')).toHaveTextContent('GitHub：SHA-256 校验不符');
    expect(within(setup).getByText(/也可以手动放进这个文件夹/)).toHaveTextContent('C:\\Amadeus\\models\\speech');
    expect(within(setup).getByRole('button', { name: '重新下载' })).toBeInTheDocument();
  });

  it('the DeepSeek fallback is off until switched on, and says the recording goes to DeepSeek', async () => {
    let enabled = false;
    voiceInputHandler = (method, _url, body) => {
      if (method === 'PATCH') enabled = Boolean(body?.deepseek_asr_fallback);
      return json(voiceSettings({ state: 'absent' }, { enabled }));
    };
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    const toggle = within(setup).getByRole('checkbox', { name: /改用 DeepSeek 转写/ });
    expect(toggle).not.toBeChecked();
    expect(within(setup).getByText('打开后，录音会发给 DeepSeek 转成文字。')).toBeInTheDocument();
    await act(async () => { fireEvent.click(toggle); });
    await flush(20);
    expect(toggle).toBeChecked();
    expect(fetchLog.filter((call) => call.method === 'PATCH' && call.url === '/api/voice/input'))
      .toEqual([{ method: 'PATCH', url: '/api/voice/input', body: { deepseek_asr_fallback: true } }]);

    fireEvent.click(within(setup).getByRole('button', { name: '关闭' }));
    await startSpeaking();
  });

  it('switching the DeepSeek fallback asks for the capability manifest again', async () => {
    voiceInputHandler = (method, _url, body) => json(voiceSettings({ state: 'absent' }, { enabled: method === 'PATCH' && Boolean(body?.deepseek_asr_fallback) }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    await act(async () => { fireEvent.click(within(setup).getByRole('checkbox', { name: /改用 DeepSeek 转写/ })); });
    await flush(20);
    const patched = fetchLog.findIndex((call) => call.method === 'PATCH' && call.url === '/api/voice/input');
    expect(patched).toBeGreaterThanOrEqual(0);
    expect(fetchLog.slice(patched + 1).some((call) => call.url.startsWith('/api/capabilities?'))).toBe(true);
  });

  it('an utterance the backend cannot recognise brings the setup up with its reason', async () => {
    await mountReady();
    const voice = await startSpeaking();
    voiceInputHandler = () => json(voiceSettings({ state: 'absent' }));
    await act(async () => {
      voice.emit({ type: 'voice.error', code: 'stt_unavailable', stage: 'stt', message: '语音识别还不能用：本地模型没下载，DeepSeek 兜底也没打开。' });
    });
    await flush(20);
    expect(mic()).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('dialog', { name: '语音识别设置' })).toHaveTextContent('本地模型没下载');
    expect(screen.getByLabelText('输入消息')).toHaveValue('');
  });

  it('[661] model files without the speech runtime keep the mic shut and the setup says what is missing', async () => {
    voiceInputHandler = () => json(voiceSettings({ state: 'ready', runtime: 'missing' }));
    await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    act(() => {
      chat.emit({ type: 'turn.started', turn_id: 'turn-1', generation: 1, conversation_id: 'conv-a' });
      chat.emit({ type: 'segment.ready', turn_id: 'turn-1', generation: 1, segment_id: 0, ja: 'まだ話してる' });
    });
    await flush(20);
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    expect(microphone.asked).toBe(0);
    expect(chat.sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    expect(setup).toHaveTextContent('语音识别还没准备好。');
    expect(setup).toHaveTextContent('缺语音识别运行库');
    expect(setup).not.toHaveTextContent('已就绪');
  });

  it('[661] with the speech runtime missing, a switched-on DeepSeek fallback still listens', async () => {
    voiceInputHandler = () => json(voiceSettings({ state: 'ready', runtime: 'missing' }, { enabled: true }));
    await mountReady();
    await startSpeaking();
  });

  it('[661] when the voice settings cannot be read, the mic says so and does not stop her reply', async () => {
    voiceInputHandler = () => json({ detail: { code: 'data_unavailable' } }, 503);
    await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    act(() => {
      chat.emit({ type: 'turn.started', turn_id: 'turn-1', generation: 1, conversation_id: 'conv-a' });
      chat.emit({ type: 'segment.ready', turn_id: 'turn-1', generation: 1, segment_id: 0, ja: 'まだ話してる' });
    });
    await flush(20);
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    expect(microphone.asked).toBe(0);
    expect(chat.sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    expect(screen.getByRole('alert')).toHaveTextContent('连不上本地服务');
  });

  it('[661] a mic press that fails while opening can be pressed again', async () => {
    let failing = true;
    setTranscriber({
      ...socketTranscriber,
      settings: () => (failing ? Promise.reject(new Error('settings broke')) : socketTranscriber.settings()),
    });
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    expect(screen.getByRole('alert')).toHaveTextContent('语音输入没能打开');
    failing = false;
    fireEvent.click(screen.getByRole('button', { name: '知道了' }));
    await startSpeaking();
  });

  it('[665] voice settings from a backend without the runtime field still open the local mic', async () => {
    voiceInputHandler = () => json(JSON.parse(JSON.stringify(voiceSettings({ state: 'ready', runtime: undefined }))));
    await mountReady();
    await startSpeaking();
    expect(screen.queryByRole('dialog', { name: '语音识别设置' })).toBeNull();
  });

  it('[665] with no model and no speech runtime, the setup says the runtime is missing instead of offering the download', async () => {
    voiceInputHandler = () => json(voiceSettings({ state: 'absent', runtime: 'missing' }));
    await mountReady();
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    const setup = screen.getByRole('dialog', { name: '语音识别设置' });
    expect(setup).toHaveTextContent('缺语音识别运行库');
    expect(setup).toHaveTextContent('重新安装 Amadeus 能补上');
    expect(within(setup).queryByRole('button', { name: '下载模型' })).toBeNull();
    expect(setup).not.toHaveTextContent('手动放进这个文件夹');
  });

  it('[674] during data relocation (503 data_relocating), pressing the mic says data is moving without stopping her reply', async () => {
    voiceInputHandler = () => json({ detail: { code: 'data_relocating' } }, 503);
    await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    act(() => {
      chat.emit({ type: 'turn.started', turn_id: 'turn-1', generation: 1, conversation_id: 'conv-a' });
      chat.emit({ type: 'segment.ready', turn_id: 'turn-1', generation: 1, segment_id: 0, ja: 'まだ話してる' });
    });
    await flush(20);
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    expect(microphone.asked).toBe(0);
    expect(chat.sent.filter((f) => f.type === 'turn.cancel')).toHaveLength(0);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('搬');
    expect(alert).toHaveTextContent('稍后再试');
    expect(alert).not.toHaveTextContent('连不上本地服务');

    voiceInputHandler = () => json(voiceSettings({ state: 'ready', runtime: 'available' }));
    fireEvent.click(screen.getByRole('button', { name: '知道了' }));
    await startSpeaking();
  });

  it('[639] the mic opens once however often it is pressed while it opens, and is let go when the line is dropped', async () => {
    await mountReady();
    microphone.held = true;
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    microphone.allow();
    await flush(20);
    expect(microphone.asked).toBe(1);
    expect(voiceSockets()).toHaveLength(1);
    expect(mic()).toHaveAttribute('aria-pressed', 'true');

    await act(async () => { fireEvent.keyDown(mic(), { key: 'Escape' }); });
    await flush(20);
    expect(mic()).toHaveAttribute('aria-pressed', 'false');
    expect(microphone.open()).toBe(0);
    expect(microphone.sounding()).toBe(0);
  });

  it('[639] a mic that is refused or will not start says so, listens to nothing and leaves nothing open', async () => {
    await mountReady();
    for (const trouble of ['refused', 'tapBroken'] as const) {
      microphone[trouble] = true;
      await act(async () => { fireEvent.click(mic()); });
      await flush(20);
      expect(screen.getByRole('alert'), trouble).toHaveTextContent('麦克风打不开');
      expect(voiceSockets(), trouble).toHaveLength(0);
      expect(mic(), trouble).toHaveAttribute('aria-pressed', 'false');
      expect(microphone.open(), trouble).toBe(0);
      expect(microphone.sounding(), trouble).toBe(0);
      microphone[trouble] = false;
      fireEvent.click(screen.getByRole('button', { name: '知道了' }));
    }
  });

  it('[639] a workstation that goes away while the mic is opening leaves no mic or audio behind', async () => {
    const { view } = await mountReady();
    microphone.held = true;
    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    view.unmount();
    microphone.allow();
    await flush(20);
    expect(voiceSockets()).toHaveLength(0);
    expect(microphone.open()).toBe(0);
    expect(microphone.sounding()).toBe(0);
  });

  it('[639] whatever ends a line, the mic and its audio are let go', async () => {
    const { view } = await mountReady();
    await openHistory('conv-a');
    const endings: [string, (voice: FakeWebSocket) => Promise<void>][] = [
      ['cancelled', async () => { fireEvent.keyDown(mic(), { key: 'Escape' }); }],
      ['taken over by another window', async (voice) => { voice.close(4409); }],
      ['another conversation opened', async () => { await openHistory('conv-b'); }],
      ['the worldline shifted', async () => {
        view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
      }],
      ['logged out', async () => { view.unmount(); }],
    ];
    for (const [how, end] of endings) {
      const voice = await startSpeaking();
      expect(microphone.open(), how).toBe(1);
      await act(async () => { await end(voice); });
      await flush(50);
      expect(microphone.open(), how).toBe(0);
      expect(microphone.sounding(), how).toBe(0);
    }
  });

  it('[639] a line lands in the conversation it was spoken in, its preview id with it, and nowhere else', async () => {
    const { view } = await mountReady();
    const chat = latest();
    const field = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    await openHistory('conv-b');
    fireEvent.change(field(), { target: { value: '在B打的字' } });
    await openHistory('conv-a');

    const voice = await startSpeaking();
    await act(async () => { fireEvent.click(mic()); });
    await openHistory('conv-b');
    act(() => {
      voice.emit({ type: 'stt.final', content: '在A说的话', emotion: 'NEUTRAL', confidence: 0.9, preview_id: 'preview-a' });
      voice.emit({ type: 'pong' });
    });
    await flush(50);
    expect(field().value).toBe('在B打的字');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);

    await openHistory('conv-a');
    expect(field().value).toBe('在A说的话');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(chat.sent.filter((f) => f.type === 'chat.send')).toEqual([
      { type: 'chat.send', content: '在B打的字', conversation_id: 'conv-b', send_id: expect.any(String) },
      { type: 'chat.send', content: '在A说的话', conversation_id: 'conv-a', voice_preview_id: 'preview-a', send_id: expect.any(String) },
    ]);

    const shifted = await startSpeaking();
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    act(() => {
      shifted.emit({ type: 'stt.final', content: '在SG说的话', emotion: 'NEUTRAL', confidence: 0.9, preview_id: 'preview-sg' });
      shifted.emit({ type: 'pong' });
    });
    await flush(50);
    expect(field().value).toBe('');
    expect(mic()).toHaveAttribute('aria-pressed', 'false');
  });

  it('[639] pressing the mic while her voice still plays after the text has ended stops the voice before it listens', async () => {
    const { view } = await mountReady();
    await openHistory('conv-a');
    const chat = latest();
    playback.playing = true;
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(screen.queryByRole('button', { name: '停止回复（Esc）' })).not.toBeInTheDocument();
    vi.mocked(audioPlayer.stopAll).mockClear();

    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(chat.sent.filter((f) => f.type === 'voice.stop')).toHaveLength(1);
    expect(audioPlayer.stopAll).toHaveBeenCalled();
    expect(microphone.open()).toBe(1);
  });

  it('[639] pressing the mic during a replayed reply stops the replay before it listens', async () => {
    const answer = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.startsWith('/api/conversations/conv-a/messages?')) {
        return json([
          { id: 1, role: 'user', content: '在吗' },
          { id: 2, role: 'assistant', content: 'ここにいるわ', translation: '我在' },
        ]);
      }
      if (url.includes('/replay?')) return json({ source: 'original', segments: ['c2VnbWVudA=='] });
      return answer(input, init);
    });
    await mountReady();
    await openHistory('conv-a');
    const menu = screen.getByTestId('message-menu-trigger-history_conv-a_1');
    menu.focus();
    fireEvent.keyDown(menu, { key: 'Enter' });
    await act(async () => { fireEvent.click(screen.getByRole('menuitem', { name: '重播' })); });
    await flush(20);
    expect(audioPlayer.playBase64).toHaveBeenCalled();
    vi.mocked(audioPlayer.stopAll).mockClear();

    await act(async () => { fireEvent.click(mic()); });
    await flush(20);
    expect(audioPlayer.stopAll).toHaveBeenCalled();
    expect(microphone.open()).toBe(1);
    menu.focus();
    fireEvent.keyDown(menu, { key: 'Enter' });
    expect(screen.getByRole('menuitem', { name: '重播' })).toBeInTheDocument();
  });
});
