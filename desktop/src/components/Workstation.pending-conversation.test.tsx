import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { audioPlayer } from '../hooks/useAudioPlayer';
import { audioService } from '../services/AudioService';
import { Workstation } from './Workstation';
import { chooseConnection } from '../test/modelDeck';

// Keep the real Workstation, HistorySidebar and useAmadeusWS; replace peripherals only.
const playback = vi.hoisted(() => ({ playing: false }));
vi.mock('../hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ currentVolume: 0, isPlaying: playback.playing }),
  audioPlayer: { init: vi.fn(), playBase64: vi.fn(), stopAll: vi.fn(), holdAfterCurrent: vi.fn(), dropRest: vi.fn(), resume: vi.fn() },
}));
vi.mock('../services/AudioService', () => ({
  audioService: {
    setEnableBGM: vi.fn(), setBGMVolume: vi.fn(), setEnableSFX: vi.fn(),
    setSFXVolume: vi.fn(), playBGMForWorldline: vi.fn(), stopBGM: vi.fn(), playSFX: vi.fn(),
  },
}));
vi.mock('./SettingsModal', () => ({
  SettingsModal: () => null,
  DEFAULT_IDENTITY_MODE: 'okabe',
  normalizeIdentityMode: (v: unknown) => v === 'self' ? 'self' : 'okabe',
  loadStoredIdentityMode: () => localStorage.getItem('amadeus_pc_identity_mode') || 'okabe', persistIdentityMode: () => {},
  loadStoredSelfName: () => '', persistSelfName: () => {},
}));
vi.mock('./AvatarViewer', () => ({ default: ({ emotion }: { emotion?: string }) => <div data-testid="avatar-stage" data-emotion={emotion} /> }));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({ BilingualMessage: ({ fallbackJa }: { fallbackJa: string }) => <span>{fallbackJa}</span> }));
vi.mock('./ForgetConversationModal', () => ({ ForgetConversationModal: () => null }));
/** The memory page, open on this line of this conversation. */
const reading = vi.hoisted(() => ({ conversationId: '', messageId: null as number | null }));
vi.mock('../memory-space/MemorySpace', () => ({
  MemorySpace: ({ onGoTo, onClose }: { onGoTo?: (conversationId: string, messageId: number | null) => void; onClose: () => void }) => (
    <button type="button" onClick={() => { onGoTo?.(reading.conversationId, reading.messageId); onClose(); }}>去原处</button>
  ),
}));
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
class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  static autoReady = true;
  static autoSwitch = true;
  static autoRuntime = true;
  readyState = 0;
  sent: Frame[] = [];
  chats: { content: string; conversationId: string | null }[] = [];
  conversationId: string | null = null;
  onopen: (() => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor(public url: string) { FakeWebSocket.instances.push(this); }
  emit(frame: Frame) { this.onmessage?.({ data: JSON.stringify(frame) }); }
  open() { this.readyState = FakeWebSocket.OPEN; this.onopen?.(); }
  close() { this.readyState = 3; }
  drop() { this.readyState = 3; this.onclose?.({ code: 1006 }); }
  ready(overrides: Frame = {}) {
    const auth = this.sent.find(f => f.type === 'auth')!;
    this.emit({ type: 'session.ready', conversation_id: this.conversationId,
      conversation_mode: auth.conversation_mode, worldline: auth.worldline, generation: 1, ...overrides });
  }
  send(raw: string) {
    const frame = JSON.parse(raw) as Frame;
    this.sent.push(frame);
    if (frame.type === 'auth') {
      this.conversationId = frame.conversation_id ?? null;
      if (FakeWebSocket.autoReady) queueMicrotask(() => this.ready());
    }
    if (frame.type === 'conversation.switch') {
      this.conversationId = frame.conversation_id;
      if (FakeWebSocket.autoSwitch) queueMicrotask(() => this.emit({
        type: 'conversation.switched', request_id: frame.request_id,
        conversation_id: this.conversationId, worldline: 'steins_gate', generation: 2,
      }));
    }
    if (frame.type === 'worldline.switch') {
      this.conversationId = null;
      queueMicrotask(() => this.emit({
        type: 'worldline.switched', request_id: frame.request_id, worldline: frame.target_worldline, generation: 3,
        conversation_mode: 'draft', conversation_id: null, provider_id: 'deepseek', model, reasoning_effort: null,
      }));
    }
    if (frame.type === 'session.set_runtime') {
      if (!FakeWebSocket.autoRuntime) return;
      const nextProvider = frame.provider_id ?? (this.conversationId ? rows.find(r => r.id === this.conversationId)?.provider_id : null) ?? 'deepseek';
      const nextModel = frame.model ?? (nextProvider === 'local' ? 'local-model' : model);
      if (this.conversationId) {
        rows = rows.map(r => r.id === this.conversationId ? { ...r, provider_id: nextProvider, model_id: nextModel } : r);
      }
      queueMicrotask(() => this.emit({
        type: 'session.runtime_updated',
        request_id: frame.request_id,
        provider_id: nextProvider,
        model: nextModel,
        reasoning_effort: frame.reasoning_effort ?? null,
        effective: 'immediate',
      }));
    }
    if (frame.type === 'chat.send') {
      this.chats.push({ content: frame.content, conversationId: this.conversationId });
    }
  }
}
const model = 'deepseek-v4-flash';
const cap = { id: model, display_name: model, lifecycle: 'stable', callable: true,
  source: 'manifest', thinking_control: null };
const oldRow = { id: 'old', title: '旧对话', title_source: 'auto', is_default: false,
  is_pinned: false, is_selected: true, provider_id: 'deepseek', model_id: model,
  identity_mode: 'okabe', last_active_at: '2026-10-23T00:00:00Z' };
const newRow = { ...oldRow, id: 'new', title: 'New Conversation', is_selected: false };
const json = (body: unknown, status = 200) => ({ ok: status < 400, status,
  json: async () => body } as Response);
let rows: typeof oldRow[];
let httpDown: boolean;
let postCount: number;
let historyCount: number;
let patchCount: number;
let deleteCount: number;
let listQueryCount: number;
/** A conversation the list, which stops at 200, leaves out. */
let unlisted: typeof oldRow | null = null;
let heldLookup: Promise<void> | null = null;
let afterPost: (() => void) | null;
let assistantHistory: string | null = null;
const historyByConversation = new Map<string, string>();
const wireHistory = new Map<string, Frame[]>();
const missingHistory = new Set<string>();
const failedHistory = new Set<string>();
const statusHistory = new Map<string, number>();
const heldHistory = new Map<string, Promise<void>>();
let heldProviders: Promise<void> | null = null;
let heldSearch: Promise<void> | null = null;
let refreshSearchSnippet = '旧匹配结果。';
let flashThinkingControl: Record<string, unknown> | null = null;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'] });
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('amadeus_pc_session_id', 'issue46');
  localStorage.setItem('amadeus_pc_model', model);
  localStorage.setItem('amadeus_pc_enable_tts', 'false');
  localStorage.setItem('amadeus_pc_history_collapsed', 'false');
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 });
  FakeWebSocket.instances = []; rows = [oldRow]; httpDown = false; postCount = 0; historyCount = 0; patchCount = 0; deleteCount = 0;
  FakeWebSocket.autoReady = true; FakeWebSocket.autoSwitch = true; FakeWebSocket.autoRuntime = true; afterPost = null; missingHistory.clear();
  failedHistory.clear(); heldHistory.clear(); statusHistory.clear(); playback.playing = false;
  heldProviders = null; heldSearch = null; refreshSearchSnippet = '旧匹配结果。'; flashThinkingControl = null;
  unlisted = null; heldLookup = null;
  listQueryCount = 0; assistantHistory = null; historyByConversation.clear(); wireHistory.clear();
  vi.stubGlobal('WebSocket', FakeWebSocket);
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 16));
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id));
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('prefers-reduced-motion'),
    media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === '/api/conversations' && init?.method === 'POST') {
      postCount++;
      if (httpDown) throw new TypeError('Failed to fetch');
      const created = { ...newRow, id: postCount === 1 ? 'new' : `new-${postCount}`, ...JSON.parse(String(init.body)) };
      rows = [created, ...rows]; afterPost?.(); return json(created, 201);
    }
    if (httpDown) throw new TypeError('Failed to fetch');
    if (url.startsWith('/api/conversations/') && init?.method === 'DELETE') {
      const id = url.split('/')[3].split('?')[0];
      deleteCount++; rows = rows.filter(r => r.id !== id); return json(null, 204);
    }
    if (url.startsWith('/api/conversations/') && init?.method === 'PATCH') {
      patchCount++;
      const id = url.split('/')[3].split('?')[0];
      const patch = JSON.parse(String(init.body));
      const updated = { ...rows.find(r => r.id === id)!, ...patch,
        ...(patch.provider_id === 'local' ? { model_id: 'local-model' } : {}) };
      rows = rows.map(r => r.id === id ? updated : r);
      return json(updated);
    }
    if (url === '/api/providers') {
      if (heldProviders) await heldProviders;
      const flashCap = { ...cap, thinking_control: flashThinkingControl };
      return json([{ id: 'deepseek', display_name: 'DeepSeek',
        default_model: model, default_model_capability: flashCap, catalog_version: 1,
        configured: true, credential_required: false, model_discovery: true, enabled: true },
        { id: 'local', display_name: 'Local', default_model: 'local-model',
          default_model_capability: { ...cap, id: 'local-model', display_name: 'local-model' },
          catalog_version: 1, configured: true, credential_required: false, model_discovery: true, enabled: true },
        { id: 'missing-key-provider', display_name: 'Missing Key', default_model: model,
          default_model_capability: flashCap, catalog_version: 1, configured: false,
          credential_required: true, model_discovery: true, enabled: true },
        { id: 'removed', display_name: 'Removed', default_model: 'gone-model',
          default_model_capability: { ...cap, id: 'gone-model', display_name: 'gone-model', callable: false, lifecycle: 'unavailable' },
          catalog_version: 1, configured: false, credential_required: false, model_discovery: true, enabled: false }]);
    }
    if (url.startsWith('/api/providers/local/models')) return json({ catalog: [{ ...cap, id: 'local-model', display_name: 'local-model' }] });
    if (url.startsWith('/api/providers/removed/models')) return json({ catalog: [] });
    if (url.startsWith('/api/providers/deepseek/models')) return json({
      catalog: [
        { ...cap, thinking_control: flashThinkingControl },
        { ...cap, id: 'deepseek-flash', display_name: 'DeepSeek Flash', thinking_control: flashThinkingControl },
        { ...cap, id: 'deepseek-v4-pro', display_name: 'deepseek-v4-pro' },
      ],
    });
    if (url.startsWith('/api/conversations?')) {
      if (new URL(url, 'http://localhost').searchParams.get('query') === '早班') {
        await new Promise(resolve => setTimeout(resolve, 600));
        return json([{ ...oldRow, match_snippet: '赶早班车。' }]);
      }
      if (new URL(url, 'http://localhost').searchParams.get('query') === '车站') {
        return json([{ ...oldRow, match_snippet: '明天在车站见。' }]);
      }
      if (new URL(url, 'http://localhost').searchParams.get('query') === '回信') {
        if (heldSearch) await heldSearch;
        return json([{ ...oldRow, match_snippet: refreshSearchSnippet }]);
      }
      listQueryCount++;
      return json(url.includes('worldline=beta') ? [] : rows);
    }
    if (url.includes('/messages?')) {
      historyCount++;
      await new Promise(resolve => setTimeout(resolve, 5));
      const id = url.split('/')[3];
      await heldHistory.get(id);
      if (failedHistory.has(id)) throw new TypeError('Failed to fetch');
      if (missingHistory.has(id)) return json({}, 404);
      if (statusHistory.has(id)) return json({}, statusHistory.get(id)!);
      if (wireHistory.has(id)) return json(wireHistory.get(id));
      const assistantLine = historyByConversation.get(id) ?? assistantHistory;
      return json([{ role: 'user', content: id === 'old' ? '旧对话内容' : `历史 ${id}` },
        ...(assistantLine === null ? [] : [{ role: 'assistant', content: assistantLine }])]);
    }
    if (url.startsWith('/api/conversations/')) {
      const id = url.split('/')[3].split('?')[0];
      await heldLookup;
      if (id === unlisted?.id) return json(unlisted);
      return json({ detail: { code: 'conversation_not_found' } }, 404);
    }
    if (url === '/api/search/settings') return json({ provider: 'tavily', configured: false });
    throw new Error(`unexpected fetch: ${url}`);
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });
const active = () => document.querySelector('.conversation-item.active')?.getAttribute('data-conversation-id');
const flush = async (ms = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
async function startOld(drop = true) {
  const onWorldlineChange = vi.fn();
  const view = render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
  await act(async () => { FakeWebSocket.instances[0].open(); });
  await flush();
  expect(screen.getByText('旧对话', { selector: '.conversation-title' })).toBeInTheDocument();
  fireEvent.click(document.querySelector('[data-conversation-id="old"] .conversation-select')!);
  await flush(100);
  // Works on both sides of the fix: an online ACK used to enter immediately.
  if (FakeWebSocket.instances.at(-1)!.readyState === 0) await act(async () => { FakeWebSocket.instances.at(-1)!.open(); });
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  if (drop) {
    act(() => FakeWebSocket.instances.at(-1)!.drop());
    expect(screen.getByLabelText('输入消息')).toBeDisabled();
  }
  return { onWorldlineChange, view };
}
async function recover() {
  await flush(1000);
  const socket = FakeWebSocket.instances.at(-1)!;
  await act(async () => { socket.open(); });
  if (FakeWebSocket.autoReady) expect(screen.getByLabelText('输入消息')).toBeEnabled();
  return socket;
}

it('finds dialogue beyond the title and clears its excerpt without changing the open conversation', async () => {
  await startOld(false);
  const search = screen.getByLabelText('搜索会话');
  fireEvent.change(search, { target: { value: '早班' } });
  await flush(260);
  fireEvent.change(search, { target: { value: '车站' } });
  await flush(800);
  expect(screen.queryByText('赶早班车。')).toBeNull();
  expect(screen.getByText('明天在车站见。')).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText('清除搜索'));
  expect(screen.queryByText('明天在车站见。')).toBeNull();
  expect(active()).toBe('old');
});

it('keeps prior search results visible while refreshing the same query after a conversation list update', async () => {
  await startOld(false);
  const search = screen.getByLabelText('搜索会话');
  fireEvent.change(search, { target: { value: '回信' } });
  await flush(260);
  expect(screen.getByText('旧匹配结果。')).toBeInTheDocument();

  let releaseRefresh!: () => void;
  heldSearch = new Promise<void>((resolve) => { releaseRefresh = resolve; });
  refreshSearchSnippet = '新匹配结果。';
  rows = [{ ...oldRow, last_active_at: '2026-10-23T00:05:00Z' }];
  const listsBefore = listQueryCount;
  act(() => {
    latest().emit({ type: 'turn.completed', conversation_id: 'old', turn_id: 'reply', generation: 2 });
  });
  await flush(300);
  expect(listQueryCount).toBeGreaterThan(listsBefore);
  await flush(200);
  expect(screen.getByText('旧匹配结果。')).toBeInTheDocument();
  expect(screen.queryByText('正在搜索…')).toBeNull();

  releaseRefresh();
  await flush(50);
  expect(screen.getByText('新匹配结果。')).toBeInTheDocument();
  expect(screen.queryByText('旧匹配结果。')).toBeNull();
});

it('a blank page is no conversation: New and twenty changes of identity create, list, mark and move nothing', async () => {
  rows = [oldRow, { ...newRow, id: 'b', title: '第二段' }, { ...newRow, id: 'c', title: '第三段', is_pinned: true }];
  await startOld(false);
  const list = () => [...document.querySelectorAll('.conversation-item')].map((row) => row.textContent);
  const before = list();
  for (let i = 0; i < 2; i++) {
    fireEvent.click(newButton());
    await flush(400);
    expect(active()).toBeUndefined();
    expect(newButton()).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByText('旧对话内容')).toBeNull();
  }
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '还没想好' } });
  for (let i = 0; i < 20; i++) {
    fireEvent.click(screen.getByRole('radio', { name: i % 2 ? 'OKABE' : '自己' }));
    await flush(300);
    expect(list()).toEqual(before);
  }
  expect(screen.getByLabelText('输入消息')).toHaveValue('还没想好');
  expect(document.querySelector('.conversation-new')).toBeNull();
  expect(postCount).toBe(0);
  expect(FakeWebSocket.instances).toHaveLength(1);

  fireEvent.click(screen.getByRole('radio', { name: '自己' }));
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
  await flush(20);
  expect(latest().chats).toEqual([{ content: '还没想好', conversationId: null }]);
  expect(latest().sent.filter((frame) => frame.type === 'config_update').at(-1)).toMatchObject({ default_identity_mode: 'self' });
  expect(postCount).toBe(0);
});

it('a blank page opened over her running reply leaves it running, and only its end marks it NEW', async () => {
  await startOld(false);
  sendText('先回答这句');
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'old', task_id: 't1', queued: false, worldline: 'steins_gate' });
    latest().emit({ type: 'turn.started', conversation_id: 'old', turn_id: 't1', generation: 2 });
    latest().emit({ type: 'segment.ready', conversation_id: 'old', turn_id: 't1', generation: 2, segment_id: 0, ja: '途中。', emotion: 'neutral' });
  });
  const row = () => document.querySelector('[data-conversation-id="old"]');
  fireEvent.click(newButton());
  await flush(50);
  act(() => latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: true, queued: [] }));
  expect(latest().sent.map((frame) => frame.type)).not.toContain('turn.cancel');
  expect(screen.queryByText('途中。')).toBeNull();
  expect(row()).toHaveTextContent('回复中');
  expect(row()).not.toHaveTextContent('NEW');
  expect(screen.getByRole('radio', { name: 'OKABE' })).toBeChecked();
  act(() => {
    latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 't1', generation: 2 });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: false, queued: [] });
  });
  await flush(300);
  expect(row()).toHaveTextContent('NEW');
  expect(active()).toBeUndefined();
  await clickHistory('old');
  expect(row()).not.toHaveTextContent('NEW');
});

it('another identity on an opened empty conversation means the blank page, with what is half written', async () => {
  wireHistory.set('new', []);
  rows = [oldRow, newRow];
  await startOld(false);
  await clickHistory('new');
  const list = () => [...document.querySelectorAll('.conversation-item')].map((row) => row.textContent);
  const before = list();
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '写到一半' } });
  fireEvent.click(screen.getByRole('radio', { name: '自己' }));
  await flush(50);
  expect(active()).toBeUndefined();
  expect(screen.getByRole('radio', { name: '自己' })).toBeChecked();
  expect(screen.getByLabelText('输入消息')).toHaveValue('写到一半');
  expect(list()).toEqual(before);
  expect(postCount).toBe(0);

  // A line waiting on the blank page is not written over: each page keeps its own.
  await clickHistory('new');
  expect(screen.getByLabelText('输入消息')).toHaveValue('');
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '另一句' } });
  fireEvent.click(screen.getByRole('radio', { name: '自己' }));
  await flush(50);
  expect(screen.getByLabelText('输入消息')).toHaveValue('写到一半');
  await clickHistory('new');
  expect(screen.getByLabelText('输入消息')).toHaveValue('另一句');
});

it('a line sent and left for a blank page at once is taken up where it was said', async () => {
  await startOld(false);
  sendText('发完就走');
  fireEvent.click(newButton());
  act(() => latest().emit({ type: 'turn.accepted', conversation_id: 'old', task_id: 't1', queued: false, worldline: 'steins_gate' }));
  await flush(50);
  expect(active()).toBeUndefined();
  expect(screen.queryByText('发完就走')).toBeNull();
  expect(screen.getByRole('radio', { name: 'OKABE' })).toBeInTheDocument();
});

it.each([
  ['a reply that broke off', { type: 'turn.history_saved', conversation_id: 'old', turn_id: 't1', generation: 2, ending: { reason: 'unreachable' } }],
  ['a conversation moved up by its own line', null],
] as const)('NEW is not shown for %s', async (_what, frame) => {
  rows = [oldRow, newRow];
  await startOld(false);
  await clickHistory('new');
  rows = rows.map(row => row.id === 'old' ? { ...row, last_active_at: '2026-10-23T09:00:00Z' } : row);
  act(() => latest().emit(frame ?? { type: 'turn.completed', conversation_id: 'new', turn_id: 'x', generation: 2 }));
  await flush(400);
  expect(document.querySelector('[data-conversation-id="old"]')).not.toHaveTextContent('NEW');
});

it('a reply seen to its end is not NEW however soon the person leaves', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  sendText('看完就走');
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'old', task_id: 't1', queued: false, worldline: 'steins_gate' });
    latest().emit({ type: 'turn.started', conversation_id: 'old', turn_id: 't1', generation: 2 });
    latest().emit({ type: 'segment.ready', conversation_id: 'old', turn_id: 't1', generation: 2, segment_id: 0, ja: '終わり。', emotion: 'neutral' });
    latest().emit({ type: 'turn.completed', conversation_id: 'old', turn_id: 't1', generation: 2 });
    latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 't1', generation: 2 });
  });
  rows = rows.map(row => row.id === 'old' ? { ...row, last_active_at: '2026-10-23T09:00:00Z' } : row);
  await clickHistory('new');
  await flush(400);
  expect(document.querySelector('[data-conversation-id="old"]')).not.toHaveTextContent('NEW');
});

it('localizes both automatic titles and keeps a matching manual title', async () => {
  rows = [oldRow, newRow, { ...newRow, id: 'first', is_default: true, title: 'Default Conversation' },
    { ...newRow, id: 'named', title_source: 'manual' }];
  await startOld(false);
  const title = (id: string) => document.querySelector(`[data-conversation-id="${id}"] .conversation-title`);
  expect(title('first')).toHaveTextContent('默认会话');
  expect(title('new')).toHaveTextContent('新会话');
  expect(title('named')).toHaveTextContent('New Conversation');
  fireEvent.change(screen.getByLabelText('搜索会话'), { target: { value: 'Conversation' } });
  await flush(260);
  expect(title('first')).toHaveTextContent('默认会话');
  expect(title('new')).toHaveTextContent('新会话');
  expect(title('named')).toHaveTextContent('New Conversation');
});

it('a blank page opened offline is where the next connection starts, and its first line begins the conversation', async () => {
  await startOld();
  fireEvent.click(newButton());
  await flush(300);
  expect(postCount).toBe(0);
  expect(active()).toBeUndefined();
  const socket = await recover();
  expect(socket.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_mode: 'draft' });
  expect(socket.sent.find(f => f.type === 'auth')).not.toHaveProperty('conversation_id');
  sendText('恢复后下一句');
  expect(socket.chats).toEqual([{ content: '恢复后下一句', conversationId: null }]);
  expect(active()).toBeUndefined();
});

const latest = () => FakeWebSocket.instances.at(-1)!;
const newButton = () => screen.getByRole('button', { name: /新建会话/ });
/** The picked conversation is still opening: its line can be written, and pressing Enter sends nothing anywhere. */
const onlyWrites = () => {
  const field = screen.getByLabelText('输入消息');
  fireEvent.change(field, { target: { value: '还不能发' } });
  fireEvent.keyDown(field, { key: 'Enter' });
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
  expect(field).toHaveValue('还不能发');
  expect(FakeWebSocket.instances.flatMap((socket) => socket.chats)).toEqual([]);
};
const sourceStillShown = (targetId = 'new') => {
  expect(active()).toBe(targetId);
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  onlyWrites();
};
async function clickHistory(id: string) {
  fireEvent.click(document.querySelector(`[data-conversation-id="${id}"] .conversation-select`)!);
  await flush(20); await flush(100);
}

function sendText(text: string) {
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: text } });
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
}

it('shows replying, queued and unread states beside the correct conversations', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  act(() => latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: true, queued: [] }));
  await clickHistory('new');
  act(() => latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: ['wait'] }));
  expect(document.querySelector('[data-conversation-id="old"]')).toHaveTextContent('回复中');
  expect(document.querySelector('[data-conversation-id="new"]')).toHaveTextContent('排队');
  rows = rows.map(row => row.id === 'old' ? { ...row, last_active_at: '2026-10-23T00:02:00Z' } : row);
  act(() => {
    latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 'reply', generation: 2 });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: false, queued: [] });
  });
  await flush(100);
  expect(document.querySelector('[data-conversation-id="old"]')).toHaveTextContent('NEW');
  expect(document.querySelector('[data-conversation-id="old"]')).not.toHaveTextContent('回复中');
  await clickHistory('old');
  expect(document.querySelector('[data-conversation-id="old"]')).not.toHaveTextContent('NEW');
});

it('withdraws a queued message by task ID and keeps it out of the transcript', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  wireHistory.set('new', []);
  await clickHistory('new');
  sendText('撤回这句');
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'new', task_id: 'queued-id', queued: true });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: ['queued-id'] });
  });
  expect(screen.getByText('撤回这句')).toBeInTheDocument();
  expect(document.querySelector('.ws2-lines')).not.toHaveTextContent('撤回这句');
  expect(screen.queryByText('这个会话还是空的。')).not.toBeInTheDocument();
  // C2a: composer stays editable while a turn is queued, while Enter / submit stay blocked.
  const input = screen.getByLabelText('输入消息');
  expect(input).toBeEnabled();
  fireEvent.change(input, { target: { value: '已有草稿' } });
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
  const chatsBeforeEnter = latest().chats.length;
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(latest().chats.length).toBe(chatsBeforeEnter);
  fireEvent.click(screen.getByRole('button', { name: '撤回排队' }));
  expect(latest().sent.at(-1)).toEqual({ type: 'turn.withdraw', task_id: 'queued-id' });
  act(() => latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: [] }));
  expect(screen.queryByRole('button', { name: '撤回排队' })).not.toBeInTheDocument();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(screen.getByLabelText('输入消息')).toHaveValue('撤回这句\n\n已有草稿');
});

it('[613] P2-3: a withdrawn queued message that ends as failed is handed back only once', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  wireHistory.set('new', []);
  await clickHistory('new');
  sendText('撤回这句');
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'new', task_id: 'queued-id', queued: true, worldline: 'steins_gate' });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: ['queued-id'] });
  });
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '已有草稿' } });
  fireEvent.click(screen.getByRole('button', { name: '撤回排队' }));
  act(() => {
    latest().emit({ type: 'turn.cancelled', conversation_id: 'new', turn_id: 'queued-id', generation: 1, reason: 'failed' });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: [] });
  });
  expect(screen.getByLabelText('输入消息')).toHaveValue('撤回这句\n\n已有草稿');
});

it('opens the conversation that was left last time, once', async () => {
  rows = [newRow, oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(300);
  if (latest().readyState === 0) await act(async () => latest().open());
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();

  // Going on from there is the person's business: a refreshed list does not turn the page back.
  await clickHistory('new');
  expect(active()).toBe('new');
  await flush(600);
  expect(active()).toBe('new');
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

it('keeps the blank page for the one who picks whose line it will be while the last conversation opens', async () => {
  let releaseHistory!: () => void;
  heldHistory.set('old', new Promise<void>((resolve) => { releaseHistory = resolve; }));
  rows = [newRow, oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);
  fireEvent.click(screen.getByRole('radio', { name: '自己' }));
  releaseHistory();
  await flush(300);
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(screen.getByRole('radio', { name: '自己' })).toBeChecked();
});

it('keeps the connection picked while the last conversation opens', async () => {
  let releaseHistory!: () => void;
  heldHistory.set('old', new Promise<void>((resolve) => { releaseHistory = resolve; }));
  rows = [newRow, oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);
  fireEvent.click(screen.getByRole('button', { name: '模型' }));
  chooseConnection(/Local/, 'local-model');
  await flush(20);
  const asked = FakeWebSocket.instances.flatMap((socket) => socket.sent).filter((f) => f.type === 'session.set_runtime');
  expect(asked.map((f) => [f.provider_id, f.conversation_id ?? null])).toEqual([['local', null]]);
  releaseHistory();
  await flush(300);
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(FakeWebSocket.instances.flatMap((socket) => socket.sent).some((f) => f.type === 'conversation.switch')).toBe(false);
});

it('starts on a fresh page when nothing was left open', async () => {
  rows = [{ ...oldRow, is_selected: false }, newRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(300);
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(screen.getByRole('radio', { name: 'OKABE' })).toBeChecked();
});

it('keeps composer and model menu enabled while auto-reopening the last conversation, but busy on explicit switch', async () => {
  let releaseHistory!: () => void;
  heldHistory.set('old', new Promise<void>((resolve) => { releaseHistory = resolve; }));
  FakeWebSocket.autoSwitch = false;
  rows = [newRow, oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);

  // While auto-reopen is fetching history, composer and model menu stay enabled and usable.
  const modelButton = screen.getByRole('button', { name: '模型' });
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(modelButton).toBeEnabled();
  fireEvent.click(modelButton);
  expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();
  fireEvent.click(modelButton);

  // While auto-reopen is awaiting the switch ACK, composer and model menu still stay enabled.
  releaseHistory();
  await flush(20);
  expect(latest().sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'old')).toBe(true);
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(modelButton).toBeEnabled();
  fireEvent.click(modelButton);
  expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();
  fireEvent.click(modelButton);

  act(() => switchAck());
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();

  // Explicit user-initiated switching still marks the model menu busy and blocks sending until ACK.
  await clickHistory('new');
  expect(latest().sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'new')).toBe(true);
  expect(modelButton).toBeDisabled();
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '切换中' } });
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
  act(() => switchAck());
  await flush();
  expect(active()).toBe('new');
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(modelButton).toBeEnabled();
  expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
});

it('abandons in-flight auto-reopen history fetch when user sends on the blank page', async () => {
  let releaseHistory!: () => void;
  heldHistory.set('old', new Promise<void>((resolve) => { releaseHistory = resolve; }));
  rows = [newRow, oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);

  const input = screen.getByLabelText('输入消息');
  fireEvent.change(input, { target: { value: '先聊新的' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await flush(20);

  expect(latest().chats).toContainEqual({ content: '先聊新的', conversationId: null });
  expect(screen.getByText('先聊新的')).toBeInTheDocument();

  releaseHistory();
  await flush(50);

  expect(latest().sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'old')).toBe(false);
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(screen.getByText('先聊新的')).toBeInTheDocument();
  expect(active()).not.toBe('old');

  act(() => {
    latest().emit({ type: 'turn.started', conversation_id: 'created-1', turn_id: 't1', generation: 1 });
  });
  await flush(20);
  expect(active()).not.toBe('old');
  expect(screen.getByText('先聊新的')).toBeInTheDocument();
});

it('creates a new conversation instead of sending into the old one when user sends while auto-reopen switch ACK is in flight', async () => {
  FakeWebSocket.autoSwitch = false;
  rows = [oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);

  const firstSocket = latest();
  expect(firstSocket.sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'old')).toBe(true);

  const input = screen.getByLabelText('输入消息');
  fireEvent.change(input, { target: { value: '不等旧对话直接发' } });
  await flush(20);
  fireEvent.keyDown(input, { key: 'Enter' });
  await flush(20);

  // Late ACK for the abandoned background auto-reopen arrives.
  act(() => switchAck(firstSocket));
  if (latest().readyState === 0) await act(async () => latest().open());
  await flush(50);

  const allChats = FakeWebSocket.instances.flatMap((ws) => ws.chats);
  expect(allChats.some((c) => c.conversationId === 'old')).toBe(false);
  expect(postCount).toBe(0);
  expect(allChats).toContainEqual({ content: '不等旧对话直接发', conversationId: null });
  expect(active()).toBeUndefined();
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(screen.getByText('不等旧对话直接发')).toBeInTheDocument();
});

it('preserves blank-page draft if late auto-reopen ACK arrives while user is typing, then sends to a new conversation', async () => {
  FakeWebSocket.autoSwitch = false;
  rows = [oldRow];
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush(20);

  const firstSocket = latest();
  expect(firstSocket.sent.some((f) => f.type === 'conversation.switch' && f.conversation_id === 'old')).toBe(true);

  const input = screen.getByLabelText('输入消息');
  fireEvent.change(input, { target: { value: '写到一半的草稿' } });
  act(() => switchAck(firstSocket));
  await flush(20);

  expect(active()).not.toBe('old');
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(input).toHaveValue('写到一半的草稿');

  fireEvent.keyDown(input, { key: 'Enter' });
  await flush(20);
  if (latest().readyState === 0) await act(async () => latest().open());
  await flush(50);

  const allChats = FakeWebSocket.instances.flatMap((ws) => ws.chats);
  expect(allChats.some((c) => c.conversationId === 'old')).toBe(false);
  expect(postCount).toBe(0);
  expect(allChats).toContainEqual({ content: '写到一半的草稿', conversationId: null });
  expect(active()).toBeUndefined();
  expect(screen.queryByText('旧对话内容')).toBeNull();
  expect(screen.getByText('写到一半的草稿')).toBeInTheDocument();
});

it('restores the saved user line when the queued reply runs in the foreground', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  await clickHistory('new');
  sendText('排队后开始这句');
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'new', task_id: 'queued-id', queued: true });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: false, queued: ['queued-id'] });
  });
  expect(document.querySelector('.ws2-lines')).not.toHaveTextContent('排队后开始这句');
  wireHistory.set('new', [
    { id: 14, role: 'user', turn_id: 'queued-id', content: '排队后开始这句' },
    { id: 15, role: 'assistant', turn_id: 'queued-id', content: '今は返事できるわ。', translation: '现在可以回了。' },
  ]);
  act(() => {
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'new', running: true, queued: [] });
    latest().emit({ type: 'turn.started', conversation_id: 'new', turn_id: 'queued-id', generation: 2 });
    latest().emit({ type: 'segment.ready', conversation_id: 'new', turn_id: 'queued-id', generation: 2,
      segment_id: 0, ja: '今は返事できるわ。', emotion: 'neutral' });
    latest().emit({ type: 'turn.completed', conversation_id: 'new', turn_id: 'queued-id', generation: 2 });
  });
  await flush(100);
  expect(screen.getAllByText('排队后开始这句')).toHaveLength(1);
  expect(screen.getAllByText('今は返事できるわ。')).toHaveLength(1);
});

it('keeps the queued preview when its acceptance arrives during a conversation switch', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  sendText('切换中确认的排队原文');
  FakeWebSocket.autoSwitch = false;
  await clickHistory('new');
  const request = latest().sent.filter(frame => frame.type === 'conversation.switch').at(-1);
  act(() => {
    latest().emit({ type: 'turn.accepted', conversation_id: 'old', task_id: 'late-ack', queued: true });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: false, queued: ['late-ack'] });
    latest().emit({ type: 'conversation.switched', request_id: request?.request_id,
      conversation_id: 'new', worldline: 'steins_gate', generation: 3 });
  });
  expect(active()).toBe('new');
  expect(screen.queryByText('切换中确认的排队原文')).not.toBeInTheDocument();
  FakeWebSocket.autoSwitch = true;
  await clickHistory('old');
  expect(screen.getByText('切换中确认的排队原文')).toBeInTheDocument();
});

it.each([false, true])('reconciles a full reply after returning, completion before ACK=%s', async (beforeAck) => {
  rows = [oldRow, newRow];
  await startOld(false);
  sendText('在旧对话继续问');
  act(() => {
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: true, queued: [] });
    latest().emit({ type: 'turn.started', conversation_id: 'old', turn_id: 'returning', generation: 2 });
    latest().emit({ type: 'segment.ready', conversation_id: 'old', turn_id: 'returning', generation: 2,
      segment_id: 0, ja: '一部分。', emotion: 'neutral' });
  });
  await clickHistory('new');
  wireHistory.set('old', [{ id: 14, role: 'user', turn_id: 'returning', content: '在旧对话继续问' }]);
  FakeWebSocket.autoSwitch = !beforeAck;
  await clickHistory('old');
  if (!beforeAck) expect(screen.getByText('她还在回复。')).toBeInTheDocument();
  wireHistory.get('old')!.push({
    id: 15, role: 'assistant', turn_id: 'returning', content: '[EMO:happy] 一部分。ここで完了。', translation: '回答完毕。',
  });
  act(() => {
    latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 'returning', generation: 2 });
    latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: false, queued: [] });
    if (beforeAck) {
      const request = latest().sent.filter(frame => frame.type === 'conversation.switch').at(-1);
      latest().emit({ type: 'conversation.switched', request_id: request?.request_id,
        conversation_id: 'old', worldline: 'steins_gate', generation: 3 });
    }
  });
  await flush(100);
  expect(active()).toBe('old');
  expect(screen.getAllByText('在旧对话继续问')).toHaveLength(1);
  expect(screen.getAllByText('一部分。ここで完了。')).toHaveLength(1);
  expect(screen.queryByText('一部分。')).not.toBeInTheDocument();
  expect(screen.queryByText('她还在回复。')).not.toBeInTheDocument();
});

it('retains an already dispatched switch through a close before ACK and repeated reconnects', async () => {
  rows = [newRow, oldRow];
  await startOld(false);
  FakeWebSocket.autoSwitch = false;
  const sourceSocket = latest();
  await clickHistory('new');
  const switchRequest = sourceSocket.sent.find(f => f.type === 'conversation.switch' && f.conversation_id === 'new');
  expect(switchRequest).toBeDefined();
  sourceStillShown();
  FakeWebSocket.autoReady = false;
  act(() => sourceSocket.drop()); await flush();
  // The first reconnect is requested only after the target params commit.
  act(() => latest().open());
  for (const delay of [1000, 2000]) {
    expect(latest().sent[0]).toMatchObject({ conversation_id: 'new' });
    act(() => latest().drop()); await flush(delay); act(() => latest().open());
    sourceStillShown();
  }
  await act(async () => latest().ready());
  expect(active()).toBe('new');
  expect(screen.getByText('历史 new')).toBeInTheDocument();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

it.each([{ conversation_id: 'old' }, { worldline: 'beta' }, { conversation_mode: 'draft' }])(
  'only commits transcript, selection and runtime for a matching ready: %j', async mismatch => {
    rows = [{ ...newRow, model_id: 'deepseek-v4-pro' }, oldRow];
    await startOld(); FakeWebSocket.autoReady = false;
    await clickHistory('new'); await recover();
    act(() => latest().ready(mismatch));
    sourceStillShown();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent(model);
    await act(async () => latest().ready());
    expect(active()).toBe('new');
    expect(screen.getByText('历史 new')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('deepseek-v4-pro');
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
  },
);

describe('from the memory page to a line of a conversation', () => {
  const lines = (id: string, first: number) => [
    { id: first, role: 'user', content: `${id} 里的问话` }, { id: first + 1, role: 'assistant', content: `${id} 里的回答`, translation: '' },
  ];
  const seen: string[] = [];
  const goTo = async (conversationId: string, messageId: number | null, wait = 100) => {
    Object.assign(reading, { conversationId, messageId });
    fireEvent.click(screen.getByRole('button', { name: 'MEMORY' }));
    await flush(50);
    fireEvent.click(screen.getByRole('button', { name: '去原处' }));
    await flush(wait);
  };
  beforeEach(() => {
    seen.length = 0;
    Element.prototype.scrollIntoView = function scrollIntoView() { seen.push(this.textContent ?? ''); };
    wireHistory.set('old', lines('old', 11)); wireHistory.set('new', lines('new', 21)); wireHistory.set('ancient', lines('ancient', 1));
  });
  afterEach(() => { delete (Element.prototype as Partial<Element>).scrollIntoView; });
  async function start() {
    rows = [{ ...oldRow, is_selected: false }, newRow];
    render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    await act(async () => { FakeWebSocket.instances[0].open(); });
    await flush();
  }

  it('opens it on that line; what is half written stays on the page it was written on', async () => {
    await start();
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '写到一半' } });
    await goTo('new', 22);
    expect(active()).toBe('new');
    expect(seen.at(-1)).toContain('new 里的回答');
    expect(screen.getByLabelText('输入消息')).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: /新建会话/ }));
    await flush(50);
    expect(screen.getByLabelText('输入消息')).toHaveValue('写到一半');
  });

  it('only moves to the line when the conversation is the one on screen', async () => {
    await start();
    await clickHistory('old');
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '写到一半' } });
    const reads = historyCount;
    await goTo('old', 11);
    expect(active()).toBe('old');
    expect(seen.at(-1)).toContain('old 里的问话');
    expect(historyCount).toBe(reads);
    expect(screen.getByLabelText('输入消息')).toHaveValue('写到一半');
  });

  it('opens one the list no longer holds', async () => {
    await start();
    unlisted = { ...newRow, id: 'ancient', title: '很久以前' };
    await goTo('ancient', 2);
    expect(active()).toBe('ancient');
    expect(screen.getByText('很久以前', { selector: '.conversation-title' })).toBeInTheDocument();
    expect(seen.at(-1)).toContain('ancient 里的回答');
  });

  it('keeps one opened from beyond the list when the list is read again', async () => {
    const full = Array.from({ length: 199 }, (_, i) => ({ ...newRow, id: `row-${i}`, title: `第${i}段` }));
    await start();
    rows = [{ ...oldRow, is_selected: false }, ...full];
    unlisted = { ...newRow, id: 'ancient', title: '很久以前', identity_mode: 'self' };
    await goTo('ancient', 2);
    const reads = listQueryCount;
    act(() => latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 't9', generation: 9 }));
    await flush(400);
    expect(listQueryCount).toBeGreaterThan(reads);
    expect(document.querySelectorAll('.conversation-item').length).toBeGreaterThan(190);
    expect(active()).toBe('ancient');
    expect(screen.getByText('很久以前', { selector: '.conversation-title' })).toBeInTheDocument();
    expect(screen.queryAllByText('OKABE', { selector: '.ws2-line-user *' })).toEqual([]);
  });

  it('says so when the conversation is gone, and leaves the page and its line alone', async () => {
    await start();
    await clickHistory('old');
    fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '写到一半' } });
    await goTo('gone', 5);
    expect(screen.getByText('这段对话已经不在了，可能已在别处删除。')).toBeInTheDocument();
    expect(active()).toBe('old');
    expect(screen.getByLabelText('输入消息')).toHaveValue('写到一半');
  });

  it('gives way to a conversation chosen while it is still being looked up', async () => {
    await start();
    unlisted = { ...newRow, id: 'ancient', title: '很久以前' };
    let release = () => {};
    heldLookup = new Promise<void>((resolve) => { release = resolve; });
    await goTo('ancient', 2);
    await clickHistory('new');
    release();
    await flush(100);
    expect(active()).toBe('new');
    expect(screen.queryByText('很久以前', { selector: '.conversation-title' })).toBeNull();
  });

  it('leaves her answering where she was asked, and only the end of it marks that conversation NEW', async () => {
    await start();
    await clickHistory('old');
    sendText('先回答这句');
    act(() => {
      latest().emit({ type: 'turn.accepted', conversation_id: 'old', task_id: 't1', queued: false, worldline: 'steins_gate' });
      latest().emit({ type: 'turn.started', conversation_id: 'old', turn_id: 't1', generation: 2 });
      latest().emit({ type: 'segment.ready', conversation_id: 'old', turn_id: 't1', generation: 2, segment_id: 0, ja: '途中。', emotion: 'neutral' });
    });
    await goTo('new', 22);
    expect(active()).toBe('new');
    expect(screen.queryByText('途中。')).toBeNull();
    expect(latest().sent.map((frame) => frame.type)).not.toContain('turn.cancel');
    const row = () => document.querySelector('[data-conversation-id="old"]');
    act(() => latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: true, queued: [] }));
    expect(row()).not.toHaveTextContent('NEW');
    act(() => {
      latest().emit({ type: 'turn.history_saved', conversation_id: 'old', turn_id: 't1', generation: 2 });
      latest().emit({ type: 'conversation.turn_state', conversation_id: 'old', running: false, queued: [] });
    });
    await flush(300);
    expect(row()).toHaveTextContent('NEW');
    expect(active()).toBe('new');
  });

  it('stays at the end when the line itself is not there', async () => {
    await start();
    await goTo('new', 999);
    expect(active()).toBe('new');
    expect(seen).toEqual([]);
  });
});

it('lets a newer history selection supersede a pending target and rejects a retired ready/ACK', async () => {
  rows = [newRow, { ...newRow, id: 'other', title: '另一段' }, oldRow];
  await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  const retired = latest().onmessage!;
  await clickHistory('other');
  act(() => retired({ data: JSON.stringify({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'new', worldline: 'steins_gate' }) }));
  sourceStillShown('other');
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'other' });
  await act(async () => latest().ready());
  expect(active()).toBe('other');
  expect(screen.getByText('历史 other')).toBeInTheDocument();
});

it('clicking the source explicitly cancels pending entry and restores selection, transcript and auth together', async () => {
  rows = [newRow, oldRow]; await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  const retired = latest().onmessage!;
  fireEvent.click(document.querySelector('[data-conversation-id="old"] .conversation-select')!);
  await flush(100);
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'old' });
  await act(async () => latest().ready());
  act(() => retired({ data: JSON.stringify({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'new', worldline: 'steins_gate' }) }));
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

it('abandons a 404 auth target and reauthenticates the source without replacing its transcript', async () => {
  rows = [newRow, oldRow]; await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  rows = [oldRow];
  act(() => latest().emit({ type: 'error', message: '请求的会话不存在或不属于当前世界线。' }));
  await flush(100);
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'old' });
  await act(async () => latest().ready());
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  expect(screen.getByTestId('session-error-toast')).toHaveTextContent('这段对话已经不在了，可能已在别处删除。');
});

it('deleting the pending target restores the still-open source', async () => {
  rows = [newRow, oldRow]; await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  fireEvent.keyDown(screen.getByRole('button', { name: '会话操作 新会话' }), { key: 'Enter' });
  fireEvent.click(screen.getByRole('menuitem', { name: '删除 新会话' }));
  fireEvent.click(screen.getByRole('button', { name: '删除会话' })); await flush(100);
  expect(deleteCount).toBe(1);
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'old' });
  await act(async () => latest().ready());
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
});

it('does not remember a history target when its HTTP history request returns 404', async () => {
  rows = [newRow, oldRow]; await startOld(); missingHistory.add('new');
  await clickHistory('new');
  expect(screen.queryByTestId('session-error-toast')).toBeNull();
  expect(active()).toBe('old');
  const socket = await recover();
  expect(socket.sent[0]).toMatchObject({ conversation_id: 'old' });
});

it('a committed worldline shift discards an unconfirmed conversation target', async () => {
  rows = [newRow, oldRow];
  const { view, onWorldlineChange } = await startOld();
  FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  const retired = latest().onmessage!;
  fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
  fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
  await flush(600);
  expect(onWorldlineChange).toHaveBeenCalledWith('beta');
  view.rerender(<Workstation worldline="beta" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
  await flush(100);
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_mode: 'draft', worldline: 'beta' });
  expect(latest().sent[0]).not.toHaveProperty('conversation_id');
  act(() => retired({ data: JSON.stringify({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'new', worldline: 'steins_gate' }) }));
  expect(document.querySelector('[data-conversation-id="new"].active')).toBeNull();
});

it('a failed worldline shift after pending entry reauthenticates the full source context', async () => {
  rows = [newRow, oldRow];
  const { onWorldlineChange } = await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new');
  // The target socket has not opened; the worldline transaction must fail in place.
  fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
  fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' })); await flush(600);
  expect(onWorldlineChange).not.toHaveBeenCalled();
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  act(() => latest().open());
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'old', worldline: 'steins_gate' });
  await act(async () => latest().ready());
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

const authCount = () => FakeWebSocket.instances.flatMap(s => s.sent).filter(f => f.type === 'auth').length;
const switchAck = (socket = latest()) => {
  const req = socket.sent.filter(f => f.type === 'conversation.switch').at(-1)!;
  socket.emit({ type: 'conversation.switched', request_id: req.request_id,
    conversation_id: req.conversation_id, worldline: 'steins_gate', generation: 5 });
};
function sendLine(content: string) {
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: content } });
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
}

it.each(['conversation_switch_failed', 'conversation_not_found', 'socket_not_ready'])(
  'REWORK M1: live switch_error %s abandons target without reconnect and can send to source', async code => {
    rows = [newRow, oldRow]; await startOld(false); FakeWebSocket.autoSwitch = false;
    const socket = latest(); const sockets = FakeWebSocket.instances.length; const auths = authCount();
    await clickHistory('new');
    const req = socket.sent.filter(f => f.type === 'conversation.switch').at(-1)!;
    const queries = listQueryCount;
    // The backend has already rolled back before emitting switch_error.
    socket.conversationId = 'old';
    act(() => socket.emit({ type: 'conversation.switch_error', request_id: req.request_id, code }));
    await flush(100);
    expect.soft(FakeWebSocket.instances).toHaveLength(sockets);
    expect.soft(authCount()).toBe(auths);
    expect.soft(active()).toBe('old');
    expect.soft(screen.getByText('旧对话内容')).toBeInTheDocument();
    expect.soft(screen.getByLabelText('输入消息')).toBeEnabled();
    expect.soft(document.querySelector('.ws2-online')).toHaveTextContent('ONLINE');
    expect.soft(document.querySelector('.ws2-presence')).not.toHaveAttribute('data-presence', 'connecting');
    // B05: the code is said in words (and not shown) once it has a sentence of its own.
    expect(screen.getByTestId('session-error-toast')).toHaveTextContent({
      conversation_switch_failed: '没能切换到这段对话，请稍后再试。',
      conversation_not_found: '这段对话已经不在了，可能已在别处删除。',
      socket_not_ready: '和本地服务的连接断开了，连上后会自动回到这段对话。',
    }[code]!);
    expect(screen.getByTestId('session-error-toast')).not.toHaveTextContent(code);
    expect(listQueryCount).toBe(queries + (code === 'conversation_not_found' ? 1 : 0));
    sendLine('失败后留在原对话');
    expect.soft(socket.chats).toEqual([{ content: '失败后留在原对话', conversationId: 'old' }]);
  },
);

it.each(['removed', 'unavailable-model', 'missing-key'])(
  'REWORK M2a: online history with %s opens on ACK without auth and allows a new connection', async kind => {
    const targetModel = kind === 'missing-key' ? model : 'gone-model';
    rows = [{ ...newRow, provider_id: kind === 'removed' ? 'removed' : kind === 'missing-key' ? 'missing-key-provider' : 'deepseek', model_id: targetModel }, oldRow];
    await startOld(false); const socket = latest(); const sockets = FakeWebSocket.instances.length; const auths = authCount();
    await clickHistory('new');
    expect.soft(FakeWebSocket.instances).toHaveLength(sockets);
    expect.soft(authCount()).toBe(auths);
    expect.soft(active()).toBe('new');
    expect.soft(screen.queryByText('历史 new')).toBeInTheDocument();
    expect.soft(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    expect.soft(screen.getByRole('button', { name: '模型' })).toHaveTextContent(targetModel);
    expect.soft(screen.getByRole('button', { name: '模型' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    if (kind !== 'missing-key') {
      if (kind === 'removed') expect(document.querySelector('.ws2-picker-group')).toHaveTextContent('已停用/不可用');
      expect(screen.getByRole('option', { name: /gone-model.*不可用/ })).toHaveAttribute('aria-disabled', 'true');
    }
    chooseConnection(/Local/, 'local-model'); await flush(100);
    // C2a: live authenticated socket updates runtime in-place via session.set_runtime without PATCH or reconnect.
    expect(patchCount).toBe(0);
    expect(latest()).toBe(socket);
    expect(socket.sent.at(-1)).toMatchObject({ type: 'session.set_runtime', provider_id: 'local' });
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('local-model');
  },
);

it.each([
  { name: 'model_unavailable', code: 'model_unavailable', message: '请求的模型当前不可用。' },
  { name: 'missing_key_without_code', message: '缺失 deepseek API Key。' },
  { name: 'missing_key_other_source', message: '缺失 deepseek API Key。', source: 'local' },
  { name: 'nonmatching_not_found_text', message: '请求的会话不存在或不属于当前世界线。 ' },
])('REWORK M2b: rejected pending auth $name restores source and keeps the failed-turn line', async failure => {
  rows = [newRow, { ...oldRow, ...(failure.source === 'local' ? { provider_id: 'local', model_id: 'local-model' } : {}) }];
  await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  const rejected = latest(); const sockets = FakeWebSocket.instances.length;
  act(() => rejected.emit({ type: 'error', code: failure.code, message: failure.message })); await flush(100);
  expect.soft(FakeWebSocket.instances).toHaveLength(sockets + 1);
  if (latest() !== rejected) await act(async () => { latest().open(); latest().ready(); });
  expect.soft(latest().sent[0]).toMatchObject({ conversation_id: 'old' });
  expect.soft(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  // The backend's own sentence stands, behind the 出错 plate (B05: no SYSTEM ERROR on the screen).
  expect.soft(document.querySelector('.system-error-content')?.textContent).toBe(`出错：${failure.message}`);
  expect.soft(screen.getByLabelText('输入消息')).toBeEnabled();
  sendLine('认证失败后仍在原对话');
  expect.soft(latest().chats).toEqual([{ content: '认证失败后仍在原对话', conversationId: 'old' }]);
});

it('REWORK S1: opening a conversation online keeps ONLINE and presence, commits on ACK with one auth', async () => {
  rows = [newRow, oldRow];
  await startOld(false); FakeWebSocket.autoSwitch = false;
  const socket = latest(); const sockets = FakeWebSocket.instances.length;
  const presence = document.querySelector('.ws2-presence')?.getAttribute('data-presence');
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '确认前的草稿' } });
  await clickHistory('new');
  expect.soft(document.querySelector('.ws2-online')).toHaveTextContent('ONLINE');
  expect.soft(document.querySelector('.ws2-presence')).toHaveAttribute('data-presence', presence);
  onlyWrites();
  expect(socket.chats).toEqual([]);
  act(() => switchAck(socket)); await flush();
  expect.soft(FakeWebSocket.instances).toHaveLength(sockets);
  expect.soft(authCount()).toBe(1);
  expect.soft(active()).toBe('new');
  expect.soft(screen.getByLabelText('输入消息')).toBeEnabled();
  expect.soft(document.querySelector('.ws2-online')).toHaveTextContent('ONLINE');
  expect.soft(document.querySelector('.ws2-presence')).toHaveAttribute('data-presence', presence);
});

it('REWORK S2: pending highlight stays on target, permits replacement and returns to source on cancel', async () => {
  rows = [newRow, { ...newRow, id: 'other', title: '另一段' }, oldRow];
  await startOld(false); FakeWebSocket.autoSwitch = false;
  await clickHistory('new');
  expect.soft(active()).toBe('new');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  await clickHistory('other'); expect.soft(active()).toBe('other');
  fireEvent.click(document.querySelector('[data-conversation-id="old"] .conversation-select')!); await flush(100);
  if (latest().readyState === 0) await act(async () => latest().open());
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

it('REWORK exact text: missing auth conversation refreshes once and never appends SYSTEM ERROR', async () => {
  rows = [newRow, oldRow]; await startOld(); FakeWebSocket.autoReady = false;
  await clickHistory('new'); await recover();
  const queries = listQueryCount; rows = [oldRow];
  act(() => latest().emit({ type: 'error', message: '请求的会话不存在或不属于当前世界线。' })); await flush(100);
  expect(listQueryCount).toBe(queries + 1);
  expect(document.querySelector('.system-error-content')).toBeNull();
  await act(async () => { latest().open(); latest().ready(); });
  expect(latest().sent[0]).toMatchObject({ conversation_id: 'old' });
  expect(active()).toBe('old'); expect(screen.getByLabelText('输入消息')).toBeEnabled();
});

it.each(['404', 'network'])(
  'REWORK56 N1: replacing an unconfirmed switch with a %s history failure retires its socket', async failure => {
    rows = [newRow, { ...newRow, id: 'other', title: 'Y' }, oldRow];
    await startOld(false); FakeWebSocket.autoSwitch = false; FakeWebSocket.autoReady = false;
    const source = latest(); const lateMessage = source.onmessage!;
    await clickHistory('new');
    const request = source.sent.find(f => f.type === 'conversation.switch' && f.conversation_id === 'new')!;
    expect(source.conversationId).toBe('new'); // The server can switch before its ACK arrives.
    if (failure === '404') missingHistory.add('other'); else failedHistory.add('other');
    await clickHistory('other');
    expect.soft(FakeWebSocket.instances).toHaveLength(2);
    expect.soft(source.readyState).toBe(3);
    expect.soft(screen.getByLabelText('输入消息')).toBeDisabled();
    act(() => lateMessage({ data: JSON.stringify({ type: 'conversation.switched',
      request_id: request.request_id, conversation_id: 'new', worldline: 'steins_gate', generation: 5 }) }));
    expect(active()).toBe('old');
    expect(screen.getByText('旧对话内容')).toBeInTheDocument();
    if (latest() !== source) {
      await act(async () => latest().open());
      expect(latest().sent[0]).toMatchObject({ type: 'auth', conversation_id: 'old' });
      expect(screen.getByLabelText('输入消息')).toBeDisabled();
      await act(async () => latest().ready());
    }
    expect.soft(authCount()).toBe(2);
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
    sendLine('迟到确认后仍发往原对话');
    expect.soft(latest().chats).toEqual([{ content: '迟到确认后仍发往原对话', conversationId: 'old' }]);
    expect(source.chats).toEqual([]);
    expect(screen.getByLabelText('输入消息')).toHaveValue('');
  },
);

it('REWORK56 N1: replacing an unconfirmed switch enters Y on the replacement socket with two auths', async () => {
  rows = [newRow, { ...newRow, id: 'other', title: 'Y' }, oldRow];
  await startOld(false); FakeWebSocket.autoSwitch = false; FakeWebSocket.autoReady = false;
  const source = latest(); const lateMessage = source.onmessage!;
  await clickHistory('new');
  const request = source.sent.find(f => f.type === 'conversation.switch' && f.conversation_id === 'new')!;
  await clickHistory('other');
  expect.soft(FakeWebSocket.instances).toHaveLength(2);
  onlyWrites();
  act(() => lateMessage({ data: JSON.stringify({ type: 'conversation.switched',
    request_id: request.request_id, conversation_id: 'new', worldline: 'steins_gate' }) }));
  if (latest() === source) act(() => switchAck(source));
  else await act(async () => { latest().open(); latest().ready(); });
  expect.soft(authCount()).toBe(2);
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'other' });
  expect(active()).toBe('other'); expect(screen.getByText('历史 other')).toBeInTheDocument();
  sendLine('进入 Y 后发送');
  expect(latest().chats).toEqual([{ content: '进入 Y 后发送', conversationId: 'other' }]);
});

it('REWORK56 S5: a rejected send preserves the draft when transport closes before the close event', async () => {
  await startOld(false); const socket = latest();
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '尚未发出的草稿' } });
  socket.readyState = 3; // The hook can observe the closed transport before React sees onclose.
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
  expect(socket.chats).toEqual([]);
  expect(screen.queryByText('尚未发出的草稿', { selector: '.message-content' })).toBeNull();
  expect(screen.getByLabelText('输入消息')).toHaveValue('尚未发出的草稿');
});

it('REWORK56 HTTP stage: another history click before dispatch keeps one socket and one auth', async () => {
  rows = [newRow, { ...newRow, id: 'other', title: 'Y' }, oldRow];
  await startOld(false); const socket = latest();
  let release!: () => void;
  heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
  const switches = socket.sent.filter(f => f.type === 'conversation.switch').length;
  await clickHistory('new'); await clickHistory('other');
  expect(socket.sent.filter(f => f.type === 'conversation.switch')).toHaveLength(switches);
  expect(FakeWebSocket.instances).toHaveLength(1); expect(authCount()).toBe(1);
  await act(async () => release()); await flush(100);
  expect(FakeWebSocket.instances).toHaveLength(1); expect(authCount()).toBe(1);
});

/* PR #16 follow-ups (dispatch 61). */

it.each(['lands', 'fails'] as const)(
  'PR16 followup 1: the sidebar plate stays on Y while Y replaces an unconfirmed X, then Y %s', async outcome => {
    rows = [newRow, { ...newRow, id: 'other', title: '另一段' }, oldRow];
    await startOld(false); FakeWebSocket.autoSwitch = false;
    await clickHistory('new');
    expect(active()).toBe('new');
    let release!: () => void;
    heldHistory.set('other', new Promise<void>(resolve => { release = resolve; }));
    if (outcome === 'fails') statusHistory.set('other', 500);
    // Every state the plate passes through, including renders a settled check would miss.
    const seen: (string | null)[] = [];
    const watcher = new MutationObserver(() => seen.push(active() ?? null));
    watcher.observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'] });
    await clickHistory('other');
    expect(active()).toBe('other');
    // Until Y's request is answered the plate never leaves Y.
    expect(seen).not.toContain('old');
    await act(async () => release()); await flush(100);
    watcher.disconnect();
    expect(active()).toBe(outcome === 'lands' ? 'other' : 'old');
  },
);

const SEND_CUE = 'send';
const sentTypes = (socket: FakeWebSocket) => socket.sent.map(f => f.type);

it('PR16 followup 2: a send that cannot go out neither stops voice nor plays the cue', async () => {
  playback.playing = true;
  await startOld(false); const socket = latest();
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '发不出去' } });
  socket.readyState = 3; // Closed on the wire before React has seen onclose.
  vi.mocked(audioPlayer.stopAll).mockClear(); vi.mocked(audioService.playSFX).mockClear();
  fireEvent.submit(document.querySelector('form.ws2-composer')!);
  expect(sentTypes(socket)).not.toContain('voice.stop');
  expect(sentTypes(socket)).not.toContain('chat.send');
  expect(audioPlayer.stopAll).not.toHaveBeenCalled();
  expect(audioPlayer.holdAfterCurrent).not.toHaveBeenCalled();
  expect(audioService.playSFX).not.toHaveBeenCalledWith(SEND_CUE, expect.anything());
  expect(screen.getByLabelText('输入消息')).toHaveValue('发不出去');
});

it('PR16 followup 2: a send that goes out lets her end the sentence she is on', async () => {
  playback.playing = true;
  await startOld(false); const socket = latest();
  vi.mocked(audioPlayer.stopAll).mockClear(); vi.mocked(audioService.playSFX).mockClear();
  sendLine('能发出去');
  expect(sentTypes(socket)).not.toContain('voice.stop');
  expect(audioPlayer.stopAll).not.toHaveBeenCalled();
  expect(audioPlayer.holdAfterCurrent).toHaveBeenCalledTimes(1);
  expect(audioService.playSFX).toHaveBeenCalledWith(SEND_CUE, expect.anything());
  expect(socket.chats).toEqual([{ content: '能发出去', conversationId: 'old' }]);
});

it('PR16 followup 2: the first line of a SELF page lets her end her sentence, then goes out at once', async () => {
  rows = [{ ...oldRow, is_selected: false }];
  localStorage.setItem('amadeus_pc_identity_mode', 'self');
  playback.playing = true;
  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await act(async () => latest().open());
  await flush();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  const socket = latest();
  const writes = vi.spyOn(socket, 'send');
  vi.mocked(audioPlayer.holdAfterCurrent).mockClear();
  vi.mocked(audioService.playSFX).mockClear();
  sendLine('self 第一行');
  expect(postCount).toBe(0);
  expect(audioPlayer.holdAfterCurrent).toHaveBeenCalledTimes(1);
  expect(latest().chats).toEqual([{ content: 'self 第一行', conversationId: null }]);
  expect(audioService.playSFX).toHaveBeenCalledWith(SEND_CUE, expect.anything());
  expect(writes.mock.calls.map(([frame]) => JSON.parse(frame).type))
    .toEqual(['chat.send']);
  const holdOrder = vi.mocked(audioPlayer.holdAfterCurrent).mock.invocationCallOrder[0];
  const cueOrder = vi.mocked(audioService.playSFX).mock.invocationCallOrder[0];
  expect(holdOrder).toBeLessThan(cueOrder);
  expect(cueOrder).toBeLessThan(writes.mock.invocationCallOrder[0]);
});

const openErrorToast = () => screen.queryByTestId('conversation-open-error-toast');

it.each([
  ['HTTP 404', (id: string) => missingHistory.add(id)],
  ['HTTP 500', (id: string) => statusHistory.set(id, 500)],
  ['network', (id: string) => failedHistory.add(id)],
] as const)('PR16 followup 3a: opening a history conversation fails with %s and says why', async (code, fail) => {
  rows = [newRow, oldRow]; const { view } = await startOld(false);
  fail('new');
  await clickHistory('new');
  expect(active()).toBe('old');
  const toast = screen.getByTestId('conversation-open-error-toast');
  expect(toast).toHaveClass('audio-error-toast', 'session-error-toast');
  // B05: every failure is said in words; the code stays off the screen (an unexplained status keeps it in the hover tip).
  expect(toast).toHaveTextContent({
    'HTTP 404': '这段对话已经不在了，可能已在别处删除。',
    'HTTP 500': '没能打开这段对话，请稍后重试。',
    network: '连不上本地服务，没能打开这段对话。连接恢复后再点一次。',
  }[code]);
  expect(toast.querySelector('[data-code]')).toHaveAttribute('data-code', code);
  expect(toast.querySelector('code')).toBeNull();
  expect(toast).not.toHaveTextContent(code);
  // The next entry starts clean.
  missingHistory.clear(); statusHistory.clear(); failedHistory.clear();
  await clickHistory('new');
  expect(active()).toBe('new');
  expect(openErrorToast()).toBeNull();
  // Leaving the worldline also clears it.
  failedHistory.add('old');
  await clickHistory('old');
  expect(openErrorToast()).not.toBeNull();
  view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush(100);
  expect(openErrorToast()).toBeNull();
});

it('PR16 followup 3a: a failure that arrives after the worldline moved on stays silent', async () => {
  rows = [newRow, oldRow]; const { view } = await startOld(false);
  let release!: () => void;
  heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
  statusHistory.set('new', 500);
  await clickHistory('new');
  view.rerender(<Workstation worldline="beta" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush(100);
  await act(async () => release()); await flush(100);
  expect(openErrorToast()).toBeNull();
});

async function deleteHistoryConversation(title: string) {
  fireEvent.keyDown(screen.getByRole('button', { name: `会话操作 ${title}` }), { key: 'Enter' });
  fireEvent.click(screen.getByRole('menuitem', { name: `删除 ${title}` }));
  fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
  await flush(100);
}

const targetSwitches = () => FakeWebSocket.instances.flatMap(s => s.sent)
  .filter(f => f.type === 'conversation.switch' && f.conversation_id === 'new');

it.each(['success', 'HTTP 404', 'network'] as const)(
  'dispatch67 item 1: deleting the current conversation cancels HTTP entry, including late %s', async outcome => {
    rows = [newRow, oldRow];
    await startOld(false);
    let release!: () => void;
    heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
    if (outcome === 'HTTP 404') missingHistory.add('new');
    if (outcome === 'network') failedHistory.add('new');
    await clickHistory('new');
    expect(active()).toBe('new');
    expect(newButton()).toBeDisabled();

    await deleteHistoryConversation(oldRow.title);
    expect(deleteCount).toBe(1);
    expect(active()).toBeUndefined();
    expect(newButton()).toBeEnabled(); // Entry busy must fall even while the HTTP request is held.
    expect(screen.queryByText('旧对话内容')).toBeNull();
    const draft = latest();
    await act(async () => draft.open());
    expect(draft.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_mode: 'draft' });
    expect(draft.sent.find(f => f.type === 'auth')).not.toHaveProperty('conversation_id');

    await act(async () => release());
    await flush(100);
    expect(active()).toBeUndefined();
    expect(newButton()).toBeEnabled();
    expect(screen.getByLabelText('输入消息')).toBeEnabled();
    expect(targetSwitches()).toEqual([]);
    expect(screen.queryByText('历史 new')).toBeNull();
    expect(openErrorToast()).toBeNull();
  },
);

it('dispatch67 item 1: deleting the current conversation cancels an entry awaiting its switch ACK', async () => {
  rows = [newRow, oldRow];
  await startOld(false);
  FakeWebSocket.autoSwitch = false;
  const source = latest();
  const retiredHandler = source.onmessage!;
  await clickHistory('new');
  const request = targetSwitches().at(-1)!;
  expect(request).toBeDefined();

  await deleteHistoryConversation(oldRow.title);
  expect(deleteCount).toBe(1);
  expect(active()).toBeUndefined();
  expect(newButton()).toBeEnabled();
  expect(screen.queryByText('旧对话内容')).toBeNull();
  await act(async () => latest().open());
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_mode: 'draft' });
  expect(latest().sent.find(f => f.type === 'auth')).not.toHaveProperty('conversation_id');

  // Deliver an already-queued event even though reconnect detached the retired socket's handler.
  await act(async () => retiredHandler({ data: JSON.stringify({
    type: 'conversation.switched', request_id: request.request_id,
    conversation_id: 'new', worldline: 'steins_gate', generation: 5,
  }) }));
  expect(active()).toBeUndefined();
  expect(newButton()).toBeEnabled();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(targetSwitches()).toHaveLength(1);
  expect(screen.queryByText('历史 new')).toBeNull();
  expect(openErrorToast()).toBeNull();
});

it('dispatch67 item 1: deleting an unrelated conversation lets the pending HTTP entry finish', async () => {
  const unrelated = { ...oldRow, id: 'other', title: '无关对话', is_selected: false };
  rows = [newRow, oldRow, unrelated];
  await startOld(false);
  let release!: () => void;
  heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
  await clickHistory('new');
  await deleteHistoryConversation(unrelated.title);
  expect(deleteCount).toBe(1);
  expect(active()).toBe('new');
  expect(newButton()).toBeDisabled();
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();

  await act(async () => release());
  await flush(100);
  expect(active()).toBe('new');
  expect(newButton()).toBeEnabled();
  expect(targetSwitches()).toHaveLength(1);
  expect(screen.getByText('历史 new')).toBeInTheDocument();
  expect(openErrorToast()).toBeNull();
});

it('dispatch67 item 1: a failed DELETE does not cancel the pending HTTP entry', async () => {
  rows = [newRow, oldRow];
  await startOld(false);
  let release!: () => void;
  heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
  await clickHistory('new');
  const baseFetch = globalThis.fetch;
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => (
    init?.method === 'DELETE' ? Promise.resolve(json({}, 500)) : baseFetch(input, init)
  )));
  await deleteHistoryConversation(oldRow.title);
  expect(screen.getByText('删除失败，会话仍然保留。请稍后重试。')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(rows.some(row => row.id === 'old')).toBe(true);
  expect(newButton()).toBeDisabled();
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();

  await act(async () => release());
  await flush(100);
  expect(active()).toBe('new');
  expect(newButton()).toBeEnabled();
  expect(targetSwitches()).toHaveLength(1);
  expect(screen.getByText('历史 new')).toBeInTheDocument();
  expect(openErrorToast()).toBeNull();
});

it('history entry keeps playback when its HTTP response stages the target', async () => {
  rows = [newRow, oldRow];
  playback.playing = true;
  await startOld(false);
  FakeWebSocket.autoSwitch = false;
  let release!: () => void;
  heldHistory.set('new', new Promise<void>(resolve => { release = resolve; }));
  vi.mocked(audioPlayer.stopAll).mockClear();
  await clickHistory('new');
  expect(audioPlayer.stopAll).not.toHaveBeenCalled();
  vi.mocked(audioPlayer.stopAll).mockClear();

  await act(async () => release());
  await flush(100);
  expect(audioPlayer.stopAll).not.toHaveBeenCalled();
  expect(active()).toBe('new');
  expect(targetSwitches()).toHaveLength(1);
  expect(screen.getByText('旧对话内容')).toBeInTheDocument(); // No ACK yet.
});

it('opening a blank page keeps her speaking', async () => {
  playback.playing = true;
  await startOld(false);
  vi.mocked(audioPlayer.stopAll).mockClear();
  fireEvent.click(newButton());
  await flush(300);
  expect(audioPlayer.stopAll).not.toHaveBeenCalled();
  expect(FakeWebSocket.instances.flatMap(sentTypes)).not.toContain('voice.stop');
  expect(active()).toBeUndefined();
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
});


it.each([
  ['[EMO:happy] それはよかったわね。[EMO:embarrassed]べ、別に。', 'それはよかったわね。べ、別に。'],
  ['[EMO:happy] それはよかったわね。 [emo:Unknown_123]  次はね。', 'それはよかったわね。 次はね。'],
  ['[EMO:happy] 前[EMO:sad] [EMO:Unknown]後。', '前 後。'],
  ['[EMO:happy] 前[EMO:' + 'x'.repeat(24) + ']後。', '前後。'],
  ['[EMO:happy] そのまま[EMO][注意][EMOJI]ね。', 'そのまま[EMO][注意][EMOJI]ね。'],
])('cleans emotion tags when displaying stored assistant history: %s', async (raw, expected) => {
  assistantHistory = raw;
  await startOld(false);
  expect(screen.getByText(expected)).toBeInTheDocument();
});

it('updates portrait emotion when switching between conversations and going to a blank page', async () => {
  rows = [oldRow, { ...oldRow, id: 'conv-b', title: '对话 B', is_selected: false }];
  historyByConversation.set('old', '[EMO:sad] かなしいわ。');
  historyByConversation.set('conv-b', '[EMO:happy] うれしいわ！');
  await startOld(false);
  expect(screen.getByTestId('avatar-stage')).toHaveAttribute('data-emotion', 'sad');

  fireEvent.click(document.querySelector('[data-conversation-id="conv-b"] .conversation-select')!);
  await flush(100);
  expect(active()).toBe('conv-b');
  expect(screen.getByTestId('avatar-stage')).toHaveAttribute('data-emotion', 'happy');

  fireEvent.click(document.querySelector('[data-conversation-id="old"] .conversation-select')!);
  await flush(100);
  expect(active()).toBe('old');
  expect(screen.getByTestId('avatar-stage')).toHaveAttribute('data-emotion', 'sad');

  fireEvent.click(newButton());
  await flush(100);
  expect(active()).toBeUndefined();
  expect(screen.getByTestId('avatar-stage')).toHaveAttribute('data-emotion', 'neutral');
});

const FLASH_THINKING_CONTROL = {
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
};

it('dispatch337 rework 1: sends saved Flash low tier on auth even when model manifest arrives late', async () => {
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_reasoning_effort', 'low');
  localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
  flashThinkingControl = FLASH_THINKING_CONTROL;
  let releaseProviders!: () => void;
  heldProviders = new Promise<void>(resolve => { releaseProviders = resolve; });

  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush();
  await act(async () => { FakeWebSocket.instances[0].open(); });
  await flush();

  await act(async () => { releaseProviders(); });
  await flush();

  expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：low');
  const effortFrames = FakeWebSocket.instances
    .flatMap(socket => socket.sent)
    .filter(frame => frame.type === 'auth' || (frame.type === 'config_update' && 'reasoning_effort' in frame));
  expect(effortFrames.length).toBeGreaterThan(0);
  expect(effortFrames.at(-1)?.reasoning_effort).toBe('low');
});

it('dispatch337 rework 1: leaves unsaved Flash auth tier null so backend uses high default when manifest arrives late', async () => {
  localStorage.setItem('amadeus_pc_provider', 'deepseek');
  localStorage.setItem('amadeus_pc_model', 'deepseek-flash');
  localStorage.setItem('amadeus_pc_reasoning_effort', 'low');
  flashThinkingControl = FLASH_THINKING_CONTROL;
  let releaseProviders!: () => void;
  heldProviders = new Promise<void>(resolve => { releaseProviders = resolve; });

  render(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
  await flush();
  await act(async () => { FakeWebSocket.instances[0].open(); });
  await flush();

  await act(async () => { releaseProviders(); });
  await flush();

  expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');
  const effortFrames = FakeWebSocket.instances
    .flatMap(socket => socket.sent)
    .filter(frame => frame.type === 'auth' || (frame.type === 'config_update' && 'reasoning_effort' in frame));
  expect(effortFrames.length).toBeGreaterThan(0);
  expect(effortFrames.at(-1)?.reasoning_effort).toBeNull();
});

it.each([
  { status: 409, code: 'conversation_erasure_pending', notice: '正在删除，稍后完成。' },
  { status: 404, code: 'conversation_not_found', notice: null },
])('599 item 11: DELETE answered $status ($code) treats the open conversation as deleted', async ({ status, code, notice }) => {
  await startOld(false);
  const baseFetch = globalThis.fetch;
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== 'DELETE') return baseFetch(input, init);
    rows = rows.filter(row => row.id !== 'old');
    return Promise.resolve(json({ detail: { code } }, status));
  }));
  await deleteHistoryConversation(oldRow.title);
  expect(screen.queryByText('删除失败，会话仍然保留。请稍后重试。')).toBeNull();
  expect(active()).toBeUndefined();
  expect(document.querySelector('[data-conversation-id="old"]')).toBeNull();
  expect(screen.queryByText('旧对话内容')).toBeNull();
  if (notice) expect(screen.getByText(notice)).toBeInTheDocument();
  const draft = latest();
  await act(async () => draft.open());
  expect(draft.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_mode: 'draft' });
});

it('599 item 11: DELETE answered 409 conversation_busy keeps the conversation and says so', async () => {
  await startOld(false);
  const baseFetch = globalThis.fetch;
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => (
    init?.method === 'DELETE' ? Promise.resolve(json({ detail: { code: 'conversation_busy' } }, 409)) : baseFetch(input, init)
  )));
  await deleteHistoryConversation(oldRow.title);
  expect(screen.getByText('删除失败，会话仍然保留。请稍后重试。')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
});

async function verifyActionableAfterSwitchFailure(onWorldlineChange: ReturnType<typeof vi.fn>) {
  expect(active()).toBe('old');
  expect(screen.getByText('旧对话内容')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent(model);
  expect(screen.getByLabelText('输入消息')).toBeEnabled();
  expect(newButton()).toBeEnabled();

  sendLine('失败恢复后继续发送');
  expect(latest().chats).toContainEqual({ content: '失败恢复后继续发送', conversationId: 'old' });

  FakeWebSocket.autoReady = true;
  FakeWebSocket.autoSwitch = true;
  FakeWebSocket.autoRuntime = true;
  await clickHistory('other');
  expect(active()).toBe('other');
  expect(screen.getByText('历史 other')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '系统设置' }));
  fireEvent.click(screen.getByRole('button', { name: '跃迁至 β' }));
  await flush(600);
  expect(onWorldlineChange).toHaveBeenCalledWith('beta');
}

it('recovers from read-only runtime failure after conversation.switched without busy deadlock', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];

  const onWorldlineChange = vi.fn();
  render(<Workstation worldline="steins_gate" onWorldlineChange={onWorldlineChange} onLogout={vi.fn()} />);
  FakeWebSocket.autoReady = false;
  await act(async () => { FakeWebSocket.instances[0].open(); });
  await act(async () => {
    FakeWebSocket.instances[0].ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  await flush();

  FakeWebSocket.autoReady = true;
  await clickHistory('old');
  expect(active()).toBe('old');

  FakeWebSocket.autoRuntime = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');
  const runtimeRead = firstSocket.sent.filter(f => f.type === 'session.set_runtime').at(-1)!;
  expect(runtimeRead).toMatchObject({ type: 'session.set_runtime', conversation_id: 'new', read_only: true });

  act(() => {
    firstSocket.emit({
      type: 'session.runtime_error',
      request_id: runtimeRead.request_id,
      code: 'runtime_update_failed',
      message: 'runtime snapshot unavailable',
    });
  });
  await flush(10);

  expect(screen.getByTestId('session-error-toast')).toBeInTheDocument();
  expect(active()).toBe('old');
  expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent(model);

  const realignedSocket = latest();
  expect(realignedSocket).not.toBe(firstSocket);
  await act(async () => {
    realignedSocket.open();
    realignedSocket.ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(realignedSocket.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it('recovers from terminal WebSocket disconnect (4401) during conversation switch without busy deadlock', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];
  const { onWorldlineChange } = await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');
  expect(firstSocket.sent.some(f => f.type === 'conversation.switch' && f.conversation_id === 'new')).toBe(true);

  const countBeforeClose = FakeWebSocket.instances.length;
  act(() => {
    firstSocket.readyState = 3;
    firstSocket.onclose?.({ code: 4401 });
  });
  await flush(100);

  expect(FakeWebSocket.instances).toHaveLength(countBeforeClose);
  expect(screen.getByTestId('session-error-toast')).toHaveTextContent('本地服务还没认出这个窗口，请重新连接后再试。');
  expect(active()).toBe('old');
  expect(newButton()).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await act(async () => {
    latest().open();
    latest().ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it.each([4403, 4409] as const)('recovers from terminal WebSocket disconnect (%i) during conversation switch with abandoned-switch wording', async (closeCode) => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];
  const { onWorldlineChange } = await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');
  expect(firstSocket.sent.some(f => f.type === 'conversation.switch' && f.conversation_id === 'new')).toBe(true);

  const countBeforeClose = FakeWebSocket.instances.length;
  act(() => {
    firstSocket.readyState = 3;
    firstSocket.onclose?.({ code: closeCode });
  });
  await flush(100);

  expect(FakeWebSocket.instances).toHaveLength(countBeforeClose);
  const toast = screen.getByTestId('session-error-toast');
  expect(toast).toHaveTextContent('和本地服务的连接断开了，这次切换没有完成，请重新选择。');
  expect(toast).not.toHaveTextContent('连上后会自动回到这段对话');
  expect(active()).toBe('old');
  expect(newButton()).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await act(async () => {
    latest().open();
    latest().ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it('recovers from exhausted WebSocket reconnects during conversation switch without busy deadlock', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];
  const { onWorldlineChange } = await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  await clickHistory('new');

  act(() => latest().drop());
  await flush(10);
  for (const delay of [1000, 2000, 4000, 8000, 16000]) {
    act(() => latest().drop());
    await flush(delay);
  }
  act(() => latest().drop());
  await flush(10);

  const toast = screen.getByTestId('session-error-toast');
  expect(toast).toHaveTextContent('和本地服务的连接断开了，这次切换没有完成，请重新选择。');
  expect(toast).not.toHaveTextContent('连上后会自动回到这段对话');
  expect(active()).toBe('old');
  expect(newButton()).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
  await act(async () => {
    latest().open();
    latest().ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(latest().sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it('keeps auto-reconnect wording on transient disconnect during conversation switch while retry budget remains', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  rows = [targetRow, oldRow];
  await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');
  expect(firstSocket.sent.some(f => f.type === 'conversation.switch' && f.conversation_id === 'new')).toBe(true);

  act(() => firstSocket.drop());
  await flush(10);

  const toast = screen.getByTestId('session-error-toast');
  expect(toast).toHaveTextContent('和本地服务的连接断开了，连上后会自动回到这段对话。');

  await flush(1000);
  const reconnectedSocket = latest();
  expect(reconnectedSocket).not.toBe(firstSocket);
  await act(async () => {
    reconnectedSocket.open();
    reconnectedSocket.ready({ provider_id: 'local', model: 'local-model', reasoning_effort: null });
  });
  expect(reconnectedSocket.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'new' });
  expect(active()).toBe('new');
  expect(screen.getByText('历史 new')).toBeInTheDocument();
});

it('recovers from unauthenticated error frame during live conversation switch without busy deadlock', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];
  const { onWorldlineChange } = await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');

  act(() => {
    firstSocket.emit({ type: 'error', message: '请先完成连接认证。' });
  });
  await flush(10);

  expect(screen.getByTestId('session-error-toast')).toBeInTheDocument();
  expect(active()).toBe('old');

  const realignedSocket = latest();
  expect(realignedSocket).not.toBe(firstSocket);
  await act(async () => {
    realignedSocket.open();
    realignedSocket.ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(realignedSocket.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it('recovers from conversation switch timeout without busy deadlock', async () => {
  const targetRow = { ...newRow, provider_id: 'local', model_id: 'local-model' };
  const otherRow = { ...oldRow, id: 'other', title: '另一段对话', is_selected: false };
  rows = [targetRow, otherRow, oldRow];
  const { onWorldlineChange } = await startOld(false);

  FakeWebSocket.autoSwitch = false;
  FakeWebSocket.autoReady = false;
  const firstSocket = latest();
  await clickHistory('new');
  onlyWrites();

  await flush(15_000);
  await flush(10);

  expect(screen.getByTestId('session-error-toast')).toHaveTextContent('切换对话超时，已留在原来的对话，请稍后再试。');
  expect(active()).toBe('old');

  const realignedSocket = latest();
  expect(realignedSocket).not.toBe(firstSocket);
  await act(async () => {
    realignedSocket.open();
    realignedSocket.ready({ provider_id: 'deepseek', model, reasoning_effort: null });
  });
  expect(realignedSocket.sent.find(f => f.type === 'auth')).toMatchObject({ conversation_id: 'old' });

  await verifyActionableAfterSwitchFailure(onWorldlineChange);
});

it('stops the voice of A from B even between two sentences', async () => {
  rows = [oldRow, newRow];
  await startOld(false);
  sendText('说两句');
  const turn = { conversation_id: 'old', turn_id: 'reply', generation: 2 };
  const audio = { type: 'segment.audio', ...turn, segment_id: 0, ja: 'まだ。', data: 'YWJj' };
  playback.playing = true;
  vi.mocked(audioPlayer.playBase64).mockClear();
  act(() => {
    latest().emit({ type: 'turn.started', ...turn });
    latest().emit(audio);
  });
  await clickHistory('new');
  expect(screen.getByRole('button', { name: `在「${oldRow.title}」里说话` })).toBeInTheDocument();
  playback.playing = false;
  act(() => vi.mocked(audioPlayer.playBase64).mock.calls[0][2]?.());
  fireEvent.click(screen.getByRole('button', { name: '停止本句' }));
  expect(sentTypes(latest())).toContain('voice.stop');
  act(() => latest().emit({ ...audio, segment_id: 1 }));
  expect(audioPlayer.playBase64).toHaveBeenCalledOnce();
});
