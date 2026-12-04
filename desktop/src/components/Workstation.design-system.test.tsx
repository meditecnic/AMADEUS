import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

import { Workstation } from './Workstation';

const wsSpies = vi.hoisted(() => ({
  reconnect: vi.fn(),
  switchConversation: vi.fn(),
  switchWorldline: vi.fn(),
  useAmadeusWS: vi.fn(),
  sendChat: vi.fn(),
}));

const audioSpies = vi.hoisted(() => ({
  isPlaying: false,
  init: vi.fn(),
  playBase64: vi.fn(),
  stopAll: vi.fn(),
}));

const fetchMock = vi.hoisted(() => vi.fn());

vi.mock('../hooks/useAmadeusWS', () => ({
  getOrCreateAmadeusSessionId: () => 'session-ds',
  useAmadeusWS: (params: unknown) => {
    const override = wsSpies.useAmadeusWS(params);
    return (
      override || {
        status: 'READY',
        messages: [
          { id: 'u1', role: 'user', content: 'こんにちは', timestamp: Date.now() },
          {
            id: 'a1',
            role: 'assistant',
            content: '了解した',
            translation: '明白了',
            timestamp: Date.now(),
          },
        ],
        isThinking: false,
        isSynthesizing: false,
        emotion: 'neutral',
        sendChat: wsSpies.sendChat,
        stopVoice: vi.fn(),
        cancelTurn: vi.fn(),
        sendDebugTts: vi.fn(),
        updateConfig: vi.fn(),
        reconnect: wsSpies.reconnect,
        switchConversation: wsSpies.switchConversation,
        switchWorldline: wsSpies.switchWorldline,
        wsRef: { current: null },
      }
    );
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
vi.mock('./HistorySidebar', () => ({
  HistorySidebar: () => <div data-testid="history-sidebar" />,
}));
vi.mock('./TtsDebugPanel', () => ({ TtsDebugPanel: () => null }));
vi.mock('./AvatarViewer', () => ({ default: () => null }));
vi.mock('./SpriteAnimator', () => ({ default: () => null }));
vi.mock('./BilingualMessage', () => ({
  BilingualMessage: ({ japanese, chinese }: { japanese?: string; chinese?: string }) => (
    <div>
      <p>{japanese}</p>
      {chinese ? <p>{chinese}</p> : null}
    </div>
  ),
}));
vi.mock('./ForgetConversationModal', () => ({ ForgetConversationModal: () => null }));

function defaultFetch(input: RequestInfo | URL) {
  const url = String(input);
  const conversation = {
    id: 'conversation-ds',
    title: 'DS Conversation',
    title_source: 'auto',
    is_default: true,
    is_pinned: false,
    is_selected: true,
    provider_id: 'deepseek',
    model_id: 'deepseek-v4-flash',
    identity_mode: 'okabe',
    last_active_at: '2026-08-09T00:00:00Z',
  };
  if (url === '/api/providers') {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => [
        {
          id: 'deepseek',
          display_name: 'DeepSeek',
          default_model: 'deepseek-v4-flash',
          configured: true,
          credential_required: true,
          model_discovery: true,
        },
      ],
    } as Response);
  }
  if (url.startsWith('/api/providers/')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ models: ['deepseek-v4-flash'] }),
    } as Response);
  }
  if (url.startsWith('/api/conversations?')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => [conversation],
    } as Response);
  }
  if (url === '/api/search/settings') {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ provider: 'tavily', configured: false, fallback: 'duckduckgo' }),
    } as Response);
  }
  if (url.includes('/api/memory/status')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ pending_count: 0, processing_count: 0, failed_count: 0 }),
    } as Response);
  }
  if (url.includes('/api/memory/chart')) {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({
        scope: { session_id: 'session-ds', worldline: 'steins_gate', identity_mode: 'okabe' },
        generated_at: '2026-08-14T00:00:00Z',
        origin_at: null,
        topics: [],
        facts: [],
        experiences: [],
        counts: { facts: 0, experiences: 0, topics: 0 },
        truncated: false,
      }),
    } as Response);
  }
  if (url.includes('/api/memory')) {
    throw new Error(`memory API must not be called in S4-DS: ${url}`);
  }
  throw new Error(`unexpected fetch: ${url}`);
}

function renderWorkstation() {
  return render(
    <Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />,
  );
}

describe('Workstation S4-DS dark-only chrome', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    window.history.replaceState({}, '', '/');
  });

  beforeEach(() => {
    localStorage.clear();
    fetchMock.mockReset();
    fetchMock.mockImplementation(defaultFetch);
    vi.stubGlobal('fetch', fetchMock);
    wsSpies.useAmadeusWS.mockReset();
    wsSpies.sendChat.mockReset();
    audioSpies.init.mockClear();
  });

  it('drops AM-01 / SALIERI / NEURAL TERMINAL / USER ID / AMADEUS: KURISU mono-string', async () => {
    renderWorkstation();
    await waitFor(() => {
      expect(screen.getByText('AMADEUS')).toBeInTheDocument();
    });
    expect(screen.queryByText('AM-01')).not.toBeInTheDocument();
    expect(screen.queryByText(/SALIERI/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/NEURAL TERMINAL/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/USER ID/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/AMADEUS:\s*KURISU/i)).not.toBeInTheDocument();
  });

  it('assistant speaker is structured KURISU primary + Amadeus secondary', async () => {
    renderWorkstation();
    const primary = await screen.findByTestId('speaker-assistant-primary');
    const secondary = screen.getByTestId('speaker-assistant-secondary');
    expect(primary).toHaveTextContent('KURISU');
    expect(secondary).toHaveTextContent('Amadeus');
  });

  it('okabe user speaker shows only OKABE', async () => {
    renderWorkstation();
    const userSpeaker = await screen.findByTestId('speaker-user');
    expect(userSpeaker).toHaveTextContent(/^OKABE$/);
    expect(userSpeaker).not.toHaveTextContent(/user/i);
  });

  it('user raw Japanese path marks content with lang=ja when kana present', async () => {
    renderWorkstation();
    const raw = await screen.findByText('こんにちは');
    expect(raw.tagName).toBe('P');
    expect(raw).toHaveClass('ws2-user-text');
    expect(raw).toHaveAttribute('lang', 'ja');
  });

  it('Chinese user message does not force lang=ja (inherits document zh-CN)', async () => {
    wsSpies.useAmadeusWS.mockImplementation(() => ({
      status: 'READY',
      messages: [
        { id: 'u-zh', role: 'user', content: '我是谁', timestamp: Date.now() },
        {
          id: 'a-zh',
          role: 'assistant',
          content: '了解した',
          translation: '明白了',
          timestamp: Date.now(),
        },
      ],
      isThinking: false,
      isSynthesizing: false,
      emotion: 'neutral',
      sendChat: wsSpies.sendChat,
      stopVoice: vi.fn(),
      cancelTurn: vi.fn(),
      sendDebugTts: vi.fn(),
      updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect,
      switchConversation: wsSpies.switchConversation,
      switchWorldline: wsSpies.switchWorldline,
      wsRef: { current: null },
    }));
    renderWorkstation();
    const raw = await screen.findByText('我是谁');
    expect(raw).toHaveClass('ws2-user-text');
    expect(raw).not.toHaveAttribute('lang', 'ja');
    expect(raw.getAttribute('lang')).toBeNull();
  });

  it('self user shows configured name only; empty self shows neutral dash', async () => {
    localStorage.setItem('amadeus_pc_self_name', '鳳凰院');
    let switched: ((details: { conversationId: string }) => void) | undefined;
    wsSpies.useAmadeusWS.mockImplementation((params: unknown) => {
      switched = (params as { onConversationSwitched?: (d: { conversationId: string }) => void })
        .onConversationSwitched;
      return {
        status: 'READY',
        messages: [
          { id: 'u1', role: 'user', content: 'hi', timestamp: Date.now() },
          { id: 'a1', role: 'assistant', content: 'yo', timestamp: Date.now() },
        ],
        isThinking: false,
        isSynthesizing: false,
        emotion: 'neutral',
        sendChat: wsSpies.sendChat,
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
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith('/api/conversations?')) {
        return {
          ok: true,
          status: 200,
          json: async () => [
            {
              id: 'conversation-self',
              title: 'Self Conv',
              title_source: 'auto',
              is_default: true,
              is_pinned: false,
              is_selected: true,
              provider_id: 'deepseek',
              model_id: 'deepseek-v4-flash',
              identity_mode: 'self',
              last_active_at: '2026-08-09T00:00:00Z',
            },
          ],
        } as Response;
      }
      return defaultFetch(input);
    });
    renderWorkstation();
    await waitFor(() => expect(switched).toBeTypeOf('function'));
    act(() => switched?.({ conversationId: 'conversation-self' }));
    await waitFor(() => {
      expect(screen.getByTestId('speaker-user')).toHaveTextContent('鳳凰院');
    });
  });

  it('plays the login entrance only when App hands it a phase, and settles exactly once', async () => {
    const onEntranceSettled = vi.fn();
    const props = { worldline: 'steins_gate' as const, onWorldlineChange: vi.fn(), onLogout: vi.fn(), onEntranceSettled };
    const view = render(<Workstation {...props} entrance="draft" />);
    const root = view.container.querySelector('.ws2')!;
    expect(root).toHaveAttribute('data-entrance', 'draft');
    expect(root).toHaveAttribute('inert');
    // jsdom has no AnimationEvent; React may listen under the prefixed name, so send both.
    const timer = view.container.querySelector('.ws2-ent-timer')!;
    for (const type of ['animationend', 'webkitAnimationEnd']) {
      const ev = new Event(type, { bubbles: true });
      Object.defineProperty(ev, 'animationName', { value: 'ws2-ent-timer' });
      act(() => { timer.dispatchEvent(ev); });
    }
    expect(onEntranceSettled).toHaveBeenCalledTimes(1);

    view.rerender(<Workstation {...props} entrance="done" />);
    expect(root).not.toHaveAttribute('data-entrance');
    expect(root).not.toHaveAttribute('inert');
    expect(view.container.querySelector('.ws2-ent-scrim')).toBeNull();
    expect(sessionStorage.getItem('amadeus_booted')).toBeNull();
  });

  it('mounts straight into the room when there is no login entrance (menu, Memory, session switches)', async () => {
    const { container } = renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    expect(container.querySelector('[data-entrance]')).toBeNull();
    expect(container.querySelector('.ws2-ent-scrim, .ws2-ent-timer')).toBeNull();
  });

  it('has no ThemeControl / AUTO DAY NIGHT switch UI', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    expect(screen.queryByRole('radiogroup', { name: /外观/i })).not.toBeInTheDocument();
    expect(document.querySelector('[data-theme-control]')).toBeNull();
    expect(document.querySelector('.theme-aperture')).toBeNull();
    expect(screen.queryByText('AUTO')).not.toBeInTheDocument();
    expect(screen.queryByText(/^DAY$/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^NIGHT$/)).not.toBeInTheDocument();
  });

  it('nixie meter remains sole worldline percentage authority', async () => {
    renderWorkstation();
    const meter = await screen.findByRole('img', { name: 'World line divergence 1.048596%' });
    expect(meter).toHaveClass('nixie');
    expect(screen.getAllByRole('img', { name: /World line divergence/ })).toHaveLength(1);
  });

  it('header meter is a keyboard-reachable button that names the line and opens the worldline panel', async () => {
    renderWorkstation();
    const meter = await screen.findByRole('button', { name: '世界线 STEINS;GATE · 1.048596%' });
    expect(meter.tagName).toBe('BUTTON');
    expect(meter).toHaveAttribute('aria-expanded', 'false');
    // The reading plate is a Radix tip: keyboard focus opens it and links it as the meter's description.
    expect(screen.queryByRole('tooltip')).toBeNull();
    meter.focus();
    expect(meter).toHaveFocus();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('打开世界线面板');
    expect(meter).toHaveAccessibleDescription(/STEINS;GATE.*1\.048596%/);
    fireEvent.click(meter);
    await waitFor(() => expect(meter).toHaveAttribute('aria-expanded', 'true'));
    expect(await screen.findByRole('article', { name: 'STEINS;GATE 世界线（当前）' })).toBeInTheDocument();
    fireEvent.click(meter);
    await waitFor(() => expect(meter).toHaveAttribute('aria-expanded', 'false'));
  });

  it('worldline panel: a card per line; yours is lit and stamped, the other is cold until you reach for its key', async () => {
    renderWorkstation();
    fireEvent.click(await screen.findByRole('button', { name: '世界线 STEINS;GATE · 1.048596%' }));
    const here = await screen.findByRole('article', { name: 'STEINS;GATE 世界线（当前）' });
    const there = screen.getByRole('article', { name: 'β 世界线' });
    const panel = here.closest('.ws2-wl') as HTMLElement;
    // Each card reads its own line on its own tubes, with no blueprint captions; only yours is lit.
    expect(within(here).getByRole('img', { name: 'STEINS;GATE 世界线变动率 1.048596%' })).toBeInTheDocument();
    expect(within(there).getByRole('img', { name: 'β 世界线变动率 1.129848%' })).toBeInTheDocument();
    expect(panel.querySelector('.nx-blueprint')).toBeNull();
    expect(here).toHaveClass('cur');
    expect(there).not.toHaveClass('cur');
    // Where you are is said in words (the stamp only repeats it); there is no key on your own card.
    expect(within(here).getByText('当前所在', { selector: '.ws2-sr-only' })).toBeInTheDocument();
    expect(within(here).queryByRole('button')).toBeNull();
    expect(panel.querySelector('.ws2-wl-dim .d')?.textContent).toBe('Δ 0.081252');

    const key = within(there).getByRole('button', { name: '跃迁至 β' });
    fireEvent.pointerEnter(there);
    expect(panel).toHaveClass('aiming');
    expect(there).toHaveClass('aim');
    expect(panel.querySelector('.ws2-wl-dim.is-aimed')).toBeTruthy();
    fireEvent.pointerLeave(there);
    expect(panel).not.toHaveClass('aiming');
    fireEvent.focus(key);
    expect(there).toHaveClass('aim');
    fireEvent.blur(key);
    expect(there).not.toHaveClass('aim');
  });

  it('the MEMORY key opens the memory page over the whole sheet (the header gives way) and it closes again', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    const aperture = await screen.findByRole('button', { name: /^MEMORY$/i });
    fireEvent.click(aperture);
    expect(await screen.findByTestId('memory-space')).toBeInTheDocument();
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/api/memory/chart'))).toBe(true);
    });
    expect(await screen.findByTestId('memory-plate')).toBeInTheDocument();
    expect(document.querySelector('.ws2')).toHaveClass('memory-space-open');
    // One page at a time: the header band lifts away under the memory page and is out of reach.
    expect(document.querySelector('.ws2-top')).toHaveAttribute('inert');
    expect(aperture).toHaveAttribute('aria-pressed', 'true');
    // open, the key is ringed in pencil (its tip, not a native title, says Esc goes back)
    expect(aperture).toHaveClass('is-on');
    expect(aperture.querySelector('.ws2-ring')).toBeTruthy();
    expect(aperture).not.toHaveAttribute('title');
    expect(document.activeElement).toBe(screen.getByTestId('memory-space'));
    for (const covered of ['.ws2-side', '.ws2-talk', '.ws2-stage']) expect(document.querySelector(covered)).toHaveAttribute('inert');
    fireEvent.click(within(screen.getByTestId('memory-space')).getByRole('button', { name: /回到对话/ }));
    await waitFor(() => expect(screen.queryByTestId('memory-space')).toBeNull());
    expect(aperture).toHaveAttribute('aria-pressed', 'false');
    expect(document.activeElement).toBe(aperture);
    for (const covered of ['.ws2-side', '.ws2-talk', '.ws2-stage']) expect(document.querySelector(covered)).not.toHaveAttribute('inert');
  });

  it('self-hosted S4-DS fonts exist under /assets/fonts/s4-ds/', () => {
    const fontsDir = path.resolve(__dirname, '../../public/assets/fonts/s4-ds');
    expect(fs.existsSync(fontsDir)).toBe(true);
    const woff2 = fs.readdirSync(fontsDir).filter((n) => n.endsWith('.woff2'));
    expect(woff2.length).toBeGreaterThan(0);
    const total = woff2.reduce((s, n) => s + fs.statSync(path.join(fontsDir, n)).size, 0);
    expect(total).toBeLessThanOrEqual(12 * 1024 * 1024);
    const tokens = fs.readFileSync(path.resolve(__dirname, '../design-system/tokens.css'), 'utf8');
    expect(tokens).toMatch(/Oxanium|Noto Sans SC|Noto Sans JP|IBM Plex Mono/);
    expect(tokens).toMatch(/\/assets\/fonts\/s4-ds\//);
  });

  it('her voice is adjusted and muted on the stage scope without losing the level', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    const scope = screen.getByRole('slider', { name: '角色语音音量' });
    const start = Number(scope.getAttribute('aria-valuenow'));
    fireEvent.keyDown(scope, { key: 'ArrowDown' });
    expect(Number(scope.getAttribute('aria-valuenow'))).toBe(Math.max(0, start - 5));
    fireEvent.keyDown(scope, { key: 'm' });
    expect(scope.getAttribute('aria-valuetext')).toMatch(/静音/);
    // Muting keeps the level for restore.
    expect(Number(scope.getAttribute('aria-valuenow'))).toBe(Math.max(0, start - 5));
    fireEvent.keyDown(scope, { key: 'm' });
    expect(scope.getAttribute('aria-valuetext')).not.toMatch(/静音/);
  });

  it('names the reconnect attempt while retrying and offers 重新连接 once the attempts run out', async () => {
    const socket = (status: string, retry: unknown, messages: unknown[]) => ({
      status, retry, messages,
      isThinking: false, isSynthesizing: false, emotion: 'neutral',
      sendChat: wsSpies.sendChat, stopVoice: vi.fn(), cancelTurn: vi.fn(), sendDebugTts: vi.fn(), updateConfig: vi.fn(),
      reconnect: wsSpies.reconnect, switchConversation: wsSpies.switchConversation, switchWorldline: wsSpies.switchWorldline,
      wsRef: { current: null },
    });
    const lines = [{ id: 'u-r', role: 'user', content: '还在吗', timestamp: Date.now() }];
    let state = socket('CLOSED', { attempt: 2, max: 5, exhausted: false }, lines);
    wsSpies.useAmadeusWS.mockImplementation(() => state);
    const view = renderWorkstation();
    expect(await screen.findByText('重连中… 2/5')).toBeInTheDocument();
    expect(screen.getByText('连接中断，正在自动重连（2/5）。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重新连接' })).toBeNull();

    state = socket('ERROR', { attempt: 5, max: 5, exhausted: true }, lines);
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByText('自动重连没有成功。')).toBeInTheDocument();
    expect(screen.getByText('未连接 · 重连失败')).toBeInTheDocument();
    const before = wsSpies.reconnect.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    expect(wsSpies.reconnect).toHaveBeenCalledTimes(before + 1);

    // With nothing in the log yet, the empty card carries the same state and the same way out.
    state = socket('ERROR', { attempt: 5, max: 5, exhausted: true }, []);
    view.rerender(<Workstation worldline="steins_gate" onWorldlineChange={vi.fn()} onLogout={vi.fn()} />);
    expect(await screen.findByText('自动重连 5 次都没有接通。请确认后端服务已启动，再重新连接。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '暂时无法接通' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新连接' })).toBeInTheDocument();
  });

  it('exactly one App.css import owner (main.tsx only)', () => {
    const main = fs.readFileSync(path.resolve(__dirname, '../main.tsx'), 'utf8');
    const app = fs.readFileSync(path.resolve(__dirname, '../App.tsx'), 'utf8');
    expect(main).toMatch(/import\s+['"]\.\/App\.css['"]/);
    expect(app).not.toMatch(/import\s+['"]\.\/App\.css['"]/);
  });

  it('SG and β share accent aliases while resolving to their canonical worldline colors', () => {
    const tokens = fs.readFileSync(path.resolve(__dirname, '../design-system/tokens.css'), 'utf8');
    const scale = tokens.match(/:root\s*\{([^}]+)\}/)?.[1] ?? '';
    const aliases = tokens.match(/:root,\s*\[data-wl\],\s*\[data-worldline\]\s*\{([^}]+)\}/)?.[1] ?? '';
    const resolve = (worldline: 'sg' | 'steins_gate' | 'beta', alias: string): string => {
      const attribute = worldline === 'steins_gate' ? 'data-worldline' : 'data-wl';
      const semantic = tokens.match(new RegExp(`\\[${attribute}='${worldline}'\\][^{]*\\{([^}]+)\\}`))?.[1] ?? '';
      const roles = new Map([...`${scale}${semantic}${aliases}`.matchAll(/(--[\w-]+):\s*([^;]+);/g)]
        .map((match) => [match[1], match[2].trim()]));
      let value = roles.get(alias);
      const visited = new Set<string>();
      while (value?.startsWith('var(')) {
        expect(visited.has(value)).toBe(false);
        visited.add(value);
        value = roles.get(value.slice(4, -1));
      }
      expect(value).toBeDefined();
      return value ?? '';
    };
    for (const alias of ['--wl-accent', '--ws-accent', '--color-signal']) {
      expect(resolve('sg', alias)).toBe('#8fdcff');
      // Memory browses independently of its workstation parent and uses the API's
      // worldline name; returning from β must reset its own semantic boundary.
      expect(resolve('steins_gate', alias)).toBe('#8fdcff');
      expect(resolve('beta', alias)).toBe('#e98a4f');
    }
    expect(resolve('sg', '--ws-accent-2')).toBe('#ff9cc3');
    expect(resolve('beta', '--ws-accent-2')).toBe('#c9a063');
  });
});

describe('Workstation session list width (audit #6)', () => {
  const css = fs.readFileSync(path.resolve(__dirname, '../workstation/workstation.css'), 'utf8');

  beforeEach(() => {
    localStorage.clear();
    fetchMock.mockReset();
    fetchMock.mockImplementation(defaultFetch);
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('innerWidth', 1920);
    wsSpies.useAmadeusWS.mockReset();
    HTMLElement.prototype.setPointerCapture = vi.fn();
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  const root = () => document.querySelector('.ws2') as HTMLElement;
  const grip = () => screen.getByRole('separator', { name: '调整会话栏宽度' });

  it('opens at the remembered width and stays at the default 256px without one', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    expect(root().style.getPropertyValue('--ws-side-w')).toBe('256px');
    expect(localStorage.getItem('amadeus_pc_sidebar_width')).toBeNull();
    cleanup();
    localStorage.setItem('amadeus_pc_sidebar_width', '344');
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    expect(root().style.getPropertyValue('--ws-side-w')).toBe('344px');
    expect(grip()).toHaveAttribute('aria-controls', 'ws2-side');
    expect(document.getElementById('ws2-side')).toHaveAttribute('aria-label', '会话');
  });

  it('Ctrl+\\ folds and reopens the list without touching the remembered width', async () => {
    localStorage.setItem('amadeus_pc_sidebar_width', '344');
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    const toggle = screen.getByRole('button', { name: '收起会话列表' });
    expect(root()).not.toHaveClass('rail');
    act(() => { fireEvent.keyDown(window, { key: '\\', code: 'Backslash', ctrlKey: true }); });
    expect(root()).toHaveClass('rail');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // The same short fold as the header's: the list stays in the closing column, out of reach, until its fade ends.
    const side = document.getElementById('ws2-side')!;
    expect(side).toHaveAttribute('data-side-motion', 'fold');
    expect(side.querySelector('.ws2-side-pane')).toHaveAttribute('inert');
    const done = new Event('webkitAnimationEnd', { bubbles: true });
    Object.defineProperty(done, 'animationName', { value: 'ws2-pane-out' });
    act(() => { fireEvent(side.querySelector('.ws2-side-pane')!, done); });
    expect(side).toHaveAttribute('data-side-motion', 'rail');
    act(() => { fireEvent.keyDown(window, { key: '\\', code: 'Backslash' }); });
    expect(root()).toHaveClass('rail');
    act(() => { fireEvent.keyDown(window, { key: '\\', code: 'Backslash', ctrlKey: true }); });
    expect(root()).not.toHaveClass('rail');
    expect(root().style.getPropertyValue('--ws-side-w')).toBe('344px');
    expect(localStorage.getItem('amadeus_pc_sidebar_width')).toBe('344');
  });

  it('turns the column transition off while dragging and eases a settled width, then remembers it', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    fireEvent.pointerDown(grip(), { button: 0, pointerId: 1, clientX: 256 });
    expect(root()).toHaveAttribute('data-resizing');
    fireEvent.pointerMove(grip(), { pointerId: 1, clientX: 333 });
    expect(root().style.getPropertyValue('--ws-side-w')).toBe('333px');
    fireEvent.pointerUp(grip(), { pointerId: 1, clientX: 333 });
    expect(root()).not.toHaveAttribute('data-resizing');
    // The column is already where it was let go, so there is no move to wait for.
    expect(root()).not.toHaveAttribute('data-side-easing');
    expect(localStorage.getItem('amadeus_pc_sidebar_width')).toBe('333');
    fireEvent.doubleClick(grip());
    expect(root().style.getPropertyValue('--ws-side-w')).toBe('256px');
    expect(root()).toHaveAttribute('data-side-easing');
    fireEvent.transitionEnd(root(), { propertyName: 'grid-template-columns' });
    expect(root()).not.toHaveAttribute('data-side-easing');
    expect(localStorage.getItem('amadeus_pc_sidebar_width')).toBe('256');
    fireEvent.keyDown(grip(), { key: 'End' });
    expect(root()).toHaveAttribute('data-side-easing');
    // No fireEvent helper for transitioncancel; the property is set on the native event the handler reads.
    const cancelled = createEvent('transitioncancel', root(), { bubbles: true });
    Object.defineProperty(cancelled, 'propertyName', { value: 'grid-template-columns' });
    fireEvent(root(), cancelled);
    expect(root()).not.toHaveAttribute('data-side-easing');
  });

  it('Ctrl+\\ stays out of composing, repeats, handled keys and anything open over the page', async () => {
    renderWorkstation();
    await waitFor(() => expect(screen.getByText('AMADEUS')).toBeInTheDocument());
    const press = (init: KeyboardEventInit & { keyCode?: number }) => {
      act(() => { fireEvent.keyDown(window, { key: '\\', code: 'Backslash', ctrlKey: true, ...init }); });
    };
    press({ isComposing: true });
    press({ keyCode: 229 });
    press({ repeat: true });
    const handled = new KeyboardEvent('keydown', { key: '\\', code: 'Backslash', ctrlKey: true, cancelable: true });
    handled.preventDefault();
    act(() => { window.dispatchEvent(handled); });
    expect(root()).not.toHaveClass('rail');
    const menu = document.createElement('div');
    menu.setAttribute('role', 'menu');
    document.body.appendChild(menu);
    press({});
    expect(root()).not.toHaveClass('rail');
    menu.remove();
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    await waitFor(() => expect(screen.getByRole('alertdialog')).toBeInTheDocument());
    press({});
    expect(root()).not.toHaveClass('rail');
  });

  it('keeps the default frame, the stage and the header fixed in CSS', () => {
    const block = (selector: string) => css.match(new RegExp(`(?:^|\\n)${selector.replace(/[.[\]()]/g, '\\$&')} \\{([^}]*)\\}`))?.[1] ?? '';
    const base = block('.ws2');
    expect(base).toContain('--ws-side-w: 256px;');
    expect(base).toContain('--ws-side-open: min(var(--ws-side-w), var(--ws-side-max, 420px), max(256px, 100vw - var(--ws-stage) - 480px));');
    expect(base).toContain('--ws-side: var(--ws-side-open);');
    expect(base).toContain('grid-template-columns: var(--ws-side) minmax(440px, 1fr) var(--ws-stage);');
    // The column moves only in the list's own short fold and unfold (#467), never on a resized window.
    expect(base).not.toMatch(/transition:[^;]*grid-template-columns/);
    expect(base).toContain('--ws-side-in: calc(var(--dur-base) * .8);');
    expect(base).toContain('--ws-side-out: var(--dur-quick);');
    expect(block(".ws2:has(> .ws2-side[data-side-motion='open']):not([data-resizing])")).toContain('grid-template-columns var(--ws-side-in) var(--ease-move)');
    expect(block(".ws2:has(> .ws2-side[data-side-motion='fold']):not([data-resizing])")).toContain('grid-template-columns var(--ws-side-out) var(--ease-move)');
    expect(block('.ws2[data-resizing]')).not.toContain('grid-template-columns');
    expect(block('.ws2[data-side-easing]:not([data-resizing])')).toContain('grid-template-columns max(var(--dur-base), 1ms) var(--ease-move)');
    expect(block('.ws2-side-grip')).toMatch(/width: 8px;.*cursor: col-resize;/);
    expect(css).toMatch(/@media \(max-width: 1239px\) \{[^@]*\.ws2-side-grip \{ display: none; \}/);
    // The header never reads the list's width.
    expect(css).not.toMatch(/\.ws2-(top|wordmark|date)[^{]*\{[^}]*--ws-side/);
  });
});
