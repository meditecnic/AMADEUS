import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BilingualMessage } from '../components/BilingualMessage';
import { sentenceArrivals, useArrivalMemory } from './arrivalMemory';
import { PacingTonePlayer } from './pacingAudio';
import {
  computeCutIn,
  computeSchedule,
  evaluatePlayback,
  PACING_PRESETS,
  type CutInResolution,
  type PacingProfile,
  type PacingSchedule,
  type PlaybackSnapshot,
} from './pacingCadence';
import './pacingCompare.css';

type RunStatus = 'idle' | 'playing' | 'paused' | 'finished';

interface PaneProps {
  profile: PacingProfile;
  schedule: PacingSchedule;
  snapshot: PlaybackSnapshot;
  scope: string;
  cutIn: CutInResolution | null;
}

function formatRuleSummary(schedule: PacingSchedule): string {
  const r = schedule.rules;
  const gap = r.flatSentenceGapMs !== null ? `${r.flatSentenceGapMs}ms flat` : 'pace.beat()';
  const zh = r.subtitleLagMs > 0 ? `+${r.subtitleLagMs}ms` : 'coupled';
  const cut = r.cutInBehavior === 'abrupt' ? 'abrupt' : `breath (${r.cutInFadeMs}ms)`;
  return `pre ${r.preSpeechPauseMs}ms · gap ${gap} · …… +${r.ellipsisPauseMs}ms · zh ${zh} · cut-in ${cut} · post ${r.postSpeechSilenceMs}ms`;
}

function ComparisonPane({ profile, schedule, snapshot, scope, cutIn }: PaneProps) {
  const arrivalMemory = useArrivalMemory(scope);
  const { rules } = schedule;
  const isTuned = profile === 'tuned';

  return (
    <section
      className={`pc-pane pc-pane-${profile}`}
      aria-label={`${rules.label} pacing pane`}
      data-testid={`pane-${profile}`}
      data-phase={snapshot.phase}
    >
      <header className="pc-pane-head">
        <div className="pc-pane-title-row">
          <div className="pc-pane-id">
            <span className="pc-pane-side">{isTuned ? 'RIGHT' : 'LEFT'}</span>
            <h2 className="pc-pane-title">{rules.label}</h2>
            <span className="pc-pane-sub">{rules.subtitle}</span>
          </div>
          <div className="pc-pane-telemetry">
            <span
              className={`pc-phase-badge is-${snapshot.phase}`}
              data-testid={`pane-${profile}-phase`}
            >
              {snapshot.phaseLabel}
            </span>
            <span className="pc-elapsed" data-testid={`pane-${profile}-elapsed`}>
              {snapshot.elapsedMs} ms
            </span>
          </div>
        </div>
        <p className="pc-rules-line">{formatRuleSummary(schedule)}</p>
        <div className="pc-progress-track" aria-hidden="true">
          <div
            className={`pc-progress-fill is-${snapshot.phase}`}
            style={{ width: `${Math.round(snapshot.progress * 100)}%` }}
          />
          {cutIn && schedule.totalDurationMs > 0 && (
            <span
              className="pc-cut-marker"
              style={{ left: `${Math.min(100, Math.round((cutIn.requestedAtMs / schedule.totalDurationMs) * 100))}%` }}
              title={`Cut-in requested at ${Math.round(cutIn.requestedAtMs)} ms`}
            />
          )}
        </div>
      </header>

      <div className="pc-pane-body">
        {snapshot.visibleTurns.length === 0 ? (
          <p className="pc-empty-hint">Press Play Both to start synchronized comparison.</p>
        ) : (
          <div className="ws2-lines pc-lines">
            {snapshot.visibleTurns.map((turn) => {
              const live = turn.streaming || snapshot.phase === 'speaking' || snapshot.phase === 'cut-in-settling';
              const arriving = sentenceArrivals(
                arrivalMemory,
                `${profile}-${turn.id}`,
                turn.segments,
                live,
              );
              const waitingFirstLine = turn.segments.length === 0 && !turn.cutOff;
              return (
                <div className="pc-turn" key={turn.id}>
                  <article className="ws2-line ws2-line-user">
                    <header>
                      <span className="ws2-who">你</span>
                    </header>
                    <p className="ws2-user-text">{turn.userText}</p>
                  </article>

                  <article className="ws2-line ws2-line-kurisu">
                    <header data-line-number={String(turn.turnIndex + 1).padStart(2, '0')}>
                      <span className="ws2-who">
                        <span className="ws2-who-name">红莉栖</span>
                        <span className="ws2-who-sub">Amadeus</span>
                      </span>
                    </header>

                    {waitingFirstLine ? (
                      <div className="ws2-thinking" role="status">
                        <span className="ws2-thinking-label">
                          {snapshot.phase === 'pre-speech'
                            ? '蓄气停顿中'
                            : snapshot.phase === 'ellipsis-pause'
                              ? '省略号停顿中'
                              : '准备开口'}
                        </span>
                      </div>
                    ) : (
                      <BilingualMessage
                        segments={turn.segments}
                        streaming={turn.streaming}
                        layout="paragraph"
                        speakingId={turn.speakingId}
                        arriving={arriving}
                      />
                    )}

                    {turn.cutOff && (
                      <div className="ws2-ending" role="status" data-testid={`pane-${profile}-cutoff`}>
                        <span className="ws2-ending-text">
                          {cutIn?.abrupt
                            ? `已打断：立即中止（${Math.round(cutIn.settleAtMs)} ms）`
                            : cutIn?.trailedOff
                              ? `已打断：气口收声停止（${Math.round(cutIn.settleAtMs)} ms）`
                              : `已打断：收束当前句后停止（${Math.round(cutIn?.settleAtMs ?? 0)} ms）`}
                        </span>
                      </div>
                    )}
                  </article>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}

export function PacingCompareView() {
  const [presetId, setPresetId] = useState<string>(PACING_PRESETS[0].id);
  const [status, setStatus] = useState<RunStatus>('idle');
  const [elapsedMs, setElapsedMs] = useState<number>(0);
  const [runId, setRunId] = useState<number>(1);
  const [toneEnabled, setToneEnabled] = useState<boolean>(false);
  const [cutInState, setCutInState] = useState<{
    current: CutInResolution;
    tuned: CutInResolution;
  } | null>(null);

  const preset = useMemo(
    () => PACING_PRESETS.find((item) => item.id === presetId) ?? PACING_PRESETS[0],
    [presetId],
  );

  const currentSchedule = useMemo(() => computeSchedule(preset, 'current'), [preset]);
  const tunedSchedule = useMemo(() => computeSchedule(preset, 'tuned'), [preset]);

  const idleSnapshot = useCallback((profile: PacingProfile): PlaybackSnapshot => ({
    profile,
    elapsedMs: 0,
    phase: 'idle',
    phaseLabel: 'idle',
    activeTurnIndex: 0,
    speakingSentenceId: null,
    activeSentenceKey: null,
    visibleTurns: [],
    progress: 0,
    done: false,
  }), []);

  const currentSnapshot = useMemo(
    () => (status === 'idle'
      ? idleSnapshot('current')
      : evaluatePlayback(currentSchedule, elapsedMs, cutInState?.current ?? null)),
    [status, idleSnapshot, currentSchedule, elapsedMs, cutInState],
  );
  const tunedSnapshot = useMemo(
    () => (status === 'idle'
      ? idleSnapshot('tuned')
      : evaluatePlayback(tunedSchedule, elapsedMs, cutInState?.tuned ?? null)),
    [status, idleSnapshot, tunedSchedule, elapsedMs, cutInState],
  );

  const tonePlayerRef = useRef<PacingTonePlayer | null>(null);
  const lastSpokenRef = useRef<Record<PacingProfile, string | null>>({ current: null, tuned: null });
  const elapsedRef = useRef<number>(0);
  const startedAtRef = useRef<number>(0);
  const rafRef = useRef<number | null>(null);

  const getTonePlayer = useCallback(() => {
    tonePlayerRef.current ??= new PacingTonePlayer();
    return tonePlayerRef.current;
  }, []);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
      }
      tonePlayerRef.current?.dispose();
    };
  }, []);

  const stopLoop = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (status !== 'playing') {
      stopLoop();
      return;
    }

    startedAtRef.current = performance.now();
    const baseElapsed = elapsedRef.current;

    const tick = (now: number) => {
      const next = baseElapsed + Math.max(0, now - startedAtRef.current);
      elapsedRef.current = next;
      setElapsedMs(next);

      const curEnd = cutInState ? cutInState.current.settleAtMs : currentSchedule.totalDurationMs;
      const tunedEnd = cutInState ? cutInState.tuned.settleAtMs : tunedSchedule.totalDurationMs;
      const bothDone = next >= Math.max(curEnd, tunedEnd);

      if (bothDone) {
        rafRef.current = null;
        setStatus('finished');
        return;
      }
      rafRef.current = window.requestAnimationFrame(tick);
    };

    rafRef.current = window.requestAnimationFrame(tick);
    return stopLoop;
  }, [status, cutInState, currentSchedule.totalDurationMs, tunedSchedule.totalDurationMs, stopLoop]);

  useEffect(() => {
    if (!toneEnabled || status !== 'playing') {
      tonePlayerRef.current?.stopAll(0);
      lastSpokenRef.current = { current: null, tuned: null };
      return;
    }

    const player = getTonePlayer();
    const syncProfile = (profile: PacingProfile, schedule: PacingSchedule, snapshot: PlaybackSnapshot) => {
      const key = snapshot.activeSentenceKey;
      if (key === lastSpokenRef.current[profile]) return;
      lastSpokenRef.current[profile] = key;

      if (!key) {
        const fadeMs = profile === 'tuned' && cutInState?.tuned ? schedule.rules.cutInFadeMs : 0;
        player.stop(profile, fadeMs);
        return;
      }

      const turn = schedule.turns[snapshot.activeTurnIndex];
      const sentence = turn?.sentences.find((item) => item.id === snapshot.speakingSentenceId);
      if (!sentence) return;
      const remaining = Math.max(200, sentence.endMs - snapshot.elapsedMs);
      player.playSentence(profile, remaining);
    };

    syncProfile('current', currentSchedule, currentSnapshot);
    syncProfile('tuned', tunedSchedule, tunedSnapshot);
  }, [
    toneEnabled,
    status,
    currentSchedule,
    tunedSchedule,
    currentSnapshot,
    tunedSnapshot,
    cutInState,
    getTonePlayer,
  ]);

  const handlePlayBoth = () => {
    stopLoop();
    tonePlayerRef.current?.stopAll(0);
    if (toneEnabled) getTonePlayer().unlock();
    lastSpokenRef.current = { current: null, tuned: null };
    elapsedRef.current = 0;
    setElapsedMs(0);
    setCutInState(null);
    setRunId((n) => n + 1);
    setStatus('playing');
  };

  const handlePauseResume = () => {
    if (status === 'playing') {
      stopLoop();
      tonePlayerRef.current?.stopAll(0);
      setStatus('paused');
    } else if (status === 'paused') {
      if (toneEnabled) getTonePlayer().unlock();
      setStatus('playing');
    }
  };

  const handleReset = () => {
    stopLoop();
    tonePlayerRef.current?.stopAll(0);
    lastSpokenRef.current = { current: null, tuned: null };
    elapsedRef.current = 0;
    setElapsedMs(0);
    setCutInState(null);
    setRunId((n) => n + 1);
    setStatus('idle');
  };

  const handleCutInNow = () => {
    if (status !== 'playing' && status !== 'paused') return;
    const at = elapsedRef.current;
    const currentCut = computeCutIn(currentSchedule, at);
    const tunedCut = computeCutIn(tunedSchedule, at);
    setCutInState({ current: currentCut, tuned: tunedCut });

    if (toneEnabled && tonePlayerRef.current) {
      tonePlayerRef.current.stop('current', 0);
      if (tunedCut.finishingSentenceId === null) {
        tonePlayerRef.current.stop('tuned', tunedCut.fadeOutMs);
      } else {
        const remaining = Math.max(0, tunedCut.settleAtMs - at);
        if (remaining <= tunedCut.fadeOutMs) {
          tonePlayerRef.current.stop('tuned', remaining);
        }
      }
    }

    if (at >= Math.max(currentCut.settleAtMs, tunedCut.settleAtMs)) {
      stopLoop();
      setStatus('finished');
    } else if (status === 'paused') {
      setStatus('playing');
    }
  };

  const handlePresetChange = (nextId: string) => {
    stopLoop();
    tonePlayerRef.current?.stopAll(0);
    lastSpokenRef.current = { current: null, tuned: null };
    elapsedRef.current = 0;
    setElapsedMs(0);
    setCutInState(null);
    setPresetId(nextId);
    setRunId((n) => n + 1);
    setStatus('idle');
  };

  const handleToggleTone = () => {
    const next = !toneEnabled;
    if (next) {
      getTonePlayer().unlock();
    } else {
      tonePlayerRef.current?.stopAll(0);
    }
    setToneEnabled(next);
  };

  const canPauseOrResume = status === 'playing' || status === 'paused';
  const canCutIn = (status === 'playing' || status === 'paused') && cutInState === null;

  return (
    <div className="ws2 pacing-compare" data-wl="sg" data-testid="pacing-compare-view">
      <header className="pc-toolbar">
        <div className="pc-brand">
          <span className="pc-kicker">AMADEUS · PACING WORKBENCH</span>
          <h1 className="pc-heading">Arrival &amp; Pacing Comparison</h1>
        </div>

        <div className="pc-controls" role="toolbar" aria-label="Pacing playback controls">
          <label className="pc-preset-label">
            <span className="pc-preset-caption">Preset</span>
            <select
              className="pc-select"
              aria-label="Dialogue preset"
              value={preset.id}
              onChange={(e) => handlePresetChange(e.target.value)}
            >
              {PACING_PRESETS.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>

          <button type="button" className="pc-btn is-primary" onClick={handlePlayBoth}>
            Play Both
          </button>

          <button
            type="button"
            className="pc-btn"
            disabled={!canPauseOrResume}
            onClick={handlePauseResume}
          >
            {status === 'paused' ? 'Resume' : 'Pause'}
          </button>

          <button
            type="button"
            className="pc-btn is-warn"
            disabled={!canCutIn}
            onClick={handleCutInNow}
          >
            Cut-in Now
          </button>

          <button type="button" className="pc-btn" onClick={handleReset}>
            Reset
          </button>

          <button
            type="button"
            className={`pc-btn${toneEnabled ? ' is-active' : ''}`}
            aria-pressed={toneEnabled}
            onClick={handleToggleTone}
          >
            Soft Voice Tone: {toneEnabled ? 'On' : 'Off'}
          </button>
        </div>
      </header>

      <div className="pc-preset-bar">
        <span className="pc-preset-desc">{preset.description}</span>
        <span className="pc-clock" data-testid="pacing-global-clock">
          Clock: {Math.round(elapsedMs)} ms · Status: {status}
        </span>
      </div>

      <div className="pc-grid">
        <ComparisonPane
          profile="current"
          schedule={currentSchedule}
          snapshot={currentSnapshot}
          scope={`pacing:${preset.id}:current:${runId}`}
          cutIn={cutInState?.current ?? null}
        />
        <ComparisonPane
          profile="tuned"
          schedule={tunedSchedule}
          snapshot={tunedSnapshot}
          scope={`pacing:${preset.id}:tuned:${runId}`}
          cutIn={cutInState?.tuned ?? null}
        />
      </div>
    </div>
  );
}
