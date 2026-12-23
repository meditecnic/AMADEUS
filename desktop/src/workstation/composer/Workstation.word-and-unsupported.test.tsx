import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from '../../components/Workstation';

const DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';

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
  SettingsModal: () => null,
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

type Frame = Record<string, unknown>;

const THINKING_CONTROL = {
  kind: 'effort' as const,
  label: '思考',
  native: true,
  default: 'low',
  request_mode: 'reasoning_effort' as const,
  options: [{ value: 'low', label: '浅' }, { value: 'high', label: '深' }],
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

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      if (this.url.includes('/ws/voice')) return;
      this.conversationId = frame.conversation_id ?? null;
      queueMicrotask(() => this.emit({
        type: 'session.ready',
        conversation_id: this.conversationId,
        conversation_mode: frame.conversation_mode,
        worldline: this.worldline,
        generation: 1,
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: 'low',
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
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: 'low',
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: frame.provider_id ?? 'deepseek',
        model: frame.model ?? 'deepseek-flash',
        reasoning_effort: frame.reasoning_effort ?? 'low',
        effective: 'immediate',
      }));
    }
  }
}

let uploadCalls: Array<{ conversationId: string; name: string; contentType: string }>;
let nextUploadResponse: Response | null;

const latest = () => FakeWebSocket.instances.filter((ws) => !ws.url.includes('/ws/voice')).at(-1)!;
const allSends = () => FakeWebSocket.instances.flatMap((ws) => ws.sent).filter((f) => f.type === 'chat.send');
const input = () => screen.getByLabelText('输入消息') as HTMLTextAreaElement;
const sendBtn = () => screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;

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
  localStorage.setItem('amadeus_pc_session_id', 'word-upload-session');
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });

  FakeWebSocket.instances = [];
  uploadCalls = [];
  nextUploadResponse = null;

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

  let created = 0;
  const convRow = (id: string, title: string) => ({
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
  let rows = [convRow('conv-a', '已有会话')];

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
        catalog: [FLASH_MODEL],
        enabled: true,
        selector_admission: 'admitted',
        source: 'builtin',
      }]);
    }
    if (url.startsWith('/api/providers/deepseek/models')) {
      return json({ catalog: [FLASH_MODEL], discovery_status: 'live' });
    }
    if (url.startsWith('/api/capabilities?')) {
      return json({
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        model_supports: { image_input: false, source: 'models_dev' },
        capabilities: {
          vision: { state: 'off', reason: 'model_text_only', sends_to: [] },
          web_search: { state: 'off', reason: 'no_search_key', sends_to: [] },
          voice_input: { state: 'ready', reason: null, sends_to: [] },
        },
      });
    }
    if (url.startsWith('/api/conversations?')) return json(rows.map((r) => ({ ...r })));
    if (url === '/api/conversations' && method === 'POST') {
      created += 1;
      const row = convRow(`created-${created}`, `新会话 ${created}`);
      rows = [row, ...rows];
      return json(row, 201);
    }
    if (url.includes('/attachments?') && method === 'POST') {
      const parsed = new URL(url, 'http://localhost');
      const headers = new Headers(init?.headers);
      const name = parsed.searchParams.get('name') ?? '';
      const contentType = headers.get('content-type') ?? '';
      uploadCalls.push({
        conversationId: parsed.pathname.split('/')[3],
        name,
        contentType,
      });
      if (nextUploadResponse) {
        const res = nextUploadResponse;
        nextUploadResponse = null;
        return res;
      }
      return json({
        id: `att-${uploadCalls.length}`,
        kind: 'file',
        name,
        mime: contentType,
        size: 64,
        chars: 20,
        thumbnail: false,
        available: true,
      }, 201);
    }
    if (url.startsWith('/api/conversations/') && url.includes('/messages?')) return json([]);
    if (url.startsWith('/api/voice/input')) {
      return json({
        local_model: { id: 'sensevoice-small-int8', state: 'ready', size_bytes: 1, downloaded_bytes: 1, error: null, manual_path: '' },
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
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush(50);
  await act(async () => { latest().open(); });
  await flush(50);
}

describe('[662] unsupported format feedback and .docx upload', () => {
  it('immediately shows an explanation when picking unsupported .doc or .ppt on a blank draft', async () => {
    await mountReady();
    const doc = new File(['legacy'], 'old.doc', { type: 'application/msword' });
    await act(async () => {
      fireEvent.paste(input(), { clipboardData: { files: [doc], getData: () => '' } });
    });
    await flush(50);

    const alert = screen.getByRole('alert');
    expect(alert.textContent).toBe('old.doc：暂不支持这种文件类型，另存为 .docx 再传。');
    expect(screen.queryByRole('list', { name: '附件' })).toBeNull();
    expect(uploadCalls).toHaveLength(0);
  });

  it('shows an explanation when picking unsupported .ppt in an existing conversation', async () => {
    await mountReady();
    const row = document.querySelector<HTMLButtonElement>('[data-conversation-id="conv-a"] .conversation-select');
    expect(row).not.toBeNull();
    fireEvent.click(row!);
    await flush(50);

    const ppt = new File(['legacy'], 'deck.ppt', { type: 'application/vnd.ms-powerpoint' });
    await act(async () => {
      fireEvent.paste(input(), { clipboardData: { files: [ppt], getData: () => '' } });
    });
    await flush(50);

    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('deck.ppt');
    expect(alert.textContent).toContain('暂不支持');
    expect(screen.queryByRole('list', { name: '附件' })).toBeNull();
  });

  it('surfaces backend rejection when a blank draft deferred upload fails on send', async () => {
    await mountReady();
    const docx = new File(['broken'], 'broken.docx', { type: DOCX_MIME });
    await act(async () => {
      fireEvent.paste(input(), { clipboardData: { files: [docx], getData: () => '' } });
    });
    await flush(600);

    nextUploadResponse = json({ detail: { code: 'invalid_attachment_content' } }, 422);
    await act(async () => { fireEvent.click(sendBtn()); });
    await flush(50);

    const alert = screen.getByRole('alert');
    expect(alert.textContent).toContain('broken.docx');
    expect(alert.textContent).toContain('损坏');
    expect(allSends()).toEqual([]);
  });

  it('keeps source and markup files that the system calls text selectable in the file picker', async () => {
    await mountReady();
    const generalPicker = [...document.querySelectorAll<HTMLInputElement>('input[type="file"]')]
      .find((el) => el.accept !== 'image/*');
    const accepted = generalPicker!.accept.split(',');
    expect(accepted).toEqual(expect.arrayContaining(['.vue', '.svelte', '.dart', '.tex', 'text/*']));
  });

  it('accepts .docx in the file picker and sends it', async () => {
    await mountReady();
    const fileInputs = [...document.querySelectorAll<HTMLInputElement>('input[type="file"]')];
    const generalPicker = fileInputs.find((el) => el.accept !== 'image/*');
    expect(generalPicker).toBeDefined();
    expect(generalPicker!.accept).toContain('.docx');
    expect(generalPicker!.accept).not.toMatch(/(^|,)\.doc($|,)/);
    expect(generalPicker!.accept).not.toMatch(/(^|,)\.ppt($|,)/);

    const docx = new File(['pk-docx'], '报告.docx', { type: '' });
    await act(async () => {
      fireEvent.change(generalPicker!, { target: { files: [docx] } });
    });
    await flush(600);

    const tray = screen.getByRole('list', { name: '附件' });
    expect(within(tray).getByText('报告.docx')).toBeTruthy();
    expect(sendBtn().disabled).toBe(false);

    await act(async () => { fireEvent.click(sendBtn()); });
    await flush(50);

    expect(uploadCalls).toHaveLength(1);
    expect(uploadCalls[0].name).toBe('报告.docx');
    expect(uploadCalls[0].contentType).toBe(DOCX_MIME);
    expect(allSends()).toHaveLength(1);
  });

  it('keeps a scan in the tray when the model in use cannot see it, even if that shows only on send', async () => {
    await mountReady();
    nextUploadResponse = json({
      id: 'att-scan', kind: 'file', name: '旧合同.pdf', mime: 'application/pdf', size: 64, pages: 3, chars: 0,
      thumbnail: false, available: true,
    }, 201);
    await act(async () => {
      fireEvent.paste(input(), {
        clipboardData: { files: [new File(['%PDF-1.7'], '旧合同.pdf', { type: 'application/pdf' })], getData: () => '' },
      });
    });
    fireEvent.change(input(), { target: { value: '这份合同写了什么' } });
    await flush(600);
    await act(async () => { fireEvent.click(sendBtn()); });
    await flush(600);

    expect(uploadCalls).toHaveLength(1);
    expect(allSends()).toHaveLength(0);
    expect(screen.getByText(/扫描件要靠看图来读/)).toBeTruthy();
    expect(within(screen.getByRole('list', { name: '附件' })).getByText('旧合同.pdf')).toBeTruthy();
    expect((input() as HTMLTextAreaElement).value).toBe('这份合同写了什么');
    expect(sendBtn().disabled).toBe(true);
  });

  it.each([
    ['attachment_encrypted', /要密码才能打开/],
    ['attachment_no_text', /另存为 PDF 再传/],
    ['attachment_unknown_encoding', /另存为 UTF-8 再传/],
    ['unsupported_attachment', /转了再传/],
  ])('says what to do when a document is refused with %s', async (code, advice) => {
    await mountReady();
    nextUploadResponse = json({ detail: { code } }, 422);
    await act(async () => {
      fireEvent.paste(input(), {
        clipboardData: { files: [new File(['%PDF-1.7'], '资料.pdf', { type: 'application/pdf' })], getData: () => '' },
      });
    });
    fireEvent.change(input(), { target: { value: '帮我看看' } });
    await flush(600);
    await act(async () => { fireEvent.click(sendBtn()); });
    await flush(600);
    expect(screen.getByRole('alert').textContent).toMatch(advice);
  });

  it('gives each kind of file that cannot be read its own advice', async () => {
    await mountReady();
    const files = ['旧账.xls', '更旧的.xls', '照片.heic'].map((name) => new File(['x'], name));
    await act(async () => { fireEvent.paste(input(), { clipboardData: { files, getData: () => '' } }); });
    await flush(50);
    expect(screen.getByRole('alert').textContent).toBe(
      '旧账.xls、更旧的.xls：暂不支持这种文件类型，另存为 .xlsx 再传。照片.heic：暂不支持这种文件类型，转成 JPG 或 PNG 再传。',
    );
  });

  it('shows how far a long workbook was read, in the tray and under the line that took it', async () => {
    await mountReady();
    fireEvent.click(document.querySelector<HTMLButtonElement>('[data-conversation-id="conv-a"] .conversation-select')!);
    await flush(50);
    nextUploadResponse = json({
      id: 'att-book', kind: 'file', name: '流水.xlsx', mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      size: 2048, chars: 9000, cut: [{ sheet: '明细', row: 3456 }, { sheet: '日志', row: 0 }], thumbnail: false, available: true,
    }, 201);
    await act(async () => {
      fireEvent.paste(input(), { clipboardData: { files: [new File(['pk'], '流水.xlsx')], getData: () => '' } });
    });
    await flush(600);
    expect(screen.getByText('流水.xlsx 太长：「明细」只读到第 3456 行，「日志」没读。')).toBeTruthy();

    fireEvent.change(input(), { target: { value: '合计多少' } });
    await act(async () => { fireEvent.click(sendBtn()); });
    await flush(50);
    expect(within(screen.getByRole('list', { name: '随这句发出' })).getByText('「明细」只读到第 3456 行，「日志」没读')).toBeTruthy();
  });
});
