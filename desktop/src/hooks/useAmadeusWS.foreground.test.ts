import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import contract from '../../../contracts/protocol.v1.json';
import { SEND_REJECTION_CODES } from './amadeusWS/session';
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
  emit(frame: object) { this.onmessage?.({ data: JSON.stringify(frame) }); }
  sent(type: string) { return this.frames.filter((f) => f.type === type); }
}
const latest = () => Socket.all.at(-1)!;
const SG = 'steins_gate';
const base: UseAmadeusWSParams = {
  conversationId: 'A', worldline: SG, sessionId: 'foreground-unit',
  systemPrompt: '', enableTts: false, sovitsUrl: '',
  model: 'deepseek-v4-flash', providerId: 'deepseek', reasoningEffort: null,
};
const ready = (conversationId: string | null = 'A') => (conversationId
  ? { type: 'session.ready', conversation_mode: 'history', conversation_id: conversationId, worldline: SG }
  : { type: 'session.ready', conversation_mode: 'draft', conversation_id: null, worldline: SG });
const accepted = (taskId: string, conversationId: string, queued = false) => (
  { type: 'turn.accepted', task_id: taskId, queued, conversation_id: conversationId, worldline: SG });
const started = (turnId: string, conversationId: string, generation = 1) => (
  { type: 'turn.started', turn_id: turnId, conversation_id: conversationId, generation });
const ending = (type: string, turnId: string, conversationId: string, generation = 1) => (
  { type, turn_id: turnId, conversation_id: conversationId, generation });

function connected(overrides: Partial<UseAmadeusWSParams> = {}, conversationId: string | null = 'A') {
  const h = renderHook((p: UseAmadeusWSParams) => useAmadeusWS(p), {
    initialProps: { ...base, conversationId, ...overrides },
  });
  act(() => {
    latest().open();
    latest().emit(ready(conversationId));
  });
  return h;
}

function expectNoWatchdog(h: ReturnType<typeof connected>, socket: Socket) {
  act(() => { vi.advanceTimersByTime(61_000); });
  expect(socket.readyState).toBe(1);
  expect(h.result.current.status).not.toBe('ERROR');
}

beforeEach(() => {
  vi.useFakeTimers(); Socket.all = [];
  vi.stubGlobal('WebSocket', Socket);
  vi.spyOn(console, 'log').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); localStorage.clear(); });

describe('send settlement', () => {
  it('lists exactly the contract send rejection codes', () => {
    const codes = (contract as { definitions: { chat_send_rejection_code: { enum: string[] } } })
      .definitions.chat_send_rejection_code.enum;
    expect([...SEND_REJECTION_CODES].sort()).toEqual([...codes].sort());
  });

  it('B5: a send names the confirmed conversation and a draft send names none', () => {
    const history = connected();
    act(() => { history.result.current.sendChat('A への質問'); });
    expect(latest().sent('chat.send')).toEqual([{ type: 'chat.send', content: 'A への質問', conversation_id: 'A', send_id: expect.any(String) }]);
    history.unmount();
    const draft = connected({}, null);
    act(() => { draft.result.current.sendChat('草稿の質問'); });
    expect(latest().sent('chat.send')).toEqual([{ type: 'chat.send', content: '草稿の質問' }]);
    draft.unmount();
  });

  it('reconciles a replaced reply after reconnecting in place without history_saved', () => {
    const onBackgroundHistorySaved = vi.fn();
    const h = connected({ onBackgroundHistorySaved });
    const user = { id: 1, role: 'user', content: '質問' };
    act(() => h.result.current.hydrateMessageIds([user, { id: 2, role: 'assistant', content: '旧答' }], true));
    expect(h.result.current.messages.at(-1)?.dbId).toBe(2);
    onBackgroundHistorySaved.mockImplementation(() => {
      h.result.current.hydrateMessageIds([user, { id: 3, role: 'assistant', content: '新答' }], true);
    });
    act(() => { latest().close(); latest().onclose?.({ code: 1006 }); });
    act(() => { vi.advanceTimersByTime(1000); });
    act(() => { latest().open(); latest().emit(ready('A')); });
    expect(onBackgroundHistorySaved).toHaveBeenCalledWith('A');
    expect(h.result.current.messages.map(row => row.dbId)).toEqual([1, 3]);
    h.unmount();
  });

  it('B4/B5: a mismatch reconnects toward the screen target and the next send goes out there', () => {
    const h = connected();
    const first = latest();
    const onRejected = vi.fn();
    act(() => { h.result.current.sendChat('どこへ？', undefined, onRejected); });
    act(() => first.emit({ type: 'error', code: 'send_conversation_mismatch', recoverable: true, message: 'moved' }));
    expect(onRejected).toHaveBeenCalledOnce();
    expect(h.result.current.status).not.toBe('ERROR');
    expect(h.result.current.canSendChat('次')).toBe(false);
    act(() => { vi.advanceTimersByTime(0); });
    const second = latest();
    expect(second).not.toBe(first);
    act(() => second.open());
    expect(second.sent('auth')[0]).toMatchObject({ conversation_id: 'A', conversation_mode: 'history', worldline: SG });
    act(() => second.emit(ready('A')));
    act(() => { h.result.current.sendChat('A に戻った'); });
    expect(second.sent('chat.send')).toEqual([{ type: 'chat.send', content: 'A に戻った', conversation_id: 'A', send_id: expect.any(String) }]);
    h.unmount();
  });

  it('P1-3: a stop refused for a stale target realigns before anything else is sent', () => {
    const h = connected();
    const first = latest();
    act(() => { h.result.current.cancelTurn(); });
    expect(first.sent('turn.cancel')).toHaveLength(1);
    act(() => first.emit({ type: 'error', code: 'turn_scope_mismatch', recoverable: true, message: 'moved' }));
    expect(h.result.current.status).not.toBe('ERROR');
    expect(h.result.current.canSendChat('次')).toBe(false);
    act(() => { vi.advanceTimersByTime(0); });
    const second = latest();
    expect(second).not.toBe(first);
    act(() => second.open());
    expect(second.sent('auth')[0]).toMatchObject({ conversation_id: 'A', conversation_mode: 'history', worldline: SG });
    act(() => second.emit(ready('A')));
    expect(h.result.current.canSendChat('次')).toBe(true);
    h.unmount();
  });

  it('P1-5: a running turn whose only ending is turn.history_saved leaves the busy state', () => {
    const onTurnHistorySaved = vi.fn();
    const h = connected({ onTurnHistorySaved });
    const socket = latest();
    act(() => { h.result.current.sendChat('止まる', vi.fn(), vi.fn()); });
    act(() => socket.emit(accepted('m1', 'A')));
    act(() => socket.emit(started('m1', 'A')));
    expect(h.result.current.isTurnActive).toBe(true);
    act(() => socket.emit(ending('turn.history_saved', 'm1', 'A')));
    expect(h.result.current.isTurnActive).toBe(false);
    expect(h.result.current.isThinking).toBe(false);
    expect(h.result.current.messages.filter((m) => m.role === 'assistant' && m.streaming)).toEqual([]);
    expect(onTurnHistorySaved).toHaveBeenCalledWith('A');
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('P1-6: a queued send that fails before it starts hands its original text back', () => {
    const onUnsent = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('一つ目'); });
    act(() => socket.emit(accepted('m1', 'A')));
    act(() => socket.emit(started('m1', 'A')));
    act(() => { h.result.current.sendChat('並んだ原文'); });
    act(() => socket.emit(accepted('m2', 'A', true)));
    act(() => socket.emit({ type: 'conversation.turn_state', worldline: SG, conversation_id: 'A', running: true, queued: ['m2'] }));
    act(() => socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'Server error' }));
    act(() => socket.emit({ ...ending('turn.cancelled', 'm2', 'A'), reason: 'failed' }));
    act(() => socket.emit({ type: 'conversation.turn_state', worldline: SG, conversation_id: 'A', running: false, queued: [] }));
    expect(onUnsent).toHaveBeenCalledExactlyOnceWith({ worldline: SG, conversationId: 'A', content: '並んだ原文' });
    h.unmount();
  });

  it('[613] P1-4: a queued send that fails after turn.started, before its row is stored, hands its text back', () => {
    const onUnsent = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('一つ目'); });
    act(() => socket.emit(accepted('m1', 'A')));
    act(() => socket.emit(started('m1', 'A')));
    act(() => { h.result.current.sendChat('始まってから落ちた原文'); });
    act(() => socket.emit(accepted('m2', 'A', true)));
    act(() => socket.emit(ending('turn.completed', 'm1', 'A')));
    act(() => socket.emit(started('m2', 'A')));
    act(() => socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'Server error' }));
    act(() => socket.emit({ ...ending('turn.cancelled', 'm2', 'A'), reason: 'failed' }));
    expect(onUnsent).toHaveBeenCalledExactlyOnceWith({ worldline: SG, conversationId: 'A', content: '始まってから落ちた原文' });
    expect(h.result.current.isTurnActive).toBe(false);
    h.unmount();
  });

  it('P1-6: a failed send of another conversation is handed back for that conversation', () => {
    const onUnsent = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('A で待つ'); });
    act(() => socket.emit(accepted('m1', 'A', true)));
    act(() => { h.result.current.switchConversation('C', []); });
    const request = socket.sent('conversation.switch').at(-1)!;
    act(() => socket.emit({ type: 'conversation.switched', request_id: request.request_id, conversation_id: 'C', worldline: SG, conversation_mode: 'history', generation: 2 }));
    act(() => socket.emit({ ...ending('turn.cancelled', 'm1', 'A'), reason: 'failed' }));
    expect(onUnsent).toHaveBeenCalledExactlyOnceWith({ worldline: SG, conversationId: 'A', content: 'A で待つ' });
    h.unmount();
  });

  it.each(['withdrawn', 'erased', 'stopped'])('P1-6: a send ended as %s is not handed back', (reason) => {
    const onUnsent = vi.fn();
    const onRejected = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('消した文', undefined, onRejected); });
    act(() => socket.emit(accepted('m1', 'A', true)));
    act(() => socket.emit({ ...ending('turn.cancelled', 'm1', 'A'), reason }));
    expect(onUnsent).not.toHaveBeenCalled();
    expect(onRejected).not.toHaveBeenCalled();
    h.unmount();
  });

  it('P1-6: a failed edit resend restores through its own callback', () => {
    const onUnsent = vi.fn();
    const onRejected = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('直した文', undefined, onRejected); });
    act(() => socket.emit(accepted('m1', 'A', true)));
    act(() => socket.emit({ ...ending('turn.cancelled', 'm1', 'A'), reason: 'failed' }));
    expect(onRejected).toHaveBeenCalledOnce();
    expect(onUnsent).not.toHaveBeenCalled();
    h.unmount();
  });

  it('A12: a config reply error before the acceptance neither settles nor rejects the send', () => {
    const h = connected();
    const socket = latest();
    const onAccepted = vi.fn();
    const onRejected = vi.fn();
    act(() => { h.result.current.sendChat('人格変更後', onAccepted, onRejected); });
    act(() => socket.emit({ type: 'error', code: 'turn_interrupted', recoverable: true, message: '人设更新中断' }));
    expect(onRejected).not.toHaveBeenCalled();
    expect(h.result.current.canSendChat('二通目')).toBe(false);
    act(() => socket.emit(accepted('m', 'A')));
    expect(onAccepted).toHaveBeenCalledOnce();
    expect(h.result.current.messages.filter((m) => m.role === 'user')).toHaveLength(1);
    h.unmount();
  });

  it('A12: sends pair with their settlements in order across a turn error', () => {
    const h = connected();
    const socket = latest();
    const first = { ok: vi.fn(), no: vi.fn() };
    const second = { ok: vi.fn(), no: vi.fn() };
    act(() => { h.result.current.sendChat('一つ目', first.ok, first.no); });
    act(() => socket.emit(accepted('m1', 'A')));
    act(() => socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'prepare failed' }));
    act(() => socket.emit(ending('turn.cancelled', 'm1', 'A')));
    act(() => { h.result.current.sendChat('二つ目', second.ok, second.no); });
    act(() => socket.emit(accepted('m2', 'A')));
    expect([first.ok.mock.calls.length, first.no.mock.calls.length]).toEqual([1, 0]);
    expect([second.ok.mock.calls.length, second.no.mock.calls.length]).toEqual([1, 0]);
    h.unmount();
  });
});

describe('task endings', () => {
  it.each(['failure_first', 'started_first'])(
    'A4/A5: a failed switch leaves the turn in front and its completion frees the input (%s)', (order) => {
      const h = connected();
      const socket = latest();
      act(() => { h.result.current.sendChat('B の質問'); });
      act(() => socket.emit(accepted('b', 'A')));
      if (order === 'started_first') act(() => socket.emit(started('b', 'A')));
      act(() => { h.result.current.switchConversation('C', []); });
      const request = socket.sent('conversation.switch').at(-1)!;
      act(() => socket.emit({ type: 'conversation.switch_error', request_id: request.request_id, code: 'switch_failed' }));
      if (order === 'failure_first') act(() => socket.emit(started('b', 'A')));
      act(() => socket.emit(ending('turn.completed', 'b', 'A')));
      expect(h.result.current.messages.filter((m) => m.role === 'user')).toHaveLength(1);
      expect(h.result.current.canSendChat('次の質問')).toBe(true);
      act(() => { h.result.current.sendChat('次の質問'); });
      expect(socket.sent('chat.send').at(-1)).toEqual({ type: 'chat.send', content: '次の質問', conversation_id: 'A', send_id: expect.any(String) });
      act(() => socket.emit(accepted('n', 'A')));
      act(() => socket.emit(ending('turn.completed', 'n', 'A')));
      expectNoWatchdog(h, socket);
      h.unmount();
    });

  it('A6/A14: the completion ends the task whose start frame was lost while a switch was pending', () => {
    const pending: PendingConversationTarget = {
      conversationId: 'C', worldline: SG, requestEpoch: 1, history: [], providerId: 'deepseek', model: 'deepseek-v4-flash',
    };
    const h = connected();
    const socket = latest();
    act(() => { h.result.current.sendChat('B の質問'); });
    act(() => socket.emit(accepted('b', 'A')));
    h.rerender({ ...base, pendingConversation: pending });
    act(() => { h.result.current.switchConversation('C', [], 1); });
    act(() => socket.emit(started('b', 'A')));
    const request = socket.sent('conversation.switch').at(-1)!;
    h.rerender({ ...base });
    act(() => socket.emit({ type: 'conversation.switch_error', request_id: request.request_id, code: 'conversation_not_found' }));
    act(() => socket.emit(ending('turn.completed', 'b', 'A')));
    expect(h.result.current.isTurnActive).toBe(false);
    expect(h.result.current.messages.some((m) => m.streaming)).toBe(false);
    expect(h.result.current.canSendChat('もう一度')).toBe(true);
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('A14 variant: after a confirmed switch the old turn ends in the background and the new one can send', () => {
    const onBackgroundHistorySaved = vi.fn();
    const h = connected({ onBackgroundHistorySaved });
    const socket = latest();
    act(() => { h.result.current.sendChat('B の質問'); });
    act(() => socket.emit(accepted('b', 'A')));
    act(() => { h.result.current.switchConversation('C', []); });
    const request = socket.sent('conversation.switch').at(-1)!;
    act(() => socket.emit({ type: 'conversation.switched', request_id: request.request_id, conversation_id: 'C', worldline: SG }));
    act(() => socket.emit(ending('turn.history_saved', 'b', 'A')));
    expect(onBackgroundHistorySaved).toHaveBeenCalledWith('A');
    expect(h.result.current.canSendChat('C で')).toBe(true);
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('A10: a turn cancelled before it started marks the line unsent and frees the input', () => {
    const h = connected();
    const socket = latest();
    act(() => { h.result.current.sendChat('B の質問'); });
    act(() => socket.emit(accepted('b', 'A')));
    act(() => socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'prepare failed' }));
    act(() => socket.emit(ending('turn.cancelled', 'b', 'A')));
    expect(h.result.current.messages.some((m) => m.streaming)).toBe(false);
    expect(h.result.current.canSendChat('もう一度')).toBe(true);
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('A13: a draft send queued behind another turn starts no watchdog and opens its conversation', () => {
    const onTurnStarted = vi.fn();
    const h = connected({ onTurnStarted }, null);
    const socket = latest();
    act(() => { h.result.current.sendChat('X の一通目'); });
    act(() => socket.emit(accepted('x', 'X', true)));
    expect(onTurnStarted).toHaveBeenCalledWith('X');
    expectNoWatchdog(h, socket);
    act(() => socket.emit(started('x', 'X')));
    act(() => socket.emit(ending('turn.completed', 'x', 'X')));
    expect(h.result.current.isTurnActive).toBe(false);
    h.unmount();
  });
});

describe('switches', () => {
  it('A7: a failed runtime read after conversation.switched realigns instead of waiting forever', () => {
    const h = renderHook((p: UseAmadeusWSParams) => useAmadeusWS(p), { initialProps: base });
    const first = latest();
    act(() => {
      first.open();
      first.emit({ ...ready('A'), provider_id: 'deepseek', model: 'deepseek-v4-flash', reasoning_effort: null });
    });
    act(() => { h.result.current.switchConversation('C', []); });
    const request = first.sent('conversation.switch').at(-1)!;
    act(() => first.emit({ type: 'conversation.switched', request_id: request.request_id, conversation_id: 'C', worldline: SG }));
    const read = first.sent('session.set_runtime').at(-1)!;
    act(() => first.emit({ type: 'session.runtime_error', request_id: read.request_id, code: 'conversation_not_found' }));
    act(() => { vi.advanceTimersByTime(0); });
    const second = latest();
    expect(second).not.toBe(first);
    act(() => second.open());
    act(() => second.emit(ready(null)));
    expect(h.result.current.canSendChat('草稿で')).toBe(true);
    h.unmount();
  });

  it('B9: no send while a worldline switch is pending; after it fails the source conversation is named', () => {
    const h = connected();
    const socket = latest();
    act(() => { h.result.current.switchWorldline('beta'); });
    expect(h.result.current.canSendChat('β への首句')).toBe(false);
    const request = socket.sent('worldline.switch').at(-1)!;
    act(() => socket.emit({ type: 'worldline.switch_error', request_id: request.request_id, code: 'worldline_switch_failed' }));
    act(() => { h.result.current.sendChat('A に残る'); });
    expect(socket.sent('chat.send')).toEqual([{ type: 'chat.send', content: 'A に残る', conversation_id: 'A', send_id: expect.any(String) }]);
    h.unmount();
  });

  it('B9/B6: a failed switch from a draft re-authenticates before the next send', () => {
    const h = connected({}, null);
    const first = latest();
    act(() => { h.result.current.switchWorldline('beta'); });
    const request = first.sent('worldline.switch').at(-1)!;
    act(() => first.emit({ type: 'worldline.switch_error', request_id: request.request_id, code: 'worldline_switch_failed' }));
    act(() => { vi.advanceTimersByTime(0); });
    const second = latest();
    expect(second).not.toBe(first);
    expect(first.sent('chat.send')).toEqual([]);
    act(() => second.open());
    act(() => second.emit(ready(null)));
    act(() => { h.result.current.sendChat('草稿の首句'); });
    expect(second.sent('chat.send')).toEqual([{ type: 'chat.send', content: '草稿の首句' }]);
    h.unmount();
  });

  it.each(['worldline', 'conversation'])('P2-1: after a failed %s switch from a draft nothing is sent before the new ready', (kind) => {
    const h = connected({}, null);
    const first = latest();
    if (kind === 'worldline') act(() => { h.result.current.switchWorldline('beta'); });
    else act(() => { h.result.current.switchConversation('C', []); });
    const request = first.sent(`${kind}.switch`).at(-1)!;
    act(() => first.emit({ type: `${kind}.switch_error`, request_id: request.request_id, code: 'switch_failed' }));
    expect(h.result.current.canSendChat('隙間の一句')).toBe(false);
    act(() => { h.result.current.sendChat('隙間の一句'); });
    expect(first.sent('chat.send')).toEqual([]);
    act(() => { vi.advanceTimersByTime(0); });
    const second = latest();
    expect(second).not.toBe(first);
    act(() => second.open());
    act(() => second.emit(ready(null)));
    expect(h.result.current.canSendChat('隙間の一句')).toBe(true);
    h.unmount();
  });

  it('B9: no send while a conversation switch or the auth is pending', () => {
    const h = renderHook((p: UseAmadeusWSParams) => useAmadeusWS(p), { initialProps: base });
    act(() => latest().open());
    expect(h.result.current.canSendChat('認証前')).toBe(false);
    act(() => latest().emit(ready('A')));
    act(() => { h.result.current.switchConversation('C', []); });
    expect(h.result.current.canSendChat('切換中')).toBe(false);
    h.unmount();
  });
});

describe('pre-start turn cancel', () => {
  it('restores draft without error banner or phantom bubbles on pre-accept cancel', () => {
    const onUnsent = vi.fn();
    const onRejected = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('送信直後に止める', undefined, onRejected); });
    act(() => { h.result.current.cancelTurn(); });
    act(() => socket.emit(accepted('t-pre', 'A')));
    act(() => socket.emit({ ...ending('turn.cancelled', 't-pre', 'A'), reason: 'stopped' }));
    act(() => socket.emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' }));
    expect(onRejected).toHaveBeenCalledOnce();
    expect(onUnsent).not.toHaveBeenCalled();
    expect(h.result.current.messages).toEqual([]);
    expect(h.result.current.isThinking).toBe(false);
    expect(h.result.current.isTurnActive).toBe(false);
    expect(h.result.current.canSendChat('次')).toBe(true);
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('restores draft without error banner or phantom bubbles on post-accept pre-start cancel', () => {
    const onUnsent = vi.fn();
    const onRejected = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('受付後に止める', undefined, onRejected); });
    act(() => socket.emit(accepted('t-mid', 'A')));
    act(() => { h.result.current.cancelTurn(); });
    act(() => socket.emit({ ...ending('turn.cancelled', 't-mid', 'A'), reason: 'stopped' }));
    act(() => socket.emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' }));
    expect(onRejected).toHaveBeenCalledOnce();
    expect(onUnsent).not.toHaveBeenCalled();
    expect(h.result.current.messages).toEqual([]);
    expect(h.result.current.isThinking).toBe(false);
    expect(h.result.current.isTurnActive).toBe(false);
    expect(h.result.current.canSendChat('次')).toBe(true);
    expectNoWatchdog(h, socket);
    h.unmount();
  });

  it('falls back to onUnsent on pre-start cancel when sendChat has no onRejected callback', () => {
    const onUnsent = vi.fn();
    const h = connected({ onUnsent });
    const socket = latest();
    act(() => { h.result.current.sendChat('onUnsent で戻す'); });
    act(() => socket.emit(accepted('t-unsent', 'A')));
    act(() => { h.result.current.cancelTurn(); });
    act(() => socket.emit({ ...ending('turn.cancelled', 't-unsent', 'A'), reason: 'stopped' }));
    expect(onUnsent).toHaveBeenCalledExactlyOnceWith({ worldline: SG, conversationId: 'A', content: 'onUnsent で戻す' });
    expect(h.result.current.messages).toEqual([]);
    h.unmount();
  });

  it('keeps spoken partial content and does not restore draft on post-start cancel', () => {
    const onUnsent = vi.fn();
    const onRejected = vi.fn();
    const onTurnHistorySaved = vi.fn();
    const h = connected({ onUnsent, onTurnHistorySaved });
    const socket = latest();
    act(() => { h.result.current.sendChat('話し始めてから止める', undefined, onRejected); });
    act(() => socket.emit(accepted('t-post', 'A')));
    act(() => socket.emit(started('t-post', 'A')));
    act(() => socket.emit({
      type: 'segment.ready', conversation_id: 'A', turn_id: 't-post', generation: 1,
      segment_id: 0, ja: '途中まで話した。', zh: '说到一半。', emotion: 'neutral',
    }));
    act(() => { h.result.current.cancelTurn(); });
    act(() => socket.emit(ending('turn.history_saved', 't-post', 'A')));
    expect(onRejected).not.toHaveBeenCalled();
    expect(onUnsent).not.toHaveBeenCalled();
    expect(onTurnHistorySaved).toHaveBeenCalledWith('A');
    expect(h.result.current.messages.map((m) => ({ role: m.role, content: m.content, streaming: m.streaming }))).toEqual([
      { role: 'user', content: '話し始めてから止める', streaming: undefined },
      { role: 'assistant', content: '途中まで話した。', streaming: false },
    ]);
    h.unmount();
  });
});

