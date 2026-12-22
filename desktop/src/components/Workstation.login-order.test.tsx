import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Workstation } from './Workstation';
import { resetCapabilities } from '../workstation/capabilities';
import { setStage2Source } from '../workstation/stage2/source';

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
  firstWebSearchProvider: () => 'tavily',
}));
vi.mock('../design-system/useReducedMotion', () => ({ useReducedMotion: () => true }));
vi.mock('./TtsDebugPanel', () => ({ TtsDebugPanel: () => null }));
vi.mock('./AvatarViewer', () => ({ default: () => null }));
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

type Frame = Record<string, unknown>;

type ConversationRow = {
  id: string;
  title: string;
  title_source: string;
  is_default: boolean;
  is_pinned: boolean;
  provider_id: string;
  model_id: string;
  identity_mode: string;
  last_active_at: string;
};

let rows: ConversationRow[] = [];

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];

  readyState = 0;
  sent: Frame[] = [];
  conversationId: string | null = null;
  worldline = 'steins_gate';
  providerId = 'deepseek';
  model = 'deepseek-flash';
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

  ready() {
    const auth = this.sent.findLast((f) => f.type === 'auth')!;
    this.emit({
      type: 'session.ready',
      conversation_id: this.conversationId,
      conversation_mode: auth.conversation_mode,
      worldline: this.worldline,
      generation: 1,
      provider_id: this.providerId,
      model: this.model,
      reasoning_effort: 'high',
    });
  }

  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      this.conversationId = (frame.conversation_id as string | null) ?? null;
      this.worldline = (frame.worldline as string) ?? 'steins_gate';
      queueMicrotask(() => this.ready());
      return;
    }
    if (frame.type === 'conversation.switch') {
      this.conversationId = frame.conversation_id as string;
      queueMicrotask(() => this.emit({
        type: 'conversation.switched',
        request_id: frame.request_id,
        conversation_id: this.conversationId,
        worldline: this.worldline,
        generation: 2,
        reasoning_effort: 'high',
      }));
      return;
    }
    if (frame.type === 'session.set_runtime') {
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: this.providerId,
        model: this.model,
        reasoning_effort: 'high',
        effective: 'immediate',
      }));
    }
  }
}

const json = (body: unknown, status = 200) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => body,
  clone() { return this; },
} as unknown as Response);

const emptyResponse = (status = 204) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => null,
  clone() { return this; },
} as unknown as Response);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function capabilityManifest(deepseekConfigured: boolean) {
  return {
    provider_id: 'deepseek',
    model: 'deepseek-flash',
    model_supports: { image_input: false, pdf_input: false, source: 'models_dev' },
    capabilities: {
      vision: { state: 'off', gate: 'not_applicable', sends_to: [], reason: 'model_text_only', opt_in: { required: false, enabled: false } },
      ocr: deepseekConfigured
        ? { state: 'ready', gate: 'verified', sends_to: ['deepseek'], reason: null, opt_in: { required: false, enabled: false } }
        : { state: 'off', gate: 'not_applicable', sends_to: [], reason: 'no_deepseek_key', opt_in: { required: false, enabled: false } },
      web_search: { state: 'off', gate: 'not_applicable', sends_to: [], reason: 'no_search_key', opt_in: { required: false, enabled: false } },
      web_fetch: { state: 'off', gate: 'not_applicable', sends_to: [], reason: 'no_search_key', opt_in: { required: false, enabled: false } },
      voice_input: { state: 'off', gate: 'not_applicable', sends_to: [], reason: 'model_absent', opt_in: { required: false, enabled: false } },
      sheets: { state: 'ready', gate: 'verified', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
    },
  };
}

function providerList(configured: boolean) {
  return [{
    id: 'deepseek',
    display_name: 'DeepSeek',
    default_model: 'deepseek-flash',
    default_model_capability: {
      id: 'deepseek-flash',
      display_name: 'DeepSeek Flash',
      lifecycle: 'stable',
      callable: true,
      source: 'manifest',
      thinking_control: null,
    },
    catalog: [{
      id: 'deepseek-flash',
      display_name: 'DeepSeek Flash',
      lifecycle: 'stable',
      callable: true,
      source: 'manifest',
      thinking_control: null,
    }],
    catalog_version: 1,
    configured,
    credential_required: true,
    model_discovery: false,
    enabled: true,
  }];
}

function classifyRequest(method: string, url: string): string | null {
  if (url.startsWith('/api/conversations?')) return 'conversations';
  if (method === 'POST' && url === '/api/providers/deepseek/credentials') return 'credentials POST';
  if (url === '/api/providers') return 'providers';
  if (url === '/api/search/settings') return 'search/settings';
  if (url.startsWith('/api/capabilities?')) return 'capabilities';
  return null;
}

async function flush(ms = 20) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function openAllSockets() {
  for (const sock of FakeWebSocket.instances) {
    if (sock.readyState === 0) sock.open();
  }
}

function pastePdf(name = 'notes.pdf') {
  const field = screen.getByLabelText('输入消息');
  const form = field.closest('form')!;
  const pdf = new File(['%PDF-1.4\n'], name, { type: 'application/pdf' });
  fireEvent.paste(field, {
    clipboardData: {
      files: [pdf],
      getData: () => '',
    },
  });
  return { field, form };
}

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
  localStorage.clear();
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  resetCapabilities();
  setStage2Source(null);
  FakeWebSocket.instances = [];
  rows = [
    {
      id: 'conv-a',
      title: 'Session A',
      title_source: 'user',
      is_default: false,
      is_pinned: false,
      provider_id: 'deepseek',
      model_id: 'deepseek-flash',
      identity_mode: 'okabe',
      last_active_at: '2026-09-28T00:00:00Z',
    },
    {
      id: 'conv-b',
      title: 'Session B',
      title_source: 'user',
      is_default: false,
      is_pinned: false,
      provider_id: 'deepseek',
      model_id: 'deepseek-flash',
      identity_mode: 'okabe',
      last_active_at: '2026-09-28T00:01:00Z',
    },
  ];
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  cleanup();
  resetCapabilities();
  setStage2Source(undefined);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('[650] post-login request order, legacy key migration, and delete turn.cancel snapshot', () => {
  it('issues initial requests in pre-split order after unlock when no legacy key exists', async () => {
    const order: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      const kind = classifyRequest(method, url);
      if (kind) order.push(kind);
      if (url.startsWith('/api/conversations?')) return json(rows);
      if (url === '/api/providers') return json(providerList(true));
      if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
      if (url.startsWith('/api/capabilities?')) return json(capabilityManifest(true));
      return json({});
    }));

    const view = render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="locked" />,
    );
    await flush(1000);
    expect(order).toEqual([]);

    view.rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(50);

    expect(order.slice(0, 4)).toEqual([
      'conversations',
      'providers',
      'search/settings',
      'capabilities',
    ]);
    expect(order.filter((k) => k === 'capabilities')).toHaveLength(1);
  });

  it.each([0, 30])(
    'waits for legacy key migration (delay=%ims) before querying capabilities so PDF can be sent without reopening settings',
    async (delayMs) => {
      localStorage.setItem('amadeus_pc_api_key', 'sk-legacy-test-placeholder');
      let deepseekConfigured = false;
      const order: string[] = [];
      let credentialPostFinished = false;

      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        const kind = classifyRequest(method, url);
      if (kind) order.push(kind);

        if (url.startsWith('/api/conversations?')) return json(rows);
        if (method === 'POST' && url === '/api/providers/deepseek/credentials') {
          if (delayMs > 0) {
            await new Promise((resolve) => setTimeout(resolve, delayMs));
          }
          deepseekConfigured = true;
          credentialPostFinished = true;
          return json({ ok: true });
        }
        if (url === '/api/providers') return json(providerList(deepseekConfigured));
        if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
        if (url.startsWith('/api/capabilities?')) {
          expect(credentialPostFinished).toBe(true);
          return json(capabilityManifest(deepseekConfigured));
        }
        if (method === 'POST' && url === '/api/conversations') {
          return json({
            id: 'conv-new',
            title: '新对话',
            title_source: 'auto',
            is_default: false,
            is_pinned: false,
            provider_id: 'deepseek',
            model_id: 'deepseek-flash',
            identity_mode: 'okabe',
            last_active_at: '2026-09-28T00:05:00Z',
          });
        }
        if (method === 'POST' && url.includes('/attachments')) {
          return json({ id: 'att-pdf-1', kind: 'file', name: 'notes.pdf', mime: 'application/pdf', size: 10 });
        }
        return json({});
      }));

      const view = render(
        <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="locked" />,
      );
      await flush(100);
      expect(order).toEqual([]);

      view.rerender(
        <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
      );
      await flush(100);
      act(() => openAllSockets());
      await flush(100);
      act(() => openAllSockets());
      await flush(100);

      expect(localStorage.getItem('amadeus_pc_api_key')).toBeNull();
      expect(order.slice(0, 3)).toEqual(['conversations', 'credentials POST', 'search/settings']);
      expect(order.indexOf('credentials POST')).toBeLessThan(order.indexOf('capabilities'));
      expect(order.indexOf('credentials POST')).toBeLessThan(order.indexOf('providers'));
      expect(order.filter((k) => k === 'capabilities')).toHaveLength(1);

      const { field } = pastePdf('notes.pdf');
      fireEvent.change(field, { target: { value: '帮我读一下这份文档' } });
      await flush(600);
      await flush(5000);

      expect(screen.queryByText(/还没填 DeepSeek 的密钥/)).toBeNull();
      const sendButton = screen.getByRole('button', { name: '发送' });
      expect(sendButton).toBeEnabled();

      await act(async () => {
        fireEvent.click(sendButton);
      });
      await flush(100);
      act(() => openAllSockets());
      await flush(100);

      const chatFrames = FakeWebSocket.instances.flatMap((s) => s.sent).filter((f) => f.type === 'chat.send');
      expect(chatFrames).toHaveLength(1);
      expect(chatFrames[0]).toMatchObject({
        content: '帮我读一下这份文档',
        attachment_ids: ['att-pdf-1'],
      });
    },
  );

  it('releases capability query without stalling when legacy key migration fails', async () => {
    localStorage.setItem('amadeus_pc_api_key', 'sk-legacy-fail-placeholder');
    const order: string[] = [];
    const postDeferred = deferred<Response>();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      const kind = classifyRequest(method, url);
      if (kind) order.push(kind);
      if (url.startsWith('/api/conversations?')) return json(rows);
      if (method === 'POST' && url === '/api/providers/deepseek/credentials') return postDeferred.promise;
      if (url === '/api/providers') return json(providerList(false));
      if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
      if (url.startsWith('/api/capabilities?')) return json(capabilityManifest(false));
      return json({});
    }));

    const view = render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="locked" />,
    );
    view.rerender(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(50);

    expect(order).toEqual(['conversations', 'credentials POST', 'search/settings']);
    expect(order).not.toContain('capabilities');

    await act(async () => {
      postDeferred.resolve(json({ detail: { code: 'credential_save_failed' } }, 500));
    });
    await flush(50);

    expect(order.filter((k) => k === 'capabilities')).toHaveLength(1);
    expect(localStorage.getItem('amadeus_pc_api_key')).toBe('sk-legacy-fail-placeholder');
  });

  it('does not stall or leak requests when logging out mid-migration and logging back in', async () => {
    localStorage.setItem('amadeus_pc_api_key', 'sk-legacy-logout-placeholder');
    let deepseekConfigured = false;
    const order: string[] = [];
    const firstPost = deferred<Response>();
    let postCount = 0;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      const kind = classifyRequest(method, url);
      if (kind) order.push(kind);
      if (url.startsWith('/api/conversations?')) return json(rows);
      if (method === 'POST' && url === '/api/providers/deepseek/credentials') {
        postCount += 1;
        if (postCount === 1) return firstPost.promise;
        deepseekConfigured = true;
        return json({ ok: true });
      }
      if (url === '/api/providers') return json(providerList(deepseekConfigured));
      if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
      if (url.startsWith('/api/capabilities?')) return json(capabilityManifest(deepseekConfigured));
      return json({});
    }));

    const first = render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(50);
    expect(order).toEqual(['conversations', 'credentials POST', 'search/settings']);

    first.unmount();
    deepseekConfigured = true;
    await act(async () => {
      firstPost.resolve(json({ ok: true }));
    });
    await flush(50);
    expect(order).toEqual(['conversations', 'credentials POST', 'search/settings']);
    expect(localStorage.getItem('amadeus_pc_api_key')).toBeNull();

    order.length = 0;
    render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(100);
    act(() => openAllSockets());
    await flush(100);

    expect(order.slice(0, 4)).toEqual(['conversations', 'providers', 'search/settings', 'capabilities']);
    const { field } = pastePdf('after-relogin.pdf');
    fireEvent.change(field, { target: { value: '重新登录后发送' } });
    await flush(600);
    expect(screen.queryByText(/还没填 DeepSeek 的密钥/)).toBeNull();
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
  });

  it('retries legacy key migration cleanly if logout happens before a failing migration completes', async () => {
    localStorage.setItem('amadeus_pc_api_key', 'sk-legacy-retry-placeholder');
    let deepseekConfigured = false;
    const order: string[] = [];
    const firstPost = deferred<Response>();
    let postCount = 0;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      const kind = classifyRequest(method, url);
      if (kind) order.push(kind);
      if (url.startsWith('/api/conversations?')) return json(rows);
      if (method === 'POST' && url === '/api/providers/deepseek/credentials') {
        postCount += 1;
        if (postCount === 1) return firstPost.promise;
        deepseekConfigured = true;
        return json({ ok: true });
      }
      if (url === '/api/providers') return json(providerList(deepseekConfigured));
      if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
      if (url.startsWith('/api/capabilities?')) return json(capabilityManifest(deepseekConfigured));
      return json({});
    }));

    const first = render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(50);
    expect(order).toEqual(['conversations', 'credentials POST', 'search/settings']);

    first.unmount();
    await act(async () => {
      firstPost.resolve(json({ detail: { code: 'aborted' } }, 500));
    });
    await flush(50);
    expect(order).toEqual(['conversations', 'credentials POST', 'search/settings']);
    expect(localStorage.getItem('amadeus_pc_api_key')).toBe('sk-legacy-retry-placeholder');

    order.length = 0;
    render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />,
    );
    await flush(100);
    act(() => openAllSockets());
    await flush(100);
    act(() => openAllSockets());
    await flush(100);

    expect(localStorage.getItem('amadeus_pc_api_key')).toBeNull();
    expect(order.slice(0, 3)).toEqual(['conversations', 'credentials POST', 'search/settings']);
    expect(order.indexOf('credentials POST')).toBeLessThan(order.indexOf('capabilities'));
    const { field } = pastePdf('retry-relogin.pdf');
    fireEvent.change(field, { target: { value: '重试迁移后发送' } });
    await flush(600);
    expect(screen.queryByText(/还没填 DeepSeek 的密钥/)).toBeNull();
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
  });

  it.each([
    { label: 'running -> idle during DELETE', runningAtClick: true, runningAtResponse: false, expectedCancels: 1 },
    { label: 'idle -> running during DELETE', runningAtClick: false, runningAtResponse: true, expectedCancels: 0 },
    { label: 'idle -> idle during DELETE', runningAtClick: false, runningAtResponse: false, expectedCancels: 0 },
  ])(
    'decides turn.cancel from reply state at delete click time ($label)',
    async ({ runningAtClick, runningAtResponse, expectedCancels }) => {
      const deleteDeferred = deferred<Response>();

      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        if (url.startsWith('/api/conversations?')) return json(rows);
        if (url.startsWith('/api/conversations/conv-a/messages')) return json([]);
        if (url.startsWith('/api/conversations/conv-b/messages')) return json([]);
        if (method === 'DELETE' && url.startsWith('/api/conversations/conv-a?')) return deleteDeferred.promise;
        if (url === '/api/providers') return json(providerList(true));
        if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
        if (url.startsWith('/api/capabilities?')) return json(capabilityManifest(true));
        return json({});
      }));

      render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
      await flush(50);
      act(() => openAllSockets());
      await flush(50);

      fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '空白页草稿' } });
      fireEvent.click(screen.getByText('Session B'));
      await flush(50);
      fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: 'B 草稿' } });

      fireEvent.click(screen.getByText('Session A'));
      await flush(50);

      const chat = FakeWebSocket.instances[FakeWebSocket.instances.length - 1]!;
      act(() => {
        chat.emit({ type: 'conversation.turn_state', conversation_id: 'conv-a', running: runningAtClick, queued: [] });
      });
      await flush(20);

      fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 Session A' }), { key: 'Enter' });
      fireEvent.click(screen.getByRole('menuitem', { name: '删除 Session A' }));
      fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
      await flush(20);

      act(() => {
        chat.emit({ type: 'conversation.turn_state', conversation_id: 'conv-a', running: runningAtResponse, queued: [] });
      });
      await flush(20);

      rows = rows.filter((row) => row.id !== 'conv-a');
      await act(async () => {
        deleteDeferred.resolve(emptyResponse(204));
      });
      await flush(50);

      const cancels = FakeWebSocket.instances.flatMap((s) => s.sent).filter((f) => f.type === 'turn.cancel');
      expect(cancels).toHaveLength(expectedCancels);
      expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('空白页草稿');

      act(() => openAllSockets());
      await flush(50);
      fireEvent.click(screen.getByText('Session B'));
      await flush(50);
      expect((screen.getByLabelText('输入消息') as HTMLTextAreaElement).value).toBe('B 草稿');
    },
  );
});

describe('[673] what one login leaves behind for the next', () => {
  function stubBackend(options: { providers?: () => Promise<Response>; capabilityRequests?: () => void; ocrReady?: () => boolean } = {}) {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/conversations?')) return json(rows);
      if (url === '/api/providers') return options.providers ? options.providers() : json(providerList(true));
      if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false, order: ['tavily'] });
      if (url.startsWith('/api/capabilities?')) {
        options.capabilityRequests?.();
        return json(capabilityManifest(options.ocrReady?.() ?? true));
      }
      return json({});
    }));
  }

  const abilities = async () => {
    if (!screen.queryByRole('list', { name: '能力' })) {
      fireEvent.click(screen.getByRole('button', { name: /^系统设置/ }));
      fireEvent.click(within(screen.getByRole('navigation', { name: '系统菜单' })).getByRole('button', { name: /^连接/ }));
    }
    await flush(50);
    const list = screen.getByRole('list', { name: '能力' });
    return within(list).getAllByRole('listitem').find((item) => item.textContent?.startsWith('读文件'))?.textContent ?? '';
  };

  const unlockedWorkstation = () => (
    <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="done" />
  );

  it('reads the capabilities again when the same page logs in a second time', async () => {
    let capabilityRequests = 0;
    let ocrReady = true;
    stubBackend({ capabilityRequests: () => { capabilityRequests += 1; }, ocrReady: () => ocrReady });

    const first = render(unlockedWorkstation());
    await flush(50);
    expect(capabilityRequests).toBe(1);
    expect(await abilities()).toContain('读文件能用');
    first.unmount();

    ocrReady = false;
    render(
      <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} entrance="locked" />,
    );
    await flush(50);
    cleanup();
    render(unlockedWorkstation());
    await flush(50);

    expect(capabilityRequests).toBe(2);
    expect(await abilities()).not.toContain('读文件能用');
  });

  it('does not write the model shelf from a provider list that arrives after the workstation is gone', async () => {
    const providers = deferred<Response>();
    stubBackend({ providers: () => providers.promise });
    const view = render(unlockedWorkstation());
    await flush(50);
    view.unmount();

    await act(async () => {
      providers.resolve(json([{ ...providerList(true)[0], visible_models: ['deepseek-flash'] }]));
    });
    await flush(50);

    expect(localStorage.getItem('amadeus_pc_model_shelf')).toBeNull();
  });

});
