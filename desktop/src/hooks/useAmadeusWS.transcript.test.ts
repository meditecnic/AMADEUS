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

const subtitle = (id: number, turn = 't1') => ({
  type: 'segment.translated', conversation_id: 'c', turn_id: turn, generation: 1, segment_id: id, zh: ['早上好。', '还好吗？'][id],
});

function setup(subtitles = true) {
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
      segment_id: 1, ja: '元気？', emotion: 'happy',
    });
    socket.emit({
      type: 'segment.ready', conversation_id: 'c', turn_id: 't1', generation: 1,
      segment_id: 0, ja: 'おはよう。', emotion: 'happy',
    });
    socket.emit({ type: 'turn.completed', conversation_id: 'c', turn_id: 't1', generation: 1 });
    if (subtitles) for (const id of [1, 0]) socket.emit(subtitle(id));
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

  it('puts a subtitle under its own sentence, however late it is and whatever has been sent since', () => {
    const { result, socket, unmount } = setup(false);
    const reply = () => result.current.messages.find((m) => m.turnId === 't1' && m.role === 'assistant')!;
    expect(reply().streaming).toBe(false);
    expect(reply().segments?.map((s) => [s.ja, s.zh, s.subtitle])).toEqual([['おはよう。', '', 'coming'], ['元気？', '', 'coming']]);
    act(() => { result.current.sendChat('在做什么'); });
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 't2', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't2', generation: 2 });
      socket.emit(subtitle(1));
    });
    expect(reply().translation).toBe('还好吗？');
    act(() => socket.emit(subtitle(0)));
    expect(reply().translation).toBe('早上好。还好吗？');
    expect(result.current.messages.at(-1)).toMatchObject({ turnId: 't2', content: '' });
    unmount();
  });

  it('takes no subtitle for a reply that was stopped, from the press of the key on', () => {
    const { result, socket, unmount } = setup();
    act(() => { result.current.sendChat('再说一次'); });
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 't2', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't2', generation: 1 });
      socket.emit({ type: 'segment.ready', conversation_id: 'c', turn_id: 't2', generation: 1, segment_id: 0, ja: 'おはよう。', emotion: 'neutral' });
    });
    act(() => result.current.cancelTurn());
    act(() => socket.emit(subtitle(0, 't2')));
    expect(result.current.messages.at(-1)).toMatchObject({ content: 'おはよう。', translation: '' });
    unmount();
  });

  it('gets the Chinese a lost connection kept back from the saved reply', () => {
    const { result, socket, unmount } = setup(false);
    act(() => { socket.close(); socket.onclose?.(); });
    const rows = [
      { id: 11, role: 'user' as const, turn_id: 't1', content: '早上好' },
      { id: 12, role: 'assistant' as const, turn_id: 't1', content: 'おはよう。元気？', translation: '早上好。还好吗？' },
    ];
    act(() => result.current.hydrateMessageIds?.(rows, true));
    expect(result.current.messages.at(-1)).toMatchObject({ dbId: 12, translation: '早上好。还好吗？' });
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
    expect(hook.result.current.messages.map((m) => [m.role, m.content, m.ending?.reason]))
      .toEqual([['user', '在吗', undefined], ['assistant', '', 'interrupted']]);
    expect(hook.result.current.messages.some((m) => m.streaming)).toBe(false);
    hook.unmount();
  });

  it('keeps on the reply why it is not whole, and lets saved history have the last word', () => {
    const { result, socket, unmount } = setup();
    const endings = () => result.current.messages.map((m) => m.ending?.reason);
    act(() => { result.current.sendChat('讲长一点'); });
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 't2', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't2', generation: 2 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't2', generation: 2,
        segment_id: 0, ja: '長くなるわよ。', emotion: 'neutral',
      });
      socket.emit({ type: 'turn.completed', conversation_id: 'c', turn_id: 't2', generation: 2, segment_count: 1, ending: { reason: 'length' } });
    });
    expect(endings()).toEqual([undefined, undefined, undefined, 'length']);

    act(() => { result.current.sendChat('接着说'); });
    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 't3', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't3', generation: 3 });
    });
    act(() => result.current.cancelTurn());
    expect(endings().at(-1)).toBe('stopped');
    // It had all been said when the stop arrived: the server's word stands.
    act(() => socket.emit({ type: 'turn.history_saved', conversation_id: 'c', turn_id: 't3', generation: 3 }));
    expect(endings().at(-1)).toBeUndefined();

    act(() => result.current.hydrateMessageIds?.([
      { id: 21, role: 'user', turn_id: 't2', content: '讲长一点' },
      { id: 22, role: 'assistant', turn_id: 't2', content: '長くなるわよ。', ending: { reason: 'cut' } },
      { id: 23, role: 'user', turn_id: 't3', content: '接着说' },
      { id: 24, role: 'assistant', turn_id: 't3', content: 'つづきね。' },
    ], true));
    expect(result.current.messages.slice(0, 4).map((m) => [m.content, m.ending?.reason]))
      .toEqual([['讲长一点', undefined], ['長くなるわよ。', 'cut'], ['接着说', undefined], ['つづきね。', undefined]]);
    unmount();
  });

  it('says beside a reply that stays, or on the one that never came, why a second try brought none', async () => {
    const { result, socket, unmount } = setup();
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ turn_id: 'r1' }), { status: 202 })));
    const failAgain = async () => {
      await act(async () => { await result.current.regenerate?.(12); });
      act(() => socket.emit({
        type: 'turn.cancelled', conversation_id: 'c', turn_id: 'r1', generation: 1, reason: 'failed', ending: { reason: 'balance' },
      }));
    };
    await failAgain();
    expect(result.current.messages.at(-1)).toMatchObject({ systemError: true, content: expect.stringContaining('余额不足') });
    expect(result.current.messages.at(-2)).toMatchObject({ content: 'おはよう。元気？' });
    expect(result.current.messages.at(-2)?.ending).toBeUndefined();

    act(() => result.current.hydrateMessageIds?.([
      { id: 11, role: 'user', turn_id: 't1', content: '早上好' },
      { id: 12, role: 'assistant', turn_id: 't1', content: '', ending: { reason: 'timeout' } },
    ], true));
    act(() => result.current.applyTruncate?.(11));
    act(() => result.current.hydrateMessageIds?.([
      { id: 11, role: 'user', turn_id: 't1', content: '早上好' },
      { id: 12, role: 'assistant', turn_id: 't1', content: '', ending: { reason: 'timeout' } },
    ], true));
    await failAgain();
    expect(result.current.messages.at(-1)).toMatchObject({ content: '', ending: { reason: 'balance' } });
    unmount();
  });
});
