import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import contract from '../../../contracts/protocol.v1.json';
import { SEND_REJECTION_CODES } from '../hooks/amadeusWS/session';
import { Workstation } from './Workstation';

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

const VISION_MODEL = {
  id: 'deepseek-vision',
  request_id: 'deepseek-vision',
  display_name: 'DeepSeek Vision',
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

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = 0;
  sent: Frame[] = [];
  conversationId: string | null = null;
  worldline: 'steins_gate' | 'beta' = 'steins_gate';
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

  drop(code = 1006) {
    this.readyState = 3;
    this.onclose?.({ code });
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
        model: 'deepseek-vision',
        reasoning_effort: null,
      }));
      return;
    }
    if (frame.type === 'conversation.switch') {
      this.conversationId = frame.conversation_id;
      queueMicrotask(() => this.emit({
        type: 'conversation.switched',
        request_id: frame.request_id,
        conversation_id: frame.conversation_id,
        worldline: this.worldline,
        generation: 2,
        reasoning_effort: null,
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: frame.provider_id ?? 'deepseek',
        model: frame.model ?? 'deepseek-vision',
        reasoning_effort: null,
        effective: 'immediate',
      }));
    }
  }
}

const makeRow = (id: string, title: string) => ({
  id,
  title,
  title_source: 'user',
  is_default: false,
  is_pinned: false,
  is_selected: false,
  provider_id: 'deepseek',
  model_id: 'deepseek-vision',
  identity_mode: 'okabe',
  last_active_at: '2026-12-01T00:00:00Z',
});

let uploadCount = 0;

const latest = () => FakeWebSocket.instances.filter((ws) => !ws.url.includes('/ws/voice')).at(-1)!;
const allSends = () => FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((f) => f.type === 'chat.send');
const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
const transcriptText = () => document.querySelector('.ws2-lines')?.textContent ?? '';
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
  localStorage.setItem('amadeus_pc_session_id', 'rejection-session');
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-vision');
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });

  FakeWebSocket.instances = [];
  uploadCount = 0;

  let blobId = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:test-${++blobId}`);
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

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
        default_model: 'deepseek-vision',
        configured: true,
        credential_required: true,
        model_discovery: false,
        catalog_version: 1,
        catalog_verified_at: '2026-12-01T00:00:00Z',
        default_model_capability: VISION_MODEL,
        catalog: [VISION_MODEL],
        enabled: true,
        selector_admission: 'admitted',
        source: 'builtin',
      }]);
    }
    if (url.startsWith('/api/providers/deepseek/models')) return json({ catalog: [VISION_MODEL], discovery_status: 'live' });
    if (url.startsWith('/api/capabilities?')) {
      const readyEntry = { state: 'ready', sends_to: ['deepseek'], reason: null };
      return json({
        provider_id: 'deepseek',
        model: 'deepseek-vision',
        model_supports: { image_input: true, source: 'models_dev' },
        capabilities: {
          vision: readyEntry,
          web_search: { state: 'off', sends_to: [], reason: null },
          web_fetch: { state: 'off', sends_to: [], reason: null },
          voice_input: { state: 'off', sends_to: [], reason: null },
          sheets: readyEntry,
        },
      });
    }
    if (url.startsWith('/api/conversations?')) return json([makeRow('conv-a', '会话 A')]);
    if (url.includes('/attachments?') && method === 'POST') {
      uploadCount += 1;
      const parsed = new URL(url, 'http://127.0.0.1');
      const name = parsed.searchParams.get('name') || 'file.bin';
      const headers = new Headers(init?.headers);
      const mime = headers.get('Content-Type') || 'application/octet-stream';
      const isImg = mime.startsWith('image/');
      return json({
        id: `att-${uploadCount}`,
        kind: isImg ? 'image' : 'file',
        name,
        mime,
        size: 128,
        ...(isImg ? { thumbnail: true } : { chars: 24, thumbnail: false }),
        available: true,
      }, 201);
    }
    if (url.startsWith('/api/conversations/') && url.includes('/messages?')) return json([]);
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

async function mountInConversation() {
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush(50);
  await act(async () => { latest().open(); });
  await flush(50);
  await act(async () => { fireEvent.click(screen.getByText('会话 A')); });
  await flush(100);
}

async function attachFiles(files: File[]) {
  const fileInput = document.querySelector<HTMLInputElement>('input[type="file"]');
  expect(fileInput).not.toBeNull();
  await act(async () => {
    fireEvent.change(fileInput!, { target: { files } });
  });
  await flush(600);
}

const CONTRACT_REJECTION_CODES = (
  contract as { definitions: { chat_send_rejection_code: { enum: string[] } } }
).definitions.chat_send_rejection_code.enum;

describe('preserve draft and attachments on send rejection or pre-acceptance disconnect', () => {
  it.each(CONTRACT_REJECTION_CODES)(
    'restores plain text draft and removes ghost user bubble on %s',
    async (code) => {
      expect(SEND_REJECTION_CODES.has(code)).toBe(true);
      await mountInConversation();

      fireEvent.change(input(), { target: { value: `待发送草稿-${code}` } });
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
      await flush(20);

      expect(allSends()).toHaveLength(1);
      expect(input()).toHaveValue('');
      expect(transcriptText()).toContain(`待发送草稿-${code}`);

      await act(async () => {
        latest().emit({ type: 'error', code, recoverable: true, message: `rejected:${code}` });
      });
      await flush(20);

      expect(input()).toHaveValue(`待发送草稿-${code}`);
      expect(transcriptText()).not.toContain(`待发送草稿-${code}`);
      if (code !== 'send_conversation_mismatch') {
        expect(screen.getByRole('alert')).toBeInTheDocument();
      }
    },
  );

  it('restores image attachment tray and removes ghost bubble on send rejection, and resends without re-uploading', async () => {
    await mountInConversation();
    const image = new File([new Uint8Array([137, 80, 78, 71])], 'sample.png', { type: 'image/png' });
    await attachFiles([image]);
    expect(trayNames().some((name) => name.includes('sample.png'))).toBe(true);
    const uploadsBeforeSend = uploadCount;

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);

    expect(allSends()).toHaveLength(1);
    expect(trayNames()).toEqual([]);

    await act(async () => {
      latest().emit({ type: 'error', code: 'send_conversation_busy', recoverable: true, message: '会话正忙' });
    });
    await flush(50);

    expect(trayNames().some((name) => name.includes('sample.png'))).toBe(true);
    const trayImg = within(screen.getByRole('list', { name: '附件' })).getByRole('listitem').querySelector('img');
    expect(trayImg?.getAttribute('src')).toMatch(/^blob:/);
    expect(document.querySelectorAll('.ws2-lines [data-role="user"]')).toHaveLength(0);

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(allSends()).toHaveLength(2);
    expect(uploadCount).toBe(uploadsBeforeSend);
  });

  it('restores text and mixed attachments (image + file) on send rejection', async () => {
    await mountInConversation();
    const image = new File([new Uint8Array([137, 80, 78, 71])], 'diagram.png', { type: 'image/png' });
    const note = new File(['hello world'], 'notes.txt', { type: 'text/plain' });
    await attachFiles([image, note]);
    fireEvent.change(input(), { target: { value: '请同时看这张图和这份笔记' } });

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);

    expect(allSends()).toHaveLength(1);
    expect(input()).toHaveValue('');
    expect(trayNames()).toEqual([]);

    await act(async () => {
      latest().emit({ type: 'error', code: 'send_failed', recoverable: true, message: '发送失败' });
    });
    await flush(50);

    expect(input()).toHaveValue('请同时看这张图和这份笔记');
    const restored = trayNames();
    expect(restored.some((name) => name.includes('diagram.png'))).toBe(true);
    expect(restored.some((name) => name.includes('notes.txt'))).toBe(true);
    expect(transcriptText()).not.toContain('请同时看这张图和这份笔记');
  });

  it('sends text, a picture or both again by itself when the connection is lost before turn.accepted', async () => {
    await mountInConversation();
    const picture = () => new File([new Uint8Array([137, 80, 78, 71])], 'only.png', { type: 'image/png' });
    const sends = () => FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((frame) => frame.type === 'chat.send');

    for (const [text, files] of [['断连前的纯文本', []], ['', [picture()]], ['断连前的混合附件', [picture()]]] as const) {
      const before = sends().length;
      if (files.length) await attachFiles([...files]);
      fireEvent.change(input(), { target: { value: text } });
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
      await flush(50);
      expect(sends()).toHaveLength(before + 1);

      await act(async () => { latest().drop(1006); });
      await flush(20);
      expect(input()).toHaveValue('');
      expect(trayNames()).toEqual([]);
      expect(transcriptText()).toContain(text);

      await flush(1100);
      await act(async () => { latest().open(); });
      await flush(50);
      const [first, again] = sends().slice(before);
      expect(again).toMatchObject({ ...first });
      expect(sends()).toHaveLength(before + 2);

      await act(async () => {
        const reply = { conversation_id: 'conv-a', worldline: 'steins_gate' };
        latest().emit({ type: 'turn.accepted', task_id: again.send_id, queued: false, repeated: true, ...reply });
      });
      await flush(20);
      expect(input()).toHaveValue('');
      if (text) expect(transcriptText().split(text)).toHaveLength(2);
    }
  });

  it.each([
    { content: '[EMO:neutral] 届いてるわ。', reason: undefined, expected: '届いてるわ。' },
    { content: '[EMO:neutral] 届いてるわ。', reason: 'cut', expected: '没说完：服务商那边中途断了。' },
    { content: '', reason: 'empty', expected: '没有回复：模型没有给出能用的内容' },
  ])('shows the reply stored after reconnecting ($reason)', async ({ content, reason, expected }) => {
    await mountInConversation();
    fireEvent.change(input(), { target: { value: '断线前问的' } });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    await act(async () => { latest().drop(1006); });
    await flush(1100);
    await act(async () => { latest().open(); });
    await flush(50);
    const again = FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((frame) => frame.type === 'chat.send').at(-1)!;

    const answered = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (req, init) => (String(req).includes('/messages?')
      ? json([
        { id: 1, role: 'user', content: '断线前问的', turn_id: again.send_id },
        { id: 2, role: 'assistant', content, turn_id: again.send_id, ending: reason ? { reason } : undefined },
      ])
      : answered(req, init)));
    await act(async () => {
      latest().emit({
        type: 'turn.accepted', task_id: again.send_id, queued: false, repeated: true,
        conversation_id: 'conv-a', worldline: 'steins_gate',
      });
    });
    await flush(100);

    expect(transcriptText()).toContain(expected);
    if (content) expect(transcriptText().split('届いてるわ。')).toHaveLength(2);
    expect(transcriptText().split('断线前问的')).toHaveLength(2);
  });

  it('does NOT restore draft or attachments after turn.accepted on subsequent disconnect or turn error', async () => {
    await mountInConversation();
    const img = new File([new Uint8Array([137, 80, 78, 71])], 'accepted.png', { type: 'image/png' });
    await attachFiles([img]);
    fireEvent.change(input(), { target: { value: '已受理的消息' } });

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '发送' })); });
    await flush(50);
    expect(input()).toHaveValue('');
    expect(trayNames()).toEqual([]);

    await act(async () => {
      latest().emit({
        type: 'turn.accepted',
        task_id: 'task-1',
        queued: false,
        conversation_id: 'conv-a',
        worldline: 'steins_gate',
      });
      latest().emit({
        type: 'turn.started',
        turn_id: 'task-1',
        conversation_id: 'conv-a',
        generation: 2,
      });
    });
    await flush(20);

    await act(async () => {
      latest().emit({ type: 'error', code: 'turn_failed', recoverable: true, message: '模型超时' });
    });
    await flush(20);
    expect(input()).toHaveValue('');
    expect(trayNames()).toEqual([]);
    expect(transcriptText()).toContain('已受理的消息');

    await act(async () => { latest().drop(1006); });
    await flush(20);
    expect(input()).toHaveValue('');
    expect(trayNames()).toEqual([]);
    expect(transcriptText()).toContain('已受理的消息');
  });
});
