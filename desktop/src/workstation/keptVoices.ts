import type { Message } from '../hooks/amadeusWS/types';
import { publishSpeech } from '../hooks/amadeusWS/speechEvents';
import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch } from '../apiBase';

type Worldline = 'steins_gate' | 'beta';

/** One line of hers the user kept (`saved_voice` in the contract). It outlives its conversation. */
export interface KeptVoice {
  id: string;
  conversation_id: string;
  conversation_title: string;
  message_id: number;
  worldline: Worldline;
  identity_mode: 'self' | 'okabe';
  ja: string;
  zh: string;
  spoken_at: string;
  saved_at: string;
  source: 'original' | 'synthesized';
}

export interface VoiceShelf { sessionId: string; worldline: Worldline }

export class KeptVoiceError extends Error {
  constructor(readonly code: string | undefined) { super(code ?? 'kept_voice_failed'); }
}

export const keptVoicePath = ({ sessionId, worldline }: VoiceShelf, path = '', extra: Record<string, string> = {}) => (
  `/api/saved-voices${path}?${new URLSearchParams({ session_id: sessionId, worldline, ...extra })}`
);

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  const body = await response.json().catch(() => null) as (T & { detail?: { code?: string; reason?: string } }) | null;
  if (!response.ok || !body) {
    const detail = body?.detail;
    throw new KeptVoiceError(detail?.reason === 'no_reference' ? 'no_reference' : detail?.code);
  }
  return body;
}

/** A recording deleted is gone for good, so a ribbon taken off can be put back for this long before that happens. */
export const DROP_AFTER_MS = 8_000;
/** Ids taken off a line and not deleted yet: listed nowhere. */
const leaving = new Set<string>();
const recording = (shelf: VoiceShelf, id: string) => JSON.stringify([shelf.sessionId, shelf.worldline, id]);

export const listKeptVoices = async (shelf: VoiceShelf, signal?: AbortSignal) => (
  (await call<{ items: KeptVoice[] }>(keptVoicePath(shelf), { signal })).items.filter((item) => !leaving.has(recording(shelf, item.id)))
);
export async function removeKeptVoice(shelf: VoiceShelf, id: string) {
  await call(keptVoicePath(shelf, `/${encodeURIComponent(id)}`), { method: 'DELETE' });
  publishSpeech({ kind: 'turn.unsaved', version: 1, worldline: shelf.worldline, voiceId: id, at: performance.now() });
}
export const keptVoiceAudio = async (shelf: VoiceShelf, id: string, signal?: AbortSignal) => (
  (await call<{ segments: string[] }>(keptVoicePath(shelf, `/${encodeURIComponent(id)}/audio`), { signal })).segments
);

/** `leaving`: just taken off, and pressing again puts it back. */
export type KeepState = 'open' | 'keeping' | 'kept' | 'leaving';

/** Which lines of this worldline are kept, for the ribbon at the end of each. `paused` holds the reading while the
 *  page is locked or another page may be changing the list; it is read again when that ends. */
export function useKeptVoices({ sessionId, worldline, paused, onError }: VoiceShelf & {
  paused: boolean;
  onError: (code: string | undefined, step: 'keep' | 'drop') => void;
}) {
  const [kept, setKept] = useState<ReadonlyMap<string, string>>(() => new Map());
  const [keeping, setKeeping] = useState<ReadonlySet<string>>(() => new Set());
  const [dropping, setDropping] = useState<ReadonlyMap<string, string>>(() => new Map());
  const changesDuringRead = useRef<Set<string> | null>(null);
  const dropsRef = useRef(new Map<string, { timer: number; drop: () => void }>());
  const shelfKey = `${sessionId}:${worldline}`;
  const lineKey = useCallback((conversationId: string, messageId: number | '') =>
    `${shelfKey}:${conversationId}:${messageId}`, [shelfKey]);
  const shelfRef = useRef(shelfKey);
  shelfRef.current = shelfKey;

  useEffect(() => { setKept(new Map()); setKeeping(new Set()); }, [shelfKey]);

  useEffect(() => {
    const drops = dropsRef.current;
    return () => drops.forEach(({ timer, drop }) => { window.clearTimeout(timer); drop(); });
  }, []);

  useEffect(() => {
    if (paused) return undefined;
    const reading = new AbortController();
    const changed = new Set<string>();
    changesDuringRead.current = changed;
    listKeptVoices({ sessionId, worldline }, reading.signal)
      .then((items) => {
        if (reading.signal.aborted) return;
        const listed = new Map(items.map((item) => [lineKey(item.conversation_id, item.message_id), item.id]));
        setKept((current) => {
          const next = new Map(listed);
          for (const key of changed) {
            const id = current.get(key);
            if (id) next.set(key, id); else next.delete(key);
          }
          return next;
        });
      })
      .catch(() => { /* keeping a kept line again returns the same recording */ })
      .finally(() => { if (changesDuringRead.current === changed) changesDuringRead.current = null; });
    return () => { reading.abort(); changesDuringRead.current = null; };
  }, [sessionId, worldline, paused, lineKey]);

  const toggle = useCallback(async (conversationId: string, messageId: number, message?: Message) => {
    const key = lineKey(conversationId, messageId);
    const id = kept.get(key);
    const shelf = { sessionId, worldline };
    const here = () => shelfRef.current === shelfKey;
    const put = (voiceId: string | null) => {
      changesDuringRead.current?.add(key);
      setKept((current) => {
        const next = new Map(current);
        if (voiceId) next.set(key, voiceId); else next.delete(key);
        return next;
      });
    };
    const settle = (voiceId: string) => {
      window.clearTimeout(dropsRef.current.get(recording(shelf, voiceId))?.timer);
      dropsRef.current.delete(recording(shelf, voiceId));
      setDropping((current) => { const next = new Map(current); next.delete(key); return next; });
    };
    const taken = dropping.get(key);
    if (taken) {
      settle(taken);
      leaving.delete(recording(shelf, taken));
      put(taken);
      return;
    }
    if (id) {
      const drop = () => {
        settle(id);
        removeKeptVoice(shelf, id).catch((error: KeptVoiceError) => {
          if (!here() || error.code === 'saved_voice_not_found') return;
          put(id);
          onError(error.code, 'drop');
        }).finally(() => leaving.delete(recording(shelf, id)));
      };
      put(null);
      leaving.add(recording(shelf, id));
      setDropping((current) => new Map(current).set(key, id));
      dropsRef.current.set(recording(shelf, id), { drop, timer: window.setTimeout(drop, DROP_AFTER_MS) });
      return;
    }
    setKeeping((current) => new Set(current).add(key));
    try {
      const voice = await call<KeptVoice>(
        keptVoicePath(shelf, '', { conversation_id: conversationId, message_id: String(messageId) }), { method: 'POST' },
      );
      if (here()) put(voice.id);
      publishSpeech({
        kind: 'turn.saved', version: 1, at: performance.now(), worldline, identityMode: voice.identity_mode,
        conversationId, messageId, voiceId: voice.id, turnId: message?.turnId, generation: message?.speechGeneration,
        segmentIds: message?.content === voice.ja ? message?.segments?.map((segment) => segment.id) : undefined,
      });
    } catch (error) {
      if (here()) onError((error as KeptVoiceError).code, 'keep');
    } finally {
      setKeeping((current) => { const next = new Set(current); next.delete(key); return next; });
    }
  }, [dropping, kept, onError, sessionId, shelfKey, worldline, lineKey]);

  const stateOf = (conversationId: string, messageId: number): KeepState => {
    const key = lineKey(conversationId, messageId);
    return keeping.has(key) ? 'keeping' : dropping.has(key) ? 'leaving' : kept.has(key) ? 'kept' : 'open';
  };
  const anyFrom = (conversationId: string) => [...kept.keys()].some((key) => key.startsWith(lineKey(conversationId, '')));
  return { stateOf, anyFrom, toggle };
}
