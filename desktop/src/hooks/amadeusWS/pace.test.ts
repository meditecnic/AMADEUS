import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatServerMessage } from '../../protocol.generated';
import { beat, createPace } from './pace';

const at = { conversation_id: 'c', turn_id: 't', generation: 1 };
const started = { type: 'turn.started', ...at } as ChatServerMessage;
const said = (segment_id: number, ja: string) => ({ type: 'segment.ready', ...at, segment_id, ja, emotion: 'neutral' }) as ChatServerMessage;
const chinese = (segment_id: number) => ({ type: 'segment.translated', ...at, segment_id, zh: '译文' }) as ChatServerMessage;
const completed = { type: 'turn.completed', ...at, ending: null, sheets: [] } as unknown as ChatServerMessage;

const SHORT = 'うん。';
const LONG = '今日は朝からずっと実験の続きをしていて、気がついたら外が暗くなっていたの。';

let seen: string[];
let voice: { on: boolean; speaking: boolean; busy?: boolean };
let pace: ReturnType<typeof createPace>;

beforeEach(() => {
  vi.useFakeTimers();
  seen = [];
  voice = { on: false, speaking: false };
  pace = createPace({
    deliver: (frame) => seen.push('ja' in frame ? frame.ja as string : frame.type),
    speaking: () => voice.speaking,
    busy: () => Boolean(voice.busy),
    voiced: () => voice.on,
  });
});
afterEach(() => vi.useRealTimers());

const burst = (...sentences: string[]) => {
  pace.take(started);
  sentences.forEach((ja, index) => pace.take(said(index, ja)));
  pace.take(completed);
};

describe('how her sentences come', () => {
  it('never holds the first one back', () => {
    burst(LONG, SHORT);
    expect(seen).toEqual(['turn.started', LONG]);
  });

  it('begins only when she is through with what she was broken into', () => {
    voice = { on: true, speaking: false, busy: true };
    burst(LONG);
    vi.advanceTimersByTime(1000);
    expect(seen).toEqual(['turn.started']);
    voice.busy = false;
    vi.advanceTimersByTime(150);
    expect(seen.at(-1)).toBe(LONG);
  });

  it('leaves a long sentence longer to be read than a short one, and a trailing off longer still', () => {
    expect(beat(LONG, SHORT)).toBeGreaterThan(3 * beat(SHORT, LONG));
    expect(beat('そう……', SHORT)).toBeGreaterThan(beat('そう。', SHORT));
    expect(beat(SHORT, '……別に。')).toBeGreaterThan(beat(SHORT, '別に。'));
  });

  it('brings the next one when the last has been read, and ends after a silence', () => {
    burst(LONG, SHORT);
    vi.advanceTimersByTime(beat(LONG, SHORT) - 10);
    expect(seen).toHaveLength(2);
    vi.advanceTimersByTime(20);
    expect(seen.at(-1)).toBe(SHORT);
    vi.advanceTimersByTime(500);
    expect(seen.at(-1)).toBe(SHORT);
    vi.advanceTimersByTime(200);
    expect(seen.at(-1)).toBe('turn.completed');
  });

  it('does not make anyone wait for a long answer', () => {
    burst(...Array.from({ length: 60 }, () => LONG));
    vi.advanceTimersByTime(9000);
    expect(seen.at(-1)).toBe('turn.completed');
  });

  it('does not wait again for a sentence that took its time anyway', () => {
    pace.take(started);
    pace.take(said(0, SHORT));
    vi.advanceTimersByTime(5000);
    pace.take(said(1, LONG));
    expect(seen.at(-1)).toBe(LONG);
  });

  it('shows a sentence as her voice begins it', () => {
    voice = { on: true, speaking: true };
    burst(SHORT, LONG);
    vi.advanceTimersByTime(8000);
    expect(seen).not.toContain(LONG);
    pace.reached('t', 1);
    expect(seen.at(-1)).toBe(LONG);
  });

  it('goes on without the voice when it does not come', () => {
    voice = { on: true, speaking: false };
    burst(SHORT, LONG);
    vi.advanceTimersByTime(1300);
    expect(seen).toContain(LONG);
  });

  it('keeps a subtitle behind its own sentence, and lets one through whose sentence is out', () => {
    burst(LONG, SHORT);
    pace.take(chinese(1));
    pace.take(chinese(0));
    expect(seen.at(-1)).toBe('segment.translated');
    expect(seen).not.toContain(SHORT);
    vi.advanceTimersByTime(3000);
    expect(seen.slice(-3)).toEqual([SHORT, 'segment.translated', 'turn.completed']);
  });

  it('says nothing more once she is broken into, and goes on if the line was refused', () => {
    burst(SHORT, SHORT, LONG);
    pace.pause();
    vi.advanceTimersByTime(10_000);
    expect(seen).toHaveLength(2);
    pace.resume();
    vi.advanceTimersByTime(10_000);
    expect(seen.at(-1)).toBe('turn.completed');
  });

  it('drops what had not appeared', () => {
    burst(SHORT, LONG);
    expect(pace.drop()).toEqual([completed]);
    vi.advanceTimersByTime(10_000);
    expect(seen).toEqual(['turn.started', SHORT]);
  });

  it('gives everything at once when the page moves on', () => {
    burst(SHORT, LONG);
    pace.flush();
    expect(seen).toEqual(['turn.started', SHORT, LONG, 'turn.completed']);
  });
});
