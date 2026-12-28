import { ALLOWED_EMOTIONS, parseLeadingEmotion, stripHistoryEmotionTags } from '../../workstation/emotion';
import type { ChatSegmentReady, ChatSegmentTranslated, ReplyEnding } from '../../protocol.generated';
import type { BoardSheet, Sheet } from '../../workstation/stage2/types';
import type { HistoryMessageRow, LookupMiss, Message, Sentence } from './types';
import { solve, type Plan } from '../../board/solve';

/** How the transcript changes as frames arrive. Each step takes the current list and returns the next one. */

export const ABORT_NOTICE = '这一问中断了，没有收到回复。请再发一次。';

function record(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function validSource(value: unknown): boolean {
  if (!record(value) || typeof value.title !== 'string' || typeof value.site !== 'string'
    || typeof value.url !== 'string' || !value.url || typeof value.excerpt !== 'string') return false;
  return value.date === undefined || typeof value.date === 'string';
}

function validBoard(value: unknown): value is BoardSheet {
  if (!record(value) || typeof value.id !== 'string' || !value.id || typeof value.no !== 'number'
    || !Number.isInteger(value.no) || value.no < 0 || typeof value.title !== 'string'
    || value.kind !== 'board' || !record(value.plan)) return false;
  const result = solve(value.plan as unknown as Plan);
  return result.kind !== 'invalid' && result.kind !== 'conflict';
}

function validSources(value: unknown): value is Sheet {
  if (!record(value) || typeof value.id !== 'string' || !value.id || typeof value.no !== 'number'
    || !Number.isInteger(value.no) || value.no < 1 || typeof value.title !== 'string'
    || typeof value.query !== 'string' || value.kind !== 'sources' || value.untrusted !== true
    || !Array.isArray(value.items)) return false;
  return value.items.every(validSource);
}

/** Keep a bad board or source from taking the transcript down with it. */
export function safeSheets(input: unknown): Sheet[] {
  if (!Array.isArray(input)) return [];
  const seen = new Set<string>();
  return input.flatMap((value) => {
    const sheet = validBoard(value) || validSources(value) ? value as Sheet : undefined;
    if (!sheet || seen.has(sheet.id)) return [];
    seen.add(sheet.id);
    return [sheet];
  });
}

function settled(message: Message): Message {
  return { ...message, streaming: false };
}

/** No subtitle comes any more: `never` after a stop, when a missing one needs no word; otherwise it is missing. */
export function withoutSubtitles(message: Message, subtitle?: 'never'): Message {
  if (!message.segments?.some((segment) => segment.subtitle === 'coming')) return message;
  return {
    ...message,
    segments: message.segments.map((segment) => (segment.subtitle === 'coming' ? { ...segment, subtitle } : segment)),
  };
}

/** The connection is gone, and with it whatever was still to come. */
export function settleStreaming(messages: Message[]): Message[] {
  return messages.map((message) => withoutSubtitles(message.streaming ? settled(message) : message));
}

export function settleMessage(messages: Message[], id: string): Message[] {
  return messages.map((message) => (message.id === id ? settled(message) : message));
}

/** turn.sheets: the verified boards of the running reply replace the previous frame. */
export function withBoards(messages: Message[], id: string, sheets: BoardSheet[]): Message[] {
  return messages.map((message) => (message.id === id
    ? { ...message, sheets: safeSheets(sheets).filter((sheet): sheet is BoardSheet => sheet.kind === 'board') }
    : message));
}

export function withHandover(messages: Message[], id: string, sheets: Sheet[], missed: LookupMiss[]): Message[] {
  const safe = safeSheets(sheets);
  if (!safe.length && !missed.length) return messages;
  return messages.map((message) => (message.id === id ? {
    ...message,
    ...(safe.length ? { sheets: safe } : {}),
    ...(missed.length ? { lookupMissed: missed } : {}),
  } : message));
}

/** The reply of this turn is over, and `ending` says why when it is not whole. */
export function withEnding(messages: Message[], turnId: string, ending: ReplyEnding | undefined): Message[] {
  return messages.map((message) => (message.role === 'assistant' && message.turnId === turnId
    ? { ...(ending?.reason === 'stopped' ? withoutSubtitles(settled(message), 'never') : settled(message)), ending } : message));
}

/** The next line broke into this reply: it ends with the sentences on the screen. */
export function withCutIn(messages: Message[], turnId: string): Message[] {
  return messages.map((message) => (message.role === 'assistant' && message.turnId === turnId && message.streaming
    ? { ...settled(message), ending: { reason: 'cut_in' as const } } : message));
}

/** Broken into before a word of it came: there is nothing to show, and nothing went wrong. */
export function cutBeforeAWord(message: Message): boolean {
  return message.ending?.reason === 'cut_in' && !hasReply(message);
}

export function hasReply(message: Message): boolean {
  return Boolean(message.content.trim() || message.segments?.length || message.sheets?.length);
}

/** A second try at the last reply brought none: one without words now has this reason, any other stays as it was. */
export function withFailedRetry(messages: Message[], ending: ReplyEnding, notice: string): Message[] {
  const reply = [...messages].reverse().find((message) => message.role === 'assistant' && !message.systemError);
  if (reply && !hasReply(reply)) {
    return messages.map((message) => (message === reply ? { ...message, ending } : message));
  }
  return [...messages, { id: `err_${Date.now()}`, role: 'assistant', content: notice, systemError: true }];
}

/** The link is gone. A reply that was streaming ends here; a question without even that gets a line that says so. */
export function withAbortNotice(messages: Message[]): Message[] {
  const lastUserIndex = messages.reduce(
    (last, message, index) => message.role === 'user' ? index : last,
    -1,
  );
  const currentTurnMessages = messages.slice(lastUserIndex + 1);
  const settled = settleStreaming(messages).map((message, index) => (
    messages[index].streaming && message.role === 'assistant' && !message.ending
      ? { ...message, ending: { reason: 'interrupted' as const } } : message));
  if (currentTurnMessages.some((message) => message.role === 'assistant'
    && (!message.systemError || message.content === ABORT_NOTICE))) {
    return settled;
  }
  return [
    ...settled,
    {
      id: `err_abort_${Date.now()}`,
      role: 'assistant' as const,
      content: ABORT_NOTICE,
      systemError: true,
    },
  ];
}

/** turn.started: the line that was sent takes the turn id, and an empty reply starts streaming under it. */
export function withReplyStarted(
  messages: Message[],
  sentId: string | undefined,
  turnId: string,
  replyId: string,
): Message[] {
  return [
    ...messages.map((message) => message.id === sentId
      ? { ...message, turnId } : message),
    {
      id: replyId,
      role: 'assistant',
      content: '',
      translation: '',
      turnId,
      segments: [],
      streaming: true,
      emotion: 'neutral',
    },
  ];
}

/** segment.ready: the sentence takes its place by id, and the reply's text is the sentences in order. */
export function withSegment(messages: Message[], replyId: string, frame: ChatSegmentReady): Message[] {
  return messages.map((message) => {
    if (message.id !== replyId) return message;
    const segments = [...(message.segments || [])];
    const index = segments.findIndex((segment) => segment.id === frame.segment_id);
    const nextSegment: Sentence = { id: frame.segment_id, ja: frame.ja || '', zh: '', subtitle: 'coming' };
    if (index >= 0) segments[index] = nextSegment;
    else segments.push(nextSegment);
    segments.sort((a, b) => a.id - b.id);
    return {
      ...message,
      segments,
      content: segments.map((segment) => segment.ja).join(''),
      translation: segments.map((segment) => segment.zh).join(''),
      emotion: frame.emotion && ALLOWED_EMOTIONS.has(frame.emotion)
        ? frame.emotion
        : message.emotion,
    };
  });
}

/** segment.translated: the subtitle goes to its sentence, whatever has been said or sent since. */
export function withSubtitle(messages: Message[], frame: ChatSegmentTranslated): Message[] {
  return messages.map((message) => {
    if (message.role !== 'assistant' || message.turnId !== frame.turn_id
      || !message.segments?.some((segment) => segment.id === frame.segment_id && segment.subtitle === 'coming')) return message;
    const segments = message.segments.map((segment) => (segment.id === frame.segment_id
      ? { id: segment.id, ja: segment.ja, zh: frame.zh, translationError: frame.translation_error, late: true } : segment));
    return { ...message, segments, translation: segments.map((segment) => segment.zh).join('') };
  });
}

/** turn.translation_repaired: one translation for the whole turn replaces the per-sentence ones. */
export function withTurnTranslation(messages: Message[], replyId: string, translation: string): Message[] {
  return messages.map((message) => {
    if (message.id !== replyId) return message;
    const segments = (message.segments || []).map((segment) => ({
      ...segment,
      translationError: undefined,
    }));
    return {
      ...message,
      translation,
      translationScope: 'turn',
      segments,
    };
  });
}

/**
 * Gives saved history ids to the lines that match by turn and role. With reconcile, the saved rows become the
 * transcript and only unsaved lines stay after them; emotionFrom is then the saved lines her portrait follows.
 */
export function withHistoryIds(
  messages: Message[],
  rows: ReadonlyArray<HistoryMessageRow>,
  reconcile: boolean,
): { next: Message[]; changed: boolean; emotionFrom: Message[] | null } {
  const byTurnAndRole = new Map<string, HistoryMessageRow | null>();
  for (const row of rows) {
    if (!row.turn_id || typeof row.id !== 'number' || row.id <= 0
      || (row.role !== 'user' && row.role !== 'assistant')) continue;
    const key = row.role + ':' + row.turn_id;
    byTurnAndRole.set(key, byTurnAndRole.has(key) ? null : row);
  }
  // The connection was lost before every subtitle was there; the saved row may have got them since.
  const complete = (message: Message, row: HistoryMessageRow): Message => (
    row.translation && row.translation !== message.translation
      && message.segments?.some((segment) => !segment.zh && !segment.subtitle)
      ? { ...message, translation: row.translation, segments: undefined } : message);
  let changed = false;
  let emotionFrom: Message[] | null = null;
  let next = messages.map((message) => {
    if (message.systemError || message.streaming || message.dbId !== undefined || !message.turnId) return message;
    const row = byTurnAndRole.get(message.role + ':' + message.turnId);
    if (!row) return message;
    changed = true;
    const content = message.role === 'assistant' ? stripHistoryEmotionTags(row.content) : row.content;
    const sheets = !message.sheets && row.sheets?.length ? { sheets: safeSheets(row.sheets) } : {};
    const attachments = row.attachments?.length ? row.attachments : message.attachments;
    if (message.content === content) {
      return { ...complete(message, row), dbId: row.id, ending: row.ending, ...sheets, ...(attachments ? { attachments } : {}) };
    }
    return {
      ...message,
      dbId: row.id,
      ending: row.ending,
      content,
      translation: row.translation ?? undefined,
      segments: undefined,
      emotion: message.role === 'assistant' ? parseLeadingEmotion(row.content) : undefined,
      ...sheets,
      ...(attachments ? { attachments } : {}),
    };
  });
  if (reconcile) {
    const byId = new Map(next.map((message) => [message.dbId, message]));
    const durable: Message[] = [];
    for (const row of rows) {
      if (typeof row.id !== 'number' || row.id <= 0 || (row.role !== 'user' && row.role !== 'assistant')) continue;
      const known = byId.get(row.id);
      const existing = known && known.ending !== row.ending ? { ...known, ending: row.ending } : known;
      const failure = row.memory_failure ? { memoryFailure: row.memory_failure } : {};
      durable.push(existing
        ? { ...complete(existing, row), memoryFailure: row.memory_failure, ...(row.attachments?.length ? { attachments: row.attachments } : {}) }
        : {
          ...failure,
          id: `history_${row.id}`,
          dbId: row.id,
          role: row.role,
          content: row.role === 'assistant' ? stripHistoryEmotionTags(row.content) : row.content,
          turnId: row.turn_id ?? undefined,
          translation: row.translation ?? undefined,
          emotion: row.role === 'assistant' ? parseLeadingEmotion(row.content) : undefined,
          ...(row.attachments?.length ? { attachments: row.attachments } : {}),
          ...(row.sheets?.length ? { sheets: safeSheets(row.sheets) } : {}),
          ...(row.ending ? { ending: row.ending } : {}),
        });
      byId.delete(row.id);
    }
    next = [...durable, ...next.filter((message) => message.dbId === undefined)];
    if (durable.some((message) => message.role === 'assistant') && !next.some((message) => message.streaming)) {
      emotionFrom = durable;
    }
    changed = true;
  }
  return { next, changed, emotionFrom };
}

/** Drops every line from the first saved one at or after fromDbId. */
export function truncatedFrom(messages: Message[], fromDbId: number): Message[] {
  const cutIndex = messages.findIndex((message) => message.dbId !== undefined && message.dbId >= fromDbId);
  return cutIndex >= 0 ? messages.slice(0, cutIndex) : messages;
}

/** The same failure straight after itself (a retry that met it again) is still one failure, said once. */
export function withError(messages: Message[], error: Message): Message[] {
  const last = messages[messages.length - 1];
  return last?.systemError && last.content === error.content ? messages : [...messages, error];
}
