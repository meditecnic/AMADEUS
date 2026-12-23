import { keptVoiceAudio, type KeptVoice, type VoiceShelf } from '../workstation/keptVoices';

/** What a kept line looks like: how long it is, and how loud along the way (0..1, one value per bar). */
export interface VoiceShape { seconds: number; bars: number[] }

const PER_SECOND = 7;
const MAX_BARS = 70;
const read = new Map<string, VoiceShape | null>();

export const shapeKey = (voice: KeptVoice) => `${voice.worldline}:${voice.id}`;

function decoded(base64: string): Promise<AudioBuffer> {
  const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
  return new OfflineAudioContext(1, 1, 44100).decodeAudioData(bytes.buffer);
}

export function shapeOf(parts: ReadonlyArray<{ samples: Float32Array; rate: number }>): VoiceShape {
  const seconds = parts.reduce((sum, part) => sum + part.samples.length / part.rate, 0);
  const count = Math.max(6, Math.min(MAX_BARS, Math.round(seconds * PER_SECOND)));
  const square = new Float64Array(count);
  const taken = new Float64Array(count);
  let before = 0;
  for (const { samples, rate } of parts) {
    for (let i = 0; i < samples.length; i += 4) {
      const bar = Math.min(count - 1, Math.floor(((before + i / rate) / seconds) * count));
      square[bar] += samples[i] ** 2;
      taken[bar] += 1;
    }
    before += samples.length / rate;
  }
  const levels = Array.from(square, (sum, bar) => Math.sqrt(sum / (taken[bar] || 1)));
  const peak = Math.max(...levels);
  return { seconds, bars: levels.map((level) => (peak > .002 ? level / peak : 0)) };
}

/** Reads the shapes one after another, so a long shelf never asks for all its audio at once. */
export async function readShapes(shelf: VoiceShelf, voices: readonly KeptVoice[], signal: AbortSignal, onRead: (key: string, shape: VoiceShape | null) => void) {
  for (const voice of voices) {
    const key = shapeKey(voice);
    if (!read.has(key)) {
      try {
        const parts = await Promise.all((await keptVoiceAudio(shelf, voice.id, signal)).map(decoded));
        read.set(key, shapeOf(parts.map((part) => ({ samples: part.getChannelData(0), rate: part.sampleRate }))));
      } catch {
        if (signal.aborted) return;
        read.set(key, null);
      }
    }
    if (signal.aborted) return;
    onRead(key, read.get(key) ?? null);
  }
}
