import { ALLOWED_EMOTIONS, parseLeadingEmotion, stripHistoryEmotionTags } from '../../workstation/emotion';
import type { Sheet, TextSheet } from '../../workstation/stage2/types';
import type { HistoryMessageRow, LookupMiss, Message } from './types';

/** How the transcript changes as frames arrive. Each step takes the current list and returns the next one. */

export const ABORT_NOTICE = '这一问中断了，没有收到回复。请再发一次。';

/** Over: a sheet she had not finished writing goes with it. */
function settled(message: Message): Message {
  const sheets = message.sheets?.filter((sheet) => sheet.kind === 'sources' || !sheet.drawing);
  return { ...message, streaming: false, ...(message.sheets ? { sheets: sheets?.length ? sheets : undefined } : {}) };
}

export function settleStreaming(messages: Message[]): Message[] {
  return messages.map((message) => (message.streaming ? settled(message) : message));
}

export function settleMessage(messages: Message[], id: string): Message[] {
  return messages.map((message) => (message.id === id ? settled(message) : message));
}

/** turn.sheets: every sheet of the running reply as far as it is drawn, in place of the frame before. */
export function withDrawnSheets(messages: Message[], id: string, sheets: TextSheet[]): Message[] {
  return messages.map((message) => (message.id === id ? { ...message, sheets } : message));
}

export function withHandover(messages: Message[], id: string, sheets: Sheet[], missed: LookupMiss[]): Message[] {
  if (!sheets.length && !missed.length) return messages;
  return messages.map((message) => (message.id === id ? {
    ...message,
    ...(sheets.length ? { sheets } : {}),
    ...(missed.length ? { lookupMissed: missed } : {}),
  } : message));
}

/** Settles whatever was streaming and, unless this turn already has a reply or the notice, says it was cut off. */
export function withAbortNotice(messages: Message[]): Message[] {
  const lastUserIndex = messages.reduce(
    (last, message, index) => message.role === 'user' ? index : last,
    -1,
  );
  const currentTurnMessages = messages.slice(lastUserIndex + 1);
  const hasReply = currentTurnMessages.some((message) => (
    message.role === 'assistant'
    && !message.systemError
    && (
      Boolean(message.content && message.content.trim())
      || Boolean(message.segments && message.segments.length)
    )
  ));
  const settled = settleStreaming(messages);
  if (hasReply || currentTurnMessages.some((message) => message.systemError && message.content === ABORT_NOTICE)) {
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

export interface SegmentFrame {
  segment_id: number;
  ja?: string;
  zh?: string;
  translation_error?: string | null;
  emotion?: string;
}

/** segment.ready: the sentence takes its place by id, and the reply's text is the sentences in order. */
export function withSegment(messages: Message[], replyId: string, frame: SegmentFrame): Message[] {
  return messages.map((message) => {
    if (message.id !== replyId) return message;
    const segments = [...(message.segments || [])];
    const index = segments.findIndex((segment) => segment.id === frame.segment_id);
    const nextSegment = {
      id: frame.segment_id,
      ja: frame.ja || '',
      zh: frame.zh || '',
      translationError: frame.translation_error || undefined,
    };
    if (index >= 0) segments[index] = nextSegment;
    else segments.push(nextSegment);
    segments.sort((a, b) => a.id - b.id);
    return {
      ...message,
      segments,
      content: segments.map((segment) => segment.ja).join(''),
      translation: segments.map((segment) => segment.zh).join(''),
      emotion: frame.emotion && ALLOWED_EMOTIONS.has(frame.emotion)
        ? frame.emotion as Message['emotion']
        : message.emotion,
    };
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

/** Legacy translation frame: it belongs to the last line when that line is hers. */
export function withLastTranslation(messages: Message[], translation: string): Message[] {
  const lastMsg = messages[messages.length - 1];
  if (lastMsg && lastMsg.role === 'assistant') {
    return [
      ...messages.slice(0, -1),
      { ...lastMsg, translation },
    ];
  }
  return messages;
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
  let changed = false;
  let emotionFrom: Message[] | null = null;
  let next = messages.map((message) => {
    if (message.systemError || message.streaming || message.dbId !== undefined || !message.turnId) return message;
    const row = byTurnAndRole.get(message.role + ':' + message.turnId);
    if (!row) return message;
    changed = true;
    const content = message.role === 'assistant' ? stripHistoryEmotionTags(row.content) : row.content;
    const sheets = !message.sheets && row.sheets?.length ? { sheets: row.sheets } : {};
    const attachments = row.attachments?.length ? row.attachments : message.attachments;
    if (message.content === content) {
      return { ...message, dbId: row.id, ...sheets, ...(attachments ? { attachments } : {}) };
    }
    return {
      ...message,
      dbId: row.id,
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
      const existing = byId.get(row.id);
      durable.push(existing
        ? (row.attachments?.length ? { ...existing, attachments: row.attachments } : existing)
        : {
          id: `history_${row.id}`,
          dbId: row.id,
          role: row.role,
          content: row.role === 'assistant' ? stripHistoryEmotionTags(row.content) : row.content,
          turnId: row.turn_id ?? undefined,
          translation: row.translation ?? undefined,
          emotion: row.role === 'assistant' ? parseLeadingEmotion(row.content) : undefined,
          ...(row.attachments?.length ? { attachments: row.attachments } : {}),
          ...(row.sheets?.length ? { sheets: row.sheets } : {}),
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
