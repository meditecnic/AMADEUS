import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { SpeechSource } from './amadeusWS/speechCoordinator';
import type { Message } from './amadeusWS/types';
import { useAmadeusWS, type UseAmadeusWSParams } from './useAmadeusWS';

class Socket {
  static OPEN = 1;
  static last: Socket;
  readyState = 1;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor() { Socket.last = this; }
  send(raw: string) { this.sent.push(JSON.parse(raw)); }
  close() { this.readyState = 3; }
}

const LINES = [
  { ja: '一つ目。', zh: '第一句。' }, { ja: '二つ目。', zh: '第二句。' }, { ja: '三つ目。', zh: '第三句。' },
];
const text = (count: number) => ({
  ja: LINES.slice(0, count).map((line) => line.ja).join(''), zh: LINES.slice(0, count).map((line) => line.zh).join(''),
});
const turn = { conversation_id: 'A', turn_id: 't', generation: 1 };

beforeEach(() => { vi.stubGlobal('WebSocket', Socket); });
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

/** She answers in A, by default aloud. The frames are the server's; `begins` and `ends` are the loudspeaker's. */
function talk(voice = true) {
  const clips: SpeechSource[] = [];
  let stored = false;
  const question: Message = { id: 'history_1', dbId: 1, role: 'user', content: '说三句', turnId: 't' };
  const history = (): Message[] => (stored ? [question, {
    id: 'history_2', dbId: 2, role: 'assistant', turnId: 't', content: text(3).ja, translation: text(3).zh,
  }] : [question]);
  const base: UseAmadeusWSParams = {
    conversationId: 'A', worldline: 'steins_gate', sessionId: 'leaving', systemPrompt: '', enableTts: voice, sovitsUrl: '',
    model: 'deepseek-v4-flash', providerId: 'deepseek', reasoningEffort: null,
    onAudioChunk: (id, _data, source) => { clips[id] = source!; },
    onBackgroundHistorySaved: () => hook.result.current.hydrateMessageIds(history().map((row) => ({
      id: row.dbId, turn_id: row.turnId, role: row.role, content: row.content, translation: row.translation,
    })), true),
  };
  const hook = renderHook((params: UseAmadeusWSParams) => useAmadeusWS(params), { initialProps: base });
  const emit = (frame: object) => act(() => Socket.last.onmessage?.({ data: JSON.stringify(frame) }));
  const answered = (type: string, more: object) => emit({
    type, request_id: Socket.last.sent.at(-1)!.request_id, worldline: 'steins_gate', reasoning_effort: null, ...more,
  });
  const open = (id: string, rows: Message[]) => {
    act(() => { hook.result.current.switchConversation(id, rows); });
    answered('conversation.switched', { conversation_id: id, generation: 2 });
    hook.rerender({ ...base, conversationId: id });
  };
  act(() => Socket.last.onopen?.());
  emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'A', worldline: 'steins_gate', generation: 1 });
  act(() => { hook.result.current.sendChat('说三句'); });
  emit({ type: 'turn.accepted', task_id: 't', queued: false, conversation_id: 'A', worldline: 'steins_gate' });
  emit({ type: 'turn.started', ...turn });
  return {
    writes: (id: number) => {
      emit({ type: 'segment.ready', ...turn, segment_id: id, ja: LINES[id].ja, emotion: 'neutral' });
      emit({ type: 'segment.translated', ...turn, segment_id: id, zh: LINES[id].zh });
      if (voice) emit({ type: 'segment.audio', ...turn, segment_id: id, ja: LINES[id].ja, emotion: 'neutral', data: 'AQ==' });
    },
    begins: (id: number) => act(() => clips[id].onStarted?.()),
    ends: (id: number) => act(() => clips[id].onEnded?.()),
    stores: () => { stored = true; emit({ type: 'turn.history_saved', ...turn }); },
    leave: {
      'New': () => {
        act(() => { hook.result.current.openBlankPage(); });
        answered('worldline.switched', {
          conversation_mode: 'draft', conversation_id: null, generation: 2, provider_id: 'deepseek', model: 'deepseek-v4-flash',
        });
        hook.rerender({ ...base, conversationId: null });
      },
      'the list': () => open('B', [{ id: 'history_9', dbId: 9, role: 'assistant', content: '別の話。' }]),
    },
    back: () => open('A', history()),
    /** Her replies on screen, in both languages. */
    shown: () => hook.result.current.messages.filter((message) => message.role === 'assistant')
      .map((message) => ({ ja: message.content, zh: message.translation })),
    asked: () => hook.result.current.messages.filter((message) => message.role === 'user').map((message) => message.content),
    clips: () => clips.length,
  };
}
type Talk = ReturnType<typeof talk>;

const left: Record<string, (her: Talk, leave: () => void) => void> = {
  'before her first word': (her, leave) => { leave(); her.writes(0); her.begins(0); },
  'as her first sentence begins': (her, leave) => { her.writes(0); her.begins(0); leave(); },
  'between her first sentence and the second': (her, leave) => { her.writes(0); her.begins(0); her.ends(0); leave(); },
};
const cases = Object.keys(left).flatMap((when) => (['New', 'the list'] as const).map((way) => [when, way] as const));

it.each(cases)('left %s, by %s: back on screen is what she has said, once, and no more until she says it', (when, way) => {
  const her = talk();
  left[when](her, her.leave[way]);
  expect(her.shown().map((reply) => reply.ja)).toEqual(way === 'New' ? [] : ['別の話。']);
  her.back();
  expect(her.shown()).toEqual([text(1)]);
  her.leave[way]();
  her.ends(0);
  her.writes(1);
  her.begins(1);
  her.back();
  expect(her.shown()).toEqual([text(2)]);

  // It goes on in front of you.
  her.writes(2);
  her.stores();
  expect(her.shown()).toEqual([text(2)]);
  her.ends(1);
  her.begins(2);
  expect(her.shown()).toEqual([text(3)]);
  her.ends(2);
  expect(her.shown()).toEqual([text(3)]);
  expect(her.asked()).toEqual(['说三句']);
  expect(her.clips()).toBe(3);
});

it.each(cases)('left %s, by %s: the reply is stored before she has said it, and is not read ahead of her', (when, way) => {
  const her = talk();
  left[when](her, her.leave[way]);
  her.writes(1);
  her.writes(2);
  her.stores();
  her.back();
  expect(her.shown()).toEqual([text(1)]);
  her.ends(0);
  her.begins(1);
  expect(her.shown()).toEqual([text(2)]);
  her.leave[way]();
  her.ends(1);
  her.begins(2);
  her.ends(2);
  her.back();
  expect(her.shown()).toEqual([text(3)]);
  expect(her.asked()).toEqual(['说三句']);
  expect(her.clips()).toBe(3);
});

it('left with her voice off: back on screen is all she has written so far, and the rest as it comes', () => {
  const her = talk(false);
  her.writes(0);
  her.leave.New();
  her.writes(1);
  her.back();
  expect(her.shown()).toEqual([text(2)]);
  her.writes(2);
  her.stores();
  expect(her.shown()).toEqual([text(3)]);
  expect(her.asked()).toEqual(['说三句']);
});
