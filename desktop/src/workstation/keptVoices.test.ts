import { subscribeSpeech } from '../hooks/amadeusWS/speechEvents';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { apiFetch } from '../apiBase';
import { listKeptVoices, useKeptVoices } from './keptVoices';

vi.mock('../apiBase', async (original) => ({ ...await original<typeof import('../apiBase')>(), apiFetch: vi.fn() }));

const shelf = { sessionId: 's', worldline: 'steins_gate' as const };
let saved: { id: string; conversation_id: string; message_id: number }[];
const deletions = () => vi.mocked(apiFetch).mock.calls.filter(([, init]) => init?.method === 'DELETE').map(([path]) => String(path));

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(apiFetch).mockImplementation(async (path, init) => {
    if (init?.method === 'DELETE') {
      saved = saved.filter((voice) => !String(path).includes(`/${voice.id}?`));
      return Response.json({ deleted: true });
    }
    return Response.json({ count: saved.length, items: saved });
  });
});
afterEach(() => { vi.useRealTimers(); vi.mocked(apiFetch).mockReset(); });

const start = async (id: string) => {
  saved = [{ id, conversation_id: 'c', message_id: 7 }];
  const view = renderHook(() => useKeptVoices({ ...shelf, paused: false, onError: vi.fn() }));
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(view.result.current.stateOf('c', 7)).toBe('kept');
  const press = () => act(async () => { await view.result.current.toggle('c', 7); });
  return { ...view, press };
};

it('a ribbon taken off by a slip can be put back, and the recording is never deleted', async () => {
  const { result, press } = await start('slip');
  await press();
  expect(result.current.stateOf('c', 7)).toBe('leaving');
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  await press();
  expect(result.current.stateOf('c', 7)).toBe('kept');
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(deletions()).toEqual([]);
  expect(await listKeptVoices(shelf)).toHaveLength(1);
});

it('left off, it is out of the list at once and deleted a little later', async () => {
  const { result, press } = await start('meant');
  await press();
  expect(await listKeptVoices(shelf)).toEqual([]);
  expect(deletions()).toEqual([]);
  await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
  expect(result.current.stateOf('c', 7)).toBe('open');
  expect(deletions()).toEqual([expect.stringContaining('/api/saved-voices/meant?')]);
});

it('leaving the workstation does not lose the deletion', async () => {
  const { unmount, press } = await start('gone');
  await press();
  unmount();
  expect(deletions()).toHaveLength(1);
});

it('allows the same message and recording IDs to belong to different shelves during undo', async () => {
  saved = [{ id: 'shared', conversation_id: 'c', message_id: 7 }];
  const { result, rerender } = renderHook((worldline: 'steins_gate' | 'beta') =>
    useKeptVoices({ ...shelf, worldline, paused: false, onError: vi.fn() }), { initialProps: shelf.worldline });
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  await act(async () => result.current.toggle('c', 7));
  rerender('beta');
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  expect(result.current.stateOf('c', 7)).toBe('kept');
  rerender('steins_gate');
  expect(result.current.stateOf('c', 7)).toBe('leaving');
});

it('ignores a previous shelf read that finishes after the switch', async () => {
  let finish!: (response: Response) => void;
  vi.mocked(apiFetch).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  saved = [];
  const { result, rerender } = renderHook((worldline: 'steins_gate' | 'beta') =>
    useKeptVoices({ ...shelf, worldline, paused: false, onError: vi.fn() }), { initialProps: shelf.worldline });
  rerender('beta');
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
    finish(Response.json({ items: [{ id: 'late', conversation_id: 'c', message_id: 7 }] }));
  });
  expect(result.current.stateOf('c', 7)).toBe('open');
});

it('reports only confirmed changes and identifies the recording after the transcript is gone', async () => {
  saved = [];
  const view = renderHook(() => useKeptVoices({ ...shelf, paused: false, onError: vi.fn() }));
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  const listener = vi.fn();
  const unsubscribe = subscribeSpeech(listener);
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({ id: 'rain', identity_mode: 'self', ja: '傘は？' }));
  await act(async () => view.result.current.toggle('c', 7, {
    role: 'assistant', id: 'a', turnId: 't', speechGeneration: 2, content: '傘は？',
    segments: [{ id: 0, ja: '傘は？', zh: '伞呢？' }],
  }));
  expect(listener).toHaveBeenCalledWith(expect.objectContaining({
    kind: 'turn.saved', turnId: 't', voiceId: 'rain', messageId: 7, segmentIds: [0],
  }));
  await act(async () => view.result.current.toggle('c', 7));
  await act(async () => view.result.current.toggle('c', 7));
  expect(listener).toHaveBeenCalledOnce();
  await act(async () => view.result.current.toggle('c', 7));
  await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
  expect(listener).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'turn.unsaved', voiceId: 'rain' }));
  unsubscribe();
  await act(async () => view.result.current.toggle('c', 7));
  expect(listener).toHaveBeenCalledTimes(2);
});

it('retains a completed save when an earlier list read finishes later', async () => {
  let finish!: (response: Response) => void;
  vi.mocked(apiFetch).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const view = renderHook(() => useKeptVoices({ ...shelf, paused: false, onError: vi.fn() }));
  vi.mocked(apiFetch).mockResolvedValueOnce(Response.json({ id: 'rain', identity_mode: 'self' }));
  await act(async () => view.result.current.toggle('c', 7));
  await act(async () => { finish(Response.json({ items: [] })); });
  expect(view.result.current.stateOf('c', 7)).toBe('kept');
});
