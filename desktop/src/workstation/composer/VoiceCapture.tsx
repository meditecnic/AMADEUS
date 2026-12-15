import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { Tip } from '../Tip';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { joinSpoken, openEar, voiceUsable, type Ear, type Hearing, type Transcriber, type VoiceInputSettings } from './voice';
import { createVoiceField, type VoiceField } from './voiceField';
import './voice.css';

type Phase = 'idle' | 'listening' | 'settling' | 'dropping';

export interface VoiceScope {
  sessionId: string;
  worldline: 'steins_gate' | 'beta';
  /** The line, heard to its end, and the preview id that sending it should carry. */
  onText: (text: string, previewId: string | null) => void;
  /** Runs just before listening starts (a reply still running is stopped first). */
  beforeListen?: () => void;
}

/**
 * Speaking a line (design session 12-09). The mic key starts listening: the field gives way to the mound of sound
 * (voiceField.ts), a clock starts in its corner, and each utterance the backend recognises is carried out of the mound
 * onto the line. The key again, or Enter, ends it: the mound drains into the floor, a light runs along it to the send
 * key, and the words stay in the field, ready to change and send. Esc drops them. When recognition is not set up yet,
 * the key opens the voice setup instead (VoiceSetup below).
 */
export function useVoiceCapture(transcriber: Transcriber | null, scope: VoiceScope | null) {
  const worldline = scope?.worldline ?? 'steins_gate';
  const [phase, setPhase] = useState<Phase>('idle');
  const [words, setWords] = useState<string[]>([]);
  const [seconds, setSeconds] = useState(0);
  const [handed, setHanded] = useState(false);
  const [setup, setSetup] = useState<VoiceInputSettings | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const ear = useRef<Ear | null>(null);
  const hearing = useRef<Hearing | null>(null);
  const field = useRef<VoiceField | null>(null);
  const wordsRef = useRef<string[]>([]);
  wordsRef.current = words;
  const previewRef = useRef<string | null>(null);
  const phaseRef = useRef<Phase>('idle');
  phaseRef.current = phase;
  const reduced = useReducedMotion();
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  const release = () => {
    ear.current?.close(); ear.current = null;
  };
  useEffect(() => () => { hearing.current?.cancel(); release(); field.current?.stop(); }, []);

  useEffect(() => {
    if (phase !== 'listening') return undefined;
    const from = performance.now();
    setSeconds(0);
    const tick = window.setInterval(() => setSeconds(Math.floor((performance.now() - from) / 1000)), 250);
    return () => window.clearInterval(tick);
  }, [phase]);

  useEffect(() => {
    if (!handed) return undefined;
    const timer = window.setTimeout(() => setHanded(false), 900);
    return () => window.clearTimeout(timer);
  }, [handed]);

  /** The stage's canvas, once it has a size (a test DOM has none: nothing is painted, words just appear). */
  const attach = (canvas: HTMLCanvasElement | null) => {
    field.current?.stop();
    field.current = canvas?.clientWidth
      ? createVoiceField(canvas, worldline === 'beta' ? 'phosphor' : 'chalk', ear.current?.analyser ?? null, reduced)
      : null;
  };
  const land = (el: HTMLElement) => {
    if (field.current) field.current.land(el);
    else el.classList.add('is-landed');
  };

  const openSetup = async (message: string | null) => {
    const settings = transcriber ? await transcriber.settings() : null;
    if (settings) { setSetup(settings); setNotice(message); } else setNotice(message ?? '语音输入现在连不上本地服务。');
  };

  const drop = (message: string | null, code: string | null) => {
    hearing.current = null;
    release();
    field.current?.stop(); field.current = null;
    setPhase('idle');
    setWords([]);
    if (code === 'stt_unavailable') void openSetup(message);
    else setNotice(message);
  };

  const start = async () => {
    const at = scopeRef.current;
    if (!transcriber || !at || phaseRef.current !== 'idle') return;
    setNotice(null);
    const settings = await transcriber.settings();
    if (settings && !voiceUsable(settings)) { setSetup(settings); return; }
    setSetup(null);
    at.beforeListen?.();
    setWords([]);
    previewRef.current = null;
    ear.current = await openEar();
    setPhase('listening');
    hearing.current = transcriber.listen({ sessionId: at.sessionId, worldline: at.worldline }, ear.current, {
      text: (piece) => {
        setWords((was) => [...was, piece.text]);
        if (piece.previewId) previewRef.current = piece.previewId;
      },
      error: ({ code, message }) => drop(message, code),
    });
  };

  const finish = (keep: boolean) => {
    if (phaseRef.current !== 'listening') return;
    const heard = hearing.current;
    hearing.current = null;
    release();
    if (!keep) heard?.cancel();
    setPhase(keep ? 'settling' : 'dropping');
    const live = field.current;
    const drained = new Promise<void>((done) => {
      if (!live) done();
      else if (keep) live.settle(done);
      else live.scatter(done);
    });
    const recognised = keep && heard
      ? heard.finish().then(() => null, (failure: { code: string | null; message: string }) => failure)
      : Promise.resolve(null);
    void Promise.all([recognised, drained]).then(([failure]) => {
      field.current = null;
      const text = wordsRef.current.reduce(joinSpoken, '');
      setPhase('idle');
      setWords([]);
      if (keep && text) { scopeRef.current?.onText(text, previewRef.current); setHanded(true); }
      if (failure?.code === 'stt_unavailable') void openSetup(failure.message);
      else if (failure) setNotice(failure.message);
    });
  };

  const download = async () => {
    if (!transcriber) return;
    const next = await transcriber.download();
    if (next) setSetup(next);
  };
  const setFallback = async (enabled: boolean) => {
    if (!transcriber) return;
    const next = await transcriber.setFallback(enabled);
    if (next) setSetup(next);
  };

  // While the model downloads, the setup reads its progress back from GET /api/voice/input.
  const downloading = setup?.local_model.state === 'downloading';
  useEffect(() => {
    if (!downloading || !transcriber) return undefined;
    let live = true;
    const timer = window.setInterval(() => {
      void transcriber.settings().then((next) => { if (live && next) setSetup(next); });
    }, 700);
    return () => { live = false; window.clearInterval(timer); };
  }, [downloading, transcriber]);

  return {
    phase, words, seconds, handed, attach, land, start, finish,
    setup, notice, download, setFallback,
    closeSetup: () => { setSetup(null); setNotice(null); },
    dismissNotice: () => setNotice(null),
    available: Boolean(transcriber && scope),
  };
}

export type VoiceCaptureState = ReturnType<typeof useVoiceCapture>;

/** The field opens to make room for the mound and closes back round the line, instead of jumping. */
export function useStageGrowth(form: RefObject<HTMLElement | null>, phase: Phase) {
  const reduced = useReducedMotion();
  const was = useRef(phase);
  useLayoutEffect(() => {
    const before = was.current;
    was.current = phase;
    const opening = before === 'idle' && phase !== 'idle';
    const closing = before !== 'idle' && phase === 'idle';
    const box = form.current?.querySelector<HTMLElement>('.ws2-field-box');
    const field = box?.querySelector('textarea');
    if ((!opening && !closing) || reduced || !box || !field || typeof box.animate !== 'function') return;
    const rest = `${field.offsetHeight}px`;
    const open = `${Math.max(140, field.offsetHeight)}px`;
    box.animate(
      [{ minHeight: opening ? rest : open }, { minHeight: opening ? open : rest }],
      { duration: opening ? 260 : 340, easing: 'cubic-bezier(.2, .7, .2, 1)' },
    );
  }, [phase, reduced, form]);
}

/** The mic key: inert without a transcriber; a stop square while it hears; three dots while the line settles. */
export function VoiceKey({ voice }: { voice: VoiceCaptureState }) {
  if (!voice.available) {
    return (
      <Tip label="语音输入不可用" side="top">
        <button type="button" className="ws2-bar-key ws2-voice" aria-label="语音输入" aria-disabled="true" data-bar-item="">
          <MicGlyph />
        </button>
      </Tip>
    );
  }
  const on = voice.phase === 'listening';
  const busy = voice.phase === 'settling' || voice.phase === 'dropping';
  return (
    <Tip label={on ? '说完了' : '说一句'} side="top">
      <button
        type="button"
        className={`ws2-bar-key ws2-voice is-live${on ? ' is-on' : ''}${busy ? ' is-busy' : ''}`}
        aria-label="语音输入"
        aria-pressed={on}
        data-bar-item=""
        disabled={busy}
        onClick={() => (on ? voice.finish(true) : void voice.start())}
        onKeyDown={(event) => { if (on && event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); voice.finish(false); } }}
      >
        {on ? <StopGlyph /> : busy ? <BusyGlyph /> : <MicGlyph />}
      </button>
    </Tip>
  );
}

function MicGlyph() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <circle className="hole" cx="10" cy="10" r="8.5" />
      <rect className="mic" x="8" y="5" width="4" height="7" rx="2" />
      <path className="mic" d="M6.4 10.2a3.6 3.6 0 0 0 7.2 0M10 13.8v1.7" />
    </svg>
  );
}

function StopGlyph() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <circle className="hole" cx="10" cy="10" r="8.5" />
      <rect className="stop" x="7" y="7" width="6" height="6" rx="1" />
    </svg>
  );
}

function BusyGlyph() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <circle className="hole" cx="10" cy="10" r="8.5" />
      <circle className="dot" cx="6.6" cy="10" r="1" />
      <circle className="dot" cx="10" cy="10" r="1" />
      <circle className="dot" cx="13.4" cy="10" r="1" />
    </svg>
  );
}

/** Over the field while a line is spoken: the mound, the clock, and the words as they land. */
export function VoiceStage({ voice }: { voice: VoiceCaptureState }) {
  if (voice.phase === 'idle') return null;
  return <StageBody voice={voice} />;
}

function StageBody({ voice }: { voice: VoiceCaptureState }) {
  const stage = useRef<HTMLDivElement>(null);
  const line = useRef<HTMLParagraphElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [before, setBefore] = useState('');
  const { attach } = voice;

  useLayoutEffect(() => {
    // The words take the field's own type and margins, so the line does not move when the field takes it back.
    const field = stage.current?.parentElement?.querySelector('textarea');
    if (field && line.current) {
      const cs = getComputedStyle(field);
      const to = line.current.style;
      to.paddingTop = cs.paddingTop; to.paddingLeft = cs.paddingLeft; to.paddingRight = cs.paddingRight;
      to.fontFamily = cs.fontFamily; to.fontSize = cs.fontSize; to.fontWeight = cs.fontWeight;
      to.lineHeight = cs.lineHeight; to.letterSpacing = cs.letterSpacing;
      setBefore(field.value.replace(/\s+$/, ''));
    }
    attach(canvas.current);
    // Attached once for the life of the stage; the hook lets go of it when the line ends.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const listening = voice.phase === 'listening';
  const clock = `${Math.floor(voice.seconds / 60)}:${String(voice.seconds % 60).padStart(2, '0')}`;
  return (
    <div ref={stage} className={`ws2-voice-stage is-${voice.phase}`} aria-hidden="true">
      <canvas ref={canvas} className="ws2-voice-field" />
      <p ref={line} className="ws2-voice-words">
        {before && <span className="was">{before}</span>}
        {voice.words.map((word, i) => <Heard key={`${i}-${word}`} word={word} land={voice.land} />)}
        {listening && !voice.words.length && !before && <span className="ws2-voice-hint">正在听…</span>}
      </p>
      <span className="ws2-voice-clock"><i />{clock}</span>
    </div>
  );
}

function Heard({ word, land }: { word: string; land: (el: HTMLElement) => void }) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    if (ref.current) land(ref.current);
    // A word lands once, when it is first heard.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <span ref={ref} className="w">{word}</span>;
}

const MB = 1024 * 1024;

/**
 * What voice input needs before it can hear: the local model (downloaded from GitHub or a mirror, each file checked
 * against its SHA-256) or, if the user turns it on, DeepSeek's recognition, which sends the recording to DeepSeek.
 */
export function VoiceSetup({ voice }: { voice: VoiceCaptureState }) {
  const { setup, notice } = voice;
  if (!setup) {
    if (!notice) return null;
    return (
      <p className="ws2-voice-note" role="alert">
        <span>{notice}</span>
        <button type="button" onClick={voice.dismissNotice}>知道了</button>
      </p>
    );
  }
  const model = setup.local_model;
  const fallback = setup.deepseek_asr_fallback;
  const ready = model.state === 'ready' || (fallback.enabled && fallback.available);
  const percent = model.size_bytes ? Math.min(100, Math.round((model.downloaded_bytes / model.size_bytes) * 100)) : 0;
  return (
    <section className="ws2-voice-setup" role="dialog" aria-label="语音识别设置">
      <p className="ws2-voice-setup-lead">
        {notice ?? (ready ? '语音识别可以用了，再按一下麦克风就能说。' : '语音识别还没准备好。')}
      </p>
      <div className="ws2-voice-setup-row">
        <strong>本机识别模型</strong>
        {model.state === 'ready' && <span>已就绪，录音不出本机。</span>}
        {model.state === 'downloading' && (
          <>
            <span>正在下载 {percent}%</span>
            <progress aria-label="模型下载进度" max={100} value={percent} />
          </>
        )}
        {(model.state === 'absent' || model.state === 'failed') && (
          <>
            <span>录音不出本机，约 {Math.round(model.size_bytes / MB)} MB，下载时逐个文件核对校验值。</span>
            <button type="button" onClick={() => void voice.download()}>
              {model.state === 'failed' ? '重新下载' : '下载模型'}
            </button>
          </>
        )}
        {model.state === 'failed' && model.error && <span className="ws2-voice-setup-error" role="alert">{model.error}</span>}
        {model.state !== 'ready' && model.manual_path && (
          <span className="ws2-voice-setup-path">也可以手动放进这个文件夹：<code>{model.manual_path}</code></span>
        )}
      </div>
      {fallback.visible && (
        <label className="ws2-voice-setup-row">
          <input
            type="checkbox"
            checked={fallback.enabled}
            disabled={!fallback.available && !fallback.enabled}
            onChange={(event) => void voice.setFallback(event.target.checked)}
          />
          <strong>本机模型用不了时改用 DeepSeek 转写</strong>
          <span>打开后，录音会发给 DeepSeek 转成文字。</span>
        </label>
      )}
      <button type="button" className="ws2-voice-setup-close" onClick={voice.closeSetup}>关闭</button>
    </section>
  );
}
