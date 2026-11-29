import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./assetPack', () => ({
  loadAssetPack: vi.fn(async () => false),
  hasAssetPack: vi.fn(() => false),
  hasPackFile: vi.fn(() => false),
  packAsset: vi.fn(() => null),
  subscribeAssetPack: vi.fn(() => () => {}),
  getAssetPackRevision: vi.fn(() => 0),
}));

vi.mock('./components/SalieriLogin', () => ({
  SalieriLogin: ({ onLoginSuccess }: { onLoginSuccess?: () => void }) => (
    <div data-testid="salieri-login">
      <button type="button" onClick={() => onLoginSuccess?.()}>enter-workstation</button>
    </div>
  ),
}));

vi.mock('./services/AudioService', () => ({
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

vi.mock('./hooks/useAudioPlayer', () => ({
  useAudioPlayer: () => ({ isPlaying: false }),
  audioPlayer: {
    playBase64: vi.fn(),
    stopAll: vi.fn(),
    hasPendingPlayback: vi.fn(() => false),
    setVoiceVolume: vi.fn(),
    setMuted: vi.fn(),
  },
}));

import App from './App';

class FakeWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.OPEN;
  url: string;
  events: string[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(raw: string) {
    try {
      const parsed = JSON.parse(raw) as { type?: string };
      this.events.push(parsed.type ?? raw);
    } catch {
      this.events.push(raw);
    }
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.events.push('close');
  }
}

const jsonResponse = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  FakeWebSocket.instances = [];
  localStorage.clear();
});

describe('App + Workstation real logout teardown (P2)', () => {
  it('closes WebSocket immediately on logout confirm with zero heartbeat ping and ignores late fetch updates during fade-out', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal(
      'matchMedia',
      vi.fn((query: string) => ({
        matches: query.includes('prefers-reduced-motion') ? false : false,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    let resolveLateConversations!: (response: Response) => void;
    let conversationCalls = 0;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/data/status')) {
        return Promise.resolve(jsonResponse({ status: 'ok', available: true, detail: '', backups: [] }));
      }
      if (url.includes('/api/providers')) {
        return Promise.resolve(jsonResponse([
          {
            id: 'deepseek',
            display_name: 'DeepSeek',
            default_model: 'deepseek-flash',
            configured: true,
            credential_required: true,
          },
        ]));
      }
      if (url.includes('/api/conversations')) {
        conversationCalls += 1;
        // Keep the conversation list fetch pending until after logout starts fading out.
        return new Promise<Response>((resolve) => {
          resolveLateConversations = resolve;
        });
      }
      if (url.includes('/api/search/settings')) {
        return Promise.resolve(jsonResponse({ active_provider: 'tavily', configured: false, providers: {} }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    const { container } = render(<App />);

    // Flush startup probe -> SalieriLogin renders.
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    fireEvent.click(screen.getByRole('button', { name: 'enter-workstation' }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });

    expect(FakeWebSocket.instances).toHaveLength(1);
    const socket = FakeWebSocket.instances[0];

    // Open socket and authenticate so the 30s heartbeat interval begins.
    act(() => {
      socket.onopen?.(new Event('open'));
      socket.onmessage?.(new MessageEvent('message', {
        data: JSON.stringify({ type: 'session_ready', conversation_mode: 'draft', worldline: 'steins_gate' }),
      }));
    });
    expect(socket.events).toEqual(['auth']);
    expect(conversationCalls).toBeGreaterThanOrEqual(1);

    // Advance to 1ms before the 30s heartbeat ping fires.
    act(() => { vi.advanceTimersByTime(29_999); });
    expect(socket.events).toEqual(['auth']);

    // Open unplug confirm dialog and confirm logout right before heartbeat expires.
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    const dialog = screen.getByRole('alertdialog', { name: '断开连接？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '断开' }));

    // Socket MUST send voice.stop and close immediately on confirm — not wait for fade-out end.
    expect(socket.events).toEqual(['auth', 'voice.stop', 'close']);
    expect(socket.readyState).toBe(FakeWebSocket.CLOSED);

    // Leaving snapshot layer is active while fade-out plays.
    const leavingLayer = container.querySelector('.app-workstation-layer.is-leaving');
    expect(leavingLayer).not.toBeNull();
    expect(leavingLayer).toHaveAttribute('data-presence', 'leaving');
    expect(leavingLayer).toHaveAttribute('inert');
    // Confirm dialog scrim is stripped from the frozen logout snapshot.
    expect(leavingLayer!.querySelector('.ws2-dialog-scrim')).toBeNull();

    // Advance past the 30s heartbeat boundary (still inside fade-out) -> ZERO ping frames sent.
    act(() => { vi.advanceTimersByTime(50); });
    expect(socket.events).toEqual(['auth', 'voice.stop', 'close']);

    // Resolve the pending /api/conversations fetch mid-fade -> must NOT update the frozen snapshot.
    await act(async () => {
      resolveLateConversations(jsonResponse([
        { id: 'late-conv', title: '迟到的会话标题', worldline: 'steins_gate', is_selected: false },
      ]));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(leavingLayer!.textContent).not.toContain('迟到的会话标题');

    // Finish logout fade-out -> returns cleanly to login screen.
    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        leavingLayer!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'app-logout-out' }));
      }
    });
    expect(container.querySelector('.app-workstation-layer.is-leaving')).toBeNull();
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
  });
});
