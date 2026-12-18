import { voiceInputSettings } from './fixtures';
import type { Frame } from './runtime';


const LINES = [
  ['帮我查一下', '最近关于时间晶体的报道'],
  ['Summarise last night\'s readings', 'as a table'],
  ['ログの中で読み値が', '跳ねた行を探して'],
];
const BYTES_PER_SECOND = 16000 * 2;
const MIN_SPEECH_BYTES = BYTES_PER_SECOND / 4;
const DOWNLOAD_MS = 2000;
const RATES = new Set([8000, 16000, 22050, 24000, 44100, 48000]);
const MODEL_PATH = '%APPDATA%\\Amadeus\\models\\speech\\sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17';

export function createVoiceInput(now: () => number = Date.now) {
  const settings = voiceInputSettings();
  settings.local_model.manual_path = MODEL_PATH;
  let downloadFrom: number | null = null;
  const heardLines = new Map<string, number>();
  let nextPreview = 0;

  const read = () => {
    const model = settings.local_model;
    if (downloadFrom !== null) {
      const share = Math.min(1, (now() - downloadFrom) / DOWNLOAD_MS);
      model.downloaded_bytes = Math.round(model.size_bytes * share);
      if (share >= 1) { model.state = 'ready'; downloadFrom = null; }
    }
    return structuredClone(settings);
  };
  const localUsable = () => { const model = read().local_model; return model.state === 'ready' && model.runtime === 'available'; };
  const usable = () => localUsable() || settings.deepseek_asr_fallback.enabled;

  const capability = () => {
    const model = read().local_model;
    const entry = (state: 'ready' | 'via' | 'unavailable', reason: string | null, sendsTo: string[] = []) =>
      ({ state, gate: 'not_applicable' as const, sends_to: sendsTo, reason, opt_in: { required: false, enabled: false } });
    if (localUsable()) return entry('ready', null);
    if (settings.deepseek_asr_fallback.enabled) return entry('via', 'local_model_absent', ['deepseek']);
    if (model.state === 'downloading') return entry('unavailable', 'model_downloading');
    return entry('unavailable', model.state === 'ready' ? 'speech_runtime_missing' : 'model_absent');
  };

  return {
    read,
    capability,
    setFallback(enabled: boolean) {
      settings.deepseek_asr_fallback.enabled = enabled;
      return read();
    },
    download(): { status: number; body: Frame } {
      if (read().local_model.state === 'ready') return { status: 409, body: { detail: { code: 'voice_model_ready' } } };
      if (downloadFrom === null) {
        downloadFrom = now();
        Object.assign(settings.local_model, { state: 'downloading', downloaded_bytes: 0, error: null });
      }
      return { status: 202, body: read() };
    },
    listen(url: URL, send: (frame: Frame) => void, close: () => void) {
      const session = url.searchParams.get('session_id') || 'default';
      const worldline = url.searchParams.get('worldline') === 'beta' ? 'beta' : 'steins_gate';
      const line = LINES[(heardLines.get(session) ?? 0) % LINES.length];
      heardLines.set(session, (heardLines.get(session) ?? 0) + 1);
      let authenticated = false;
      let spoken = 0;
      let said = 0;

      const recognise = (reason: string, pieces: string[]) => {
        if (!usable()) {
          const missing = read().local_model.state === 'ready' ? '本机缺语音识别运行库' : '本地模型没下载';
          send({ type: 'voice.error', code: 'stt_unavailable', stage: 'stt', message: `语音识别还不能用：${missing}，DeepSeek 兜底也没打开。` });
          return;
        }
        send({ type: 'stt.status', state: 'transcribing', reason });
        nextPreview += 1;
        send({ type: 'stt.final', content: pieces.join(' ').trim(), emotion: 'NEUTRAL', confidence: 0, preview_id: `mock-voice-${nextPreview}` });
      };
      const refuse = () => {
        send({ type: 'voice.error', code: 'unauthorized', message: 'Authentication required' });
        close();
      };

      return {
        audio(bytes: number) {
          if (!authenticated) { refuse(); return; }
          spoken += bytes;
          if (said < line.length - 1 && spoken >= (said + 1) * BYTES_PER_SECOND) recognise('vad_silence', [line[said++]]);
        },
        receive(frame: Frame) {
          if (!authenticated && (frame.type === 'voice.start' || frame.type === 'voice.commit')) { refuse(); return; }
          if (frame.type === 'auth') {
            authenticated = true;
            send({ type: 'voice.ready', worldline, vad_silence_ms: 600 });
          } else if (frame.type === 'voice.start') {
            const rate = frame.sample_rate ?? 16000;
            const channels = frame.channels ?? 1;
            if (typeof rate !== 'number' || !RATES.has(rate) || (channels !== 1 && channels !== 2)) {
              send({ type: 'voice.error', code: 'invalid_audio_format', message: 'unsupported sample_rate or channels' });
              return;
            }
            spoken = 0;
          } else if (frame.type === 'voice.commit') {
            if (spoken < MIN_SPEECH_BYTES || said >= line.length) {
              spoken = 0;
              send({ type: 'voice.discarded', reason: 'too_short' });
              return;
            }
            const rest = line.slice(said);
            said = line.length;
            recognise('manual_commit', rest);
          } else if (frame.type === 'voice.cancel') {
            spoken = 0;
            send({ type: 'voice.cancelled' });
          } else if (frame.type === 'ping') {
            send({ type: 'pong' });
          }
        },
      };
    },
  };
}
