import { useCallback, useState } from 'react';

/*
 * NEW in the session list: a whole reply of hers was stored in a conversation that was not on screen, and it has not
 * been opened since. It is told by that event alone (`turn.history_saved` without an ending), never worked out from
 * times: a conversation begun, reused, renamed, pinned or moved up has nothing new in it. Kept per device.
 */
const KEY = 'amadeus_unread_replies_v1';
const LIMIT = 300;

function read(): ReadonlySet<string> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(KEY) || '[]');
    return new Set(Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : []);
  } catch {
    return new Set();
  }
}

export interface UnreadReplies {
  unread: ReadonlySet<string>;
  mark: (conversationId: string) => void;
  clear: (conversationId: string) => void;
}

export function useUnreadReplies(): UnreadReplies {
  const [unread, setUnread] = useState(read);
  const change = useCallback((conversationId: string, on: boolean) => setUnread((prev) => {
    if (prev.has(conversationId) === on) return prev;
    const next = new Set(prev);
    if (on) next.add(conversationId); else next.delete(conversationId);
    const kept = [...next].slice(-LIMIT);
    try { localStorage.setItem(KEY, JSON.stringify(kept)); } catch { /* storage refused: the marks last until the app closes */ }
    return new Set(kept);
  }), []);
  const mark = useCallback((id: string) => change(id, true), [change]);
  const clear = useCallback((id: string) => change(id, false), [change]);
  return { unread, mark, clear };
}
