import { useState, useEffect } from 'react';
import { voiceLevel } from '../workstation/voiceEnvelope';

const VOICE_VOLUME_STORAGE_KEY = 'amadeus_pc_voice_volume';

const clampVolume = (volume: number) => Math.max(0, Math.min(1, volume));

const readPersistedVoiceVolume = () => {
  try {
    const stored = window.localStorage.getItem(VOICE_VOLUME_STORAGE_KEY);
    if (stored === null) return 1.0;
    const parsed = Number(stored);
    return Number.isFinite(parsed) ? clampVolume(parsed) : 1.0;
  } catch {
    return 1.0;
  }
};

type PlaybackCallbacks = { onStarted?: () => void; onEnded?: () => void; onSettled?: () => void };
type DecodedSegment = PlaybackCallbacks & { buffer: AudioBuffer | null; playbackDuration?: number };

const TAIL_SILENCE_WINDOW_SECONDS = 0.01;
const TAIL_SILENCE_KEEP_SECONDS = 0.06;
const TAIL_SILENCE_THRESHOLD_DB = -34;

function playbackDurationWithoutTailSilence(buffer: AudioBuffer): number {
  if (!buffer.length || !buffer.sampleRate || !buffer.numberOfChannels) return buffer.duration;

  const windowSize = Math.max(1, Math.floor(buffer.sampleRate * TAIL_SILENCE_WINDOW_SECONDS));
  let peak = 0;
  const channels = Array.from({ length: buffer.numberOfChannels }, (_, index) => buffer.getChannelData(index));
  for (const channel of channels) {
    for (let index = 0; index < channel.length; index += 1) {
      peak = Math.max(peak, Math.abs(channel[index]));
    }
  }
  if (peak === 0) return buffer.duration;

  const threshold = peak * 10 ** (TAIL_SILENCE_THRESHOLD_DB / 20);
  let activeEndFrame = buffer.length;
  for (let windowEnd = buffer.length; windowEnd > 0; windowEnd -= windowSize) {
    const windowStart = Math.max(0, windowEnd - windowSize);
    let active = false;
    for (const channel of channels) {
      for (let index = windowStart; index < windowEnd; index += 1) {
        if (Math.abs(channel[index]) > threshold) {
          active = true;
          break;
        }
      }
      if (active) break;
    }
    if (active) {
      activeEndFrame = windowEnd;
      break;
    }
    activeEndFrame = windowStart;
  }

  const keepFrames = Math.ceil(buffer.sampleRate * TAIL_SILENCE_KEEP_SECONDS);
  return Math.max(
    TAIL_SILENCE_KEEP_SECONDS,
    Math.min(buffer.duration, (activeEndFrame + keepFrames) / buffer.sampleRate),
  );
}

export class AudioPlayerManager {
  public ctx: AudioContext | null = null;
  public analyser: AnalyserNode | null = null;
  private gainNode: GainNode | null = null;
  private currentSource: AudioBufferSourceNode | null = null;
  private audioQueue: DecodedSegment[] = [];
  private decodedQueue = new Map<number, DecodedSegment>();
  private nextDecodeSequence = 0;
  private decodeSequence = 0;
  private encodedBacklog: Array<PlaybackCallbacks & { base64Data: string }> = [];
  private isPlaying = false;
  private holding = false;
  private onVolumeCallback: ((vol: number) => void) | null = null;
  private onPlayStateChange: ((isPlaying: boolean) => void) | null = null;
  private onDecodeError: ((err: any) => void) | null = null;
  private animFrameId: number | null = null;
  private currentPlayId = 0;
  private isMuted = false;
  private voiceVolume = readPersistedVoiceVolume();

  init(): boolean {
    if (this.ctx) return true;
    const AudioContextClass = window.AudioContext || (window as any).webkitAudioContext;
    if (!AudioContextClass) return false;
    try {
      this.ctx = new AudioContextClass();
    } catch (err) {
      console.warn('AudioContext is not available yet:', err);
      this.ctx = null;
      return false;
    }
    this.gainNode = this.ctx.createGain();
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 256;

    this.analyser.connect(this.gainNode);
    this.gainNode.connect(this.ctx.destination);

    this.gainNode.gain.setValueAtTime(this.isMuted ? 0 : this.voiceVolume, this.ctx.currentTime);
    const backlog = this.encodedBacklog.splice(0);
    backlog.forEach(({ base64Data, onStarted, onEnded, onSettled }) => {
      void this.playBase64(base64Data, onEnded, onSettled, onStarted);
    });
    return true;
  }

  /** Ramp the voice down over `ms`, then resolve; the caller stops playback. Gain is restored for the next turn. */
  fadeOut(ms = 400): Promise<void> {
    if (!this.gainNode || !this.ctx || !this.currentSource) return Promise.resolve();
    const gain = this.gainNode.gain;
    const now = this.ctx.currentTime;
    gain.cancelScheduledValues(now);
    gain.setValueAtTime(gain.value, now);
    gain.linearRampToValueAtTime(0, now + ms / 1000);
    return new Promise((resolve) => window.setTimeout(() => {
      if (this.gainNode && this.ctx) {
        this.gainNode.gain.cancelScheduledValues(this.ctx.currentTime);
        this.gainNode.gain.setValueAtTime(this.isMuted ? 0 : this.voiceVolume, this.ctx.currentTime + 0.05);
      }
      resolve();
    }, ms));
  }

  setMuted(muted: boolean) {
    this.isMuted = muted;
    if (this.gainNode && this.ctx) {
      this.gainNode.gain.setValueAtTime(muted ? 0 : this.voiceVolume, this.ctx.currentTime);
    }
  }

  getVoiceVolume() {
    return this.voiceVolume;
  }

  setVoiceVolume(volume: number) {
    this.voiceVolume = clampVolume(volume);
    try {
      window.localStorage.setItem(VOICE_VOLUME_STORAGE_KEY, String(this.voiceVolume));
    } catch {
      // Audio playback remains usable when browser storage is unavailable.
    }
    if (this.gainNode && this.ctx) {
      this.gainNode.gain.setValueAtTime(this.isMuted ? 0 : this.voiceVolume, this.ctx.currentTime);
    }
  }

  async unlockAudioContext() {
    if (!this.init()) return;
    if (!this.ctx) return;
    if (this.ctx.state === 'suspended') {
      await this.ctx.resume();
    }
    const buffer = this.ctx.createBuffer(1, 1, 22050);
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.ctx.destination);
    source.start(0);
  }

  setVolumeListener(cb: (vol: number) => void) {
    this.onVolumeCallback = cb;
  }

  setPlayStateListener(cb: (isPlaying: boolean) => void) {
    this.onPlayStateChange = cb;
  }

  setDecodeErrorListener(cb: (err: any) => void) {
    this.onDecodeError = cb;
  }

  /** onSettled runs after the segment plays or is skipped, in queue order. */
  async playBase64(
    base64Data: string,
    onEnded?: () => void,
    onSettled?: () => void,
    onStarted?: () => void,
  ) {
    if (!this.init() || !this.ctx || !this.analyser) {
      this.encodedBacklog.push({ base64Data, onStarted, onEnded, onSettled });
      if (this.encodedBacklog.length > 32) this.encodedBacklog.shift()?.onSettled?.();
      return;
    }

    const generation = this.currentPlayId;
    const sequence = this.decodeSequence++;

    try {
      if (this.ctx.state === 'suspended') {
        await this.ctx.resume();
      }
      if (generation !== this.currentPlayId) return;

      const binary = atob(base64Data);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
      }

      const audioBuffer = await this.ctx.decodeAudioData(bytes.buffer.slice(0));

      if (generation !== this.currentPlayId) {
        return;
      }

      this.decodedQueue.set(sequence, {
        buffer: audioBuffer,
        playbackDuration: playbackDurationWithoutTailSilence(audioBuffer),
        onStarted,
        onEnded,
        onSettled,
      });
    } catch (err) {
      if (generation !== this.currentPlayId) return;
      if (this.onDecodeError) this.onDecodeError(err);
      this.decodedQueue.set(sequence, { buffer: null, onSettled });
    }
    this.flushDecodedQueue();
  }

  private flushDecodedQueue() {
    while (this.decodedQueue.has(this.nextDecodeSequence)) {
      const decoded = this.decodedQueue.get(this.nextDecodeSequence)!;
      this.decodedQueue.delete(this.nextDecodeSequence);
      this.nextDecodeSequence += 1;
      if (decoded.buffer || decoded.onSettled) {
        this.audioQueue.push(decoded);
      }
    }
    if (!this.isPlaying && !this.holding && this.audioQueue.length > 0) {
      this.processQueue();
    }
  }

  isSpeaking(): boolean {
    return this.currentSource !== null;
  }

  /** The segment being played is played to its end, and nothing after it until `resume` or `dropRest`. */
  holdAfterCurrent() {
    this.holding = true;
  }

  resume() {
    this.holding = false;
    this.flushDecodedQueue();
  }

  /** Forgets everything but the segment being played; what comes next follows it. */
  dropRest() {
    this.holding = false;
    this.currentPlayId++;
    this.audioQueue = [];
    this.decodedQueue.clear();
    this.encodedBacklog = [];
    this.decodeSequence = 0;
    this.nextDecodeSequence = 0;
  }

  private processQueue() {
    if (!this.ctx || !this.analyser) return;
    while (!this.holding && this.audioQueue.length > 0) {
      const { buffer, playbackDuration, onStarted, onEnded, onSettled } = this.audioQueue.shift()!;
      if (!buffer) {
        onSettled?.();
        continue;
      }
      let source: AudioBufferSourceNode | null = null;
      try {
        source = this.ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(this.analyser);
        const playingSource = source;
        source.onended = () => {
          if (this.currentSource !== playingSource) return;
          this.currentSource = null;
          playingSource.disconnect();
          try {
            onEnded?.();
            onSettled?.();
          } finally {
            this.processQueue();
          }
        };
        const startAt = this.ctx.currentTime;
        source.start(startAt);
        if (playbackDuration !== undefined && playbackDuration < buffer.duration) {
          source.stop(startAt + playbackDuration);
        }
      } catch (err) {
        if (source) {
          source.onended = null;
          source.disconnect();
        }
        this.onDecodeError?.(err);
        onSettled?.();
        continue;
      }
      this.currentSource = source;
      const wasPlaying = this.isPlaying;
      this.isPlaying = true;
      if (!wasPlaying) this.onPlayStateChange?.(true);
      this.startVolumeTracking();
      onStarted?.();
      return;
    }
    const wasPlaying = this.isPlaying;
    this.isPlaying = false;
    if (wasPlaying) this.onPlayStateChange?.(false);
    this.onVolumeCallback?.(0);
  }

  private startVolumeTracking() {
    if (this.animFrameId) cancelAnimationFrame(this.animFrameId);
    if (!this.analyser) return;

    const dataArray = new Uint8Array(this.analyser.frequencyBinCount);

    const track = () => {
      if (!this.isPlaying || !this.analyser) {
        if (this.onVolumeCallback) this.onVolumeCallback(0);
        return;
      }
      this.analyser.getByteTimeDomainData(dataArray);

      let sumSquares = 0;
      for (let i = 0; i < dataArray.length; i++) {
        const normalized = (dataArray[i] - 128) / 128;
        sumSquares += normalized * normalized;
      }
      const rms = Math.sqrt(sumSquares / dataArray.length);

      if (this.onVolumeCallback) {
        this.onVolumeCallback(rms);
      }
      this.animFrameId = requestAnimationFrame(track);
    };

    this.animFrameId = requestAnimationFrame(track);
  }

  hasPendingPlayback(): boolean {
    return this.isPlaying || this.encodedBacklog.length > 0 || this.nextDecodeSequence !== this.decodeSequence;
  }

  stopAll() {
    this.holding = false;
    this.currentPlayId++;
    if (this.currentSource) {
      this.currentSource.onended = null;
      try {
        this.currentSource.stop();
      } catch (e) {}
      this.currentSource.disconnect();
      this.currentSource = null;
    }
    this.audioQueue = [];
    this.decodedQueue.clear();
    this.encodedBacklog = [];
    this.decodeSequence = 0;
    this.nextDecodeSequence = 0;
    const wasPlaying = this.isPlaying;
    this.isPlaying = false;
    if (wasPlaying && this.onPlayStateChange) this.onPlayStateChange(false);
    if (this.animFrameId) {
      cancelAnimationFrame(this.animFrameId);
      this.animFrameId = null;
    }
    if (this.onVolumeCallback) this.onVolumeCallback(0);
  }
}

export const audioPlayer = new AudioPlayerManager();

export const useAudioPlayer = () => {
  const [isPlaying, setIsPlaying] = useState(false);
  const [decodeErrors, setDecodeErrors] = useState(0);

  useEffect(() => {
    // Every frame goes to the shared envelope (no React state, so the workstation does not re-render per level).
    audioPlayer.setVolumeListener((vol) => voiceLevel.set(vol));
    audioPlayer.setPlayStateListener((playing) => {
      setIsPlaying(playing);
    });
    audioPlayer.setDecodeErrorListener((_err) => {
      setDecodeErrors((n) => n + 1);
    });
    return () => {
      audioPlayer.setVolumeListener(() => {});
      voiceLevel.set(0);
      audioPlayer.setPlayStateListener(() => {});
      audioPlayer.setDecodeErrorListener(() => {});
    };
  }, []);

  return {
    isPlaying,
    decodeErrors,
    playAudio: (base64: string, onEnded?: () => void) => audioPlayer.playBase64(base64, onEnded),
    stopAudio: () => audioPlayer.stopAll(),
    initContext: () => audioPlayer.init(),
    unlockAudioContext: () => audioPlayer.unlockAudioContext(),
    setMuted: (muted: boolean) => audioPlayer.setMuted(muted),
    voiceVolume: audioPlayer.getVoiceVolume(),
    setVoiceVolume: (volume: number) => audioPlayer.setVoiceVolume(volume),
  };
};
