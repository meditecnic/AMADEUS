import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { Message } from '../hooks/useAmadeusWS';
import { audioPlayer, useAudioPlayer } from '../hooks/useAudioPlayer';
import { audioService } from '../services/AudioService';
import { formatReplayError, type ReplayStatus } from './MessageMenu';
import { DEFAULT_VOICE_SERVICE } from './VoiceOutputGroup';
import type { SoundSettings } from './WorkstationSystemMenu';

const AUDIO_INFO_REASONS = new Set(['action_only', 'tts_absent']);

export interface PlaybackSettingsPatch {
  enableBgm: boolean;
  bgmVolume: number;
  enableSfx: boolean;
  sfxVolume: number;
}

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
  replayStatus: ReplayStatus | null;
  audioError: string | null;
  setAudioError: (error: string | null) => void;
  audioInfo: { code: string } | null;
  soundPanelProps: Omit<SoundSettings, 'voiceOn' | 'onVoiceOn'>;
  setVoiceVolume: (value: number) => void;
  toggleVoiceMute: () => void;
  initAudio: () => void;
  playSfx: (kind: 'send' | 'ui' | 'error') => void;
  enqueueAudioChunk: (sentenceId: number, base64Data: string) => void;
  handleAudioDegraded: (reason: string) => void;
  stopReplay: (stopPlayer?: boolean) => void;
  stopPlayerOnly: () => void;
  stopAllPlayback: () => void;
  fadeOutAndStop: (ms?: number) => void;
  hasActiveOrPendingPlayback: () => boolean;
  replayMessage: (message: Message) => Promise<void>;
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
  turnBusyRef,
  flagIfRelocating,
  pushMessageNotice,
}: {
  locked: boolean;
  relocating: boolean;
  worldline: 'steins_gate' | 'beta';
  sessionId: string;
  assetPackRevision: number;
  activeConversationIdRef: MutableRefObject<string | null>;
  turnBusyRef: MutableRefObject<{ turnActive: boolean; isSynthesizing: boolean }>;
  flagIfRelocating: (response: Response) => Promise<void>;
  pushMessageNotice: (notice: { text: string; kind: 'info' | 'error' }) => void;
}): WorkstationPlaybackController {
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
  const speakingQueueRef = useRef<number[]>([]);
  const [speakingId, setSpeakingId] = useState<number | null>(null);
  const [replayStatus, setReplayStatus] = useState<ReplayStatus | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const replayRunIdRef = useRef(0);
  const replayPlayingRef = useRef(false);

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
    if (isPlaying) return;
    const timer = window.setTimeout(() => { speakingQueueRef.current = []; setSpeakingId(null); }, 800);
    return () => window.clearTimeout(timer);
  }, [isPlaying]);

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
    audioPlayer.stopAll();
  }, []);

  const stopAllPlayback = useCallback(() => {
    stopReplay(false);
    audioPlayer.stopAll();
  }, [stopReplay]);

  const fadeOutAndStop = useCallback((ms = 400) => {
    if (!isPlaying) return;
    const fade = audioPlayer.fadeOut?.(ms);
    if (fade) void fade.then(stopAllPlayback);
    else stopAllPlayback();
  }, [isPlaying, stopAllPlayback]);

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

  const enqueueAudioChunk = useCallback((sentenceId: number, base64Data: string) => {
    speakingQueueRef.current.push(sentenceId);
    setSpeakingId(speakingQueueRef.current[0] ?? null);
    void audioPlayer.playBase64(base64Data, () => {
      speakingQueueRef.current.shift();
      setSpeakingId(speakingQueueRef.current[0] ?? null);
    });
  }, []);

  const handleAudioDegraded = useCallback((reason: string) => {
    if (reason === 'user_disabled') return;
    if (AUDIO_INFO_REASONS.has(reason)) setAudioInfo({ code: reason });
    else setAudioError(reason);
  }, []);

  const hasActiveOrPendingPlayback = useCallback(() => (
    isPlaying || Boolean(replayStatus) || Boolean(audioPlayer.hasPendingPlayback?.())
  ), [isPlaying, replayStatus]);

  const replayMessage = useCallback(async (message: Message) => {
    const convId = activeConversationIdRef.current;
    if (!convId || !message.dbId || relocating) return;
    const { turnActive, isSynthesizing } = turnBusyRef.current;
    if (turnActive || isSynthesizing || (!replayPlayingRef.current && (isPlaying || Boolean(audioPlayer.hasPendingPlayback?.())))) {
      pushMessageNotice({ text: '她正在回复这一轮，等这轮结束后再重播。', kind: 'info' });
      return;
    }
    stopReplay();
    const runId = replayRunIdRef.current;
    const controller = new AbortController();
    replayAbortRef.current = controller;
    setReplayStatus({ messageId: message.id, phase: 'loading' });
    try {
      const response = await apiFetch(
        `/api/conversations/${encodeURIComponent(convId)}/messages/${message.dbId}/replay?session_id=${encodeURIComponent(sessionId)}&worldline=${encodeURIComponent(worldline)}`,
        { method: 'POST', signal: controller.signal },
      );
      if (replayRunIdRef.current !== runId) return;
      if (!response.ok) {
        await flagIfRelocating(response);
        const detail = (await response.json().catch(() => null))?.detail as { code?: string; reason?: string } | undefined;
        setReplayStatus(null);
        pushMessageNotice(formatReplayError(detail?.reason === 'no_reference' ? 'no_reference' : detail?.code));
        return;
      }
      const data = await response.json() as { source?: 'original' | 'synthesized'; segments?: string[] };
      if (replayRunIdRef.current !== runId) return;
      const segments = Array.isArray(data.segments) ? data.segments.filter((s): s is string => typeof s === 'string' && s.length > 0) : [];
      if (!segments.length) {
        setReplayStatus(null);
        pushMessageNotice({ text: '这条回复没有可播放的语音。', kind: 'info' });
        return;
      }
      if (audioPlayer.hasPendingPlayback?.()) {
        stopReplay();
        pushMessageNotice({ text: '她正在回复这一轮，等这轮结束后再重播。', kind: 'info' });
        return;
      }
      replayPlayingRef.current = true;
      setReplayStatus({ messageId: message.id, phase: 'playing', source: data.source });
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
      pushMessageNotice({ text: '连不上语音服务，暂时无法重播。', kind: 'error' });
    } finally {
      if (replayAbortRef.current === controller) replayAbortRef.current = null;
    }
  }, [activeConversationIdRef, flagIfRelocating, isPlaying, pushMessageNotice, relocating, sessionId, stopReplay, turnBusyRef, worldline]);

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
    speakingId,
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
    stopAllPlayback,
    fadeOutAndStop,
    hasActiveOrPendingPlayback,
    replayMessage,
    applySettingsAudio,
    setVoice,
  };
}
