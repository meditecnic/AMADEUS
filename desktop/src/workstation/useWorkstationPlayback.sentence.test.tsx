import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { audioPlayer } from '../hooks/useAudioPlayer';
import { useWorkstationPlayback } from './useWorkstationPlayback';

// The real player on a fake sound card: each segment is one byte, and `end` lets the one being played run out.
const card = vi.hoisted(() => ({ played: [] as number[], end: null as null | (() => void), stopped: 0 }));

class FakeAudioContext {
  state = 'running'; currentTime = 0; destination = {};
  createGain() { return { connect() {}, gain: { setValueAtTime() {} } }; }
  createAnalyser() { return { connect() {}, fftSize: 0, frequencyBinCount: 1, getByteTimeDomainData() {} }; }
  async decodeAudioData(data: ArrayBuffer) { return new Uint8Array(data)[0]; }
  createBufferSource() {
    const source = {
      buffer: 0, onended: null as null | (() => void), connect() {}, disconnect() {},
      stop() { card.stopped += 1; card.end = null; },
      start() { card.played.push(source.buffer); card.end = () => { card.end = null; source.onended?.(); }; },
    };
    return source;
  }
}

vi.mock('../services/AudioService', () => ({ audioService: new Proxy({}, { get: () => () => undefined }) }));

const settle = () => act(async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve(); });
const end = async () => { act(() => card.end?.()); await settle(); };

async function speaking(turnId = 't1', count = 3) {
  const { result } = renderHook(() => useWorkstationPlayback({
    locked: false, relocating: false, worldline: 'steins_gate', sessionId: 's', assetPackRevision: 0,
    activeConversationIdRef: { current: 'A' }, flagIfRelocating: async () => {}, pushMessageNotice: () => {},
  }));
  const chunk = (id: number, turn = turnId) => act(() => {
    result.current.enqueueAudioChunk(id, btoa(String.fromCharCode(id + 1)), { conversationId: 'A', turnId: turn });
  });
  for (let id = 0; id < count; id += 1) chunk(id);
  await settle();
  return { result, chunk };
}

beforeEach(() => {
  localStorage.setItem('amadeus_pc_enable_tts', 'true');
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('requestAnimationFrame', () => 1);
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
  Object.assign(card, { played: [], end: null, stopped: 0 });
});
afterEach(() => { audioPlayer.stopAll(); vi.unstubAllGlobals(); localStorage.clear(); });

it('lets her end the sentence she is on, drops the rest, and the next reply follows it', async () => {
  const { result, chunk } = await speaking();
  await end();
  expect(card.played).toEqual([1, 2]);
  expect(result.current.voiceOf('t1')).toEqual({ through: 1, finishing: 2, left: true });

  act(() => result.current.finishSentence());
  act(() => result.current.settleSentence(true));
  chunk(0, 't2');
  await settle();
  expect(card).toMatchObject({ played: [1, 2], stopped: 0 });
  await end();
  expect(card.played).toEqual([1, 2, 1]);
  expect(result.current.speakingSource).toMatchObject({ turnId: 't2' });
  expect(result.current.voiceOf('t1')).toEqual({ through: 2, finishing: 2, left: false });
});

it('goes on where it was when the line is refused, also after the sentence has run out', async () => {
  const { result } = await speaking();
  act(() => result.current.finishSentence());
  await end();
  expect(card.played).toEqual([1]);
  act(() => result.current.settleSentence(false));
  await settle();
  await end();
  await end();
  expect(card.played).toEqual([1, 2, 3]);
  expect(result.current.voiceOf('t1')).toEqual({ through: 3, finishing: 3, left: false });
});
