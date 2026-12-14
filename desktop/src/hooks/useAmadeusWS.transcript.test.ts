import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useAmadeusWS, type UseAmadeusWSParams } from './useAmadeusWS';

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = FakeWebSocket.OPEN;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(payload: string) {
    this.sent.push(payload);
  }
  close() {
    this.readyState = 3;
  }
  emit(payload: object) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

const params: UseAmadeusWSParams = {
  sessionId: 'session-transcript',
  conversationId: 'c',
  systemPrompt: 'prompt',
  worldline: 'steins_gate',
  enableTts: false,
  sovitsUrl: '',
  providerId: 'deepseek',
  model: 'deepseek-v4-flash',
  reasoningEffort: 'high',
};

function setup() {
  const hook = renderHook(() => useAmadeusWS(params));
  const socket = FakeWebSocket.instances[0];
  act(() => socket.onopen?.());
  act(() => socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'c', worldline: 'steins_gate' }));
  act(() => { hook.result.current.sendChat('早上好'); });
  act(() => {
    socket.emit({ type: 'turn.accepted', task_id: 't1', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
    socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't1', generation: 1 });
    socket.emit({
      type: 'segment.ready', conversation_id: 'c', turn_id: 't1', generation: 1,
      segment_id: 1, ja: '元気？', zh: '还好吗？', emotion: 'happy',
    });
    socket.emit({
      type: 'segment.ready', conversation_id: 'c', turn_id: 't1', generation: 1,
      segment_id: 0, ja: 'おはよう。', zh: '早上好。', emotion: 'happy',
    });
    socket.emit({ type: 'turn.completed', conversation_id: 'c', turn_id: 't1', generation: 1 });
  });
  return { ...hook, socket };
}

describe('useAmadeusWS transcript', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeWebSocket);
  });
  afterEach(() => {
    FakeWebSocket.instances = [];
    vi.unstubAllGlobals();
    vi.useRealTimers();
    try { localStorage.clear(); } catch {}
  });

  it('puts sentences in order and settles the reply when the turn completes', () => {
    const { result, unmount } = setup();
    const reply = result.current.messages.find((m) => m.role === 'assistant');
    expect(reply?.content).toBe('おはよう。元気？');
    expect(reply?.translation).toBe('早上好。还好吗？');
    expect(reply?.streaming).toBe(false);
    expect(result.current.messages.find((m) => m.role === 'user')?.turnId).toBe('t1');
    unmount();
  });

  it('gives saved ids to the lines of the turn and cuts from a saved id', () => {
    const { result, unmount } = setup();
    act(() => result.current.hydrateMessageIds?.([
      { id: 11, role: 'user', turn_id: 't1', content: '早上好' },
      { id: 12, role: 'assistant', turn_id: 't1', content: 'おはよう。元気？', translation: '早上好。还好吗？' },
    ]));
    expect(result.current.messages.map((m) => [m.role, m.dbId])).toEqual([['user', 11], ['assistant', 12]]);

    act(() => result.current.applyTruncate?.(12));
    expect(result.current.messages.map((m) => m.dbId)).toEqual([11]);
    unmount();
  });

  it('lets saved history lead the transcript when reconciling', () => {
    const { result, unmount } = setup();
    act(() => result.current.hydrateMessageIds?.([
      { id: 5, role: 'user', turn_id: 't0', content: '昨天的话' },
      { id: 6, role: 'assistant', turn_id: 't0', content: '[EMO:sad] そうだったね。' },
      { id: 11, role: 'user', turn_id: 't1', content: '早上好' },
      { id: 12, role: 'assistant', turn_id: 't1', content: 'おはよう。元気？' },
    ], true));
    expect(result.current.messages.map((m) => m.dbId)).toEqual([5, 6, 11, 12]);
    expect(result.current.messages[1].content).toBe('そうだったね。');
    unmount();
  });

  it('says the question was cut off when the link drops before any reply', () => {
    const hook = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'c', worldline: 'steins_gate' }));
    act(() => { hook.result.current.sendChat('在吗'); });
    act(() => socket.emit({ type: 'turn.accepted', task_id: 't9', queued: false, conversation_id: 'c', worldline: 'steins_gate' }));
    act(() => socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't9', generation: 1 }));
    act(() => { vi.advanceTimersByTime(31_000); });
    const notices = hook.result.current.messages.filter((m) => m.systemError);
    expect(notices.map((m) => m.content)).toEqual(['这一问中断了，没有收到回复。请再发一次。']);
    expect(hook.result.current.messages.some((m) => m.streaming)).toBe(false);
    hook.unmount();
  });
});
