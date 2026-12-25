import type { BilingualSegment } from '../components/BilingualMessage';
import { beat, silenceBetween } from '../hooks/amadeusWS/pace';
import { fallsSilentAt } from '../hooks/breath';

export type PacingProfile = 'current' | 'tuned';

export type CutInBehavior = 'abrupt' | 'breath-trail-off';

export interface PacingSegment extends BilingualSegment {
  late?: boolean;
}

export interface PacingRuleSet {
  profile: PacingProfile;
  label: string;
  subtitle: string;
  preSpeechPauseMs: number;
  flatSentenceGapMs: number | null;
  ellipsisPauseMs: number;
  subtitleLagMs: number;
  cutInBehavior: CutInBehavior;
  cutInFadeMs: number;
  postSpeechSilenceMs: number;
  turnReplyGapMs: number;
}

const PRODUCTION_ELLIPSIS_MS = silenceBetween('……', '');
const PRODUCTION_POST_SPEECH_MS = 600;
const PRODUCTION_TRAIL_OFF_FADE_MS = 250;

export const PACING_RULES: Record<PacingProfile, PacingRuleSet> = {
  current: {
    profile: 'current',
    label: 'Current',
    subtitle: 'Flat network-driven cadence',
    preSpeechPauseMs: 0,
    flatSentenceGapMs: 220,
    ellipsisPauseMs: 0,
    subtitleLagMs: 0,
    cutInBehavior: 'abrupt',
    cutInFadeMs: 0,
    postSpeechSilenceMs: 0,
    turnReplyGapMs: 360,
  },
  tuned: {
    profile: 'tuned',
    label: 'Tuned',
    subtitle: 'Production pace.ts + breath.ts + late zh',
    preSpeechPauseMs: 480,
    flatSentenceGapMs: null,
    ellipsisPauseMs: PRODUCTION_ELLIPSIS_MS,
    subtitleLagMs: 420,
    cutInBehavior: 'breath-trail-off',
    cutInFadeMs: PRODUCTION_TRAIL_OFF_FADE_MS,
    postSpeechSilenceMs: PRODUCTION_POST_SPEECH_MS,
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
  zhReadyAtMs: number;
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
  trailedOff: boolean;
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
  segments: PacingSegment[];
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

const CLAUSE_BREATH_PATTERN = /[、，；;…]/;
const ENVELOPE_RATE_HZ = 100;
const CLAUSE_BREATH_HALF_SAMPLES = 6;

/** Matches the procedural soft-tone scaling in dev-mock/runtime.ts (`toneFor`). */
export function estimateSpeechDurationMs(ja: string): number {
  const chars = Array.from(ja.trim()).length;
  return Math.max(600, Math.min(3600, Math.round(chars * 115)));
}

export function computeEllipsisPauseMs(beforeJa: string, nextJa: string, profile: PacingProfile): number {
  if (profile === 'current') return 0;
  return silenceBetween(beforeJa, nextJa);
}

export function computeSentenceGapMs(beforeJa: string, nextJa: string, profile: PacingProfile): number {
  if (profile === 'current') return PACING_RULES.current.flatSentenceGapMs ?? 220;
  return beat(beforeJa, nextJa) - silenceBetween(beforeJa, nextJa);
}

/** Deterministic amplitude envelope so `breath.ts`'s `fallsSilentAt` resolves cut-in trail-off without audio buffers. */
function buildSpeechEnvelope(ja: string, durationMs: number): Float32Array {
  const totalSamples = Math.max(1, Math.round((durationMs / 1000) * ENVELOPE_RATE_HZ));
  const samples = new Float32Array(totalSamples);
  for (let i = 0; i < totalSamples; i += 1) {
    const t = i / ENVELOPE_RATE_HZ;
    samples[i] = 0.55 + 0.45 * Math.abs(Math.sin(t * Math.PI * 3.5));
  }
  const chars = Array.from(ja.trim());
  if (chars.length > 0) {
    for (let idx = 0; idx < chars.length; idx += 1) {
      if (!CLAUSE_BREATH_PATTERN.test(chars[idx])) continue;
      const center = Math.round(((idx + 0.5) / chars.length) * totalSamples);
      const from = Math.max(0, center - CLAUSE_BREATH_HALF_SAMPLES);
      const to = Math.min(totalSamples, center + CLAUSE_BREATH_HALF_SAMPLES);
      for (let s = from; s < to; s += 1) samples[s] = 0;
    }
  }
  return samples;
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
      const prevJa = sentenceIndex > 0 ? turn.sentences[sentenceIndex - 1].ja : '';
      const nextJa = sentenceIndex < turn.sentences.length - 1 ? turn.sentences[sentenceIndex + 1].ja : '';

      const ellipsisMs = computeEllipsisPauseMs(prevJa, sentence.ja, profile);
      const ellipsisStartMs = cursor;
      const ellipsisEndMs = ellipsisStartMs + ellipsisMs;
      cursor = ellipsisEndMs;

      const durationMs = estimateSpeechDurationMs(sentence.ja);
      const startMs = cursor;
      const zhReadyAtMs = startMs + rules.subtitleLagMs;
      const endMs = startMs + durationMs;
      cursor = endMs;

      const isLastInTurn = sentenceIndex === turn.sentences.length - 1;
      const gapMs = isLastInTurn ? 0 : computeSentenceGapMs(sentence.ja, nextJa, profile);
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
        zhReadyAtMs,
        endMs,
        durationMs,
        gapEndMs,
        gapMs,
      });
    }

    const postSpeechStartMs = cursor;
    const lastZhReadyAtMs = scheduledSentences.length > 0
      ? scheduledSentences[scheduledSentences.length - 1].zhReadyAtMs
      : postSpeechStartMs;
    const postSpeechEndMs = Math.max(postSpeechStartMs + rules.postSpeechSilenceMs, lastZhReadyAtMs);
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
      trailedOff: false,
      lastTurnIndex: Math.max(0, lastTurnIndex),
      lastSentenceId,
      finishingTurnIndex: null,
      finishingSentenceId: null,
    };
  }

  if (speakingNow) {
    const playedSec = Math.max(0, (clampedAt - speakingNow.startMs) / 1000);
    const silentSec = fallsSilentAt(buildSpeechEnvelope(speakingNow.ja, speakingNow.durationMs), ENVELOPE_RATE_HZ, playedSec);
    const settleAtMs = silentSec === null
      ? speakingNow.endMs
      : Math.min(speakingNow.endMs, Math.max(clampedAt, speakingNow.startMs + Math.round(silentSec * 1000)));
    return {
      profile: schedule.profile,
      requestedAtMs: clampedAt,
      settleAtMs,
      fadeOutMs: rules.cutInFadeMs,
      abrupt: false,
      trailedOff: silentSec !== null && settleAtMs < speakingNow.endMs,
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
    trailedOff: false,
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
    const segments: PacingSegment[] = [];
    let turnSpeakingId: number | null = null;
    const decoupled = schedule.rules.subtitleLagMs > 0;

    for (const sentence of turn.sentences) {
      if (!isSentenceAllowedAfterCutIn(turn.turnIndex, sentence.id, cutIn)) break;
      if (elapsedMs >= sentence.startMs) {
        const subtitleBlockedByCutIn = cutIn !== null && sentence.zhReadyAtMs > cutIn.settleAtMs;
        const zhArrived = !decoupled || (!subtitleBlockedByCutIn && elapsedMs >= sentence.zhReadyAtMs);
        if (zhArrived) {
          segments.push({
            id: sentence.id,
            ja: sentence.ja,
            zh: sentence.zh,
            ...(decoupled ? { late: true } : {}),
          });
        } else {
          segments.push({
            id: sentence.id,
            ja: sentence.ja,
            zh: '',
            subtitle: isCutInSettled ? 'never' : 'coming',
          });
        }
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
      ? (cutIn.trailedOff
        ? `cut-in trailing off (#${cutIn.finishingSentenceId})`
        : `cut-in finishing (#${cutIn.finishingSentenceId})`)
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
