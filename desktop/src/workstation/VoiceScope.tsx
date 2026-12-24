import { useEffect, useRef, type PointerEvent } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import type { PresenceState } from './PresenceIndicator';
import { Tip } from './Tip';
import { VolumeNumber } from './VolumeNumber';
import { voiceEnvelope, voiceHeard } from './voiceEnvelope';

const WIDTH = 276;
const HEIGHT = 26;
const MID = HEIGHT / 2;
const POINTS = 72;
/** One sample enters under her name every so many ms and runs along the line to its end. */
const STEP_MS = 32;
/** A thought: one small swing every this many samples. */
const THOUGHT_EVERY = 84;

const clamp = (v: number) => Math.max(0, Math.min(1, v));
const thought = (k: number) => (k < 12 ? 0.5 * Math.sin((k / 12) * Math.PI * 2) * Math.sin((k / 12) * Math.PI) : 0);
/** With reduced motion the state is a drawing that holds still. */
const STILL: Partial<Record<PresenceState, (i: number) => number>> = {
  thinking: (i) => thought(i - 24),
  voicing: (i) => 0.12 * Math.sin(i * 2.2),
  speaking: (i) => 0.6 * Math.sin(i * 1.9) * (0.55 + 0.45 * Math.sin(i * 0.37)),
};

/** The line from under her name to where the volume ends, bent by `at` and tied down at both ends. `on`: how far the
 *  samples have moved on towards the next place. */
function linePath(at: (i: number) => number, lit: number, on = 0): string {
  if (lit * WIDTH < 1) return '';
  let d = '';
  for (let i = 0; i <= POINTS + 1; i += 1) {
    const place = Math.max(0, Math.min(POINTS, i - 1 + on));
    const tied = Math.min(1, place / 5, (POINTS - place) / 5);
    d += `${i ? 'L' : 'M'}${((place / POINTS) * lit * WIDTH).toFixed(1)} ${(MID - at(i) * tied * (MID - 2)).toFixed(2)}`;
  }
  return d;
}

/** The hairline under her name is her voice. How far it is lit is the volume; what runs along it is how she is:
 *  a swing now and then while she thinks, a tremor before she speaks, the voice itself while she does (the envelope
 *  the lips read). It goes dark when she is muted or the link is down. While she is quiet, typing leaves a faint
 *  blip — she hears the keys.
 *  Drag, wheel and arrows set the volume; click / Enter / M mutes (level kept for restore); ■ stops the sentence. */
export function VoiceScope({ state, volume, muted, speaking, stoppable = speaking, onVolume, onToggleMute, onStop }: {
  state: PresenceState;
  volume: number;
  muted: boolean;
  speaking: boolean;
  /** There is a voice to stop, even between two of its sentences. */
  stoppable?: boolean;
  onVolume: (v: number) => void;
  onToggleMute: () => void;
  onStop: () => void;
}) {
  const reducedMotion = useReducedMotion();
  const lineRef = useRef<SVGPathElement>(null);
  const endRef = useRef<SVGGElement>(null);
  const linked = state !== 'offline' && state !== 'connecting';
  const act: PresenceState = speaking ? 'speaking' : state;
  const lit = muted || !linked ? 0 : volume;
  const shown = useRef({ lit, end: volume });
  const wave = useRef<number[]>(Array(POINTS + 2).fill(0));

  useEffect(() => {
    const at = shown.current;
    const draw = (sample: (i: number) => number, on?: number) => {
      lineRef.current?.setAttribute('d', linePath(sample, at.lit, on));
      endRef.current?.setAttribute('transform', `translate(${(at.end * WIDTH).toFixed(1)} ${MID})`);
    };
    if (reducedMotion) {
      at.lit = lit;
      at.end = volume;
      draw(STILL[act] ?? (() => 0));
      return;
    }
    const samples = wave.current;
    const busy = act === 'speaking' || act === 'thinking' || act === 'voicing';
    let raf = 0;
    let running = false;
    let last = 0;
    let between = 0;
    let phase = 0;
    const next = () => {
      phase += 1;
      const heard = voiceHeard.get() * 0.3 * Math.sin(phase * 2.7);
      if (act === 'thinking') return thought(phase % THOUGHT_EVERY) + heard;
      if (act === 'voicing') return 0.12 * Math.sin(phase * 2.2) * (0.55 + 0.45 * Math.sin(phase * 0.16)) + heard;
      if (act !== 'speaking') return heard;
      // RMS is small (≈0–0.3); lift it, then give it a carrier so it reads as a waveform rather than a bar.
      return Math.min(1, voiceEnvelope.get() * 5) * Math.sin(phase * 1.9) * (0.7 + 0.3 * Math.random()) + heard;
    };
    const tick = (t: number) => {
      const dt = Math.min(100, last ? t - last : 16);
      last = t;
      const ease = 1 - Math.exp(-dt / 55);
      at.lit += (lit - at.lit) * ease;
      at.end += (volume - at.end) * ease;
      const moving = Math.abs(lit - at.lit) > 0.001 || Math.abs(volume - at.end) > 0.001;
      if (!moving) { at.lit = lit; at.end = volume; }
      between += dt / STEP_MS;
      while (between >= 1) {
        between -= 1;
        samples.pop();
        samples.unshift(next());
      }
      draw((i) => samples[i], between);
      running = busy || moving || voiceHeard.get() > 0.002 || samples.some((v) => Math.abs(v) > 0.004);
      if (running) raf = requestAnimationFrame(tick);
    };
    const start = () => {
      if (running) return;
      running = true;
      last = 0;
      raf = requestAnimationFrame(tick);
    };
    start();
    const stopListening = voiceHeard.on('change', (v) => { if (v > 0.002) start(); });
    return () => { cancelAnimationFrame(raf); stopListening(); };
  }, [act, lit, volume, reducedMotion]);

  const pct = Math.round(volume * 100);
  // Reaching for the volume while she is muted lets her speak again.
  const quiet = useRef(muted);
  quiet.current = muted;
  const set = (value: number) => {
    if (quiet.current) { quiet.current = false; onToggleMute(); }
    onVolume(Math.round(clamp(value) * 100) / 100);
  };
  const step = (delta: number) => set(volume + delta);

  // A press that travels sets the volume; one that does not is the click that mutes.
  const press = useRef<{ x: number; dragged: boolean } | null>(null);
  const drag = (e: PointerEvent<HTMLDivElement>) => {
    const from = press.current;
    if (!from || !e.buttons) return;
    if (!from.dragged && Math.abs(e.clientX - from.x) < 4) return;
    from.dragged = true;
    const box = e.currentTarget.getBoundingClientRect();
    set((e.clientX - box.left) / box.width);
  };

  return (
    <div className={`ws2-scope${muted ? ' muted' : ''}`} data-presence={act}>
      <Tip label="拖动、滚轮或方向键调音量 · 点击静音" side="top" align="end">
      <div
        className="ws2-scope-body"
        role="slider"
        tabIndex={0}
        aria-label="角色语音音量"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-valuetext={muted ? `静音（${pct}%）` : `${pct}%`}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          press.current = { x: e.clientX, dragged: false };
          e.currentTarget.setPointerCapture?.(e.pointerId);
        }}
        onPointerMove={drag}
        onClick={() => {
          const dragged = press.current?.dragged;
          press.current = null;
          if (!dragged) onToggleMute();
        }}
        onWheel={(e) => { e.preventDefault(); step(e.deltaY < 0 ? 0.05 : -0.05); }}
        onKeyDown={(e) => {
          if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); step(0.05); }
          else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); step(-0.05); }
          else if (e.key === 'Home') { e.preventDefault(); set(0); }
          else if (e.key === 'End') { e.preventDefault(); set(1); }
          else if (e.key === 'Enter' || e.key === ' ' || e.key.toLowerCase() === 'm') { e.preventDefault(); onToggleMute(); }
        }}
      >
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width={WIDTH} height={HEIGHT} aria-hidden="true">
          {/* The link is down: the line is cut. */}
          <path className="base" d={state === 'offline' ? `M0 ${MID}H120l5 -4M151 ${MID + 4}l5 -4H${WIDTH}` : `M0 ${MID}H${WIDTH}`} />
          <path className="lit" ref={lineRef} />
          <g className="end" ref={endRef}><path d={muted ? 'M-3.5 -3.5L3.5 3.5M3.5 -3.5L-3.5 3.5' : 'M0 -4V4'} /></g>
        </svg>
      </div>
      </Tip>
      {muted
        ? <span className="ws2-scope-val" aria-hidden="true">静音</span>
        : <VolumeNumber className="ws2-scope-val" value={pct} onChange={(v) => onVolume(v / 100)} label="角色语音音量（0–100）" />}
      {stoppable && (
        <Tip label="停止本句" side="top">
          <button type="button" className="ws2-scope-stop" aria-label="停止本句" onClick={onStop}>
            <i aria-hidden="true" />
          </button>
        </Tip>
      )}
    </div>
  );
}
