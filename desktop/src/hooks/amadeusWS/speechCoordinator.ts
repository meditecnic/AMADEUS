import type { AmadeusEmotion } from '../../workstation/emotion';
import type { ChatTurnStarted, IdentityMode, Worldline } from '../../protocol.generated';
import type { SpeechWindow } from './speechGate';

export type SpeechScope = Readonly<{
  worldline: Worldline;
  identityMode: IdentityMode;
  conversationId: string;
  turnId: string;
  generation: number;
}>;

export type SpeechEvent = SpeechScope & {
  version: 1;
  kind: 'turn.started' | 'segment.generated' | 'segment.visible' | 'subtitle.received' | 'subtitle.visible'
    | 'audio.ready' | 'audio.started' | 'audio.ended' | 'audio.failed' | 'turn.stop_requested'
    | 'turn.stopped' | 'turn.interrupted' | 'turn.failed';
  at: number;
  segmentId?: number;
  reason?: string;
  said?: number;
  heard?: number;
};

export type SpeechSource = {
  conversationId: string;
  turnId: string;
  ja?: string;
  onStarted?: () => void;
  onEnded?: () => void;
  onSkipped?: () => void;
};

type Frame = Pick<ChatTurnStarted, 'turn_id' | 'generation' | 'conversation_id'>;

/** One turn owns the audio callbacks even when a different conversation is on screen. */
export class SpeechCoordinator {
  private generated = new Map<number, AmadeusEmotion | undefined>();
  private emotion?: AmadeusEmotion;
  private subtitles = new Set<number>();
  private ready = new Set<number>();
  private failed = new Set<number>();
  private waiting = new Set<number>();
  private count = 0;
  private started = 0;
  private ended = 0;
  private heard = 0;
  private playing = false;
  private timer?: number;
  private held = false;
  private closed = false;
  private complete = false;

  constructor(
    readonly scope: SpeechScope,
    private voiced: boolean,
    private readonly show: (view: SpeechWindow | null) => void,
    private readonly publish: (event: SpeechEvent) => void,
    private readonly cancelAudio: () => void,
  ) {
    this.record('turn.started');
    this.show(null);
  }

  matches(frame: Frame) {
    return frame.turn_id === this.scope.turnId && frame.generation === this.scope.generation
      && (frame.conversation_id || 'draft') === this.scope.conversationId;
  }

  private record(kind: SpeechEvent['kind'], segmentId?: number, reason?: string) {
    const boundary = kind === 'turn.stop_requested' ? this.boundary(reason === 'cut_in') : undefined;
    this.publish({ version: 1, ...this.scope, kind, at: performance.now(), segmentId, reason, ...boundary });
  }

  generate(id: number, emotion?: AmadeusEmotion) {
    if (this.closed || this.complete || this.generated.has(id)) return false;
    this.generated.set(id, emotion);
    this.record('segment.generated', id);
    this.advance();
    return true;
  }

  translate(id: number) {
    if (this.closed || this.subtitles.has(id) || !this.generated.has(id)) return false;
    this.subtitles.add(id);
    this.record('subtitle.received', id);
    if (id < this.count) this.record('subtitle.visible', id);
    return true;
  }

  audio(id: number, ja?: string): SpeechSource | undefined {
    if (!this.voiced || this.closed || this.complete || this.ready.has(id) || this.failed.has(id)) return;
    this.ready.add(id);
    this.waiting.add(id);
    this.record('audio.ready', id);
    this.advance();
    const { conversationId, turnId } = this.scope;
    return {
      conversationId, turnId, ja,
      onStarted: () => {
        if (this.closed || !this.waiting.has(id) || this.started > id) return;
        this.started = id + 1;
        this.playing = true;
        this.record('audio.started', id);
        this.advance();
      },
      onEnded: () => {
        if (this.started !== id + 1 || !this.waiting.delete(id)) return;
        this.ended = id + 1;
        this.playing = false;
        if (this.heard === id) this.heard++;
        this.record('audio.ended', id);
        this.advance();
      },
      onSkipped: () => this.fail(id, 'playback'),
    };
  }

  fail(id: number, reason: string) {
    if (this.closed || !this.voiced || this.failed.has(id) || id < this.started) return;
    this.waiting.delete(id);
    this.failed.add(id);
    this.record('audio.failed', id, reason);
    this.advance();
  }

  finish() {
    this.complete = true;
    for (const id of this.generated.keys()) {
      if (!this.ready.has(id) && !this.failed.has(id) && this.voiced) this.fail(id, 'missing_audio');
    }
    this.advance();
  }

  private clearTimer() {
    window.clearTimeout(this.timer);
    this.timer = undefined;
  }

  private advance() {
    if (this.closed || this.held) return;
    const before = this.count;
    while (this.generated.has(this.count) && (!this.voiced || this.count === 0
      || this.count < this.started || (this.failed.has(this.count) && !this.waiting.size))) {
      this.emotion = this.generated.get(this.count) ?? this.emotion;
      this.record('segment.visible', this.count);
      if (this.subtitles.has(this.count)) this.record('subtitle.visible', this.count);
      this.count++;
    }
    if (this.complete && !this.waiting.size && this.count === this.generated.size) {
      this.show(null);
    } else if (before !== this.count || this.generated.size > this.count) {
      const { turnId, conversationId } = this.scope;
      this.show(this.voiced ? { turnId, conversationId, count: this.count, emotion: this.emotion } : null);
    }
    // Synthesis has its own server deadline. Only time out a queued clip that cannot start.
    if (!this.voiced || this.playing || !this.waiting.size) this.clearTimer();
    else if (this.timer === undefined) {
      this.timer = window.setTimeout(() => this.textOnly('playback_timeout'), 10000);
    }
  }

  boundary(finishing: boolean) {
    if (this.closed || !this.voiced || (this.complete && !this.waiting.size && this.count >= this.generated.size)) return;
    const heard = this.heard + Number(finishing && this.playing && this.heard + 1 === this.started);
    let said = finishing ? this.started : this.ended;
    while (said < this.count && this.failed.has(said)) said++;
    return { said: Math.min(this.count, said), heard };
  }

  hold() {
    this.held = true;
    this.clearTimer();
    this.record('turn.stop_requested', undefined, 'cut_in');
  }

  resume() {
    this.held = false;
    this.advance();
  }

  textOnly(reason: string) {
    this.clearTimer();
    if (this.closed || !this.voiced || (this.complete && !this.waiting.size)) return;
    this.voiced = false;
    if (this.waiting.size) this.cancelAudio();
    this.waiting.clear();
    this.record('turn.stopped', undefined, reason);
    this.advance();
    this.show(null);
  }

  stop(reason: string) {
    if (this.closed) return;
    if (reason === 'stopped') this.record('turn.stop_requested', undefined, reason);
    this.closed = true;
    this.clearTimer();
    if (this.waiting.size && reason !== 'cut_in' && reason !== 'finished') this.cancelAudio();
    if (reason !== 'cut_in') this.waiting.clear();
    if (reason !== 'finished') {
      this.record(reason === 'cut_in' ? 'turn.interrupted' : reason === 'failed' ? 'turn.failed' : 'turn.stopped',
        undefined, reason);
    }
    this.show(null);
  }
}
