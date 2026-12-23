/// <reference lib="es2022.intl" />
import { useEffect, useState } from 'react';
import { apiFetch, wsProtocols, wsUrl } from '../../apiBase';
import type { VoiceClientMessage, VoiceError, VoiceServerMessage, Worldline } from '../../protocol.generated';
// A file of its own: the app's CSP lets scripts, worklets included, come only from the app itself.
import tapModule from './pcm-tap.worklet.js?url&no-inline';


export interface VoiceInputSettings {
  local_model: {
    id: string;
    state: 'absent' | 'downloading' | 'ready' | 'failed';
    runtime: 'available' | 'missing';
    size_bytes: number;
    downloaded_bytes: number;
    error: string | null;
    manual_path: string | null;
  };
  deepseek_asr_fallback: { enabled: boolean; visible: boolean; available: boolean; sends_to: 'deepseek' };
}

export interface HeardPiece { partial?: boolean; text: string; previewId: string | null }
export interface VoiceFailure { code: string | null; message: string }

export interface Hearing {
  /** Ends the line: resolves once every word said so far has been recognised. */
  finish(): Promise<void>;
  cancel(): void;
}

export interface Transcriber {
  settings(): Promise<VoiceInputSettings | null>;
  download(): Promise<VoiceInputSettings | null>;
  setFallback(enabled: boolean): Promise<VoiceInputSettings | null>;
  listen(
    scope: { sessionId: string; worldline: Worldline },
    ear: Ear,
    on: { text: (piece: HeardPiece) => void; error: (failure: VoiceFailure) => void },
  ): Hearing;
}

export function voiceUsable(settings: VoiceInputSettings): boolean {
  const fallback = settings.deepseek_asr_fallback;
  const local = settings.local_model;
  return (local.state === 'ready' && local.runtime !== 'missing') || (fallback.enabled && fallback.available);
}

export function joinSpoken(before: string, piece: string): string {
  const head = before.replace(/\s+$/, '');
  const tail = piece.trim();
  if (!head) return tail;
  if (!tail) return head;
  return /[A-Za-z0-9.,!?;:'")\]]$/.test(head) && /^[A-Za-z0-9("'[]/.test(tail) ? `${head} ${tail}` : `${head}${tail}`;
}

const SAMPLE_RATE = 16000;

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
  data_relocating: '数据正在搬到新位置，请稍后再试。',
  data_unavailable: '数据目录现在打不开，语音输入用不了。',
};

export class VoiceSettingsError extends Error {
  constructor(readonly code: string, message: string) {
    super(message);
  }
}

function failureOf(frame: VoiceError): VoiceFailure {
  const code = typeof frame.code === 'string' ? frame.code : null;
  if (code === 'stt_unavailable' && typeof frame.message === 'string') return { code, message: frame.message };
  return { code, message: (code && FAILURES[code]) || '这句没听清，语音识别出错了。' };
}

async function settingsCall(path: string, init?: RequestInit): Promise<VoiceInputSettings | null> {
  let response: Response;
  try {
    response = await apiFetch(path, { cache: 'no-store', ...init });
  } catch {
    return null;
  }
  if (!response.ok && response.status !== 409) {
    if (response.status === 503) {
      const body = await response.json().catch(() => null) as { detail?: { code?: unknown } } | null;
      if (body?.detail?.code === 'data_relocating') {
        throw new VoiceSettingsError('data_relocating', FAILURES.data_relocating);
      }
    }
    return null;
  }
  if (response.status === 409) return settingsCall('/api/voice/input');
  try {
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
    const sendFrame = (frame: VoiceClientMessage) => send(JSON.stringify(frame));
    const commit = () => { sendFrame({ type: 'voice.commit' }); sendFrame({ type: 'ping' }); };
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

    socket.onopen = () => sendFrame({ type: 'auth' });
    socket.onmessage = (event) => {
      if (typeof event.data !== 'string') return;
      let frame: VoiceServerMessage;
      try {
        const parsed: unknown = JSON.parse(event.data);
        if (!parsed || typeof parsed !== 'object') return;
        frame = parsed as VoiceServerMessage;
      } catch {
        return;
      }
      switch (frame.type) {
        case 'voice.ready':
          ready = true;
          sendFrame({ type: 'voice.start', sample_rate: SAMPLE_RATE, channels: 1 });
          held.splice(0).forEach(send);
          if (wantsEnd) commit();
          break;
        case 'stt.partial': {
          if (typeof frame.content !== 'string') break;
          // SenseVoice adds punctuation even to an unfinished word. Hold the last word
          // and adjacent single Han characters until the next pass can resolve the compound.
          const parts = Array.from(new Intl.Segmenter('zh', { granularity: 'word' }).segment(frame.content));
          let tail = parts.length - 1;
          while (tail >= 0 && !parts[tail].isWordLike) tail--;
          if (tail < 0) break;
          const singleHan = /^\p{Script=Han}$/u;
          while (tail > 0 && singleHan.test(parts[tail].segment) && singleHan.test(parts[tail - 1].segment)) tail--;
          const text = frame.content.slice(0, parts[tail].index).trimEnd();
          if (text) on.text({ text, partial: true, previewId: null });
          break;
        }
        case 'stt.final':
          if (typeof frame.content === 'string' && frame.content.trim()) {
            on.text({ text: frame.content, previewId: typeof frame.preview_id === 'string' ? frame.preview_id : null });
          }
          break;
        case 'voice.error':
          fail(failureOf(frame));
          break;
        case 'pong':
          if (ending) {
            const done = ending;
            close();
            done.resolve();
          }
          break;
        case 'stt.status':
        case 'voice.discarded':
        case 'voice.cancelled':
          break;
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
        sendFrame({ type: 'voice.cancel' });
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

export interface Ear {
  analyser: AnalyserNode | null;
  tap: (onChunk: (pcm: Int16Array) => void) => () => void;
  close: () => void;
}

/** The microphone and its audio graph, or null when it cannot be opened; whatever was opened on the way is let go. */
export async function openEar(): Promise<Ear | null> {
  let stream: MediaStream | null = null;
  let audio: AudioContext | null = null;
  try {
    if (!navigator.mediaDevices?.getUserMedia) return null;
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    audio = new Ctx();
    const source = audio.createMediaStreamSource(stream);
    const analyser = audio.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.72;
    source.connect(analyser);
    if (!audio.audioWorklet) throw new Error('no audio worklet');
    await audio.audioWorklet.addModule(tapModule);
    if (audio.state === 'suspended') await audio.resume();
    const [mic, graph] = [stream, audio];
    let stopTap = () => undefined as void;
    return {
      analyser,
      tap(onChunk) {
        const resample = pcmResampler(graph.sampleRate);
        const node = new AudioWorkletNode(graph, 'pcm-tap', { numberOfInputs: 1, numberOfOutputs: 0 });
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
      close: () => { stopTap(); mic.getTracks().forEach((track) => track.stop()); void graph.close(); },
    };
  } catch {
    stream?.getTracks().forEach((track) => track.stop());
    void audio?.close();
    return null;
  }
}
