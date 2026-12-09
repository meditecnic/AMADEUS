import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { Tip } from '../Tip';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { openEar, type Ear, type Transcriber } from './voice';
import { createVoiceField, type VoiceField } from './voiceField';
import './voice.css';

type Phase = 'idle' | 'listening' | 'settling' | 'dropping';

/**
 * Speaking a line (design session 12-09, prototype only — see voice.ts). The mic key starts listening: the field gives
 * way to the mound of sound (voiceField.ts), a clock starts in its corner, and each word she hears is carried out of
 * the mound onto the line. The key again, or Enter, ends it: the mound drains into the floor, a light runs along it to
 * the send key, and the words stay in the field, ready to send. Esc drops them. Without a transcriber the key is the
 * engraved, inert hole it always was.
 */
export function useVoiceCapture(transcriber: Transcriber | null, worldline: 'steins_gate' | 'beta', onText: (text: string) => void) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [words, setWords] = useState<string[]>([]);
  const [seconds, setSeconds] = useState(0);
  const [handed, setHanded] = useState(false);
  const ear = useRef<Ear | null>(null);
  const stopHearing = useRef<(() => void) | null>(null);
  const field = useRef<VoiceField | null>(null);
  const wordsRef = useRef<string[]>([]);
  wordsRef.current = words;
  const phaseRef = useRef<Phase>('idle');
  phaseRef.current = phase;
  const reduced = useReducedMotion();
  const onTextRef = useRef(onText);
  onTextRef.current = onText;

  const release = () => {
    stopHearing.current?.(); stopHearing.current = null;
    ear.current?.close(); ear.current = null;
  };
  useEffect(() => () => { release(); field.current?.stop(); }, []);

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

  const start = async () => {
    if (!transcriber || phaseRef.current !== 'idle') return;
    setWords([]);
    ear.current = await openEar();
    setPhase('listening');
    stopHearing.current = transcriber.start((piece) => setWords((was) => [...was, piece]));
  };
  const finish = (keep: boolean) => {
    if (phaseRef.current !== 'listening') return;
    release();
    const text = wordsRef.current.join('');
    const close = () => {
      field.current = null;
      setPhase('idle');
      setWords([]);
      if (keep && text) { onTextRef.current(text); setHanded(true); }
    };
    setPhase(keep ? 'settling' : 'dropping');
    const live = field.current;
    if (!live) { close(); return; }
    if (keep) live.settle(close);
    else live.scatter(close);
  };

  return { phase, words, seconds, handed, attach, land, start, finish, available: Boolean(transcriber) };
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
      <Tip label="语音输入 · 阶段 2 开放" side="top">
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
