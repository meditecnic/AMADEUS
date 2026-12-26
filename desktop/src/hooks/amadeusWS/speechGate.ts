import type { AmadeusEmotion } from '../../workstation/emotion';
import type { Message } from './types';

export type SpeechWindow = { turnId: string; conversationId: string; count: number; emotion?: AmadeusEmotion };

/** Only the transcript follows the voice. Sheets, memory marks and server acknowledgements stay live. */
export function spokenPrefix(message: Message, count: number, snapshot?: Message): Message {
  const live = snapshot && snapshot.turnId === message.turnId && message.content.startsWith(snapshot.content)
    ? snapshot : undefined;
  const all = message.segments ?? live?.segments;
  if (!all || all.length < count || (message.segments && all.length === count)) return message;
  const segments = all.slice(0, count);
  return {
    ...message, segments, speechGeneration: message.speechGeneration ?? live?.speechGeneration,
    content: segments.map((s) => s.ja).join(''),
    translation: segments.map((s) => s.zh).join(''),
    translationScope: undefined,
  };
}

export function followSpeech(
  messages: Message[], view: SpeechWindow | null, conversationId?: string | null, snapshot?: Message,
) {
  if (!view || view.conversationId !== conversationId) return messages;
  // Reloaded history is a single string. Use only the sentence boundaries received for this turn.
  return messages.map((message) => message.role === 'assistant' && message.turnId === view.turnId
    ? spokenPrefix(message, view.count, snapshot) : message);
}
