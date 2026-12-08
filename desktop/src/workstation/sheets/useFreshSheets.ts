import { useEffect, useRef, useState } from 'react';

/** Sheets handed over while you watch drop in once; those already in a conversation when it opens simply are there. */
export function useFreshSheets(scope: string | null, ids: string[], loaded: boolean): ReadonlySet<string> {
  const memory = useRef<{ scope: string | null; known: Set<string>; seeded: boolean }>({ scope: null, known: new Set(), seeded: false });
  const [fresh, setFresh] = useState<ReadonlySet<string>>(() => new Set());
  const key = ids.join('\n');
  useEffect(() => {
    const kept = memory.current;
    if (kept.scope !== scope) {
      kept.scope = scope;
      kept.known = new Set();
      kept.seeded = false;
    }
    if (!loaded) return undefined;
    const added = ids.filter((id) => !kept.known.has(id));
    added.forEach((id) => kept.known.add(id));
    if (!kept.seeded) {
      kept.seeded = true;
      return undefined;
    }
    if (!added.length) return undefined;
    setFresh(new Set(added));
    const timer = window.setTimeout(() => setFresh(new Set()), 1200);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, key, loaded]);
  return fresh;
}
