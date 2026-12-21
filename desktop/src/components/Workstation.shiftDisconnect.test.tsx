import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { Workstation } from './Workstation';
import { SHIFT_TIMING } from '../workstation/WorldlineShift';
import { resetShiftStageForTests } from '../workstation/shiftStage';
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
}));
vi.mock('./TtsDebugPanel', () => ({ TtsDebugPanel: () => null }));
vi.mock('./AvatarViewer', () => ({ default: () => <div data-testid="avatar-stage" /> }));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({
  BilingualMessage: ({ fallbackJa, fallbackZh }: { fallbackJa: string; fallbackZh?: string }) => (
    <span>{fallbackZh || fallbackJa}</span>
  ),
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

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  static holdWorldlineSwitch = false;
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
      this.conversationId = (frame.conversation_id as string | null) ?? null;
      this.worldline = (frame.worldline as 'steins_gate' | 'beta') ?? 'steins_gate';
      queueMicrotask(() => this.emit({
        type: 'session.ready',
        conversation_id: this.conversationId,
        conversation_mode: frame.conversation_mode,
        worldline: this.worldline,
        generation: 1,
        emotion: 'neutral',
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: null,
      }));
      return;
    }
    if (frame.type === 'conversation.switch') {
      this.conversationId = frame.conversation_id as string;
      queueMicrotask(() => this.emit({
        type: 'conversation.switched',
        request_id: frame.request_id,
        conversation_id: frame.conversation_id,
        worldline: this.worldline,
        generation: 2,
        emotion: 'neutral',
        reasoning_effort: null,
      }));
      return;
    }
    if (frame.type === 'worldline.switch') {
      if (FakeWebSocket.holdWorldlineSwitch) return;
      this.worldline = frame.target_worldline as 'steins_gate' | 'beta';
      this.conversationId = null;
      queueMicrotask(() => this.emit({
        type: 'worldline.switched',
        request_id: frame.request_id,
        worldline: frame.target_worldline,
        conversation_mode: 'draft',
        conversation_id: null,
        generation: 3,
        emotion: 'neutral',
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
        provider_id: (frame.provider_id as string) ?? 'deepseek',
        model: (frame.model as string) ?? 'deepseek-flash',
        reasoning_effort: (frame.reasoning_effort as string | null | undefined) ?? null,
        effective: 'immediate',
      }));
      return;
    }
    if (frame.type === 'chat.send') {
      const targetId = (frame.conversation_id as string) || this.conversationId || 'conv-sg-1';
      queueMicrotask(() => {
        this.emit({
          type: 'turn.accepted',
          task_id: 'task-1',
          queued: false,
          conversation_id: targetId,
          worldline: this.worldline,
        });
        this.emit({
          type: 'turn.started',
          conversation_id: targetId,
          turn_id: 'task-1',
          generation: 4,
        });
        this.emit({
          type: 'segment.ready',
          conversation_id: targetId,
          turn_id: 'task-1',
          generation: 4,
          segment_id: 0,
          ja: '了解。',
          zh: '收到，继续。',
          emotion: 'neutral',
        });
        this.emit({
          type: 'turn.completed',
          conversation_id: targetId,
          turn_id: 'task-1',
          generation: 4,
          segment_count: 1,
        });
      });
    }
  }
}

const makeRow = (id: string, title: string, worldline: 'steins_gate' | 'beta' = 'steins_gate') => ({
  id,
  worldline,
  title,
  title_source: 'user',
  is_default: false,
  is_pinned: false,
  is_selected: false,
  provider_id: 'deepseek',
  model_id: 'deepseek-flash',
  identity_mode: 'okabe',
  last_active_at: '2026-12-01T00:00:00Z',
  created_at: '2026-12-01T00:00:00Z',
});

const latestChatSocket = () => FakeWebSocket.instances.filter((ws) => !ws.url.includes('/ws/voice')).at(-1)!;

const flush = async (ms = 50) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
    for (let i = 0; i < 6; i += 1) await Promise.resolve();
  });
};

function WorkstationHarness({ onWorldlineChanged }: { onWorldlineChanged?: (next: 'steins_gate' | 'beta') => void }) {
  const [worldline, setWorldline] = useState<'steins_gate' | 'beta'>('steins_gate');
  return (
    <Workstation
      worldline={worldline}
      onWorldlineChange={(next) => {
        onWorldlineChanged?.(next);
        setWorldline(next);
      }}
      onLogout={vi.fn()}
    />
  );
}

describe('Workstation worldline shift WebSocket disconnect recovery', () => {
  beforeEach(() => {
    vi.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'requestAnimationFrame', 'cancelAnimationFrame', 'Date', 'performance'],
    });
    resetShiftStageForTests();
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem('amadeus_pc_session_id', 'shift-disconnect-session');
    localStorage.setItem('amadeus_pc_provider', 'deepseek');
    localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
    localStorage.setItem('amadeus_pc_enable_tts', 'false');
    localStorage.setItem('amadeus_pc_history_collapsed', 'false');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });
    setStage2Source(null);

    FakeWebSocket.instances = [];
    FakeWebSocket.holdWorldlineSwitch = false;

    vi.stubGlobal('WebSocket', FakeWebSocket);
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
    if (!Range.prototype.getClientRects) {
      Range.prototype.getClientRects = () => ({
        length: 0,
        item: () => null,
        [Symbol.iterator]: function* () {},
      }) as unknown as DOMRectList;
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      media: '',
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }));
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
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
      if (url.startsWith('/api/conversations?') && url.includes('worldline=beta')) {
        return json([makeRow('conv-beta-1', '观测笔记', 'beta')]);
      }
      if (url.startsWith('/api/conversations?')) {
        return json([
          makeRow('conv-sg-1', '实验记录', 'steins_gate'),
          makeRow('conv-sg-2', '备忘录', 'steins_gate'),
        ]);
      }
      if (url.startsWith('/api/conversations/conv-sg-1/messages?')) {
        return json([
          { id: 1, role: 'user', content: 'SG 原会话问题' },
          { id: 2, role: 'assistant', content: '元の返信。', translation: 'SG 原会话回复' },
        ]);
      }
      if (url.startsWith('/api/conversations/conv-sg-2/messages?')) {
        return json([
          { id: 3, role: 'assistant', content: '別の会話。', translation: '备忘录旧消息' },
        ]);
      }
      if (url.startsWith('/api/conversations/') && url.includes('/messages?')) {
        return json([]);
      }
      if (url.startsWith('/api/worldlines/summary')) {
        return json({
          steins_gate: { conversations: 2, memories: 0, last_active_at: '2026-12-01T00:00:00Z' },
          beta: { conversations: 1, memories: 0, last_active_at: '2026-12-01T00:00:00Z' },
        });
      }
      if (url.startsWith('/api/capabilities')) {
        return json({
          provider_id: 'deepseek',
          model: 'deepseek-flash',
          model_supports: { image_input: false, pdf_input: false, source: 'unknown' },
          capabilities: {
            vision: { state: 'unavailable', gate: 'not_applicable', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
            ocr: { state: 'unavailable', gate: 'not_applicable', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
            web_search: { state: 'off', gate: 'not_applicable', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
            web_fetch: { state: 'off', gate: 'not_applicable', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
            voice_input: { state: 'off', gate: 'not_applicable', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
            sheets: { state: 'ready', gate: 'verified', sends_to: [], reason: null, opt_in: { required: false, enabled: false } },
          },
        });
      }
      if (url.startsWith('/api/search/settings')) {
        return json({
          enabled: false,
          order: ['tinyfish', 'exa', 'tavily', 'firecrawl', 'gemini_native'],
          providers: {},
          keyless_fallback: { enabled: false, available: false, scope: 'no_key_only', sends_to: 'tavily', retains_queries: true },
          deepseek_search_fallback: { enabled: false, visible: false, available: false, sends_to: 'deepseek' },
          model_native_paid_fallback: { enabled: false, available: false },
          configured: false,
          active_provider: 'tavily',
          provider: 'tavily',
          fallback: null,
          fallback_note: '',
        });
      }
      if (url.startsWith('/api/voice-input/settings')) {
        return json({
          local_model: { id: 'sensevoice-small-int8', state: 'absent', runtime: 'missing', size_bytes: 0, downloaded_bytes: 0, error: null, manual_path: null },
          deepseek_asr_fallback: { enabled: false, visible: false, available: false, sends_to: 'deepseek' },
        });
      }
      return json({});
    }));
  });

  afterEach(() => {
    cleanup();
    resetShiftStageForTests();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  async function mountAndStartShift() {
    const onWorldlineChanged = vi.fn();
    render(<WorkstationHarness onWorldlineChanged={onWorldlineChanged} />);
    await flush(50);
    act(() => { latestChatSocket().open(); });
    await flush(50);

    fireEvent.click(screen.getByRole('button', { name: /No\.\d+.*实验记录/ }));
    await flush(50);
    expect(latestChatSocket().sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'conv-sg-1')).toBe(true);
    expect(screen.getByText('SG 原会话问题')).toBeTruthy();

    FakeWebSocket.holdWorldlineSwitch = true;
    fireEvent.click(screen.getByRole('button', { name: /^世界线 STEINS;GATE/ }));
    await flush(50);
    fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
    await flush(50);

    expect(screen.getByRole('status', { name: '世界线跃迁：β' })).toBeTruthy();
    const shiftFrame = latestChatSocket().sent.find((f) => f.type === 'worldline.switch');
    expect(shiftFrame).toMatchObject({
      type: 'worldline.switch',
      target_worldline: 'beta',
      request_id: expect.any(String),
    });

    return { onWorldlineChanged, socket: latestChatSocket() };
  }

  it.each([
    { label: 'pressing Esc', triggerExit: () => fireEvent.keyDown(window, { key: 'Escape' }) },
    { label: 'clicking Skip', triggerExit: () => fireEvent.click(screen.getByRole('button', { name: '跳过跃迁（Esc 或点击画面）' })) },
    { label: 'automatic failure settlement', triggerExit: () => {} },
  ])('settles shift and exits overlay on WebSocket disconnect via $label', async ({ triggerExit }) => {
    const { onWorldlineChanged, socket } = await mountAndStartShift();

    act(() => { socket.close(1012); });
    await flush(20);
    triggerExit();
    await flush(SHIFT_TIMING.failHold + SHIFT_TIMING.failExit + 100);

    expect(screen.queryByRole('status', { name: '世界线跃迁：β' })).toBeNull();
    expect(onWorldlineChanged).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeTruthy();
    expect(screen.getByTestId('session-error-toast')).toHaveTextContent('跃迁途中和本地服务断开了');
    expect(screen.getByText('SG 原会话问题')).toBeTruthy();
  });

  it('recovers after rollback so the user can send messages, switch conversations, and shift again', async () => {
    const { onWorldlineChanged, socket } = await mountAndStartShift();

    act(() => { socket.close(1012); });
    await flush(SHIFT_TIMING.failHold + SHIFT_TIMING.failExit + 200);

    expect(screen.queryByRole('status', { name: '世界线跃迁：β' })).toBeNull();
    expect(onWorldlineChanged).not.toHaveBeenCalled();

    const reconnected = latestChatSocket();
    expect(reconnected).not.toBe(socket);
    act(() => { reconnected.open(); });
    await flush(50);

    expect(reconnected.sent.find((f) => f.type === 'auth')).toMatchObject({
      type: 'auth',
      worldline: 'steins_gate',
      conversation_id: 'conv-sg-1',
      provider_id: 'deepseek',
      model: 'deepseek-flash',
    });

    const composer = screen.getByLabelText('输入消息') as HTMLTextAreaElement;
    expect(composer.disabled).toBe(false);
    fireEvent.change(composer, { target: { value: '断线恢复后的消息' } });
    fireEvent.keyDown(composer, { key: 'Enter' });
    await flush(50);

    expect(reconnected.sent.some((f) => f.type === 'chat.send' && f.content === '断线恢复后的消息')).toBe(true);
    expect(screen.getAllByText('收到，继续。').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: /No\.\d+.*备忘录/ }));
    await flush(50);
    expect(reconnected.sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'conv-sg-2')).toBe(true);
    expect(screen.getAllByText('备忘录旧消息').length).toBeGreaterThan(0);

    FakeWebSocket.holdWorldlineSwitch = false;
    fireEvent.click(screen.getByRole('button', { name: /^世界线 STEINS;GATE/ }));
    await flush(50);
    fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
    await flush(SHIFT_TIMING.cssHold + SHIFT_TIMING.cssExit + 200);

    expect(screen.queryByRole('status', { name: '世界线跃迁：β' })).toBeNull();
    expect(onWorldlineChanged).toHaveBeenCalledWith('beta');
    expect(screen.getByRole('button', { name: /^世界线 β/ })).toBeTruthy();
  });
});
