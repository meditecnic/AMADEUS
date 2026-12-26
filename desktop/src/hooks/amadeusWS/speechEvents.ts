import type { SpeechEvent, SpeechScope } from './speechCoordinator';

type RecordingEvent = Pick<SpeechEvent, 'version' | 'worldline' | 'at'> & { voiceId: string } & (
  | { kind: 'turn.unsaved' }
  | (Pick<SpeechScope, 'conversationId' | 'identityMode'> & {
    kind: 'turn.saved';
    messageId: number;
    turnId?: string;
    generation?: number;
    segmentIds?: number[];
  })
);

type Listener = (event: SpeechEvent | RecordingEvent) => void;
const listeners = new Set<Listener>();

/** Local timing and identifiers only. A recording can outlive its original message. */
export function subscribeSpeech(listener: Listener) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function publishSpeech(event: SpeechEvent | RecordingEvent) {
  for (const listener of listeners) {
    try { listener(event); } catch { /* A diagnostic observer cannot interrupt playback. */ }
  }
}
