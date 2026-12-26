import { useCallback, useEffect, useRef, useState } from 'react';
import { bringEstimate, moveOn, openEstimate, readDesk, type Desk, type DeskScope, type Estimate, type Move, type ShelfRow } from './estimate';

const EMPTY: Desk = { estimates: [], shelf: [], score: { you: 0, her: 0 } };

/** The working sheets of the open conversation. `beat` changes whenever she may have written on one. */
export function useEstimates({ sessionId, worldline, conversationId, beat, onFailed }: {
  sessionId: string; worldline: string; conversationId: string | null; beat: string; onFailed: () => void;
}) {
  const [found, setFound] = useState<{ scope: string; desk: Desk } | null>(null);
  const [busy, setBusy] = useState(false);
  const scopeKey = `${worldline}/${conversationId ?? ''}`;
  const current = useRef(scopeKey);
  current.current = scopeKey;
  const asked = useRef(0);
  const failed = useRef(onFailed);
  failed.current = onFailed;

  const read = useCallback(async () => {
    if (!conversationId) return;
    const turn = ++asked.current;
    try {
      const desk = await readDesk({ sessionId, worldline, conversationId });
      if (turn === asked.current && current.current === scopeKey) setFound({ scope: scopeKey, desk });
    } catch { /* The sheets stay as they were; the next beat asks again. */ }
  }, [sessionId, worldline, conversationId, scopeKey]);
  useEffect(() => { void read(); }, [read, beat]);

  const change = useCallback(async (ask: (scope: DeskScope) => Promise<Estimate>, inConversation = conversationId) => {
    if (!inConversation) return null;
    setBusy(true);
    try {
      const made = await ask({ sessionId, worldline, conversationId: inConversation });
      await read();
      return made;
    } catch {
      failed.current();
      void read();
      return null;
    } finally {
      setBusy(false);
    }
  }, [sessionId, worldline, conversationId, read]);

  return {
    desk: found?.scope === scopeKey ? found.desk : EMPTY,
    busy,
    read,
    move: useCallback((id: string, move: Move) => change((scope) => moveOn(scope, id, move)), [change]),
    open: useCallback((question: string, inConversation: string | null) => change((scope) => openEstimate(scope, question), inConversation), [change]),
    bring: useCallback((row: ShelfRow) => change((scope) => bringEstimate(scope, row)), [change]),
  };
}
