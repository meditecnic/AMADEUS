import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { Message } from '../hooks/useAmadeusWS';
import { silenceBetween } from '../hooks/amadeusWS/pace';
import type { VoiceProgress } from '../hooks/amadeusWS/types';
import { audioPlayer, useAudioPlayer } from '../hooks/useAudioPlayer';
import { audioService } from '../services/AudioService';
import { keptVoicePath, type KeptVoice } from './keptVoices';
import { formatReplayError, type ReplayStatus } from './MessageMenu';
import { DEFAULT_VOICE_SERVICE } from './VoiceOutputGroup';
import type { SoundSettings } from './WorkstationSystemMenu';

type MessageNotice = { text: string; kind: 'info' | 'error' };

const AUDIO_INFO_REASONS = new Set(['action_only', 'tts_absent']);

export interface PlaybackSettingsPatch {
  enableBgm: boolean;
  bgmVolume: number;
  enableSfx: boolean;
  sfxVolume: number;
}

export type SpeakingSource = { conversationId: string; turnId: string; ja?: string };

export interface WorkstationPlaybackController {
  enableTts: boolean;
  sovitsUrl: string;
  enableBgm: boolean;
  bgmVolume: number;
  enableSfx: boolean;
  sfxVolume: number;
  voiceVolume: number;
  voiceMuted: boolean;
  isPlaying: boolean;
  speakingId: number | null;
  speakingSource: SpeakingSource | null;
  replayStatus: ReplayStatus | null;
  audioError: string | null;
  setAudioError: (error: string | null) => void;
  audioInfo: { code: string } | null;
  soundPanelProps: Omit<SoundSettings, 'voiceOn' | 'onVoiceOn'>;
  setVoiceVolume: (value: number) => void;
  toggleVoiceMute: () => void;
  initAudio: () => void;
  playSfx: (kind: 'send' | 'ui' | 'error') => void;
  enqueueAudioChunk: (sentenceId: number, base64Data: string, source?: SpeakingSource) => void;
  handleAudioDegraded: (reason: string) => void;
  stopReplay: (stopPlayer?: boolean) => void;
  stopPlayerOnly: () => void;
  /** A line is on its way out: she ends the sentence she is on and waits. A replay just stops. */
  finishSentence: () => void;
  /** The line was taken, and what she had left to say is gone; or it was refused, and she goes on. */
  settleSentence: (taken: boolean) => void;
  voiceOf: (turnId: string) => VoiceProgress | null;
  /** She is heard at this moment, whatever it is she says. */
  voiceBusy: () => boolean;
  stopAllPlayback: () => void;
  fadeOutAndStop: (ms?: number) => void;
  hasActiveOrPendingPlayback: () => boolean;
  replayMessage: (message: Message) => Promise<void>;
  playKept: (voice: KeptVoice, onFault: (text: string) => void) => Promise<void>;
  applySettingsAudio: (patch: PlaybackSettingsPatch) => void;
  setVoice: (patch: { enableTts?: boolean; sovitsUrl?: string }) => void;
}

export function useWorkstationPlayback({
  locked,
  relocating,
  worldline,
  sessionId,
  assetPackRevision,
  activeConversationIdRef,
  flagIfRelocating,
  pushMessageNotice,
  paced = true,
}: {
  locked: boolean;
  relocating: boolean;
  worldline: 'steins_gate' | 'beta';
  sessionId: string;
  assetPackRevision: number;
  activeConversationIdRef: MutableRefObject<string | null>;
  flagIfRelocating: (response: Response) => Promise<void>;
  pushMessageNotice: (notice: MessageNotice) => void;
  /** She breathes between her sentences, and falls silent at a breath when broken into. */
  paced?: boolean;
}): WorkstationPlaybackController {
  const pacedRef = useRef(paced);
  pacedRef.current = paced;
  const [enableTts, setEnableTts] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_enable_tts') === 'true'; } catch { return false; }
  });
  const [sovitsUrl, setSovitsUrl] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_sovits_url') || DEFAULT_VOICE_SERVICE; } catch { return DEFAULT_VOICE_SERVICE; }
  });

  const [enableBgm, setEnableBgm] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_enable_bgm') !== 'false'; } catch { return true; }
  });
  const [bgmVolume, setBgmVolume] = useState(() => {
    try { const v = localStorage.getItem('amadeus_pc_bgm_volume'); return v ? parseFloat(v) : 0.15; } catch { return 0.15; }
  });
  const [enableSfx, setEnableSfx] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_enable_sfx') !== 'false'; } catch { return true; }
  });
  const [sfxVolume, setSfxVolume] = useState(() => {
    try { const v = localStorage.getItem('amadeus_pc_sfx_volume'); return v ? parseFloat(v) : 1.0; } catch { return 1.0; }
  });
  const [voiceVolume, setVoiceVolumeState] = useState(() => {
    try {
      const v = localStorage.getItem('amadeus_pc_voice_volume');
      return v ? Math.max(0, Math.min(1, parseFloat(v))) : 1.0;
    } catch { return 1.0; }
  });
  const [voiceMuted, setVoiceMuted] = useState(() => {
    try { return localStorage.getItem('amadeus_pc_voice_muted') === 'true'; } catch { return false; }
  });

  const [audioError, setAudioError] = useState<string | null>(null);
  const [audioInfo, setAudioInfo] = useState<{ code: string } | null>(null);
  const speakingQueueRef = useRef<{ sentenceId: number; source?: SpeakingSource }[]>([]);
  const [speaking, setSpeaking] = useState<(typeof speakingQueueRef.current)[number] | null>(null);
  const [replayStatus, setReplayStatus] = useState<ReplayStatus | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const replayRunIdRef = useRef(0);
  const replayPlayingRef = useRef(false);
  const throughRef = useRef({ turnId: '', count: 0 });

  const { isPlaying } = useAudioPlayer();

  useEffect(() => {
    if (locked) return;
    audioService.setEnableBGM(enableBgm);
    audioService.setBGMVolume(bgmVolume);
    audioService.setEnableSFX(enableSfx);
    audioService.setSFXVolume(sfxVolume);
  }, [locked, enableBgm, bgmVolume, enableSfx, sfxVolume]);

  useEffect(() => {
    if (locked) return undefined;
    if (enableBgm) audioService.playBGMForWorldline(worldline, bgmVolume);
    else audioService.stopBGM();
    return () => { audioService.stopBGM(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [locked, worldline, enableBgm, assetPackRevision]);

  useEffect(() => {
    if (!audioInfo) return;
    const timer = window.setTimeout(() => setAudioInfo(null), 4000);
    return () => window.clearTimeout(timer);
  }, [audioInfo]);

  useEffect(() => {
    if (!enableTts || locked || relocating) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await apiFetch('/health/dependencies');
        if (!response.ok) return;
        const body = await response.json() as { dependencies?: { tts?: { ok?: boolean } } };
        if (cancelled || body.dependencies?.tts?.ok !== false) return;
        setAudioError('service_unavailable');
      } catch {
      }
    })();
    return () => { cancelled = true; };
  }, [enableTts, locked, relocating]);

  useEffect(() => {
    audioPlayer.setVoiceVolume?.(voiceVolume);
    audioPlayer.setMuted?.(voiceMuted);
    try { localStorage.setItem('amadeus_pc_voice_muted', String(voiceMuted)); } catch {}
  }, [voiceVolume, voiceMuted]);

  const stopReplay = useCallback((stopPlayer = true) => {
    replayRunIdRef.current += 1;
    replayAbortRef.current?.abort();
    replayAbortRef.current = null;
    setReplayStatus(null);
    if (stopPlayer && replayPlayingRef.current) audioPlayer.stopAll();
    replayPlayingRef.current = false;
  }, []);

  useEffect(() => () => { stopReplay(); }, [stopReplay]);

  const stopPlayerOnly = useCallback(() => {
    speakingQueueRef.current = [];
    setSpeaking(null);
    audioPlayer.stopAll();
  }, []);

  const stopAllPlayback = useCallback(() => {
    stopReplay(false);
    stopPlayerOnly();
  }, [stopReplay, stopPlayerOnly]);

  const fadeOutAndStop = useCallback((ms = 400) => {
    if (!isPlaying) return stopAllPlayback();
    const fade = audioPlayer.fadeOut?.(ms);
    if (fade) void fade.then(stopAllPlayback);
    else stopAllPlayback();
  }, [isPlaying, stopAllPlayback]);

  const finishSentence = useCallback(() => {
    if (replayAbortRef.current || replayPlayingRef.current) stopAllPlayback();
    else audioPlayer.holdAfterCurrent?.(!pacedRef.current);
  }, [stopAllPlayback]);

  const settleSentence = useCallback((taken: boolean) => {
    if (!taken) {
      audioPlayer.resume?.();
      return;
    }
    audioPlayer.dropRest?.();
    // In place: the sentence being played still takes itself off this list when it ends.
    const queue = speakingQueueRef.current;
    queue.length = Math.min(queue.length, audioPlayer.isSpeaking?.() ? 1 : 0);
    setSpeaking(queue[0] ?? null);
  }, []);

  const voiceOf = useCallback((turnId: string): VoiceProgress | null => {
    const waiting = speakingQueueRef.current.filter(({ source }) => source?.turnId === turnId);
    const through = throughRef.current.turnId === turnId ? throughRef.current.count : 0;
    if (!enableTts || voiceMuted || voiceVolume === 0 || (!waiting.length && !through)) return null;
    const playing = audioPlayer.isSpeaking?.() && speakingQueueRef.current[0] === waiting[0] ? waiting[0] : undefined;
    const finishing = playing && !audioPlayer.breaksOff?.() ? playing.sentenceId + 1 : through;
    return { through, finishing, left: waiting.length > 0 };
  }, [enableTts, voiceMuted, voiceVolume]);

  const voiceBusy = useCallback(() => enableTts && !voiceMuted && voiceVolume > 0 && Boolean(audioPlayer.isSpeaking?.()),
    [enableTts, voiceMuted, voiceVolume]);

  const setVoiceVolume = useCallback((value: number) => {
    const next = Math.max(0, Math.min(1, value));
    setVoiceVolumeState(next);
    try { localStorage.setItem('amadeus_pc_voice_volume', String(next)); } catch {}
  }, []);

  const toggleVoiceMute = useCallback(() => {
    setVoiceMuted((muted) => !muted);
  }, []);

  const initAudio = useCallback(() => {
    audioPlayer.init();
  }, []);

  const playSfx = useCallback((kind: 'send' | 'ui' | 'error') => {
    audioService.playSFX(kind, sfxVolume);
  }, [sfxVolume]);

  const enqueueAudioChunk = useCallback((sentenceId: number, base64Data: string, source?: SpeakingSource) => {
    const queue = speakingQueueRef.current;
    queue.push({ sentenceId, source });
    setSpeaking(queue[0]);
    void audioPlayer.playBase64(base64Data, undefined, () => {
      if (queue !== speakingQueueRef.current) return;
      queue.shift();
      if (source) throughRef.current = { turnId: source.turnId, count: sentenceId + 1 };
      setSpeaking(queue[0] ?? null);
    }, () => (pacedRef.current ? silenceBetween(queue[0]?.source?.ja, queue[1]?.source?.ja) : 0));
  }, []);

  const handleAudioDegraded = useCallback((reason: string) => {
    if (reason === 'user_disabled') return;
    if (AUDIO_INFO_REASONS.has(reason)) setAudioInfo({ code: reason });
    else setAudioError(reason);
  }, []);

  const hasActiveOrPendingPlayback = useCallback(() => (
    isPlaying || Boolean(replayStatus) || Boolean(audioPlayer.hasPendingPlayback?.())
  ), [isPlaying, replayStatus]);

  /** Plays a line read from the server; whatever was playing stops first. */
  const playFetched = useCallback(async (
    target: Omit<ReplayStatus, 'phase'>, path: string, method: 'GET' | 'POST', onFault: (notice: MessageNotice) => void,
  ) => {
    stopAllPlayback();
    const runId = replayRunIdRef.current;
    const controller = new AbortController();
    replayAbortRef.current = controller;
    setReplayStatus({ ...target, phase: 'loading' });
    try {
      const response = await apiFetch(path, { method, signal: controller.signal });
      if (replayRunIdRef.current !== runId) return;
      if (!response.ok) {
        await flagIfRelocating(response);
        const detail = (await response.json().catch(() => null))?.detail as { code?: string; reason?: string } | undefined;
        setReplayStatus(null);
        onFault(formatReplayError(detail?.reason === 'no_reference' ? 'no_reference' : detail?.code));
        return;
      }
      const data = await response.json() as { source?: 'original' | 'synthesized'; segments?: string[] };
      if (replayRunIdRef.current !== runId) return;
      const segments = Array.isArray(data.segments) ? data.segments.filter((s): s is string => typeof s === 'string' && s.length > 0) : [];
      if (!segments.length) {
        setReplayStatus(null);
        onFault({ text: '这条回复没有可播放的语音。', kind: 'info' });
        return;
      }
      replayPlayingRef.current = true;
      setReplayStatus({ ...target, phase: 'playing', source: data.source });
      const finishReplay = () => {
        if (replayRunIdRef.current === runId) {
          replayPlayingRef.current = false;
          setReplayStatus(null);
        }
      };
      segments.forEach((seg, index) => {
        const onSettled = index === segments.length - 1 ? finishReplay : undefined;
        void audioPlayer.playBase64(seg, undefined, onSettled);
      });
    } catch (error) {
      if ((error as { name?: string })?.name === 'AbortError' || replayRunIdRef.current !== runId) return;
      setReplayStatus(null);
      onFault({ text: '连不上语音服务，暂时无法重播。', kind: 'error' });
    } finally {
      if (replayAbortRef.current === controller) replayAbortRef.current = null;
    }
  }, [flagIfRelocating, stopAllPlayback]);

  const replayMessage = useCallback(async (message: Message) => {
    const convId = activeConversationIdRef.current;
    if (!convId || !message.dbId || relocating) return;
    await playFetched(
      { conversationId: convId, messageId: message.id },
      `/api/conversations/${encodeURIComponent(convId)}/messages/${message.dbId}/replay?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
      'POST', pushMessageNotice,
    );
  }, [activeConversationIdRef, playFetched, pushMessageNotice, relocating, sessionId, worldline]);

  const playKept = useCallback(async (voice: KeptVoice, onFault: (text: string) => void) => {
    await playFetched(
      { keptId: voice.id },
      keptVoicePath({ sessionId, worldline: voice.worldline }, `/${encodeURIComponent(voice.id)}/audio`),
      'GET', (notice) => onFault(notice.text),
    );
  }, [playFetched, sessionId]);

  const applySettingsAudio = useCallback((patch: PlaybackSettingsPatch) => {
    setEnableBgm(patch.enableBgm);
    setBgmVolume(patch.bgmVolume);
    setEnableSfx(patch.enableSfx);
    setSfxVolume(patch.sfxVolume);
    try {
      localStorage.setItem('amadeus_pc_enable_bgm', String(patch.enableBgm));
      localStorage.setItem('amadeus_pc_bgm_volume', String(patch.bgmVolume));
      localStorage.setItem('amadeus_pc_enable_sfx', String(patch.enableSfx));
      localStorage.setItem('amadeus_pc_sfx_volume', String(patch.sfxVolume));
    } catch (e) {
      console.warn('LocalStorage save failed:', e);
    }
  }, []);

  // Turning her voice on also lifts the stage's mute: one switch, one meaning.
  const setVoice = useCallback(({ enableTts: on, sovitsUrl: address }: { enableTts?: boolean; sovitsUrl?: string }) => {
    if (on !== undefined) {
      setEnableTts(on);
      if (on) setVoiceMuted(false);
      try { localStorage.setItem('amadeus_pc_enable_tts', String(on)); } catch {}
    }
    if (address !== undefined) {
      setSovitsUrl(address);
      try { localStorage.setItem('amadeus_pc_sovits_url', address); } catch {}
    }
  }, []);

  const soundPanelProps = useMemo<Omit<SoundSettings, 'voiceOn' | 'onVoiceOn'>>(() => ({
    voiceVolume,
    onVoiceVolume: setVoiceVolume,
    bgmVolume,
    onBgmVolume: setBgmVolume,
    bgmOn: enableBgm,
    onBgmOn: setEnableBgm,
    sfxVolume,
    onSfxVolume: setSfxVolume,
    sfxOn: enableSfx,
    onSfxOn: setEnableSfx,
  }), [voiceVolume, setVoiceVolume, bgmVolume, enableBgm, sfxVolume, enableSfx]);

  return {
    enableTts,
    sovitsUrl,
    enableBgm,
    bgmVolume,
    enableSfx,
    sfxVolume,
    voiceVolume,
    voiceMuted,
    isPlaying,
    speakingId: speaking?.sentenceId ?? null,
    speakingSource: speaking?.source ?? null,
    replayStatus,
    audioError,
    setAudioError,
    audioInfo,
    soundPanelProps,
    setVoiceVolume,
    toggleVoiceMute,
    initAudio,
    playSfx,
    enqueueAudioChunk,
    handleAudioDegraded,
    stopReplay,
    stopPlayerOnly,
    finishSentence,
    settleSentence,
    voiceOf,
    voiceBusy,
    stopAllPlayback,
    fadeOutAndStop,
    hasActiveOrPendingPlayback,
    replayMessage,
    playKept,
    applySettingsAudio,
    setVoice,
  };
}
