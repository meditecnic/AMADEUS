import type { Message } from './types';

export type SpeechWindow = { turnId: string; conversationId: string; count: number };

/** Only the transcript follows the voice. Sheets, memory marks and server acknowledgements stay live. */
export function spokenPrefix(message: Message, count: number): Message {
  const all = message.segments;
  if (!all || all.length <= count) return message;
  const segments = all.slice(0, count);
  return {
    ...message, segments,
    content: segments.map((s) => s.ja).join(''),
    translation: segments.map((s) => s.zh).join(''),
    translationScope: undefined,
  };
}

export function followSpeech(messages: Message[], view: SpeechWindow | null, conversationId?: string | null) {
  if (!view || view.conversationId !== conversationId) return messages;
  return messages.map((message) => message.role === 'assistant' && message.turnId === view.turnId
    ? spokenPrefix(message, view.count) : message);
}
