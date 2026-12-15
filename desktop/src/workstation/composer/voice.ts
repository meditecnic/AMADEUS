import { useEffect, useState } from 'react';
import { apiFetch, wsProtocols, wsUrl } from '../../apiBase';
// A file of its own: the app's CSP lets scripts, worklets included, come only from the app itself.
import tapModule from './pcm-tap.worklet.js?url&no-inline';

/*
 * Where spoken words come from: the backend's /ws/voice. It only transcribes. Each utterance comes back as text with a
 * preview id; the line goes into the field, can be changed there, and is sent like typed text (chat.send carries the
 * preview id, so her mood follows what was said only once the line is really sent). Recognition is the local
 * SenseVoice model once it is downloaded, or DeepSeek's when the user turns that fallback on (GET/PATCH
 * /api/voice/input, POST /api/voice/input/model/download).
 */

export interface VoiceInputSettings {
  local_model: {
    id: string;
    state: 'absent' | 'downloading' | 'ready' | 'failed';
    size_bytes: number;
    downloaded_bytes: number;
    error: string | null;
    manual_path: string | null;
  };
  deepseek_asr_fallback: { enabled: boolean; visible: boolean; available: boolean; sends_to: 'deepseek' };
}

export interface HeardPiece { text: string; previewId: string | null }
export interface VoiceFailure { code: string | null; message: string }

export interface Hearing {
  /** Ends the line: resolves once every word said so far has been recognised. */
  finish(): Promise<void>;
  /** Drops the line. */
  cancel(): void;
}

export interface Transcriber {
  settings(): Promise<VoiceInputSettings | null>;
  download(): Promise<VoiceInputSettings | null>;
  setFallback(enabled: boolean): Promise<VoiceInputSettings | null>;
  listen(
    scope: { sessionId: string; worldline: 'steins_gate' | 'beta' },
    ear: Ear,
    on: { text: (piece: HeardPiece) => void; error: (failure: VoiceFailure) => void },
  ): Hearing;
}

export function voiceUsable(settings: VoiceInputSettings): boolean {
  const fallback = settings.deepseek_asr_fallback;
  return settings.local_model.state === 'ready' || (fallback.enabled && fallback.available);
}

/** Joins two pieces of a line: a space between words of Latin script, nothing between CJK. */
export function joinSpoken(before: string, piece: string): string {
  const head = before.replace(/\s+$/, '');
  const tail = piece.trim();
  if (!head) return tail;
  if (!tail) return head;
  return /[A-Za-z0-9.,!?;:'")\]]$/.test(head) && /^[A-Za-z0-9("'[]/.test(tail) ? `${head} ${tail}` : `${head}${tail}`;
}

const SAMPLE_RATE = 16000;

/** Float samples at the microphone's rate to 16 kHz signed 16-bit PCM, carrying the fractional position across chunks. */
export function pcmResampler(fromRate: number) {
  const step = fromRate / SAMPLE_RATE;
  let pos = 0;
  return (input: Float32Array): Int16Array => {
    const out = new Int16Array(Math.max(0, Math.ceil((input.length - pos) / step)));
    let n = 0;
    while (pos < input.length) {
      const i = Math.floor(pos);
      const next = i + 1 < input.length ? input[i + 1] : input[i];
      const value = Math.max(-1, Math.min(1, input[i] + (next - input[i]) * (pos - i)));
      out[n++] = value < 0 ? value * 0x8000 : value * 0x7fff;
      pos += step;
    }
    pos -= input.length;
    return out.subarray(0, n);
  };
}

const FAILURES: Record<string, string> = {
  data_relocating: '数据正在搬到新位置，搬完再说。',
  data_unavailable: '数据目录现在打不开，语音输入用不了。',
};

function failureOf(frame: { code?: unknown; message?: unknown }): VoiceFailure {
  const code = typeof frame.code === 'string' ? frame.code : null;
  if (code === 'stt_unavailable' && typeof frame.message === 'string') return { code, message: frame.message };
  return { code, message: (code && FAILURES[code]) || '这句没听清，语音识别出错了。' };
}

async function settingsCall(path: string, init?: RequestInit): Promise<VoiceInputSettings | null> {
  try {
    const response = await apiFetch(path, { cache: 'no-store', ...init });
    if (!response.ok && response.status !== 409) return null;
    if (response.status === 409) return settingsCall('/api/voice/input');
    return await response.json() as VoiceInputSettings;
  } catch {
    return null;
  }
}

export const socketTranscriber: Transcriber = {
  settings: () => settingsCall('/api/voice/input'),
  download: () => settingsCall('/api/voice/input/model/download', { method: 'POST' }),
  setFallback: (enabled) => settingsCall('/api/voice/input', {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ deepseek_asr_fallback: enabled }),
  }),
  listen({ sessionId, worldline }, ear, on) {
    const query = `session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`;
    const socket = new WebSocket(wsUrl(`/ws/voice?${query}`), wsProtocols());
    socket.binaryType = 'arraybuffer';
    const held: ArrayBuffer[] = [];
    let ready = false;
    let over = false;
    let ending: { resolve: () => void; reject: (failure: VoiceFailure) => void } | null = null;
    let wantsEnd = false;

    const send = (data: string | ArrayBuffer) => { if (socket.readyState === WebSocket.OPEN) socket.send(data); };
    // A manual commit is answered before the server reads the next frame, so the pong after it means every word is in.
    const commit = () => { send(JSON.stringify({ type: 'voice.commit' })); send(JSON.stringify({ type: 'ping' })); };
    const close = () => {
      over = true;
      untap();
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) socket.close(1000);
    };
    const fail = (failure: VoiceFailure) => {
      if (over) return;
      close();
      if (ending) ending.reject(failure);
      else on.error(failure);
    };
    const untap = ear.tap((pcm) => {
      const chunk = pcm.slice().buffer;
      if (ready) send(chunk);
      else held.push(chunk);
    });

    socket.onopen = () => send(JSON.stringify({ type: 'auth' }));
    socket.onmessage = (event) => {
      if (typeof event.data !== 'string') return;
      let frame: Record<string, unknown>;
      try { frame = JSON.parse(event.data); } catch { return; }
      if (frame.type === 'voice.ready') {
        ready = true;
        send(JSON.stringify({ type: 'voice.start', sample_rate: SAMPLE_RATE, channels: 1 }));
        held.splice(0).forEach(send);
        if (wantsEnd) commit();
      } else if (frame.type === 'stt.final' && typeof frame.content === 'string' && frame.content.trim()) {
        on.text({ text: frame.content, previewId: typeof frame.preview_id === 'string' ? frame.preview_id : null });
      } else if (frame.type === 'voice.error') {
        fail(failureOf(frame));
      } else if (frame.type === 'pong' && ending) {
        const done = ending;
        close();
        done.resolve();
      }
    };
    socket.onclose = (event) => {
      if (over) return;
      fail(event.code === 4409
        ? { code: 'replaced', message: '语音输入在另一个窗口里打开了。' }
        : { code: null, message: '语音输入的连接断了。' });
    };

    return {
      finish() {
        if (over) return Promise.resolve();
        untap();
        return new Promise<void>((resolve, reject) => {
          ending = { resolve, reject };
          wantsEnd = true;
          if (ready) commit();
        });
      },
      cancel() {
        if (over) return;
        send(JSON.stringify({ type: 'voice.cancel' }));
        close();
      },
    };
  },
};

let injected: Transcriber | null | undefined;

/** Tests: stand a transcriber in (or `null` for none); `undefined` restores the default. */
export function setTranscriber(next: Transcriber | null | undefined) {
  injected = next;
}

function current(): Transcriber | null {
  if (injected !== undefined) return injected;
  return import.meta.env.MODE === 'test' ? null : socketTranscriber;
}

export function useTranscriber(): Transcriber | null {
  const [found, setFound] = useState<Transcriber | null>(current);
  useEffect(() => { setFound(current()); }, []);
  return found;
}

/** The microphone: its spectrum for the effect and its samples for recognition, when the browser lets us have them. */
export interface Ear {
  analyser: AnalyserNode | null;
  /** Hands over the microphone as 16 kHz PCM until the returned stop is called. */
  tap: (onChunk: (pcm: Int16Array) => void) => () => void;
  close: () => void;
}

export async function openEar(): Promise<Ear> {
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('no microphone');
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const audio = new Ctx();
    const source = audio.createMediaStreamSource(stream);
    const analyser = audio.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.72;
    source.connect(analyser);
    const tapReady = audio.audioWorklet
      ? audio.audioWorklet.addModule(tapModule).then(() => true, () => false)
      : Promise.resolve(false);
    const canTap = await tapReady;
    let stopTap = () => undefined as void;
    return {
      analyser,
      tap(onChunk) {
        if (!canTap) return () => undefined;
        const resample = pcmResampler(audio.sampleRate);
        const node = new AudioWorkletNode(audio, 'pcm-tap', { numberOfInputs: 1, numberOfOutputs: 0 });
        node.port.onmessage = (event: MessageEvent<Float32Array>) => onChunk(resample(event.data));
        source.connect(node);
        let tapped = true;
        stopTap = () => {
          if (!tapped) return;
          tapped = false;
          node.port.onmessage = null;
          source.disconnect(node);
        };
        return stopTap;
      },
      close: () => { stopTap(); stream.getTracks().forEach((track) => track.stop()); void audio.close(); },
    };
  } catch {
    return { analyser: null, tap: () => () => undefined, close: () => undefined };
  }
}
