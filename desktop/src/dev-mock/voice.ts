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

export interface VoiceInputOptions {
  runtime?: 'available' | 'missing';
  fallbackAvailable?: boolean;
}

const EMOTIONS = ['neutral', 'tsundere', 'embarrassed', 'intellectual', 'happy', 'surprised', 'annoyed', 'disappointed', 'sad'];

/** Her voice is silence here, and has no clips until a folder is imported. A path with `missing` in it does not exist. */
function createVoiceOutput() {
  let imported = false;
  return {
    read: () => ({
      service: 'ready', folder: '%APPDATA%\\Amadeus\\voice-pack\\ref',
      references: Object.fromEntries(EMOTIONS.map((emotion) => [emotion, imported])),
    }),
    importFolder(path: string) {
      if (path.includes('missing')) return { status: 422 as const, code: 'folder_not_found' };
      imported = true;
      return { status: 200 as const, body: { imported: EMOTIONS, rejected: [], model: 'found' } };
    },
  };
}

export function createVoiceInput(now: () => number = Date.now, options: VoiceInputOptions = {}) {
  const settings = voiceInputSettings();
  settings.local_model.manual_path = MODEL_PATH;
  if (options.runtime) settings.local_model.runtime = options.runtime;
  if (options.fallbackAvailable !== undefined) {
    settings.deepseek_asr_fallback.available = options.fallbackAvailable;
    settings.deepseek_asr_fallback.visible = options.fallbackAvailable;
  }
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
  const fallbackActive = () => settings.deepseek_asr_fallback.enabled && settings.deepseek_asr_fallback.available;
  const usable = () => localUsable() || fallbackActive();

  const capability = () => {
    const model = read().local_model;
    const entry = (state: 'ready' | 'via' | 'unavailable', reason: string | null, sendsTo: string[] = []) =>
      ({ state, sends_to: sendsTo, reason });
    if (localUsable()) return entry('ready', null);
    if (fallbackActive()) return entry('via', 'local_model_absent', ['deepseek']);
    if (model.runtime === 'missing') return entry('unavailable', 'speech_runtime_missing');
    if (model.state === 'downloading') return entry('unavailable', 'model_downloading');
    return entry('unavailable', 'model_absent');
  };

  return {
    output: createVoiceOutput(),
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
          const current = read();
          const missing = current.local_model.runtime === 'missing' ? '本机缺语音识别运行库' : '本地模型没下载';
          const fallback = current.deepseek_asr_fallback.enabled && !current.deepseek_asr_fallback.available
            ? 'DeepSeek 兜底已打开但还没填 DeepSeek 密钥'
            : 'DeepSeek 兜底也没打开';
          send({ type: 'voice.error', code: 'stt_unavailable', stage: 'stt', message: `语音识别还不能用：${missing}，${fallback}。` });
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
          if (localUsable() && spoken >= 2.5 * BYTES_PER_SECOND && !said) {
            if (spoken - bytes < 2.5 * BYTES_PER_SECOND) send({ type: 'stt.partial', content: line[0] });
            return;
          }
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
            recognise('manual_commit', [rest.join(/^[A-Za-z]/.test(line[0]) ? ' ' : '')]);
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
