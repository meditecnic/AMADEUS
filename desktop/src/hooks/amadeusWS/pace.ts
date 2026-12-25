import type { ChatServerMessage } from '../../protocol.generated';

/**
 * Lets her sentences onto the screen at the speed they are read or heard. The network brings a whole reply in one
 * burst; held back, a sentence has not been said yet, so a person who breaks in really does cut it off.
 */

const BREATH_MS = 240;
const READ_MS = 55;
const LONGEST_MS = 2400;
/** After 「……」, hers or the one the next sentence starts with. */
const TRAILING_OFF_MS = 600;
/** Before the reply counts as over and its marks appear. */
const QUIET_MS = 600;
/** How long a sentence waits for a voice that has nothing to play before it appears without it. */
const VOICE_LATE_MS = 1200;
const LOOK_AGAIN_MS = 120;

const MARKS = /[\s、。，．！？!?…「」『』（）()―—]/g;

const hesitates = (before: string, next: string) => /…[\s」』）]*$/.test(before) || /^[\s「『（]*…/.test(next);

/** The silence her voice leaves between two sentences, beyond what the recordings bring along. */
export const silenceBetween = (before = '', next = '') => (hesitates(before, next) ? TRAILING_OFF_MS : 0);

/** The time between a sentence and the next: about as long as reading the first one takes. */
export function beat(before: string, next: string): number {
  const read = Math.min(BREATH_MS + before.replace(MARKS, '').length * READ_MS, LONGEST_MS);
  return read + silenceBetween(before, next);
}

type Turn = { id: string; conversationId: string; shown: number; last: { ja: string; at: number }; voiceAt: number | null };
export type Pace = ReturnType<typeof createPace>;

const OPENERS = new Set(['turn.started', 'session.ready', 'conversation.switched', 'worldline.switched']);
const IN_LINE = new Set([
  'segment.ready', 'turn.completed', 'turn.history_saved', 'turn.cancelled', 'turn.translation_repaired',
  'memory.referenced', 'memory.recorded',
]);

export function createPace({ deliver, speaking, voiced, now = () => performance.now() }: {
  deliver: (frame: ChatServerMessage) => void;
  /** Something of this turn is being heard, or about to be. */
  speaking: (turnId: string) => boolean;
  voiced: () => boolean;
  now?: () => number;
}) {
  let turn: Turn | null = null;
  let held: ChatServerMessage[] = [];
  let timer: number | undefined;
  let paused = false;

  const belongs = (frame: ChatServerMessage) => turn !== null && (
    frame.type === 'status'
    || (frame.type === 'conversation.turn_state' && frame.conversation_id === turn.conversationId)
    || (IN_LINE.has(frame.type) && 'turn_id' in frame && frame.turn_id === turn.id));

  /** How long the frame at the head still has to wait. */
  const wait = (frame: ChatServerMessage) => {
    if (!turn?.shown) return 0;
    const since = now() - turn.last.at;
    if (frame.type !== 'segment.ready') return frame.type === 'turn.completed' ? QUIET_MS - since : 0;
    const waiting = held.filter((item) => item.type === 'segment.ready').length;
    // Nobody waits at reading speed for a long answer: the more there is, the closer it comes.
    const due = beat(turn.last.ja, frame.ja) * Math.max(0.4, Math.min(1, 4 / waiting)) - since;
    if (!voiced()) return document.hidden ? 0 : due;
    if (speaking(turn.id)) {
      turn.voiceAt = now();
      return LOOK_AGAIN_MS;
    }
    if (turn.voiceAt === null && turn.shown > 1) return due;
    return Math.max(due, VOICE_LATE_MS - (now() - (turn.voiceAt ?? turn.last.at)));
  };

  const release = () => {
    const frame = held.shift()!;
    if (frame.type === 'segment.ready' && turn) {
      turn.shown += 1;
      turn.last = { ja: frame.ja, at: now() };
    }
    deliver(frame);
  };

  const run = () => {
    window.clearTimeout(timer);
    timer = undefined;
    while (held.length && !paused) {
      const ms = wait(held[0]);
      if (ms > 0) {
        timer = window.setTimeout(run, ms);
        return;
      }
      release();
    }
  };

  const flush = () => {
    window.clearTimeout(timer);
    paused = false;
    while (held.length) release();
    turn = null;
  };

  return {
    take(frame: ChatServerMessage) {
      if (OPENERS.has(frame.type)) {
        flush();
        if (frame.type === 'turn.started') {
          turn = { id: frame.turn_id, conversationId: frame.conversation_id, shown: 0, last: { ja: '', at: 0 }, voiceAt: null };
        }
        deliver(frame);
        return;
      }
      // A subtitle waits only as long as its sentence.
      const waits = frame.type === 'segment.translated'
        ? held.some((item) => item.type === 'segment.ready' && item.turn_id === frame.turn_id && item.segment_id === frame.segment_id)
        : belongs(frame);
      if (!waits) {
        deliver(frame);
        return;
      }
      if (frame.type === 'segment.translated') {
        const own = held.findIndex((item) => item.type === 'segment.ready' && item.segment_id === frame.segment_id);
        held.splice(own + 1, 0, frame);
        return;
      }
      held.push(frame);
      if (timer === undefined) run();
    },
    /** She has begun to say this sentence, so it is time for it on the screen. */
    reached(turnId: string, segmentId: number) {
      if (paused || turn?.id !== turnId) return;
      while (held.some((frame) => frame.type === 'segment.ready' && frame.segment_id <= segmentId)) release();
      run();
    },
    /** The person has sent a line into the reply: nothing more appears until it is known whether it was taken. */
    pause() {
      paused = true;
      window.clearTimeout(timer);
      timer = undefined;
    },
    resume() {
      paused = false;
      run();
    },
    /** The reply ends with what is on the screen. Returns what had come beyond her words. */
    drop(): ChatServerMessage[] {
      window.clearTimeout(timer);
      timer = undefined;
      const rest = held.filter((frame) => frame.type === 'turn.completed' || frame.type === 'conversation.turn_state');
      held = [];
      turn = null;
      paused = false;
      return rest;
    },
    flush,
  };
}
