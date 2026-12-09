import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { Tip } from '../Tip';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { openEar, type Ear, type Transcriber } from './voice';
import { paintPile } from './voicePile';
import './voice.css';

type Phase = 'idle' | 'listening' | 'settling';

/**
 * Speaking a line (design session 12-09, prototype only — see voice.ts). The mic key starts listening: the text area
 * gives way to the heap of sound (voicePile.ts) and the words she hears lift out of it into the line, sharpening as
 * they land. The key again, or Enter, ends it: the heap falls into one rule and the words go into the field, ready to
 * send. Esc drops them. Without a transcriber the key is the engraved, inert hole it always was.
 */
export function useVoiceCapture(transcriber: Transcriber | null, worldline: 'steins_gate' | 'beta', onText: (text: string) => void) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [words, setWords] = useState<string[]>([]);
  const ear = useRef<Ear | null>(null);
  const stopHearing = useRef<(() => void) | null>(null);
  const pile = useRef<ReturnType<typeof paintPile> | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const wordsRef = useRef<string[]>([]);
  wordsRef.current = words;
  const reduced = useReducedMotion();
  const onTextRef = useRef(onText);
  onTextRef.current = onText;

  const release = () => {
    stopHearing.current?.(); stopHearing.current = null;
    ear.current?.close(); ear.current = null;
  };
  useEffect(() => () => { release(); pile.current?.stop(); }, []);

  useEffect(() => {
    // No layout (a test DOM): nothing to paint, and no canvas context is asked for.
    if (phase !== 'listening' || !canvasRef.current?.clientWidth || !ear.current) return undefined;
    pile.current = paintPile(canvasRef.current, worldline === 'beta' ? 'nixie' : 'chalk', ear.current.analyser, reduced);
    return undefined;
  }, [phase, worldline, reduced]);

  const start = async () => {
    if (!transcriber || phase !== 'idle') return;
    setWords([]);
    ear.current = await openEar();
    setPhase('listening');
    stopHearing.current = transcriber.start((piece) => setWords((was) => [...was, piece]));
  };
  const finish = (keep: boolean) => {
    if (phase !== 'listening') return;
    release();
    setPhase('settling');
    pile.current?.settle();
    const text = wordsRef.current.join('');
    window.setTimeout(() => {
      pile.current?.stop(); pile.current = null;
      setPhase('idle');
      setWords([]);
      if (keep && text) onTextRef.current(text);
    }, reduced ? 0 : 700);
  };

  return { phase, words, canvasRef, start, finish, available: Boolean(transcriber) };
}

export type VoiceCaptureState = ReturnType<typeof useVoiceCapture>;

/** The mic key: inert without a transcriber; a lit key with a level ring while listening. */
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
  return (
    <Tip label={on ? '说完了' : '说一句'} side="top">
      <button
        type="button"
        className={`ws2-bar-key ws2-voice is-live${on ? ' is-on' : ''}`}
        aria-label="语音输入"
        aria-pressed={on}
        data-bar-item=""
        disabled={voice.phase === 'settling'}
        onClick={() => (on ? voice.finish(true) : void voice.start())}
        onKeyDown={(event) => { if (on && event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); voice.finish(false); } }}
      >
        <MicGlyph />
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

/** Over the text area while listening: the heap, and the words lifting out of it. */
export function VoiceStage({ voice }: { voice: VoiceCaptureState }) {
  if (voice.phase === 'idle') return null;
  return (
    <div
      className={`ws2-voice-stage is-${voice.phase}`}
      aria-hidden="true"
      // The words land exactly where the field's own text starts.
      ref={(el) => {
        const field = el?.parentElement?.querySelector('textarea');
        if (el && field) el.style.setProperty('--text-in', getComputedStyle(field).paddingLeft);
      }}
    >
      <canvas ref={voice.canvasRef} className="ws2-voice-pile" />
      <p className="ws2-voice-words">
        {voice.words.map((word, i) => (
          <span key={`${i}-${word}`} style={{ '--d': `${(i * 37) % 60}ms` } as CSSProperties}>{word}</span>
        ))}
        {voice.phase === 'listening' && <i className="ws2-voice-caret" />}
      </p>
    </div>
  );
}
