import { describe, expect, it } from 'vitest';
import {
  computeCutIn,
  computeEllipsisPauseMs,
  computeSchedule,
  computeSentenceGapMs,
  evaluatePlayback,
  PACING_PRESETS,
  PACING_RULES,
} from './pacingCadence';

describe('pacingCadence', () => {
  const mixedPreset = PACING_PRESETS.find((p) => p.id === 'mixed-ellipsis')!;
  const multiTurnPreset = PACING_PRESETS.find((p) => p.id === 'multi-turn')!;
  const cutInPreset = PACING_PRESETS.find((p) => p.id === 'mid-cut-in')!;

  it('adds a pre-speech pause in tuned while current starts immediately', () => {
    const current = computeSchedule(mixedPreset, 'current');
    const tuned = computeSchedule(mixedPreset, 'tuned');

    expect(current.turns[0].preSpeechEndMs).toBe(0);
    expect(current.turns[0].sentences[0].startMs).toBe(0);

    expect(tuned.turns[0].preSpeechEndMs).toBe(PACING_RULES.tuned.preSpeechPauseMs);
    expect(tuned.turns[0].preSpeechEndMs).toBeGreaterThan(0);
    expect(tuned.turns[0].sentences[0].startMs).toBe(PACING_RULES.tuned.preSpeechPauseMs);

    const earlyCurrent = evaluatePlayback(current, 200);
    const earlyTuned = evaluatePlayback(tuned, 200);
    expect(earlyCurrent.phase).toBe('speaking');
    expect(earlyCurrent.speakingSentenceId).toBe(1);
    expect(earlyTuned.phase).toBe('pre-speech');
    expect(earlyTuned.speakingSentenceId).toBeNull();
  });

  it('gives long sentences longer post-sentence gaps than short sentences in tuned', () => {
    const shortLine = mixedPreset.turns[0].sentences[0].ja;
    const longLine = mixedPreset.turns[0].sentences[1].ja;

    const currentShortGap = computeSentenceGapMs(shortLine, 'current');
    const currentLongGap = computeSentenceGapMs(longLine, 'current');
    expect(currentShortGap).toBe(currentLongGap);

    const tunedShortGap = computeSentenceGapMs(shortLine, 'tuned');
    const tunedLongGap = computeSentenceGapMs(longLine, 'tuned');
    expect(tunedLongGap).toBeGreaterThan(tunedShortGap);

    const tuned = computeSchedule(mixedPreset, 'tuned');
    expect(tuned.turns[0].sentences[1].gapMs).toBeGreaterThan(tuned.turns[0].sentences[0].gapMs);
  });

  it('adds a measurable ellipsis pause for …… sentences in tuned only', () => {
    const plainLine = mixedPreset.turns[0].sentences[0].ja;
    const ellipsisLine = mixedPreset.turns[0].sentences[2].ja;

    expect(computeEllipsisPauseMs(plainLine, 'tuned')).toBe(0);
    expect(computeEllipsisPauseMs(ellipsisLine, 'current')).toBe(0);
    expect(computeEllipsisPauseMs(ellipsisLine, 'tuned')).toBe(PACING_RULES.tuned.ellipsisPauseMs);
    expect(computeEllipsisPauseMs(ellipsisLine, 'tuned')).toBeGreaterThan(0);

    const tuned = computeSchedule(mixedPreset, 'tuned');
    const ellipsisSentence = tuned.turns[0].sentences[2];
    expect(ellipsisSentence.ellipsisMs).toBe(PACING_RULES.tuned.ellipsisPauseMs);

    const duringEllipsis = evaluatePlayback(tuned, ellipsisSentence.ellipsisStartMs + 100);
    expect(duringEllipsis.phase).toBe('ellipsis-pause');
    expect(duringEllipsis.visibleTurns[0].segments.map((s) => s.id)).toEqual([1, 2]);
  });

  it('stops both profiles cleanly on cut-in without emitting any later sentences', () => {
    const current = computeSchedule(cutInPreset, 'current');
    const tuned = computeSchedule(cutInPreset, 'tuned');

    const tunedSecond = tuned.turns[0].sentences[1];
    const cutAt = tunedSecond.startMs + 250;

    const currentCut = computeCutIn(current, cutAt);
    const tunedCut = computeCutIn(tuned, cutAt);

    expect(currentCut.abrupt).toBe(true);
    expect(currentCut.settleAtMs).toBe(cutAt);

    expect(tunedCut.abrupt).toBe(false);
    expect(tunedCut.finishingSentenceId).toBe(2);
    expect(tunedCut.settleAtMs).toBe(tunedSecond.endMs);

    const settlingTuned = evaluatePlayback(tuned, cutAt + 50, tunedCut);
    expect(settlingTuned.phase).toBe('cut-in-settling');
    expect(settlingTuned.speakingSentenceId).toBe(2);

    const afterCurrent = evaluatePlayback(current, current.totalDurationMs + 5000, currentCut);
    const afterTuned = evaluatePlayback(tuned, tuned.totalDurationMs + 5000, tunedCut);

    expect(afterCurrent.phase).toBe('stopped');
    expect(afterCurrent.done).toBe(true);
    expect(afterCurrent.visibleTurns[0].segments.every((s) => s.id <= (currentCut.lastSentenceId ?? 0))).toBe(true);

    expect(afterTuned.phase).toBe('stopped');
    expect(afterTuned.done).toBe(true);
    expect(afterTuned.visibleTurns[0].segments.map((s) => s.id)).toEqual([1, 2]);
  });

  it('does not leak the next sentence when cut-in occurs during an ellipsis pause', () => {
    const tuned = computeSchedule(mixedPreset, 'tuned');
    const third = tuned.turns[0].sentences[2];
    const cutAt = third.ellipsisStartMs + 120;

    const cut = computeCutIn(tuned, cutAt);
    expect(cut.lastSentenceId).toBe(2);
    expect(cut.finishingSentenceId).toBeNull();

    const settled = evaluatePlayback(tuned, cut.settleAtMs + 500, cut);
    expect(settled.phase).toBe('stopped');
    expect(settled.visibleTurns[0].segments.map((s) => s.id)).toEqual([1, 2]);
  });

  it('holds post-speech silence in tuned before settling to idle', () => {
    const current = computeSchedule(mixedPreset, 'current');
    const tuned = computeSchedule(mixedPreset, 'tuned');

    const currentLast = current.turns[0];
    expect(currentLast.postSpeechEndMs).toBe(currentLast.postSpeechStartMs);

    const tunedLast = tuned.turns[0];
    expect(tunedLast.postSpeechEndMs - tunedLast.postSpeechStartMs).toBe(PACING_RULES.tuned.postSpeechSilenceMs);

    const duringPostSilence = evaluatePlayback(tuned, tunedLast.postSpeechStartMs + 150);
    expect(duringPostSilence.phase).toBe('post-speech-silence');
    expect(duringPostSilence.done).toBe(false);

    const settled = evaluatePlayback(tuned, tuned.totalDurationMs);
    expect(settled.phase).toBe('idle');
    expect(settled.done).toBe(true);
  });

  it('schedules multi-turn presets monotonically across all turns', () => {
    const tuned = computeSchedule(multiTurnPreset, 'tuned');
    expect(tuned.turns).toHaveLength(3);
    expect(tuned.turns[1].userAtMs).toBeGreaterThanOrEqual(tuned.turns[0].postSpeechEndMs);
    expect(tuned.turns[2].userAtMs).toBeGreaterThanOrEqual(tuned.turns[1].postSpeechEndMs);

    const finalSnap = evaluatePlayback(tuned, tuned.totalDurationMs);
    expect(finalSnap.visibleTurns).toHaveLength(3);
    expect(finalSnap.done).toBe(true);
  });
});
