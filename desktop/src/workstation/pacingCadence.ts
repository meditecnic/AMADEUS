import type { BilingualSegment } from '../components/BilingualMessage';

export type PacingProfile = 'current' | 'tuned';

export type CutInBehavior = 'abrupt' | 'finish-sentence';

export interface PacingRuleSet {
  profile: PacingProfile;
  label: string;
  subtitle: string;
  preSpeechPauseMs: number;
  shortSentenceMaxChars: number;
  longSentenceMinChars: number;
  shortSentenceGapMs: number;
  mediumSentenceGapMs: number;
  longSentenceGapMs: number;
  ellipsisPauseMs: number;
  cutInBehavior: CutInBehavior;
  cutInFadeMs: number;
  postSpeechSilenceMs: number;
  turnReplyGapMs: number;
}

export const PACING_RULES: Record<PacingProfile, PacingRuleSet> = {
  current: {
    profile: 'current',
    label: 'Current',
    subtitle: 'Flat network-driven cadence',
    preSpeechPauseMs: 0,
    shortSentenceMaxChars: 14,
    longSentenceMinChars: 22,
    shortSentenceGapMs: 220,
    mediumSentenceGapMs: 220,
    longSentenceGapMs: 220,
    ellipsisPauseMs: 0,
    cutInBehavior: 'abrupt',
    cutInFadeMs: 0,
    postSpeechSilenceMs: 0,
    turnReplyGapMs: 360,
  },
  tuned: {
    profile: 'tuned',
    label: 'Tuned',
    subtitle: 'Human-paced conversational cadence',
    preSpeechPauseMs: 480,
    shortSentenceMaxChars: 14,
    longSentenceMinChars: 22,
    shortSentenceGapMs: 240,
    mediumSentenceGapMs: 420,
    longSentenceGapMs: 640,
    ellipsisPauseMs: 520,
    cutInBehavior: 'finish-sentence',
    cutInFadeMs: 180,
    postSpeechSilenceMs: 720,
    turnReplyGapMs: 420,
  },
};

export interface DialogueSentence {
  id: number;
  ja: string;
  zh: string;
  emotion?: string;
}

export interface DialogueTurn {
  id: string;
  userText: string;
  sentences: DialogueSentence[];
}

export interface DialoguePreset {
  id: string;
  label: string;
  description: string;
  suggestedCutInMs?: number;
  turns: DialogueTurn[];
}

export const PACING_PRESETS: readonly DialoguePreset[] = [
  {
    id: 'mixed-ellipsis',
    label: '短长句与省略号 · Mixed + Ellipsis',
    description: 'Short opening, multi-clause explanation, …… hesitation beat, and a calm closing line.',
    turns: [
      {
        id: 'turn-1',
        userText: '今天的实验记录整理得怎么样了？',
        sentences: [
          {
            id: 1,
            ja: '記録は順調よ。',
            zh: '记录很顺利。',
            emotion: 'neutral',
          },
          {
            id: 2,
            ja: 'まず、観測したことを方眼紙に一つずつ整理してから、仮説を確かめましょう。',
            zh: '先把观测到的事情逐一整理在方格纸上，再慢慢核对假设吧。',
            emotion: 'intellectual',
          },
          {
            id: 3,
            ja: '……もっとも、あそこまで夜更かしばかりされるのは感心しないけれど。',
            zh: '……不过总是熬夜到那么晚，实在让人没法赞同就是了。',
            emotion: 'teasing',
          },
          {
            id: 4,
            ja: '結論は急がずに待つの。',
            zh: '别急着下结论，等结果就好。',
            emotion: 'happy',
          },
        ],
      },
    ],
  },
  {
    id: 'multi-turn',
    label: '多轮对话 · Multi-Turn Exchange',
    description: 'Three short back-and-forth exchanges grounded in the photo-selection dialogue.',
    turns: [
      {
        id: 'photo-1',
        userText: '给我挑一张洗出来。甲，只有海。乙，伸进来半只手，画面也斜了。',
        sentences: [
          {
            id: 1,
            ja: '一枚だけなら甲。',
            zh: '只洗一张就选甲。',
            emotion: 'neutral',
          },
          {
            id: 2,
            ja: '乙なら、左下は切るわね。',
            zh: '换成乙的话，我会把左下角裁掉。',
            emotion: 'intellectual',
          },
        ],
      },
      {
        id: 'photo-2',
        userText: '我偏要留乙。',
        sentences: [
          {
            id: 1,
            ja: '……じゃ、何で私に選ばせたのよ。',
            zh: '……那你干嘛还让我挑啊。',
            emotion: 'teasing',
          },
        ],
      },
      {
        id: 'photo-3',
        userText: '多扫出一格底片。赶来自拍的是我爸，就赶上那么一点。',
        sentences: [
          {
            id: 1,
            ja: 'ちょっと待って。',
            zh: '等一下。',
            emotion: 'surprised',
          },
          {
            id: 2,
            ja: 'それ、切っちゃだめ。',
            zh: '那可不能裁。',
            emotion: 'serious',
          },
        ],
      },
    ],
  },
  {
    id: 'mid-cut-in',
    label: '中途打断 · Mid-Reply Cut-In',
    description: 'Trigger Cut-in Now mid-reply to compare abrupt stop against finish-sentence settle.',
    suggestedCutInMs: 2400,
    turns: [
      {
        id: 'cut-1',
        userText: '先把上次的观测笔记和结论都过一遍吧。',
        sentences: [
          {
            id: 1,
            ja: '接続は安定しているわ。',
            zh: '连接很稳定。',
            emotion: 'neutral',
          },
          {
            id: 2,
            ja: '仮説から丁寧に確かめようとする姿勢は嫌いじゃないし、記録も順調よ。',
            zh: '从假设开始仔细求证的态度我并不讨厌，记录也很顺利。',
            emotion: 'intellectual',
          },
          {
            id: 3,
            ja: '……結論を急がずにデータを待つ時間は、少しだけ落ち着くの。',
            zh: '……不急着下结论、静静等待数据的那段时间，反而让人稍微安心一点。',
            emotion: 'calm',
          },
          {
            id: 4,
            ja: '次の結果を待ちましょう。',
            zh: '等下一次结果吧。',
            emotion: 'happy',
          },
        ],
      },
    ],
  },
];

export interface ScheduledSentence {
  turnIndex: number;
  sentenceIndex: number;
  id: number;
  ja: string;
  zh: string;
  emotion?: string;
  ellipsisStartMs: number;
  ellipsisEndMs: number;
  ellipsisMs: number;
  startMs: number;
  endMs: number;
  durationMs: number;
  gapEndMs: number;
  gapMs: number;
}

export interface ScheduledTurn {
  turnIndex: number;
  id: string;
  userText: string;
  userAtMs: number;
  preSpeechStartMs: number;
  preSpeechEndMs: number;
  sentences: ScheduledSentence[];
  postSpeechStartMs: number;
  postSpeechEndMs: number;
}

export interface PacingSchedule {
  presetId: string;
  profile: PacingProfile;
  rules: PacingRuleSet;
  turns: ScheduledTurn[];
  totalDurationMs: number;
}

export interface CutInResolution {
  profile: PacingProfile;
  requestedAtMs: number;
  settleAtMs: number;
  fadeOutMs: number;
  abrupt: boolean;
  /** Inclusive turn index and sentence ID of the last sentence permitted to appear. */
  lastTurnIndex: number;
  lastSentenceId: number | null;
  finishingTurnIndex: number | null;
  finishingSentenceId: number | null;
}

export type PlaybackPhase =
  | 'idle'
  | 'pre-speech'
  | 'ellipsis-pause'
  | 'speaking'
  | 'sentence-gap'
  | 'cut-in-settling'
  | 'post-speech-silence'
  | 'stopped';

export interface VisibleTurnState {
  id: string;
  turnIndex: number;
  userText: string;
  segments: BilingualSegment[];
  streaming: boolean;
  speakingId: number | null;
  cutOff: boolean;
}

export interface PlaybackSnapshot {
  profile: PacingProfile;
  elapsedMs: number;
  phase: PlaybackPhase;
  phaseLabel: string;
  activeTurnIndex: number;
  speakingSentenceId: number | null;
  activeSentenceKey: string | null;
  visibleTurns: VisibleTurnState[];
  progress: number;
  done: boolean;
}

const ELLIPSIS_PATTERN = /……|\.\.\.|…/;
const MULTI_CLAUSE_PATTERN = /[、，；;]/;

export function hasEllipsis(text: string): boolean {
  return ELLIPSIS_PATTERN.test(text);
}

/** Matches the procedural soft-tone scaling in dev-mock/runtime.ts (`toneFor`). */
export function estimateSpeechDurationMs(ja: string): number {
  const chars = Array.from(ja.trim()).length;
  return Math.max(600, Math.min(3600, Math.round(chars * 115)));
}

export function computeEllipsisPauseMs(ja: string, profile: PacingProfile): number {
  const rules = PACING_RULES[profile];
  return hasEllipsis(ja) ? rules.ellipsisPauseMs : 0;
}

export function computeSentenceGapMs(ja: string, profile: PacingProfile): number {
  const rules = PACING_RULES[profile];
  if (profile === 'current') return rules.shortSentenceGapMs;
  const chars = Array.from(ja.trim()).length;
  const multiClause = MULTI_CLAUSE_PATTERN.test(ja);
  if (chars >= rules.longSentenceMinChars || (multiClause && chars > rules.shortSentenceMaxChars)) {
    return rules.longSentenceGapMs;
  }
  if (chars <= rules.shortSentenceMaxChars) {
    return rules.shortSentenceGapMs;
  }
  return rules.mediumSentenceGapMs;
}

export function computeSchedule(preset: DialoguePreset, profile: PacingProfile): PacingSchedule {
  const rules = PACING_RULES[profile];
  const turns: ScheduledTurn[] = [];
  let cursor = 0;

  for (let turnIndex = 0; turnIndex < preset.turns.length; turnIndex += 1) {
    const turn = preset.turns[turnIndex];
    const userAtMs = cursor;
    if (turnIndex > 0) {
      cursor += rules.turnReplyGapMs;
    }

    const preSpeechStartMs = cursor;
    const preSpeechEndMs = preSpeechStartMs + rules.preSpeechPauseMs;
    cursor = preSpeechEndMs;

    const scheduledSentences: ScheduledSentence[] = [];
    for (let sentenceIndex = 0; sentenceIndex < turn.sentences.length; sentenceIndex += 1) {
      const sentence = turn.sentences[sentenceIndex];
      const ellipsisMs = computeEllipsisPauseMs(sentence.ja, profile);
      const ellipsisStartMs = cursor;
      const ellipsisEndMs = ellipsisStartMs + ellipsisMs;
      cursor = ellipsisEndMs;

      const durationMs = estimateSpeechDurationMs(sentence.ja);
      const startMs = cursor;
      const endMs = startMs + durationMs;
      cursor = endMs;

      const isLastInTurn = sentenceIndex === turn.sentences.length - 1;
      const gapMs = isLastInTurn ? 0 : computeSentenceGapMs(sentence.ja, profile);
      const gapEndMs = endMs + gapMs;
      cursor = gapEndMs;

      scheduledSentences.push({
        turnIndex,
        sentenceIndex,
        id: sentence.id,
        ja: sentence.ja,
        zh: sentence.zh,
        emotion: sentence.emotion,
        ellipsisStartMs,
        ellipsisEndMs,
        ellipsisMs,
        startMs,
        endMs,
        durationMs,
        gapEndMs,
        gapMs,
      });
    }

    const postSpeechStartMs = cursor;
    const postSpeechEndMs = postSpeechStartMs + rules.postSpeechSilenceMs;
    cursor = postSpeechEndMs;

    turns.push({
      turnIndex,
      id: turn.id,
      userText: turn.userText,
      userAtMs,
      preSpeechStartMs,
      preSpeechEndMs,
      sentences: scheduledSentences,
      postSpeechStartMs,
      postSpeechEndMs,
    });
  }

  return {
    presetId: preset.id,
    profile,
    rules,
    turns,
    totalDurationMs: cursor,
  };
}

export function computeCutIn(schedule: PacingSchedule, cutInAtMs: number): CutInResolution {
  const clampedAt = Math.max(0, Math.min(cutInAtMs, schedule.totalDurationMs));
  const { rules } = schedule;

  let lastTurnIndex = -1;
  let lastSentenceId: number | null = null;
  let speakingNow: ScheduledSentence | null = null;

  for (const turn of schedule.turns) {
    if (turn.userAtMs <= clampedAt) {
      lastTurnIndex = turn.turnIndex;
    }
    for (const sentence of turn.sentences) {
      if (sentence.startMs <= clampedAt) {
        lastTurnIndex = turn.turnIndex;
        lastSentenceId = sentence.id;
        if (clampedAt < sentence.endMs) {
          speakingNow = sentence;
        }
      }
    }
  }

  if (rules.cutInBehavior === 'abrupt') {
    return {
      profile: schedule.profile,
      requestedAtMs: clampedAt,
      settleAtMs: clampedAt,
      fadeOutMs: 0,
      abrupt: true,
      lastTurnIndex: Math.max(0, lastTurnIndex),
      lastSentenceId,
      finishingTurnIndex: null,
      finishingSentenceId: null,
    };
  }

  if (speakingNow) {
    return {
      profile: schedule.profile,
      requestedAtMs: clampedAt,
      settleAtMs: speakingNow.endMs,
      fadeOutMs: rules.cutInFadeMs,
      abrupt: false,
      lastTurnIndex: speakingNow.turnIndex,
      lastSentenceId: speakingNow.id,
      finishingTurnIndex: speakingNow.turnIndex,
      finishingSentenceId: speakingNow.id,
    };
  }

  return {
    profile: schedule.profile,
    requestedAtMs: clampedAt,
    settleAtMs: Math.min(schedule.totalDurationMs, clampedAt + rules.cutInFadeMs),
    fadeOutMs: rules.cutInFadeMs,
    abrupt: false,
    lastTurnIndex: Math.max(0, lastTurnIndex),
    lastSentenceId,
    finishingTurnIndex: null,
    finishingSentenceId: null,
  };
}

function isSentenceAllowedAfterCutIn(
  turnIndex: number,
  sentenceId: number,
  cutIn: CutInResolution | null,
): boolean {
  if (!cutIn) return true;
  if (turnIndex < cutIn.lastTurnIndex) return true;
  if (turnIndex > cutIn.lastTurnIndex) return false;
  if (cutIn.lastSentenceId === null) return false;
  return sentenceId <= cutIn.lastSentenceId;
}

export function evaluatePlayback(
  schedule: PacingSchedule,
  rawElapsedMs: number,
  cutIn: CutInResolution | null = null,
): PlaybackSnapshot {
  const effectiveEnd = cutIn ? cutIn.settleAtMs : schedule.totalDurationMs;
  const elapsedMs = Math.max(0, Math.min(rawElapsedMs, effectiveEnd));
  const total = Math.max(1, schedule.totalDurationMs);

  const visibleTurns: VisibleTurnState[] = [];
  let phase: PlaybackPhase = 'idle';
  let phaseLabel = 'idle';
  let activeTurnIndex = 0;
  let speakingSentenceId: number | null = null;
  let activeSentenceKey: string | null = null;

  const isCutInActive = cutIn !== null && rawElapsedMs >= cutIn.requestedAtMs;
  const isCutInSettled = cutIn !== null && rawElapsedMs >= cutIn.settleAtMs;
  const done = cutIn ? isCutInSettled : rawElapsedMs >= schedule.totalDurationMs;

  for (const turn of schedule.turns) {
    if (elapsedMs < turn.userAtMs) break;
    if (cutIn && turn.turnIndex > cutIn.lastTurnIndex) break;

    activeTurnIndex = turn.turnIndex;
    const segments: BilingualSegment[] = [];
    let turnSpeakingId: number | null = null;

    for (const sentence of turn.sentences) {
      if (!isSentenceAllowedAfterCutIn(turn.turnIndex, sentence.id, cutIn)) break;
      if (elapsedMs >= sentence.startMs) {
        segments.push({ id: sentence.id, ja: sentence.ja, zh: sentence.zh });
        const speakingThis =
          !isCutInSettled
          && elapsedMs < sentence.endMs
          && (!isCutInActive || (
            cutIn?.finishingTurnIndex === turn.turnIndex && cutIn?.finishingSentenceId === sentence.id
          ));
        if (speakingThis) {
          turnSpeakingId = sentence.id;
          speakingSentenceId = sentence.id;
          activeSentenceKey = `${turn.id}:${sentence.id}`;
        }
      }
    }

    const isLastVisibleTurn = cutIn
      ? turn.turnIndex === cutIn.lastTurnIndex
      : turn.turnIndex === schedule.turns.length - 1;
    const cutOff = Boolean(isCutInSettled && isLastVisibleTurn);
    const streaming = !done && elapsedMs < turn.postSpeechEndMs;

    visibleTurns.push({
      id: turn.id,
      turnIndex: turn.turnIndex,
      userText: turn.userText,
      segments,
      streaming,
      speakingId: turnSpeakingId,
      cutOff,
    });
  }

  if (isCutInSettled) {
    phase = 'stopped';
    phaseLabel = cutIn.abrupt ? 'stopped (abrupt cut-in)' : 'stopped (cut-in settled)';
  } else if (isCutInActive) {
    phase = 'cut-in-settling';
    phaseLabel = cutIn.finishingSentenceId !== null
      ? `cut-in settling (#${cutIn.finishingSentenceId})`
      : 'cut-in settling';
  } else if (done) {
    phase = 'idle';
    phaseLabel = 'idle';
  } else if (rawElapsedMs > 0 || schedule.totalDurationMs > 0) {
    const turn = schedule.turns[activeTurnIndex];
    if (turn) {
      if (elapsedMs < turn.preSpeechEndMs && turn.preSpeechEndMs > turn.preSpeechStartMs) {
        phase = 'pre-speech';
        phaseLabel = 'pre-speech';
      } else {
        let matched = false;
        for (const sentence of turn.sentences) {
          if (sentence.ellipsisMs > 0 && elapsedMs >= sentence.ellipsisStartMs && elapsedMs < sentence.ellipsisEndMs) {
            phase = 'ellipsis-pause';
            phaseLabel = `ellipsis pause (#${sentence.id})`;
            matched = true;
            break;
          }
          if (elapsedMs >= sentence.startMs && elapsedMs < sentence.endMs) {
            phase = 'speaking';
            phaseLabel = `speaking #${sentence.id}`;
            matched = true;
            break;
          }
          if (sentence.gapMs > 0 && elapsedMs >= sentence.endMs && elapsedMs < sentence.gapEndMs) {
            phase = 'sentence-gap';
            phaseLabel = `gap after #${sentence.id}`;
            matched = true;
            break;
          }
        }
        if (!matched && elapsedMs >= turn.postSpeechStartMs && elapsedMs < turn.postSpeechEndMs) {
          phase = 'post-speech-silence';
          phaseLabel = 'post-speech silence';
        }
      }
    }
  }

  return {
    profile: schedule.profile,
    elapsedMs: Math.round(elapsedMs),
    phase,
    phaseLabel,
    activeTurnIndex,
    speakingSentenceId,
    activeSentenceKey,
    visibleTurns,
    progress: Math.min(1, elapsedMs / total),
    done,
  };
}
