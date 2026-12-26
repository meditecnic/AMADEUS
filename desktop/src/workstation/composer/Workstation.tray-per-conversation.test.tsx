import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from '../../components/Workstation';
import { setTranscriber, socketTranscriber } from './voice';

let latestSettingsSave: ((patch: Record<string, unknown>) => Promise<void>) | null = null;

vi.mock('../../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: false }),
  audioPlayer: {
    init: vi.fn(),
    playBase64: vi.fn(),
    stopAll: vi.fn(),
    hasPendingPlayback: () => false,
  },
}));
vi.mock('../../services/AudioService', () => ({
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
vi.mock('../../components/SettingsModal', () => ({
  SettingsModal: (props: {
    onSaveSettings: (settings: Record<string, unknown>) => Promise<void>;
  }) => {
    latestSettingsSave = props.onSaveSettings;
    return null;
  },
  DEFAULT_IDENTITY_MODE: 'okabe',
  normalizeIdentityMode: (v: unknown) => (v === 'self' ? 'self' : 'okabe'),
  loadStoredIdentityMode: () => localStorage.getItem('amadeus_pc_identity_mode') || 'okabe',
  persistIdentityMode: () => {},
  loadStoredSelfName: () => '',
  persistSelfName: () => {},
  firstWebSearchProvider: () => 'tavily',
}));
vi.mock('../../components/AvatarViewer', () => ({ default: () => <div data-testid="avatar-stage" /> }));
vi.mock('../../components/SpriteAnimator', () => ({ default: () => null }));
vi.mock('../../components/BilingualMessage', () => ({
  BilingualMessage: ({ fallbackJa }: { fallbackJa: string }) => <span>{fallbackJa}</span>,
}));
vi.mock('../../components/ForgetConversationModal', () => ({ ForgetConversationModal: () => null }));
vi.mock('../../memory-space/MemorySpace', () => ({ MemorySpace: () => null }));
vi.mock('../SideGrip', async (importOriginal) => ({
  ...await importOriginal<typeof import('../SideGrip')>(),
  SideGrip: () => null,
}));
vi.mock('../Atmosphere', () => ({ Atmosphere: () => null }));
vi.mock('../Nixie', async (importOriginal) => ({
  ...await importOriginal<typeof import('../Nixie')>(),
  Nixie: ({ value, label, ariaLabel }: { value: string; label?: string; ariaLabel?: string }) => (
    <div role="img" aria-label={ariaLabel ?? `World line divergence ${label ?? value}%`} />
  ),
  useTunedValue: (value: string) => ({
    text: value, locked: Array(8).fill(true), volt: Array(8).fill(1), run: 0, tuning: false,
  }),
}));
vi.mock('../Tip', async (importOriginal) => ({
  ...await importOriginal<typeof import('../Tip')>(),
  TipProvider: ({ children }: { children: unknown }) => children,
  Tip: ({ children }: { children: unknown }) => children,
}));
vi.mock('motion/react', () => import('../../test/lightMotion'));

type Frame = Record<string, any>;

const THINKING_CONTROL = {
  kind: 'effort' as const,
  label: '思考',
  native: true,
  default: 'low',
  request_mode: 'reasoning_effort' as const,
  options: [
    { value: 'low', label: '浅' },
    { value: 'high', label: '深' },
  ],
};

const FLASH_MODEL = {
  id: 'deepseek-flash',
  request_id: 'deepseek-flash',
  display_name: 'DeepSeek Flash',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: THINKING_CONTROL,
};

const PRO_MODEL = {
  id: 'deepseek-pro',
  request_id: 'deepseek-pro',
  display_name: 'DeepSeek Pro',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: THINKING_CONTROL,
};

const json = (body: unknown, status = 200) => ({
  ok: status < 400,
  status,
  clone() { return this; },
  json: async () => body,
} as Response);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  static holdSwitch = false;
  static holdRuntime = false;
  readyState = 0;
  sent: Frame[] = [];
  conversationId: string | null = null;
  worldline: 'steins_gate' | 'beta' = 'steins_gate';
  providerId = 'deepseek';
  model = 'deepseek-flash';
  reasoningEffort: string | null = 'low';
  heldSwitches: Frame[] = [];
  heldRuntimes: Frame[] = [];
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

  acknowledgeSwitch(frame: Frame) {
    this.conversationId = frame.conversation_id;
    this.emit({
      type: 'conversation.switched',
      request_id: frame.request_id,
      conversation_id: frame.conversation_id,
      worldline: this.worldline,
      generation: 2,
      provider_id: this.providerId,
      model: this.model,
      reasoning_effort: this.reasoningEffort,
    });
  }

  acknowledgeRuntime(frame: Frame) {
    this.providerId = frame.provider_id ?? this.providerId;
    this.model = frame.model ?? this.model;
    if (frame.reasoning_effort !== undefined) this.reasoningEffort = frame.reasoning_effort;
    this.emit({
      type: 'session.runtime_updated',
      request_id: frame.request_id,
      provider_id: this.providerId,
      model: this.model,
      reasoning_effort: this.reasoningEffort,
      effective: 'immediate',
    });
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      if (this.url.includes('/ws/voice')) return;
      this.conversationId = frame.conversation_id ?? null;
      this.worldline = frame.worldline ?? 'steins_gate';
      this.providerId = frame.provider_id ?? 'deepseek';
      this.model = frame.model ?? 'deepseek-flash';
      this.reasoningEffort = frame.reasoning_effort ?? 'low';
      queueMicrotask(() => this.emit({
        type: 'session.ready',
        conversation_id: this.conversationId,
        conversation_mode: frame.conversation_mode,
        worldline: this.worldline,
        generation: 1,
        provider_id: this.providerId,
        model: this.model,
        reasoning_effort: this.reasoningEffort,
      }));
      return;
    }
    if (frame.type === 'conversation.switch') {
      if (FakeWebSocket.holdSwitch) {
        this.heldSwitches.push(frame);
        return;
      }
      queueMicrotask(() => this.acknowledgeSwitch(frame));
      return;
    }
    if (frame.type === 'worldline.switch') {
      this.worldline = frame.target_worldline;
      this.conversationId = null;
      queueMicrotask(() => this.emit({
        type: 'worldline.switched',
        request_id: frame.request_id,
        worldline: frame.target_worldline,
        generation: 3,
        provider_id: this.providerId,
        model: this.model,
        reasoning_effort: this.reasoningEffort,
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      if (FakeWebSocket.holdRuntime) {
        this.heldRuntimes.push(frame);
        return;
      }
      queueMicrotask(() => this.acknowledgeRuntime(frame));
    }
  }
}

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

const makeRow = (id: string, title: string): ConvRow => ({
  id,
  title,
  title_source: 'user',
  is_default: false,
  is_pinned: false,
  is_selected: false,
  provider_id: 'deepseek',
  model_id: 'deepseek-flash',
  identity_mode: 'okabe',
  last_active_at: '2026-12-01T00:00:00Z',
});

let rows: ConvRow[];
let uploads: Array<{ conversationId: string; name: string; done: ReturnType<typeof deferred<Response>> }>;
let deletes: Array<{ conversationId: string; attachmentId: string }>;

const attachmentRecord = (id: string, name = 'notes.txt') => ({
  id, kind: 'file', name, mime: 'text/plain', size: 36, chars: 12, thumbnail: false, available: true,
});

const allSends = () => FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((f) => f.type === 'chat.send');
const latest = () => FakeWebSocket.instances.filter((ws) => !ws.url.includes('/ws/voice')).at(-1)!;
const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
const sendBtn = () => screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;
const trayNames = () => {
  const tray = screen.queryByRole('list', { name: '附件' });
  return tray ? within(tray).getAllByRole('listitem').map((chip) => chip.textContent ?? '') : [];
};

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
  localStorage.setItem('amadeus_pc_session_id', 'tray-scope-session');
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });

  latestSettingsSave = null;
  FakeWebSocket.instances = [];
  FakeWebSocket.holdSwitch = false;
  FakeWebSocket.holdRuntime = false;
  rows = [makeRow('conv-a', '会话 A'), makeRow('conv-b', '会话 B')];
  uploads = [];
  deletes = [];
  let created = 0;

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
  vi.stubGlobal('fetch', vi.fn(async (req: RequestInfo | URL, init?: RequestInit) => {
    const url = String(req);
    const method = init?.method || 'GET';
    if (url === '/api/providers') {
      return json([{
        id: 'deepseek',
        display_name: 'DeepSeek',
        default_model: 'deepseek-flash',
        configured: true,
        credential_required: true,
        model_discovery: false,
        catalog_version: 1,
        catalog_verified_at: '2026-12-01T00:00:00Z',
        default_model_capability: FLASH_MODEL,
        catalog: [FLASH_MODEL, PRO_MODEL],
        enabled: true,
        selector_admission: 'admitted',
        source: 'builtin',
      }]);
    }
    if (url.startsWith('/api/providers/deepseek/models')) {
      return json({ catalog: [FLASH_MODEL, PRO_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/conversations?')) return json(rows.map((row) => ({ ...row })));
    if (url === '/api/conversations' && method === 'POST') {
      created += 1;
      const row = makeRow(`created-${created}`, `新会话 ${created}`);
      rows = [row, ...rows];
      return json(row, 201);
    }
    if (url.includes('/attachments?') && method === 'POST') {
      const done = deferred<Response>();
      const parsed = new URL(url, 'http://localhost');
      uploads.push({
        conversationId: parsed.pathname.split('/')[3],
        name: parsed.searchParams.get('name') ?? '',
        done,
      });
      return done.promise;
    }
    if (url.includes('/attachments/') && method === 'DELETE') {
      const parsed = new URL(url, 'http://localhost');
      const parts = parsed.pathname.split('/');
      deletes.push({ conversationId: parts[3], attachmentId: parts[5] });
      return json(null, 204);
    }
    if (url.startsWith('/api/conversations/conv-b/messages?')) {
      return json([{ id: 1, role: 'assistant', content: 'B 的旧回复' }]);
    }
    if (url.startsWith('/api/conversations/') && url.includes('/messages?')) return json([]);
    if (url.startsWith('/api/conversations/') && method === 'DELETE') {
      const id = url.split('/')[3].split('?')[0];
      rows = rows.filter((row) => row.id !== id);
      return json(null, 204);
    }
    if (url.startsWith('/api/voice/input')) {
      return json({
        local_model: {
          id: 'sensevoice-small-int8', state: 'ready', runtime: 'available', size_bytes: 1, downloaded_bytes: 1, error: null, manual_path: '',
        },
        deepseek_asr_fallback: { enabled: false, visible: true, available: true, sends_to: 'deepseek' },
      });
    }
    if (url === '/api/search/settings') return json({ active_provider: 'tavily', configured: false, providers: {} });
    if (url.startsWith('/api/data/restore/status')) return json({ pending: false });
    return json({});
  }));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function mountReady() {
  const view = render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush(50);
  await act(async () => { latest().open(); });
  await flush(50);
  return view;
}

async function openHistory(id: string) {
  const row = document.querySelector<HTMLButtonElement>(`[data-conversation-id="${id}"] .conversation-select`);
  expect(row).not.toBeNull();
  fireEvent.click(row!);
  await flush(50);
}

async function attachFile(name = 'notes.txt', body = '实验记录：第三组温度偏高', waitReady = true) {
  const file = new File([body], name, { type: 'text/plain' });
  await act(async () => { fireEvent.paste(input(), { clipboardData: { files: [file], getData: () => '' } }); });
  await flush(waitReady ? 600 : 20);
  expect(trayNames().join('')).toContain(name);
}

async function pressSend() {
  await act(async () => { fireEvent.click(sendBtn()); });
  await flush(50);
}

async function finishUpload(index: number, response: Response) {
  await act(async () => { uploads[index].done.resolve(response); });
  await flush(50);
}

async function deleteHistoryConversation(title: string) {
  await flush(300);
  fireEvent.keyDown(screen.getByRole('button', { name: `会话操作 ${title}` }), { key: 'Enter' });
  fireEvent.click(screen.getByRole('menuitem', { name: `删除 ${title}` }));
  fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
  await flush(100);
  await act(async () => { latest().open(); });
  await flush(50);
}

function installMicrophone() {
  class FakeAudioContext {
    sampleRate = 48000;
    audioWorklet = { addModule: async () => {} };
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createAnalyser() { return { fftSize: 0, smoothingTimeConstant: 0, connect() {} }; }
    close() { return Promise.resolve(); }
  }
  class FakeAudioWorkletNode {
    port = { onmessage: null as unknown };
  }
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('AudioWorkletNode', FakeAudioWorkletNode);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: async () => {
        const track = { stop() {} };
        return { getTracks: () => [track] };
      },
    },
  });
}

async function speak(text: string, previewId: string) {
  const mic = () => screen.getByRole('button', { name: '语音输入' });
  const before = FakeWebSocket.instances.length;
  await act(async () => { fireEvent.click(mic()); });
  await flush(20);
  const voice = FakeWebSocket.instances.slice(before).find((ws) => ws.url.includes('/ws/voice'));
  expect(voice).toBeDefined();
  await act(async () => { voice!.open(); });
  act(() => { voice!.emit({ type: 'voice.ready', worldline: 'steins_gate', vad_silence_ms: 600 }); });
  await act(async () => { fireEvent.click(mic()); });
  act(() => {
    voice!.emit({ type: 'stt.status', state: 'transcribing', reason: 'manual_commit' });
    voice!.emit({ type: 'stt.final', content: text, emotion: 'NEUTRAL', confidence: 0.9, preview_id: previewId });
    voice!.emit({ type: 'pong' });
  });
  await flush(50);
  expect(input().value).toBe(text);
}

describe('[657] attachment tray belongs to its own conversation', () => {
  it('1a: leaving before the newly created conversation is entered still sends the line there', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：进入前切走' } });
    await attachFile('notes.txt');

    FakeWebSocket.holdSwitch = true;
    await pressSend();
    expect(latest().heldSwitches).toHaveLength(1);
    expect(input().value).toBe('');
    expect(trayNames()).toEqual([]);

    FakeWebSocket.holdSwitch = false;
    await openHistory('conv-b');
    if (latest().readyState === 0) {
      await act(async () => { latest().open(); });
      await flush(50);
    }
    expect(uploads.map((u) => u.conversationId)).toEqual(['created-1']);
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([{
      type: 'chat.send', send_id: expect.any(String), content: '甲：进入前切走', conversation_id: 'created-1', worldline: 'steins_gate', attachment_ids: ['att-1'],
    }]);
    expect(input().value).toBe('');
    expect(trayNames()).toEqual([]);
    expect(screen.queryByText('甲：进入前切走')).toBeNull();
  });

  it('1b: an upload finishing while conversation.switch is unacknowledged sends the line once, to its own conversation', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：窄窗口切走' } });
    await attachFile('notes.txt');
    await pressSend();
    expect(uploads.map((u) => u.conversationId)).toEqual(['created-1']);

    FakeWebSocket.holdSwitch = true;
    await openHistory('conv-b');
    expect(latest().heldSwitches.map((frame) => frame.conversation_id)).toEqual(['conv-b']);
    await finishUpload(0, json(attachmentRecord('att-1'), 201));
    await act(async () => { latest().acknowledgeSwitch(latest().heldSwitches.shift()!); });
    await flush(50);
    FakeWebSocket.holdSwitch = false;

    const sent = [{
      type: 'chat.send', send_id: expect.any(String), content: '甲：窄窗口切走', conversation_id: 'created-1', worldline: 'steins_gate', attachment_ids: ['att-1'],
    }];
    expect(allSends()).toEqual(sent);
    expect(deletes).toEqual([]);

    await openHistory('created-1');
    expect(input().value).toBe('');
    expect(trayNames()).toEqual([]);
    expect(allSends()).toEqual(sent);
  });

  it('2a: a line whose upload finishes while a model switch is in flight goes out by itself', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：换模型在途' } });
    await attachFile('notes.txt');
    await pressSend();

    FakeWebSocket.holdRuntime = true;
    fireEvent.click(screen.getByRole('button', { name: /模型/ }));
    fireEvent.click(screen.getByRole('option', { name: /DeepSeek Pro/ }));
    await flush(20);
    expect(latest().heldRuntimes).toHaveLength(1);

    await finishUpload(0, json(attachmentRecord('att-1'), 201));
    await act(async () => { latest().acknowledgeRuntime(latest().heldRuntimes.shift()!); });
    await flush(50);
    FakeWebSocket.holdRuntime = false;

    expect(uploads).toHaveLength(1);
    expect(allSends()).toMatchObject([
      { type: 'chat.send', send_id: expect.any(String), content: '甲：换模型在途', conversation_id: 'created-1', attachment_ids: ['att-1'] },
    ]);
    act(() => {
      latest().emit({ type: 'turn.accepted', conversation_id: 'created-1', task_id: 'turn-1', queued: false, worldline: 'steins_gate' });
    });
    expect(screen.getAllByText('甲：换模型在途')).toHaveLength(1);
  });

  it('2b: resending after partial multi-file upload failure reuses already uploaded files', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：两份附件' } });
    await attachFile('a.txt', 'alpha');
    await attachFile('b.txt', 'beta');
    await pressSend();
    expect(uploads.map((u) => u.name)).toEqual(['a.txt']);

    await finishUpload(0, json(attachmentRecord('att-1', 'a.txt'), 201));
    expect(uploads.map((u) => u.name)).toEqual(['a.txt', 'b.txt']);
    await finishUpload(1, json({ detail: 'boom' }, 500));
    expect(allSends()).toEqual([]);

    await pressSend();
    expect(uploads.map((u) => u.name)).toEqual(['a.txt', 'b.txt', 'b.txt']);
    await finishUpload(2, json(attachmentRecord('att-2', 'b.txt'), 201));
    expect(allSends()).toEqual([
      { type: 'chat.send', send_id: expect.any(String), content: '甲：两份附件', conversation_id: 'created-1', attachment_ids: ['att-1', 'att-2'] },
    ]);
  });

  it('3: switching to B while A is uploading leaves B send button enabled and able to send', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：A 的附件' } });
    await attachFile('notes.txt');
    await pressSend();
    expect(uploads).toHaveLength(1);

    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: 'B 的新消息' } });
    expect(sendBtn().disabled).toBe(false);

    await pressSend();
    expect(allSends()).toEqual([
      { type: 'chat.send', send_id: expect.any(String), content: 'B 的新消息', conversation_id: 'conv-b' },
    ]);
  });

  it('4: switching conversations keeps A attachments without deleting them against B, and manual removal deletes from A', async () => {
    await mountReady();
    await openHistory('conv-a');
    await attachFile('notes.txt', '实验记录', false);
    expect(uploads).toHaveLength(1);
    expect(uploads[0].conversationId).toBe('conv-a');
    await finishUpload(0, json(attachmentRecord('att-a'), 201));

    await openHistory('conv-b');
    expect(deletes).toEqual([]);
    expect(trayNames()).toEqual([]);

    await openHistory('conv-a');
    expect(trayNames().join('')).toContain('notes.txt');
    expect(uploads).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: '移除 notes.txt' }));
    await flush(50);
    expect(deletes).toEqual([{ conversationId: 'conv-a', attachmentId: 'att-a' }]);
    expect(trayNames()).toEqual([]);
  });

  it('a withdrawn line comes back with its attachments', async () => {
    await mountReady();
    await openHistory('conv-a');
    await attachFile('queued.txt');
    await act(async () => { uploads[0].done.resolve(json(attachmentRecord('att-queued', 'queued.txt'), 201)); });
    fireEvent.change(input(), { target: { value: '看看这份' } });
    await pressSend();
    expect(allSends().at(-1)).toMatchObject({ content: '看看这份', attachment_ids: ['att-queued'] });
    await act(async () => {
      latest().emit({ type: 'turn.accepted', conversation_id: 'conv-a', task_id: 'queued-id', queued: true, worldline: 'steins_gate' });
      latest().emit({ type: 'conversation.turn_state', conversation_id: 'conv-a', running: false, queued: ['queued-id'] });
    });
    expect(trayNames()).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: '撤回排队' }));
    await flush(50);
    expect(input()).toHaveValue('看看这份');
    expect(trayNames().join('')).toContain('queued.txt');
    expect(deletes).toEqual([]);
  });

  it('5a: changing reasoning effort while a send waits does not stop it', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：思考档变更' } });
    await attachFile('notes.txt');
    await pressSend();
    expect(screen.getByText('甲：思考档变更')).toBeInTheDocument();
    expect(screen.getByText('正在发送…')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    fireEvent.click(screen.getByRole('option', { name: 'high' }));
    await flush(50);

    await finishUpload(0, json(attachmentRecord('att-1'), 201));
    expect(allSends()).toMatchObject([{ content: '甲：思考档变更', conversation_id: 'created-1', attachment_ids: ['att-1'] }]);
    expect(screen.getAllByText('甲：思考档变更')).toHaveLength(1);
    expect(screen.queryByText('正在发送…')).toBeNull();
  });

  it('5b: changing identity mode while a send waits on an upload does not stop it', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：改身份测试' } });
    await attachFile('notes.txt');
    await pressSend();

    fireEvent.click(screen.getByRole('button', { name: /系统/ }));
    await flush(50);
    expect(latestSettingsSave).not.toBeNull();
    await act(async () => {
      await latestSettingsSave!({ identityMode: 'self' });
    });
    await flush(50);

    await finishUpload(0, json(attachmentRecord('att-1'), 201));
    expect(allSends()).toMatchObject([{ content: '甲：改身份测试', conversation_id: 'created-1', attachment_ids: ['att-1'] }]);
  });

  it('6: cleanup after deleting a sending conversation does not erase a newer voice preview recorded on the blank page', async () => {
    setTranscriber(socketTranscriber);
    installMicrophone();
    try {
      await mountReady();
      fireEvent.change(input(), { target: { value: '甲：手打文字' } });
      await attachFile('notes.txt');
      await pressSend();
      expect(uploads).toHaveLength(1);

      await deleteHistoryConversation('新会话 1');
      await speak('空白页新录的话', 'vp-new');

      await finishUpload(0, json(attachmentRecord('att-1'), 201));
      expect(allSends()).toEqual([]);

      await pressSend();
      expect(allSends()).toEqual([
        { type: 'chat.send', content: '空白页新录的话', voice_preview_id: 'vp-new' },
      ]);
    } finally {
      setTranscriber(undefined);
      Reflect.deleteProperty(navigator, 'mediaDevices');
    }
  });

  it.each([
    [422, { detail: { code: 'model_unavailable' } }, '没能新建对话：当前模型用不了，请先在下方换一个模型。'],
    [502, null, '没能新建对话，请稍后再试。'],
  ])('a first line with a file whose conversation cannot be made (HTTP %s) says why and comes back whole', async (status, body, words) => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    await mountReady();
    const fetching = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((req: RequestInfo | URL, init?: RequestInit) => (
      String(req) === '/api/conversations' && init?.method === 'POST' ? Promise.resolve(json(body, status)) : fetching(req, init)
    )));
    fireEvent.change(input(), { target: { value: '看看这个' } });
    await attachFile('notes.txt');
    await pressSend();
    expect(screen.getByText(words)).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(`HTTP|${status}`))).toBeNull();
    expect(input()).toHaveValue('看看这个');
    expect(trayNames().join('')).toContain('notes.txt');
    expect(allSends()).toEqual([]);
  });

  it('[674] blank draft spoken line with attachment keeps its voice preview after upload failure and retry', async () => {
    setTranscriber(socketTranscriber);
    installMicrophone();
    try {
      await mountReady();
      await speak('空白页语音带附件', 'vp-retry');
      await attachFile('notes.txt', '实验记录');
      await pressSend();
      expect(uploads).toHaveLength(1);
      expect(uploads[0].conversationId).toBe('created-1');

      await finishUpload(0, json({ detail: 'server error' }, 500));
      expect(allSends()).toEqual([]);

      fireEvent.click(screen.getByRole('button', { name: '新建会话' }));
      await flush(50);
      if (latest().readyState === 0) {
        await act(async () => { latest().open(); });
        await flush(50);
      }
      fireEvent.change(input(), { target: { value: '空白页手打消息' } });
      await pressSend();
      expect(allSends()).toEqual([
        { type: 'chat.send', content: '空白页手打消息' },
      ]);

      await openHistory('created-1');
      await pressSend();
      expect(uploads).toHaveLength(2);
      await finishUpload(1, json(attachmentRecord('att-retry'), 201));
      expect(allSends()).toEqual([
        { type: 'chat.send', content: '空白页手打消息' },
        {
          type: 'chat.send',
          send_id: expect.any(String),
          content: '空白页语音带附件',
          conversation_id: 'created-1',
          attachment_ids: ['att-retry'],
          voice_preview_id: 'vp-retry',
        },
      ]);
    } finally {
      setTranscriber(undefined);
      Reflect.deleteProperty(navigator, 'mediaDevices');
    }
  });

  it('7: a file added while an earlier line is uploading waits for the next line', async () => {
    await mountReady();
    fireEvent.change(input(), { target: { value: '甲：老文件' } });
    await attachFile('notes.txt');
    await pressSend();

    await openHistory('conv-b');
    await openHistory('created-1');
    expect(screen.getByText('甲：老文件')).toBeInTheDocument();
    await attachFile('b.txt', '新文件内容', false);
    expect(uploads.map((u) => u.name)).toEqual(['notes.txt', 'b.txt']);

    await finishUpload(0, json(attachmentRecord('att-1', 'notes.txt'), 201));
    await finishUpload(1, json(attachmentRecord('att-b', 'b.txt'), 201));

    expect(allSends()).toMatchObject([
      { type: 'chat.send', send_id: expect.any(String), content: '甲：老文件', conversation_id: 'created-1', attachment_ids: ['att-1'] },
    ]);
    expect(deletes).toEqual([]);
    expect(trayNames()).toHaveLength(1);
    expect(trayNames()[0]).toContain('b.txt');
  });
});
