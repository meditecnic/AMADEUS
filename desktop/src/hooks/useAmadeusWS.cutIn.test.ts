import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { VoiceProgress } from './amadeusWS/types';
import { useAmadeusWS, type UseAmadeusWSParams } from './useAmadeusWS';

class Socket {
  static OPEN = 1;
  static all: Socket[] = [];
  readyState = 0;
  frames: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  constructor() { Socket.all.push(this); }
  send(s: string) { this.frames.push(JSON.parse(s)); }
  close() { this.readyState = 3; }
  open() { this.readyState = 1; this.onopen?.(); }
  emit(...frames: object[]) { act(() => frames.forEach((frame) => this.onmessage?.({ data: JSON.stringify(frame) }))); }
  sent(type: string) { return this.frames.filter((f) => f.type === type); }
  get last() { return this.frames[this.frames.length - 1]; }
}
const socket = () => Socket.all[Socket.all.length - 1];
const worldline = 'steins_gate' as const;
const base: UseAmadeusWSParams = {
  conversationId: 'A', worldline, sessionId: 'cut-in', systemPrompt: '', enableTts: false, sovitsUrl: '',
  model: 'deepseek-v4-flash', providerId: 'deepseek', reasoningEffort: null,
};
const of = (turn_id: string) => ({ conversation_id: 'A', turn_id, generation: 1 });
const accepted = (task_id: string, queued = false) => ({ type: 'turn.accepted', task_id, queued, conversation_id: 'A', worldline });
const sentence = (turn: string, id: number, ja: string) => ({
  type: 'segment.ready', ...of(turn), segment_id: id, ja, zh: `译${ja}`, emotion: 'neutral',
});
const thinking = { type: 'status', dsk: 'thinking', state: 'thinking', tts: 'idle' };

function talking(overrides: Partial<UseAmadeusWSParams> = {}) {
  const hook = renderHook((p: UseAmadeusWSParams) => useAmadeusWS(p), { initialProps: { ...base, ...overrides } });
  act(() => socket().open());
  socket().emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'A', worldline });
  const say = (text: string, onRejected?: () => void) => {
    let sent = false;
    act(() => { sent = hook.result.current.sendChat(text, undefined, onRejected); });
    expect(sent).toBe(true);
    return String(socket().last.send_id);
  };
  const first = say('今日は何しよう');
  socket().emit(accepted(first), { type: 'turn.started', ...of(first) }, sentence(first, 0, '天気がいいわね。'));
  return { hook, say, first, lines: () => hook.result.current.messages.map((m) => [m.role, m.content, m.ending?.reason]) };
}

beforeEach(() => {
  vi.useFakeTimers();
  Socket.all = [];
  vi.stubGlobal('WebSocket', Socket);
  vi.spyOn(console, 'log').mockImplementation(() => {});
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); localStorage.clear(); });

describe('a line sent into her reply', () => {
  it('says where she was, and ends her there once it is taken', () => {
    const { hook, say, first, lines } = talking();
    const second = say('やっぱり映画');
    expect(socket().last).toMatchObject({ content: 'やっぱり映画', cut: { turn_id: first, said: 1 } });

    // What she says before the line is taken was not said: it does not appear, not even late.
    socket().emit(sentence(first, 1, '散歩でもどう？'));
    socket().emit(accepted(second), thinking, sentence(first, 1, '散歩でもどう？'));
    socket().emit({ type: 'turn.history_saved', ...of(first), ending: { reason: 'cut_in' } }, { type: 'turn.started', ...of(second) });
    expect(lines()).toEqual([
      ['user', '今日は何しよう', undefined], ['assistant', '天気がいいわね。', 'cut_in'],
      ['user', 'やっぱり映画', undefined], ['assistant', '', undefined],
    ]);
    expect(hook.result.current.isTurnActive).toBe(true);
    socket().emit(sentence(second, 0, 'いいわね。'), { type: 'turn.completed', ...of(second), segment_count: 1 });
    expect(lines().slice(-1)).toEqual([['assistant', 'いいわね。', undefined]]);
    expect(hook.result.current.isTurnActive).toBe(false);
  });

  it('leaves her talking when it is refused', () => {
    const { hook, say, first, lines } = talking();
    const back = vi.fn();
    say('やっぱり映画', back);
    socket().emit(sentence(first, 1, '散歩でもどう？'));
    socket().emit({ type: 'error', code: 'send_failed', recoverable: true, message: '没发出去' });
    expect(back).toHaveBeenCalledOnce();
    expect(lines()[1]).toEqual(['assistant', '天気がいいわね。散歩でもどう？', undefined]);
    socket().emit(sentence(first, 2, 'どう思う？'), { type: 'turn.completed', ...of(first), segment_count: 3 });
    expect(lines()[1]).toEqual(['assistant', '天気がいいわね。散歩でもどう？どう思う？', undefined]);
    expect(hook.result.current.isTurnActive).toBe(false);
  });

  it('is an ordinary line when she finished in the same instant', () => {
    const { say, first, lines } = talking();
    const second = say('やっぱり映画');
    socket().emit({ type: 'turn.completed', ...of(first), segment_count: 1 });
    socket().emit(accepted(second), { type: 'turn.started', ...of(second) }, sentence(second, 0, 'いいわね。'));
    expect(socket().sent('chat.send')).toHaveLength(2);
    expect(lines().map(([role, content]) => [role, content])).toEqual([
      ['user', '今日は何しよう'], ['assistant', '天気がいいわね。'], ['user', 'やっぱり映画'], ['assistant', 'いいわね。'],
    ]);
  });

  it('can be followed by another one before she has answered it', () => {
    const { say, first, lines } = talking();
    const second = say('やっぱり映画');
    socket().emit(accepted(second));
    const third = say('あ、でも雨か');
    expect(socket().last).toMatchObject({ cut: { turn_id: second, said: 0 } });
    socket().emit(accepted(third));
    // The one in between still starts on the server, to be stored. It does not take the screen back.
    socket().emit(
      { type: 'turn.history_saved', ...of(first), ending: { reason: 'cut_in' } },
      { type: 'turn.started', ...of(second) }, { type: 'turn.history_saved', ...of(second), ending: { reason: 'cut_in' } },
      { type: 'turn.started', ...of(third) }, sentence(third, 0, '傘は？'),
    );
    expect(lines().filter(([role]) => role === 'user').map(([, content]) => content)).toEqual(['今日は何しよう', 'やっぱり映画', 'あ、でも雨か']);
    expect(lines().slice(-1)).toEqual([['assistant', '傘は？', undefined]]);
  });

  it('is sent again after a lost connection, without the cut', () => {
    const { say } = talking();
    const second = say('やっぱり映画');
    act(() => { socket().close(); socket().onclose?.({ code: 1006 }); vi.advanceTimersByTime(1000); });
    act(() => socket().open());
    socket().emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'A', worldline });
    expect(socket().sent('chat.send')).toEqual([
      { type: 'chat.send', content: 'やっぱり映画', conversation_id: 'A', worldline, send_id: second },
    ]);
  });
});

describe('her voice', () => {
  const voiced = (progress: VoiceProgress | null) => talking({ enableTts: true, voiceOf: () => progress });

  it('counts the sentence she is ending for a line, and only whole ones for a stop', () => {
    const { hook, say, first } = voiced({ through: 0, finishing: 1, left: true });
    act(() => hook.result.current.cancelTurn());
    expect(socket().last).toEqual({ type: 'turn.cancel', cut: { turn_id: first, said: 1, heard: 0 } });
    say('やっぱり映画');
    expect(socket().last).toMatchObject({ content: 'やっぱり映画' });
  });

  it('can still be broken into after the reply is complete', () => {
    const { say, first, lines } = voiced({ through: 0, finishing: 1, left: true });
    socket().emit(sentence(first, 1, '散歩でもどう？'), { type: 'turn.completed', ...of(first), segment_count: 2 });
    const second = say('やっぱり映画');
    expect(socket().last).toMatchObject({ cut: { turn_id: first, said: 2, heard: 1 } });
    socket().emit(accepted(second));
    expect(lines()[1]).toEqual(['assistant', '天気がいいわね。散歩でもどう？', undefined]);
  });

  it('is not cut when it is through', () => {
    const { say, first } = voiced({ through: 1, finishing: 1, left: false });
    socket().emit({ type: 'turn.completed', ...of(first), segment_count: 1 });
    say('やっぱり映画');
    expect(socket().last).not.toHaveProperty('cut');
  });
});

it('takes back a line that is still on its way when she is stopped', () => {
  const { hook, say } = talking();
  say('やっぱり映画');
  act(() => hook.result.current.cancelTurn());
  expect(socket().last).toEqual({ type: 'turn.cancel' });
});
