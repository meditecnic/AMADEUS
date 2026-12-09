import { useEffect, useState } from 'react';

/*
 * Where spoken words would come from. No build has one: transcription is undecided (no speech model may ship in the
 * installer, and WebView2 is not known to recognise speech on its own), so the voice slot stays the engraved, inert
 * hole it was. Under `vite` (the dev-mock) a scripted transcriber stands in, so the listening effect can be touched
 * with a real microphone; the branch below is dead in a build, and the dev-mock client is never bundled.
 */

export interface Transcriber {
  /** Starts hearing; `onText` gets each new piece of the line. Returns the stop. */
  start(onText: (piece: string) => void): () => void;
}

let injected: Transcriber | null | undefined;

/** Tests: stand a transcriber in (or `null` for none); `undefined` restores the default. */
export function setTranscriber(next: Transcriber | null | undefined) {
  injected = next;
}

async function load(): Promise<Transcriber | null> {
  if (injected !== undefined) return injected;
  if (import.meta.env.DEV && import.meta.env.MODE !== 'test') {
    const { devTranscriber } = await import('../../dev-mock/voice-client');
    return devTranscriber;
  }
  return null;
}

export function useTranscriber(): Transcriber | null {
  const [found, setFound] = useState<Transcriber | null>(injected ?? null);
  useEffect(() => {
    let live = true;
    void load().then((next) => { if (live) setFound(next); });
    return () => { live = false; };
  }, []);
  return found;
}

/** The microphone's spectrum, when the browser lets us have it; null otherwise (the effect then breathes on its own). */
export interface Ear { analyser: AnalyserNode | null; close: () => void }

export async function openEar(): Promise<Ear> {
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('no microphone');
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const audio = new Ctx();
    const analyser = audio.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.72;
    audio.createMediaStreamSource(stream).connect(analyser);
    return {
      analyser,
      close: () => { stream.getTracks().forEach((track) => track.stop()); void audio.close(); },
    };
  } catch {
    return { analyser: null, close: () => undefined };
  }
}
