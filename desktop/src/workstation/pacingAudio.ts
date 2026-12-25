import type { PacingProfile } from './pacingCadence';

interface ActiveTone {
  osc: OscillatorNode;
  lfo: OscillatorNode;
  lfoGain: GainNode;
  gain: GainNode;
  panner: StereoPannerNode | null;
  stopTimer: number | null;
}

/**
 * Procedural soft-tone stand-in for voice playback (no external audio assets).
 * Mirrors the soft modulated 220 Hz envelope used by dev-mock `toneFor`, with
 * subtle stereo separation so Left ("Current") and Right ("Tuned") stay distinct.
 */
export class PacingTonePlayer {
  private ctx: AudioContext | null = null;
  private active = new Map<PacingProfile, ActiveTone>();

  private ensureContext(): AudioContext | null {
    if (typeof window === 'undefined') return null;
    const AudioCtor = window.AudioContext
      ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtor) return null;
    if (!this.ctx) {
      try {
        this.ctx = new AudioCtor();
      } catch {
        return null;
      }
    }
    if (this.ctx.state === 'suspended') {
      void this.ctx.resume().catch(() => undefined);
    }
    return this.ctx;
  }

  unlock(): void {
    this.ensureContext();
  }

  playSentence(profile: PacingProfile, durationMs: number): void {
    this.stop(profile, 0);
    const ctx = this.ensureContext();
    if (!ctx) return;

    const now = ctx.currentTime;
    const durSec = Math.max(0.2, durationMs / 1000);
    const osc = ctx.createOscillator();
    const lfo = ctx.createOscillator();
    const lfoGain = ctx.createGain();
    const gain = ctx.createGain();
    const panner = typeof ctx.createStereoPanner === 'function' ? ctx.createStereoPanner() : null;

    osc.type = 'sine';
    osc.frequency.setValueAtTime(profile === 'current' ? 216 : 246, now);

    lfo.type = 'sine';
    lfo.frequency.setValueAtTime(3.5, now);
    lfoGain.gain.setValueAtTime(0.024, now);

    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(0.065, now + Math.min(0.05, durSec * 0.2));
    gain.gain.setValueAtTime(0.065, now + Math.max(0.05, durSec - 0.06));
    gain.gain.linearRampToValueAtTime(0.0001, now + durSec);

    lfo.connect(lfoGain);
    lfoGain.connect(gain.gain);
    osc.connect(gain);
    if (panner) {
      panner.pan.setValueAtTime(profile === 'current' ? -0.55 : 0.55, now);
      gain.connect(panner);
      panner.connect(ctx.destination);
    } else {
      gain.connect(ctx.destination);
    }

    osc.start(now);
    lfo.start(now);
    osc.stop(now + durSec + 0.02);
    lfo.stop(now + durSec + 0.02);

    const stopTimer = window.setTimeout(() => {
      this.cleanupTone(profile);
    }, durationMs + 40);

    this.active.set(profile, { osc, lfo, lfoGain, gain, panner, stopTimer });
  }

  stop(profile: PacingProfile, fadeMs = 0): void {
    const tone = this.active.get(profile);
    if (!tone) return;
    if (tone.stopTimer !== null) {
      window.clearTimeout(tone.stopTimer);
      tone.stopTimer = null;
    }
    const ctx = this.ctx;
    if (ctx && fadeMs > 0) {
      const now = ctx.currentTime;
      const fadeSec = fadeMs / 1000;
      try {
        tone.gain.gain.cancelScheduledValues(now);
        tone.gain.gain.setValueAtTime(Math.max(0.0001, tone.gain.gain.value), now);
        tone.gain.gain.linearRampToValueAtTime(0.0001, now + fadeSec);
        tone.osc.stop(now + fadeSec + 0.02);
        tone.lfo.stop(now + fadeSec + 0.02);
      } catch {
        // Ignore nodes already stopped.
      }
      tone.stopTimer = window.setTimeout(() => {
        this.cleanupTone(profile);
      }, fadeMs + 30);
      return;
    }
    this.cleanupTone(profile);
  }

  stopAll(fadeMs = 0): void {
    this.stop('current', fadeMs);
    this.stop('tuned', fadeMs);
  }

  dispose(): void {
    this.stopAll(0);
    if (this.ctx) {
      void this.ctx.close().catch(() => undefined);
      this.ctx = null;
    }
  }

  private cleanupTone(profile: PacingProfile): void {
    const tone = this.active.get(profile);
    if (!tone) return;
    this.active.delete(profile);
    if (tone.stopTimer !== null) {
      window.clearTimeout(tone.stopTimer);
    }
    try { tone.osc.stop(); } catch { /* already stopped */ }
    try { tone.lfo.stop(); } catch { /* already stopped */ }
    try { tone.osc.disconnect(); } catch { /* ignore */ }
    try { tone.lfo.disconnect(); } catch { /* ignore */ }
    try { tone.lfoGain.disconnect(); } catch { /* ignore */ }
    try { tone.gain.disconnect(); } catch { /* ignore */ }
    try { tone.panner?.disconnect(); } catch { /* ignore */ }
  }
}
