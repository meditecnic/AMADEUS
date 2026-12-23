import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useAmadeusWS, type PendingConversationTarget, type UseAmadeusWSParams } from './useAmadeusWS';

class Socket {
  static OPEN = 1;
  static all: Socket[] = [];
  readyState = 0;
  frames: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  constructor(public url: string) { Socket.all.push(this); }
  send(s: string) { this.frames.push(JSON.parse(s)); }
  close() { this.readyState = 3; }
  open() { this.readyState = 1; this.onopen?.(); }
  drop() { this.readyState = 3; this.onclose?.({ code: 1006 }); }
  emit(frame: object) { this.onmessage?.({ data: JSON.stringify(frame) }); }
}
const latest = () => Socket.all.at(-1)!;
const source = [{ id: 'old-message', role: 'user' as const, content: 'source transcript' }];
const target = (epoch = 1): PendingConversationTarget => ({
  conversationId: 'new', worldline: 'steins_gate', requestEpoch: epoch,
  history: [{ id: 'new-message', role: 'user', content: 'target transcript' }],
  providerId: 'local', model: 'target-model',
});
const base: UseAmadeusWSParams = {
  conversationId: 'old', worldline: 'steins_gate', sessionId: 'pending-unit',
  systemPrompt: '', enableTts: false, sovitsUrl: '',
  model: 'source-model', providerId: 'deepseek', reasoningEffort: null,
};
const ready = { type: 'session.ready', conversation_mode: 'history', conversation_id: 'new', worldline: 'steins_gate' };
function setup(overrides: Partial<UseAmadeusWSParams> = {}) {
  const h = renderHook((p: UseAmadeusWSParams) => useAmadeusWS(p), { initialProps: { ...base, ...overrides } });
  act(() => {
    latest().open();
    latest().emit({ ...ready, conversation_id: 'old' });
    h.result.current.switchConversation('old', source);
    const req = latest().frames.at(-1)!;
    latest().emit({ type: 'conversation.switched', request_id: req.request_id, conversation_id: 'old' });
  });
  const stage = (pending = target()) => {
    h.rerender({ ...base, ...overrides, pendingConversation: pending });
    act(() => h.result.current.reconnect());
    act(() => latest().open());
  };
  return { ...h, stage };
}
beforeEach(() => {
  vi.useFakeTimers(); Socket.all = [];
  vi.stubGlobal('WebSocket', Socket);
  vi.spyOn(console, 'log').mockImplementation(() => {});
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); localStorage.clear(); });

describe('pending conversation auth ownership', () => {
  it.each([
    { conversation_id: 'old' }, { worldline: 'beta' }, { conversation_mode: 'draft' },
  ])('keeps source and blocks send for a mismatched ready: %j', mismatch => {
    const h = setup(); h.stage();
    act(() => { latest().emit({ ...ready, ...mismatch }); h.result.current.sendChat('blocked'); });
    expect(h.result.current.sessionState).toBe('unknown');
    expect(h.result.current.messages).toEqual(source);
    expect(latest().frames.filter(f => f.type === 'chat.send')).toEqual([]);
    act(() => latest().emit(ready));
    expect(h.result.current.messages).toEqual(target().history);
    expect(h.result.current.sessionState).toBe('ready');
    h.unmount();
  });

  it('rejects the same ID from an older request epoch and a retired socket', () => {
    const onSessionReady = vi.fn();
    const h = setup({ onSessionReady }); h.stage(target(1));
    const retired = latest().onmessage!;
    h.rerender({ ...base, onSessionReady, pendingConversation: target(2) });
    act(() => latest().emit(ready));
    expect(h.result.current.sessionState).toBe('unknown');
    expect(h.result.current.messages).toEqual(source);
    act(() => h.result.current.reconnect());
    act(() => { latest().open(); retired({ data: JSON.stringify(ready) }); });
    expect(h.result.current.sessionState).toBe('unknown');
    act(() => latest().emit(ready));
    expect(onSessionReady.mock.lastCall?.[0]).toMatchObject({ requestEpoch: 2, conversationId: 'new' });
    expect(h.result.current.messages).toEqual(target().history);
    h.unmount();
  });

  it('preserves intent through repeated automatic disconnect/connect cycles without wire fields', () => {
    const h = setup(); h.stage();
    for (const delay of [1000, 2000, 4000]) {
      act(() => latest().drop());
      act(() => vi.advanceTimersByTime(delay));
      act(() => latest().open());
      expect(latest().frames[0]).toMatchObject({
        type: 'auth', conversation_id: 'new', conversation_mode: 'history', provider_id: 'local', model: 'target-model',
      });
      expect(latest().frames[0]).not.toHaveProperty('requestEpoch');
      expect(latest().frames[0]).not.toHaveProperty('history');
      expect(h.result.current.messages).toEqual(source);
    }
    act(() => latest().emit(ready));
    expect(h.result.current.sessionState).toBe('ready');
    h.unmount();
  });

  it('drops late source turns and commits an accepted online ACK without another auth', () => {
    const onConversationSwitched = vi.fn();
    const h = setup({ onConversationSwitched });
    h.rerender({ ...base, onConversationSwitched, pendingConversation: target() });
    act(() => h.result.current.switchConversation('new', target().history, 1));
    const req = latest().frames.at(-1)!;
    act(() => {
      latest().emit({ type: 'turn.started', turn_id: 'late-source', conversation_id: 'old', generation: 3 });
    });
    expect(h.result.current.messages).toEqual(source);
    expect(h.result.current.sessionState).toBe('ready');
    act(() => latest().emit({ type: 'conversation.switched', request_id: req.request_id, conversation_id: 'new', worldline: 'steins_gate' }));
    expect(onConversationSwitched.mock.lastCall?.[0]).toMatchObject({ conversationId: 'new', requestEpoch: 1 });
    expect(h.result.current.messages).toEqual(target().history);
    expect(Socket.all).toHaveLength(1);
    expect(latest().frames.filter(f => f.type === 'auth')).toHaveLength(1);
    h.unmount();
  });

  it('allows the owner to reject ready before its newer intent has committed', () => {
    let accept = true;
    const h = setup({ onSessionReady: () => accept }); h.stage(); accept = false;
    act(() => latest().emit(ready));
    expect(h.result.current.messages).toEqual(source);
    expect(h.result.current.sessionState).toBe('unknown');
    h.unmount();
  });

  it('ignores a late switch ACK after a newer request replaced it on the same socket', () => {
    const onConversationSwitched = vi.fn();
    const h = setup({ onConversationSwitched });
    onConversationSwitched.mockClear();
    h.rerender({ ...base, onConversationSwitched, pendingConversation: target(1) });
    act(() => h.result.current.switchConversation('new', target().history, 1));
    const first = latest().frames.at(-1)!;
    const next = { ...target(2), conversationId: 'other' };
    h.rerender({ ...base, onConversationSwitched, pendingConversation: next });
    act(() => h.result.current.switchConversation('other', next.history, 2));
    const second = latest().frames.at(-1)!;
    act(() => latest().emit({ type: 'conversation.switched', request_id: first.request_id, conversation_id: 'new' }));
    expect(onConversationSwitched).not.toHaveBeenCalled();
    expect(h.result.current.messages).toEqual(source);
    act(() => latest().emit({ type: 'conversation.switched', request_id: second.request_id, conversation_id: 'other' }));
    expect(onConversationSwitched).toHaveBeenCalledWith(expect.objectContaining({ conversationId: 'other', requestEpoch: 2 }));
    expect(h.result.current.messages).toEqual(next.history);
    h.unmount();
  });

  it('reports a missing auth target with its local epoch without changing the source transcript', () => {
    const onConversationSwitchError = vi.fn();
    const h = setup({ onConversationSwitchError }); h.stage();
    act(() => latest().emit({ type: 'error', message: '请求的会话不存在或不属于当前世界线。' }));
    expect(onConversationSwitchError).toHaveBeenCalledWith({
      conversationId: 'new', requestEpoch: 1, code: 'conversation_not_found',
      message: '请求的会话不存在或不属于当前世界线。', phase: 'auth',
    });
    expect(h.result.current.messages).toEqual(source);
    expect(h.result.current.sessionState).toBe('rejected');
    h.unmount();
  });
});

it('REWORK owner gate: online ACK preserves ready and can be retried after owner rejection', () => {
  let accept = true;
  const onConversationSwitched = vi.fn(() => accept);
  const h = setup({ onConversationSwitched }); onConversationSwitched.mockClear();
  accept = false;
  h.rerender({ ...base, onConversationSwitched, pendingConversation: target() });
  act(() => h.result.current.switchConversation('new', target().history, 1));
  const socket = latest(); const req = socket.frames.at(-1)!;
  expect.soft(h.result.current.sessionState).toBe('ready');
  const ack = { type: 'conversation.switched', request_id: req.request_id, conversation_id: 'new', worldline: 'steins_gate' };
  act(() => { socket.emit(ack); h.result.current.sendChat('blocked'); });
  expect(h.result.current.messages).toEqual(source);
  expect(socket.frames.filter(f => f.type === 'chat.send')).toEqual([]);
  accept = true; act(() => socket.emit(ack));
  expect.soft(onConversationSwitched).toHaveBeenCalledTimes(2);
  expect.soft(h.result.current.messages).toEqual(target().history);
  expect.soft(Socket.all).toHaveLength(1);
  act(() => h.result.current.sendChat('accepted'));
  expect.soft(socket.frames.at(-1)).toMatchObject({ type: 'chat.send', content: 'accepted' });
  h.unmount();
});

it('REWORK epoch gate: an ACK for the same ID from an older intent cannot ask the owner', () => {
  const onConversationSwitched = vi.fn();
  const h = setup({ onConversationSwitched }); onConversationSwitched.mockClear();
  h.rerender({ ...base, onConversationSwitched, pendingConversation: target(1) });
  act(() => h.result.current.switchConversation('new', target().history, 1));
  const req = latest().frames.at(-1)!;
  h.rerender({ ...base, onConversationSwitched, pendingConversation: target(2) });
  act(() => latest().emit({ type: 'conversation.switched', request_id: req.request_id, conversation_id: 'new', worldline: 'steins_gate' }));
  expect(onConversationSwitched).not.toHaveBeenCalled();
  expect(h.result.current.messages).toEqual(source);
  h.unmount();
});

it('REWORK56 S5: sendChat reports false for blocked writes and true only for an outgoing frame', () => {
  const h = setup(); const socket = latest();
  act(() => { expect.soft(h.result.current.sendChat(' ')).toBe(false); });
  h.rerender({ ...base, pendingConversation: target() });
  act(() => {
    h.result.current.switchConversation('new', target().history, 1);
    expect.soft(h.result.current.sendChat('blocked')).toBe(false);
  });
  expect(socket.frames.filter(f => f.type === 'chat.send')).toEqual([]);
  const req = socket.frames.at(-1)!;
  act(() => socket.emit({ type: 'conversation.switched', request_id: req.request_id,
    conversation_id: 'new', worldline: 'steins_gate' }));
  act(() => { expect.soft(h.result.current.sendChat('accepted')).toBe(true); });
  expect(socket.frames.filter(f => f.type === 'chat.send')).toEqual([{ type: 'chat.send', content: 'accepted', conversation_id: 'new', send_id: expect.any(String) }]);
  socket.readyState = 3;
  act(() => { expect.soft(h.result.current.sendChat('closed')).toBe(false); });
  expect(socket.frames.filter(f => f.type === 'chat.send')).toHaveLength(1);
  h.unmount();
});

it('PR16 followup 2: canSendChat answers like sendChat in every gate and never writes anything', () => {
  const h = setup(); const socket = latest();
  const probe = (content: string) => {
    const framesBefore = socket.frames.length;
    const messagesBefore = h.result.current.messages;
    let answer: boolean | undefined;
    act(() => { answer = h.result.current.canSendChat?.(content); });
    // A gate that sends, stores a message or arms the watchdog would not be a gate.
    expect(socket.frames).toHaveLength(framesBefore);
    expect(h.result.current.messages).toBe(messagesBefore);
    return answer;
  };
  const gateOf = (content: string) => {
    const expected = probe(content);
    let sent: boolean | undefined;
    act(() => { sent = h.result.current.sendChat(content); });
    expect(sent).toBe(expected);
    return expected;
  };
  expect(gateOf(' ')).toBe(false);
  // An unconfirmed target blocks the gate until its ACK lands.
  h.rerender({ ...base, pendingConversation: target() });
  act(() => { h.result.current.switchConversation('new', target().history, 1); });
  expect(gateOf('blocked')).toBe(false);
  const req = socket.frames.at(-1)!;
  act(() => socket.emit({ type: 'conversation.switched', request_id: req.request_id,
    conversation_id: 'new', worldline: 'steins_gate' }));
  expect(probe('accepted')).toBe(true);
  expect(socket.frames.filter(f => f.type === 'chat.send')).toEqual([]);
  expect(gateOf('accepted')).toBe(true);
  expect(socket.frames.filter(f => f.type === 'chat.send')).toHaveLength(1);
  socket.readyState = 3;
  expect(gateOf('closed')).toBe(false);
  h.unmount();
});

it('PR16 followup 4: clearConversationEntryErrors drops only rejected-entry notices', () => {
  const h = setup();
  // An ordinary SYSTEM ERROR on the source session, then a rejected target auth.
  act(() => latest().emit({ type: 'error', message: '普通系统错误', recoverable: true }));
  h.stage();
  act(() => latest().emit({ type: 'error', code: 'model_unavailable', message: '目标模型不可用' }));
  const texts = () => h.result.current.messages.map(m => m.content);
  expect(texts()).toEqual(['source transcript', 'SYSTEM ERROR: 普通系统错误', 'SYSTEM ERROR: 目标模型不可用']);
  expect(h.result.current.messages.at(-1)?.conversationEntryError).toBe(true);
  act(() => h.result.current.clearConversationEntryErrors?.());
  expect(texts()).toEqual(['source transcript', 'SYSTEM ERROR: 普通系统错误']);
  expect(h.result.current.messages.some(m => m.systemError && !m.conversationEntryError)).toBe(true);
  // Nothing flagged left: the transcript identity is untouched.
  const kept = h.result.current.messages;
  act(() => h.result.current.clearConversationEntryErrors?.());
  expect(h.result.current.messages).toBe(kept);
  h.unmount();
});
