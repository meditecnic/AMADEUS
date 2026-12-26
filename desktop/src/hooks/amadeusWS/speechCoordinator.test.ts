import { withHistoryIds } from './transcript';
import { afterEach, expect, it, vi } from 'vitest';
import { SpeechCoordinator, type SpeechEvent } from './speechCoordinator';

function reply() {
  vi.useFakeTimers();
  const events: SpeechEvent[] = [];
  const stop = vi.fn();
  const show = vi.fn();
  const turn = new SpeechCoordinator({
    worldline: 'beta', identityMode: 'self', conversationId: 'a', turnId: 'rain', generation: 4,
  }, true, show, (event) => events.push(event), stop);
  [0, 1, 2].forEach((id) => turn.generate(id));
  return { turn, events, show, stop };
}
afterEach(() => { vi.useRealTimers(); });

it('does not drop a slow first synthesis or let a long sentence reveal its successors', () => {
  const { turn, show } = reply();
  vi.advanceTimersByTime(3000);
  const first = turn.audio(0)!;
  first.onStarted!();
  vi.advanceTimersByTime(30000);
  expect(show).toHaveBeenLastCalledWith(expect.objectContaining({ count: 1 }));
  expect(turn.boundary(false)).toEqual({ heard: 0, said: 0 });
  expect(turn.boundary(true)).toEqual({ heard: 1, said: 1 });
});

it('releases the transcript and cancels stalled playback once, including its late callbacks', () => {
  const { turn, stop, show, events } = reply();
  const first = turn.audio(0)!;
  turn.finish();
  vi.advanceTimersByTime(30000);
  first.onStarted!();
  expect(stop).toHaveBeenCalledOnce();
  expect(show).toHaveBeenLastCalledWith(null);
  expect(turn.audio(1)).toBeUndefined();
  expect(events.some((e) => e.kind === 'audio.started')).toBe(false);
});

it('keeps a failed sentence readable without counting it as heard', () => {
  const { turn, events } = reply();
  const first = turn.audio(0)!;
  first.onStarted!();
  turn.fail(1, 'unavailable');
  const last = turn.audio(2)!;
  first.onEnded!();
  last.onStarted!();
  expect(turn.boundary(true)).toEqual({ said: 3, heard: 1 });
  last.onEnded!();
  turn.finish();
  expect(turn.boundary(false)).toBeUndefined();
  expect(events.filter((e) => e.kind === 'audio.ended').map((e) => e.segmentId)).toEqual([0, 2]);
});

it('keeps the old end timestamp when the next turn is accepted mid-sentence', () => {
  const { turn, events } = reply();
  const first = turn.audio(0)!;
  const second = turn.audio(1)!;
  first.onStarted!();
  turn.hold();
  turn.stop('cut_in');
  first.onEnded!();
  first.onEnded!();
  second.onStarted!();
  expect(events.slice(-3).map((e) => e.kind)).toEqual(['turn.stop_requested', 'turn.interrupted', 'audio.ended']);
});

it('keeps her expression with the sentence that is on screen', () => {
  const show = vi.fn();
  const turn = new SpeechCoordinator({
    worldline: 'beta', identityMode: 'self', conversationId: 'a', turnId: 'rain', generation: 4,
  }, true, show, vi.fn(), vi.fn());
  turn.generate(0, 'intellectual');
  turn.generate(1, 'happy');
  expect(show).toHaveBeenLastCalledWith(expect.objectContaining({ emotion: 'intellectual' }));
  const first = turn.audio(0)!;
  first.onStarted!();
  first.onEnded!();
  const second = turn.audio(1)!;
  second.onStarted!();
  expect(show).toHaveBeenLastCalledWith(expect.objectContaining({ emotion: 'happy' }));
  second.onEnded!();
});

it('keeps a later complete translation when returning to the same durable row', () => {
  const message = { role: 'assistant' as const, id: 'history_104', turnId: 'rain', dbId: 104,
    content: '天気がいいわね。傘は？', translation: '天气不错。' };
  const row = { role: 'assistant', id: 104, turn_id: 'rain', content: message.content, translation: '天气不错。伞呢？' };
  expect(withHistoryIds([message], [row], true).next[0].translation).toBe(row.translation);
  expect(withHistoryIds([message], [{ ...row, turn_id: 'different' }], true).next[0].translation).toBe(message.translation);
});
