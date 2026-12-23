import { useEffect, useRef } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { voiceEnvelope } from './voiceEnvelope';

/** The conversation she is speaking in, seen from another one: its node on the spine moves with her voice. */
export function VoiceNode() {
  const ref = useRef<HTMLSpanElement>(null);
  const reducedMotion = useReducedMotion();
  useEffect(() => (reducedMotion ? undefined : voiceEnvelope.on('change', (level) => {
    ref.current?.style.setProperty('--v', Math.min(1, level * 5).toFixed(2));
  })), [reducedMotion]);
  return <span ref={ref} className="ws2-voice-node" aria-hidden="true"><i /><i /><i /><i /></span>;
}
