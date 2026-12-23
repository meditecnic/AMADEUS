import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { Tip } from '../Tip';
import { refreshCapabilities, type CapabilityHint } from '../capabilities';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { joinSpoken, openEar, VoiceSettingsError, voiceUsable, type Ear, type Hearing, type Transcriber, type VoiceInputSettings } from './voice';
import { createVoiceField, type VoiceField } from './voiceField';
import './voice.css';

type Phase = 'idle' | 'listening' | 'settling' | 'dropping';

export interface VoiceScope {
  sessionId: string;
  worldline: 'steins_gate' | 'beta';
  /** The draft a line belongs to; when it changes mid-line, the line is dropped and the mic let go. */
  draftKey: string;
  /** A line goes to the draft it was spoken in, which may no longer be the one on screen. */
  onText: (text: string, previewId: string | null, draftKey: string) => void;
  setupBlocked?: boolean;
  beforeListen?: () => void;
  capability?: CapabilityHint;
}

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
  const heardRef = useRef<string[]>([]);
  const previewRef = useRef<string | null>(null);
  const phaseRef = useRef<Phase>('idle');
  const run = useRef(0);
  const opening = useRef(false);
  const spokenIn = useRef<string | null>(null);
  const reduced = useReducedMotion();
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const moveTo = (next: Phase) => { phaseRef.current = next; setPhase(next); };

  const release = () => {
    ear.current?.close(); ear.current = null;
  };
  const abandon = () => {
    run.current += 1;
    opening.current = false;
    hearing.current?.cancel(); hearing.current = null;
    release();
    field.current?.stop(); field.current = null;
    heardRef.current = [];
  };
  useEffect(() => () => abandon(), []);

  const draftKey = scope?.draftKey ?? null;
  useEffect(() => {
    if (!opening.current && phaseRef.current !== 'listening') return;
    abandon();
    moveTo('idle');
    setWords([]);
  }, [draftKey]);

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
    if (!transcriber) { setNotice(message ?? '语音输入现在连不上本地服务。'); return; }
    try {
      const settings = await transcriber.settings();
      if (settings) { setSetup(settings); setNotice(message); } else setNotice(message ?? '语音输入现在连不上本地服务。');
    } catch (err) {
      setNotice(err instanceof VoiceSettingsError ? err.message : (message ?? '语音输入现在连不上本地服务。'));
    }
  };

  const drop = (message: string | null, code: string | null) => {
    hearing.current = null;
    release();
    field.current?.stop(); field.current = null;
    moveTo('idle');
    setWords([]);
    if (code === 'stt_unavailable') void openSetup(message);
    else setNotice(message);
  };

  const start = async () => {
    const at = scopeRef.current;
    if (!transcriber || !at || phaseRef.current !== 'idle' || opening.current) return;
    opening.current = true;
    const mine = ++run.current;
    const stale = () => mine !== run.current;
    try {
      setNotice(null);
      const settings = await transcriber.settings();
      if (stale()) return;
      if (!settings) { setNotice('语音输入现在连不上本地服务。'); return; }
      if (!voiceUsable(settings)) { setSetup(settings); return; }
      setSetup(null);
      scopeRef.current?.beforeListen?.();
      heardRef.current = [];
      setWords([]);
      previewRef.current = null;
      const opened = await openEar();
      if (stale()) { opened?.close(); return; }
      if (!opened) { setNotice('麦克风打不开。看看麦克风接好没有，系统里是否允许 Amadeus 使用它。'); return; }
      ear.current = opened;
      spokenIn.current = at.draftKey;
      moveTo('listening');
      hearing.current = transcriber.listen({ sessionId: at.sessionId, worldline: at.worldline }, opened, {
        text: (piece) => {
          if (stale()) return;
          if (piece.partial) {
            setWords([...heardRef.current, piece.text]);
            return;
          }
          heardRef.current = [...heardRef.current, piece.text];
          setWords(heardRef.current);
          if (piece.previewId) previewRef.current = piece.previewId;
        },
        error: ({ code, message }) => { if (!stale()) drop(message, code); },
      });
    } catch (err) {
      if (!stale()) {
        drop(
          err instanceof VoiceSettingsError ? err.message : '语音输入没能打开，再按一下试试。',
          err instanceof VoiceSettingsError ? err.code : null,
        );
      }
    } finally {
      if (!stale()) opening.current = false;
    }
  };

  const finish = (keep: boolean) => {
    if (phaseRef.current !== 'listening') return;
    const heard = hearing.current;
    hearing.current = null;
    release();
    if (!keep) heard?.cancel();
    moveTo(keep ? 'settling' : 'dropping');
    const mine = run.current;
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
      if (mine !== run.current) return;
      field.current = null;
      const text = heardRef.current.reduce(joinSpoken, '');
      heardRef.current = [];
      moveTo('idle');
      setWords([]);
      if (keep && text && spokenIn.current) { scopeRef.current?.onText(text, previewRef.current, spokenIn.current); setHanded(true); }
      if (failure?.code === 'stt_unavailable') void openSetup(failure.message);
      else if (failure) setNotice(failure.message);
    });
  };

  const setupVersion = useRef(0);
  const closeSetup = useCallback(() => {
    setupVersion.current += 1;
    setSetup(null);
    setNotice(null);
  }, []);
  const setupBlocked = scope?.setupBlocked;
  useEffect(() => {
    if (!setup) return;
    if (setupBlocked) { closeSetup(); return; }
    const dismiss = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      closeSetup();
    };
    window.addEventListener('keydown', dismiss);
    return () => window.removeEventListener('keydown', dismiss);
  }, [setup, setupBlocked, closeSetup]);

  const download = async () => {
    if (!transcriber) return;
    const version = setupVersion.current;
    try {
      const next = await transcriber.download();
      if (next && version === setupVersion.current) setSetup(next);
      refreshCapabilities();
    } catch (err) {
      if (version === setupVersion.current && err instanceof VoiceSettingsError) { setSetup(null); setNotice(err.message); }
    }
  };
  const setFallback = async (enabled: boolean) => {
    if (!transcriber) return;
    const version = setupVersion.current;
    try {
      const next = await transcriber.setFallback(enabled);
      if (next && version === setupVersion.current) setSetup(next);
      refreshCapabilities();
    } catch (err) {
      if (version === setupVersion.current && err instanceof VoiceSettingsError) { setSetup(null); setNotice(err.message); }
    }
  };

  const downloading = setup?.local_model.state === 'downloading';
  useEffect(() => {
    if (!downloading || !transcriber) return undefined;
    let live = true;
    const timer = window.setInterval(() => {
      void transcriber.settings().then(
        (next) => { if (live && next) setSetup(next); },
        (err) => { if (live && err instanceof VoiceSettingsError) { setSetup(null); setNotice(err.message); } },
      );
    }, 700);
    return () => { live = false; window.clearInterval(timer); refreshCapabilities(); };
  }, [downloading, transcriber]);

  return {
    phase, words, seconds, handed, attach, land, start, finish,
    setup, notice, download, setFallback,
    closeSetup,
    dismissNotice: () => setNotice(null),
    available: Boolean(transcriber && scope),
    capability: scope?.capability ?? null,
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

export function useHandedLineInView(form: RefObject<HTMLElement | null>, handed: boolean) {
  useLayoutEffect(() => {
    const field = handed ? form.current?.querySelector('textarea') : null;
    if (field) field.scrollTop = field.scrollHeight;
  }, [handed, form]);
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
  const unready = voice.capability !== null && !voice.capability.usable;
  const idleLabel = unready ? `语音输入：${voice.capability!.text}。按一下去准备` : '说一句';
  return (
    <Tip label={on ? '说完了' : idleLabel} side="top">
      <button
        type="button"
        className={`ws2-bar-key ws2-voice is-live${on ? ' is-on' : ''}${busy ? ' is-busy' : ''}${unready && !on && !busy ? ' is-unready' : ''}`}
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
    const box = stage.current?.parentElement;
    const field = box?.querySelector('textarea');
    if (field && line.current) {
      const cs = getComputedStyle(field);
      const to = line.current.style;
      to.paddingTop = cs.paddingTop; to.paddingBottom = cs.paddingBottom; to.paddingLeft = cs.paddingLeft; to.paddingRight = cs.paddingRight;
      to.fontFamily = cs.fontFamily; to.fontSize = cs.fontSize; to.fontWeight = cs.fontWeight;
      to.lineHeight = cs.lineHeight; to.letterSpacing = cs.letterSpacing;
      setBefore(field.value.replace(/\s+$/, ''));
    }
    attach(canvas.current);
    return () => { box?.style.removeProperty('--voice-h'); };
    // Attached once for the life of the stage; the hook lets go of it when the line ends.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const growUpToFieldMaxAndShowNewest = () => {
    const box = stage.current?.parentElement;
    const words = line.current;
    const field = box?.querySelector('textarea');
    if (!box || !words || !field) return;
    if (words.scrollHeight > words.clientHeight) {
      const most = parseFloat(getComputedStyle(field).maxHeight) || words.clientHeight;
      box.style.setProperty('--voice-h', `${Math.min(words.scrollHeight, most)}px`);
    }
    words.scrollTop = words.scrollHeight - words.clientHeight;
    words.classList.toggle('is-over', words.scrollTop > 0);
  };
  useLayoutEffect(growUpToFieldMaxAndShowNewest, [before]);
  const place = (el: HTMLElement) => { growUpToFieldMaxAndShowNewest(); voice.land(el); };

  const listening = voice.phase === 'listening';
  const clock = `${Math.floor(voice.seconds / 60)}:${String(voice.seconds % 60).padStart(2, '0')}`;
  return (
    <div ref={stage} className={`ws2-voice-stage is-${voice.phase}`} aria-hidden="true">
      <canvas ref={canvas} className="ws2-voice-field" />
      <p ref={line} className="ws2-voice-words">
        {before && <span className="was">{before}</span>}
        {voice.words.map((word, i) => <Heard key={i} word={word} land={place} />)}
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
  const ready = voiceUsable(setup);
  const runtimeMissing = model.runtime === 'missing';
  const percent = model.size_bytes ? Math.min(100, Math.round((model.downloaded_bytes / model.size_bytes) * 100)) : 0;
  return (
    <section className="ws2-voice-setup" role="dialog" aria-label="语音识别设置">
      <p className="ws2-voice-setup-lead">
        {notice ?? (ready ? '语音识别可以用了，再按一下麦克风就能说。' : '语音识别还没准备好。')}
      </p>
      <div className="ws2-voice-setup-row">
        <strong>本机识别模型</strong>
        {model.state === 'ready' && !runtimeMissing && <span>已就绪，录音不出本机。</span>}
        {runtimeMissing && (
          <span>{model.state === 'ready' ? '模型文件在，但' : ''}本机缺语音识别运行库，本机转写用不了。重新安装 Amadeus 能补上。</span>
        )}
        {model.state === 'downloading' && !runtimeMissing && (
          <>
            <span>正在下载 {percent}%</span>
            <progress aria-label="模型下载进度" max={100} value={percent} />
          </>
        )}
        {(model.state === 'absent' || model.state === 'failed') && !runtimeMissing && (
          <>
            <span>录音不出本机，约 {Math.round(model.size_bytes / MB)} MB，下载时逐个文件核对校验值。</span>
            <button type="button" onClick={() => void voice.download()}>
              {model.state === 'failed' ? '重新下载' : '下载模型'}
            </button>
          </>
        )}
        {!runtimeMissing && model.state === 'failed' && model.error && <span className="ws2-voice-setup-error" role="alert">{model.error}</span>}
        {!runtimeMissing && model.state !== 'ready' && model.manual_path && (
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
