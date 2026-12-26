import type { ChatSessionSetRuntime, RuntimeUpdatePayload } from '../../protocol.generated';
import type { SetRuntimeRequest } from './types';

/** Codes of the one error that settles a pending chat.send instead of turn.accepted. */
export const SEND_REJECTION_CODES: ReadonlySet<string> = new Set([
  'send_conversation_mismatch',
  'send_conversation_not_found',
  'send_conversation_busy',
  'send_erasure_pending',
  'send_invalid',
  'send_too_long',
  'send_not_open',
  'send_not_ready',
  'send_failed',
]);

type RuntimeKey = 'worldline' | 'conversation_id' | 'provider_id' | 'model' | 'reasoning_effort' | 'read_only';
// Picked from both messages that carry them: a spread is not checked for unknown names, so a rename in either
// contract entry has to fail here.
type RuntimeFields = Pick<ChatSessionSetRuntime, RuntimeKey> & Pick<RuntimeUpdatePayload, RuntimeKey>;

export function runtimeFields(patch: SetRuntimeRequest): RuntimeFields {
  return {
    worldline: patch.worldline,
    conversation_id: patch.conversationId,
    provider_id: patch.providerId,
    model: patch.model,
    reasoning_effort: patch.reasoningEffort,
    read_only: patch.readOnly,
  };
}

export function createRequestId(prefix: string): string {
  const suffix = typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `${prefix}-${suffix}`;
}

export function getOrCreateAmadeusSessionId(): string {
  // A trial copy opens a library made beforehand, so its person has a name known in advance (trial/world.py).
  if (import.meta.env.VITE_AMADEUS_SESSION_ID) return import.meta.env.VITE_AMADEUS_SESSION_ID;
  let sessionId = '';
  try {
    sessionId = localStorage.getItem('amadeus_pc_session_id') || '';
  } catch (error) {
    console.warn('LocalStorage access blocked:', error);
  }
  if (!sessionId) {
    sessionId = typeof crypto !== 'undefined' && crypto.randomUUID
      ? crypto.randomUUID()
      : Math.random().toString(36).substring(2, 15);
    try {
      localStorage.setItem('amadeus_pc_session_id', sessionId);
    } catch (error) {
      console.warn('LocalStorage write failed:', error);
    }
  }
  return sessionId;
}
