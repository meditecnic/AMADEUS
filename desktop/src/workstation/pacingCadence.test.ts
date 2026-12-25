import { describe, expect, it } from 'vitest';
import { beat, silenceBetween } from '../hooks/amadeusWS/pace';
import {
  computeCutIn,
  computeEllipsisPauseMs,
  computeSchedule,
  computeSentenceGapMs,
  evaluatePlayback,
  PACING_PRESETS,
  PACING_RULES,
  type DialoguePreset,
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

  it('derives tuned inter-sentence gaps directly from pace.ts beat() and silenceBetween()', () => {
    const [s1, s2, s3] = mixedPreset.turns[0].sentences;

    expect(computeSentenceGapMs(s1.ja, s2.ja, 'current')).toBe(PACING_RULES.current.flatSentenceGapMs);
    expect(computeSentenceGapMs(s2.ja, s3.ja, 'current')).toBe(PACING_RULES.current.flatSentenceGapMs);

    const tunedShortGap = computeSentenceGapMs(s1.ja, s2.ja, 'tuned');
    const tunedLongGap = computeSentenceGapMs(s2.ja, s3.ja, 'tuned');
    expect(tunedShortGap).toBe(beat(s1.ja, s2.ja) - silenceBetween(s1.ja, s2.ja));
    expect(tunedLongGap).toBe(beat(s2.ja, s3.ja) - silenceBetween(s2.ja, s3.ja));
    expect(tunedLongGap).toBeGreaterThan(tunedShortGap);

    const tuned = computeSchedule(mixedPreset, 'tuned');
    expect(tuned.turns[0].sentences[1].gapMs).toBe(tunedLongGap);
    expect(tuned.turns[0].sentences[1].gapMs + tuned.turns[0].sentences[2].ellipsisMs).toBe(beat(s2.ja, s3.ja));
  });

  it('derives the …… ellipsis pause directly from pace.ts silenceBetween() in tuned only', () => {
    const [s1, s2, s3] = mixedPreset.turns[0].sentences;

    expect(computeEllipsisPauseMs(s1.ja, s2.ja, 'tuned')).toBe(0);
    expect(computeEllipsisPauseMs(s2.ja, s3.ja, 'current')).toBe(0);
    expect(computeEllipsisPauseMs(s2.ja, s3.ja, 'tuned')).toBe(silenceBetween(s2.ja, s3.ja));
    expect(computeEllipsisPauseMs(s2.ja, s3.ja, 'tuned')).toBe(600);
    expect(computeEllipsisPauseMs('そう……', s1.ja, 'tuned')).toBe(silenceBetween('そう……', s1.ja));

    const tuned = computeSchedule(mixedPreset, 'tuned');
    const ellipsisSentence = tuned.turns[0].sentences[2];
    expect(ellipsisSentence.ellipsisMs).toBe(600);

    const duringEllipsis = evaluatePlayback(tuned, ellipsisSentence.ellipsisStartMs + 100);
    expect(duringEllipsis.phase).toBe('ellipsis-pause');
    expect(duringEllipsis.visibleTurns[0].segments.map((s) => s.id)).toEqual([1, 2]);
  });

  it('delivers Japanese first with subtitle coming in tuned, then backfills zh with late=true', () => {
    const current = computeSchedule(mixedPreset, 'current');
    const tuned = computeSchedule(mixedPreset, 'tuned');
    const first = tuned.turns[0].sentences[0];

    const currentAtStart = evaluatePlayback(current, 10);
    expect(currentAtStart.visibleTurns[0].segments[0]).toEqual({
      id: 1,
      ja: first.ja,
      zh: first.zh,
    });

    const beforeZh = evaluatePlayback(tuned, first.startMs + 100);
    expect(beforeZh.visibleTurns[0].segments[0]).toEqual({
      id: 1,
      ja: first.ja,
      zh: '',
      subtitle: 'coming',
    });

    const afterZh = evaluatePlayback(tuned, first.zhReadyAtMs);
    expect(afterZh.visibleTurns[0].segments[0]).toEqual({
      id: 1,
      ja: first.ja,
      zh: first.zh,
      late: true,
    });
  });

  it('trails off long remaining speech via breath.ts on cut-in and finishes nearly-done sentences', () => {
    const current = computeSchedule(cutInPreset, 'current');
    const tuned = computeSchedule(cutInPreset, 'tuned');

    const tunedSecond = tuned.turns[0].sentences[1];
    const earlyCutAt = tunedSecond.startMs + 250;

    const currentCut = computeCutIn(current, earlyCutAt);
    const tunedCut = computeCutIn(tuned, earlyCutAt);

    expect(currentCut.abrupt).toBe(true);
    expect(currentCut.settleAtMs).toBe(earlyCutAt);

    expect(tunedCut.abrupt).toBe(false);
    expect(tunedCut.trailedOff).toBe(true);
    expect(tunedCut.finishingSentenceId).toBe(2);
    expect(tunedCut.fadeOutMs).toBe(250);
    expect(tunedCut.settleAtMs).toBeGreaterThan(earlyCutAt);
    expect(tunedCut.settleAtMs).toBeLessThan(tunedSecond.endMs);
    expect(tunedCut.settleAtMs - earlyCutAt).toBeLessThanOrEqual(1500);

    const settlingTuned = evaluatePlayback(tuned, earlyCutAt + 50, tunedCut);
    expect(settlingTuned.phase).toBe('cut-in-settling');
    expect(settlingTuned.phaseLabel).toBe('cut-in trailing off (#2)');
    expect(settlingTuned.speakingSentenceId).toBe(2);

    const afterCurrent = evaluatePlayback(current, current.totalDurationMs + 5000, currentCut);
    const afterTuned = evaluatePlayback(tuned, tuned.totalDurationMs + 5000, tunedCut);

    expect(afterCurrent.phase).toBe('stopped');
    expect(afterCurrent.done).toBe(true);
    expect(afterCurrent.visibleTurns[0].segments.every((s) => s.id <= (currentCut.lastSentenceId ?? 0))).toBe(true);

    expect(afterTuned.phase).toBe('stopped');
    expect(afterTuned.done).toBe(true);
    expect(afterTuned.visibleTurns[0].segments.map((s) => s.id)).toEqual([1, 2]);

    // When less than 1s remains (breath.ts NEARLY_DONE_S), tuned finishes the sentence cleanly.
    const nearEndCutAt = tunedSecond.endMs - 600;
    const nearEndCut = computeCutIn(tuned, nearEndCutAt);
    expect(nearEndCut.trailedOff).toBe(false);
    expect(nearEndCut.settleAtMs).toBe(tunedSecond.endMs);
  });

  it('emits no further sentences or pending subtitles after a stopped cut-in', () => {
    const quickBreathPreset: DialoguePreset = {
      id: 'quick-breath',
      label: 'Quick Breath',
      description: 'Clause comma early in a long sentence triggers a breath stop before late zh arrives.',
      turns: [
        {
          id: 'qb-1',
          userText: '测试打断字幕停止。',
          sentences: [
            {
              id: 1,
              ja: 'まあ、それについてはもう少し詳しく確かめてから話すつもりだったのよ。',
              zh: '嘛，关于那个我本来打算再仔细确认一下再说的。',
            },
            {
              id: 2,
              ja: '次の文は出ないはず。',
              zh: '下一句不应该出现。',
            },
          ],
        },
      ],
    };

    const tuned = computeSchedule(quickBreathPreset, 'tuned');
    const first = tuned.turns[0].sentences[0];
    const cutAt = first.startMs + 20;
    const cut = computeCutIn(tuned, cutAt);

    expect(cut.settleAtMs).toBeLessThan(first.zhReadyAtMs);

    const stopped = evaluatePlayback(tuned, tuned.totalDurationMs + 5000, cut);
    expect(stopped.phase).toBe('stopped');
    expect(stopped.visibleTurns[0].segments).toEqual([
      {
        id: 1,
        ja: first.ja,
        zh: '',
        subtitle: 'never',
      },
    ]);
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

  it('holds 600ms post-speech silence in tuned before settling to idle', () => {
    const current = computeSchedule(mixedPreset, 'current');
    const tuned = computeSchedule(mixedPreset, 'tuned');

    const currentLast = current.turns[0];
    expect(currentLast.postSpeechEndMs).toBe(currentLast.postSpeechStartMs);

    const tunedLast = tuned.turns[0];
    expect(PACING_RULES.tuned.postSpeechSilenceMs).toBe(600);
    expect(tunedLast.postSpeechEndMs - tunedLast.postSpeechStartMs).toBe(600);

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
