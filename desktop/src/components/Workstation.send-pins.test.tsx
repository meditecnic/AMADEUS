import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from './Workstation';
import { setStage2Source } from '../workstation/stage2/source';
import { setTranscriber, socketTranscriber } from '../workstation/composer/voice';

vi.mock('../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: false }),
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
vi.mock('./AvatarViewer', () => ({ default: () => <div data-testid="avatar-stage" /> }));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({
  BilingualMessage: ({ fallbackJa }: { fallbackJa: string }) => <span>{fallbackJa}</span>,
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
vi.mock('motion/react', () => import('../test/lightMotion'));

type Frame = Record<string, any>;

const FLASH_MODEL = {
  id: 'deepseek-flash',
  request_id: 'deepseek-flash',
  display_name: 'DeepSeek Flash',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: null,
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
  readyState = 0;
  sent: Frame[] = [];
  conversationId: string | null = null;
  worldline: 'steins_gate' | 'beta' = 'steins_gate';
  heldSwitches: Frame[] = [];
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
      reasoning_effort: null,
    });
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      if (this.url.includes('/ws/voice')) return;
      this.conversationId = frame.conversation_id ?? null;
      this.worldline = frame.worldline ?? 'steins_gate';
      queueMicrotask(() => this.emit({
        type: 'session.ready',
        conversation_id: this.conversationId,
        conversation_mode: frame.conversation_mode,
        worldline: this.worldline,
        generation: 1,
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: null,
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
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: null,
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: frame.provider_id ?? 'deepseek',
        model: frame.model ?? 'deepseek-flash',
        reasoning_effort: null,
        effective: 'immediate',
      }));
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
let uploads: Array<{ conversationId: string; done: ReturnType<typeof deferred<Response>> }>;
let creationHeld: ReturnType<typeof deferred<void>> | null;

const attachmentRecord = (id: string) => ({
  id, kind: 'file', name: 'notes.txt', mime: 'text/plain', size: 36, chars: 12, thumbnail: false, available: true,
});

const allSends = () => FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((f) => f.type === 'chat.send');
const latest = () => FakeWebSocket.instances.filter((ws) => !ws.url.includes('/ws/voice')).at(-1)!;
const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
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
  localStorage.setItem('amadeus_pc_session_id', 'pins-session');
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });
  setStage2Source(null);

  FakeWebSocket.instances = [];
  FakeWebSocket.holdSwitch = false;
  rows = [makeRow('conv-a', '会话 A'), makeRow('conv-b', '会话 B')];
  uploads = [];
  creationHeld = null;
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
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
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
        catalog: [FLASH_MODEL],
        enabled: true,
        selector_admission: 'admitted',
        source: 'builtin',
      }]);
    }
    if (url.startsWith('/api/providers/deepseek/models')) return json({ catalog: [FLASH_MODEL], discovery_status: 'live' });
    if (url.startsWith('/api/conversations?')) return json(rows.map((row) => ({ ...row })));
    if (url === '/api/conversations' && method === 'POST') {
      if (creationHeld) await creationHeld.promise;
      created += 1;
      const row = makeRow(`created-${created}`, `新会话 ${created}`);
      rows = [row, ...rows];
      return json(row, 201);
    }
    if (url.includes('/attachments?') && method === 'POST') {
      const done = deferred<Response>();
      uploads.push({ conversationId: url.split('/')[3], done });
      return done.promise;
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
  setStage2Source(undefined);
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

async function attachNotes() {
  const file = new File(['实验记录：第三组温度偏高'], 'notes.txt', { type: 'text/plain' });
  await act(async () => { fireEvent.paste(input(), { clipboardData: { files: [file], getData: () => '' } }); });
  await flush(600);
  expect(trayNames().join('')).toContain('notes.txt');
}

async function pressSend() {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
  await flush(50);
}

async function sendFromBlankWithNotes(text: string) {
  fireEvent.change(input(), { target: { value: text } });
  await attachNotes();
  await pressSend();
  expect(uploads).toHaveLength(1);
  expect(uploads[0].conversationId).toBe('created-1');
}

async function finishUpload(index: number, response: Response) {
  await act(async () => { uploads[index].done.resolve(response); });
  await flush(50);
}

describe('[651] a send keeps what was there when Send was pressed', () => {
  it('a send nobody walked away from goes out to its conversation with its text and file', async () => {
    await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([
      { type: 'chat.send', content: '甲：请看这份笔记', conversation_id: 'created-1', attachment_ids: ['att-1'] },
    ]);
    expect(input().value).toBe('');
    expect(trayNames()).toEqual([]);
  });

  it('switching conversation while the file uploads sends nothing there and leaves both drafts where they were', async () => {
    await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: 'B 私稿' } });
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([]);
    expect(input().value).toBe('B 私稿');
    expect(trayNames()).toEqual([]);
    expect(screen.getByRole('alert')).toHaveTextContent('没有发出去');

    await openHistory('created-1');
    expect(input().value).toBe('甲：请看这份笔记');
    expect(trayNames().join('')).toContain('notes.txt');
    await pressSend();
    expect(uploads).toHaveLength(1);
    expect(allSends()).toEqual([
      { type: 'chat.send', content: '甲：请看这份笔记', conversation_id: 'created-1', attachment_ids: ['att-1'] },
    ]);

    await openHistory('conv-b');
    expect(input().value).toBe('B 私稿');
  });

  it('switching world line while the file uploads sends nothing on the new line', async () => {
    const view = await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    await act(async () => { latest().open(); });
    await flush(50);
    fireEvent.change(input(), { target: { value: 'β 线的草稿' } });
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([]);
    expect(input().value).toBe('β 线的草稿');
    expect(trayNames()).toEqual([]);
    expect(screen.getByRole('alert')).toHaveTextContent('没有发出去');
  });

  it('logging out while the file uploads sends nothing afterwards', async () => {
    const view = await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    view.unmount();
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([]);
  });

  it('deleting the conversation while its file uploads sends nothing to the blank page', async () => {
    await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    await flush(300);
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 新会话 1' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '删除 新会话 1' }));
    fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
    await flush(100);
    await act(async () => { latest().open(); });
    await flush(50);
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([]);
    expect(screen.getByRole('alert')).toHaveTextContent('没有发出去');
  });

  it('a file whose upload failed after switching away is still in its conversation and goes out when sent again', async () => {
    await mountReady();
    await sendFromBlankWithNotes('甲：请看这份笔记');
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: 'B 私稿' } });
    await finishUpload(0, json({ detail: 'boom' }, 500));

    expect(allSends()).toEqual([]);
    expect(input().value).toBe('B 私稿');
    expect(screen.getByRole('alert')).toHaveTextContent('没有发出去');

    await openHistory('created-1');
    expect(input().value).toBe('甲：请看这份笔记');
    expect(trayNames().join('')).toContain('notes.txt');
    await pressSend();
    expect(uploads).toHaveLength(2);
    await finishUpload(1, json(attachmentRecord('att-2'), 201));
    expect(allSends()).toEqual([
      { type: 'chat.send', content: '甲：请看这份笔记', conversation_id: 'created-1', attachment_ids: ['att-2'] },
    ]);
  });

  it('switching conversation while the line is being composed sends nothing there', async () => {
    const composed = deferred<boolean>();
    setStage2Source({
      state: async () => ({ enabled: true, abilities: {} }),
      compose: () => composed.promise,
      turns: async () => ({}),
    });
    await mountReady();
    await openHistory('conv-a');
    fireEvent.change(input(), { target: { value: 'A 的原话' } });
    await pressSend();
    await openHistory('conv-b');
    fireEvent.change(input(), { target: { value: 'B 私稿' } });
    await act(async () => { composed.resolve(true); });
    await flush(50);

    expect(allSends()).toEqual([]);
    expect(input().value).toBe('B 私稿');
    await openHistory('conv-a');
    expect(input().value).toBe('A 的原话');
  });

  it('switching world line while the new conversation is being created leaves the draft and file on the original line', async () => {
    creationHeld = deferred<void>();
    const view = await mountReady();
    fireEvent.change(input(), { target: { value: 'SG 空白页草稿' } });
    await attachNotes();
    await pressSend();
    view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    await act(async () => { latest().open(); });
    await flush(50);
    await act(async () => { creationHeld!.resolve(); });
    await flush(300);

    expect(allSends()).toEqual([]);
    expect(uploads).toEqual([]);
    expect(input().value).toBe('');
    expect(trayNames()).toEqual([]);

    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await flush(50);
    await act(async () => { latest().open(); });
    await flush(50);
    expect(input().value).toBe('SG 空白页草稿');
    expect(trayNames().join('')).toContain('notes.txt');
  });
});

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

describe('[654] a send that left its conversation stays unsent, even after coming back', () => {
  beforeEach(() => {
    setTranscriber(socketTranscriber);
    installMicrophone();
  });
  afterEach(() => {
    setTranscriber(undefined);
    Reflect.deleteProperty(navigator, 'mediaDevices');
  });

  it('coming back before the upload finishes sends nothing, and what the user then changed is what goes out', async () => {
    await mountReady();
    await sendFromBlankWithNotes('甲：原计划发送');
    await openHistory('conv-b');
    await openHistory('created-1');
    expect(input().value).toBe('甲：原计划发送');
    expect(trayNames().join('')).toContain('notes.txt');
    fireEvent.click(screen.getByRole('button', { name: '移除 notes.txt' }));
    fireEvent.change(input(), { target: { value: '改主意了不发旧话' } });
    await finishUpload(0, json(attachmentRecord('att-1'), 201));

    expect(allSends()).toEqual([]);
    expect(input().value).toBe('改主意了不发旧话');
    expect(trayNames()).toEqual([]);
    expect(screen.getByRole('alert')).toHaveTextContent('没有发出去');

    await pressSend();
    expect(allSends()).toHaveLength(1);
    expect(allSends()[0]).toMatchObject({ type: 'chat.send', content: '改主意了不发旧话', conversation_id: 'created-1' });
    expect(allSends()[0]).not.toHaveProperty('attachment_ids');
  });

  it('a spoken line left unsent keeps its preview in its own conversation and nowhere else', async () => {
    await mountReady();
    await speak('甲：语音说的这句', 'vp-1');
    await attachNotes();
    await pressSend();
    expect(uploads).toHaveLength(1);
    await openHistory('conv-b');
    await finishUpload(0, json(attachmentRecord('att-1'), 201));
    expect(allSends()).toEqual([]);

    await openHistory('created-1');
    expect(input().value).toBe('甲：语音说的这句');
    await pressSend();
    expect(allSends()).toEqual([
      {
        type: 'chat.send',
        content: '甲：语音说的这句',
        conversation_id: 'created-1',
        attachment_ids: ['att-1'],
        voice_preview_id: 'vp-1',
      },
    ]);

    await flush(300);
    fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 新会话 1' }), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '删除 新会话 1' }));
    fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
    await flush(100);
    await act(async () => { latest().open(); });
    await flush(50);
    fireEvent.change(input(), { target: { value: '全新手打的一句话' } });
    await pressSend();
    expect(allSends()).toHaveLength(2);
    expect(allSends()[1]).toMatchObject({ type: 'chat.send', content: '全新手打的一句话' });
    expect(allSends()[1]).not.toHaveProperty('voice_preview_id');
  });
});
