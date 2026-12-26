// One scope's words for one visit: its conversations, the lines read so far, and the search running now.
// A library belongs to one scope. Switching scope disposes it: whatever it still had in flight is dropped,
// so nothing of one person or worldline can be painted over another.
import type { ChartScope } from '../scope';
import { byNewest, hitsIn, type Hit } from './find';
import { fetchLines, fetchTalks, type Line, type Read, type ReadError, type Talk } from './talks';

export type Search = {
  term: string;
  hits: Hit[];
  /** Conversations still being read for this term. */
  pending: number;
  /** Conversations that could not be read: their lines may hold the words too. */
  missed: number;
  done: boolean;
  error: ReadError | null;
};

type Deps = { fetchTalks: typeof fetchTalks; fetchLines: typeof fetchLines };

const KEEP_LINES = 120;
const AT_ONCE = 4;

export function createLibrary(scope: ChartScope, deps: Deps = { fetchTalks, fetchLines }) {
  const outer = new AbortController();
  let talks: Promise<Read<Talk[]>> | null = null;
  const lines = new Map<string, Promise<Read<Line[]>>>();
  let searchRun: AbortController | null = null;
  let disposed = false;

  const keep = (talkId: string, read: Promise<Read<Line[]>>) => {
    lines.delete(talkId);
    lines.set(talkId, read);
    while (lines.size > KEEP_LINES) lines.delete(lines.keys().next().value!);
  };

  const library = {
    scope,
    /** This scope's conversations, oldest first. Read once per visit unless `fresh`. */
    talks(fresh = false): Promise<Read<Talk[]>> {
      if (!talks || fresh) {
        const read = deps.fetchTalks(scope, { signal: outer.signal }).catch(() => ({ ok: false, error: { kind: 'failed' } }) as const);
        talks = read;
        // A failure is not kept: the next ask tries again.
        void read.then((result) => { if (!result.ok && talks === read) talks = null; });
      }
      return talks;
    },
    lines(talkId: string, fresh = false): Promise<Read<Line[]>> {
      const known = lines.get(talkId);
      if (known && !fresh) { keep(talkId, known); return known; }
      const read = deps.fetchLines(scope, talkId, { signal: outer.signal })
        .catch(() => ({ ok: false, error: { kind: 'failed' } }) as const);
      keep(talkId, read);
      void read.then((result) => { if (!result.ok && lines.get(talkId) === read) lines.delete(talkId); });
      return read;
    },
    /** Lines already read, without asking: for painting at once what is known. */
    known(talkId: string): Promise<Read<Line[]>> | null {
      return lines.get(talkId) ?? null;
    },
    /**
     * Every line of this scope that holds `term`. The server names the conversations that hold it; each is read
     * (a few at a time, newest first) and its lines matched here, so a hit always carries the line's own id.
     * `onUpdate` gets the growing result; a newer search, or the library's end, stops this one silently.
     */
    search(term: string, onUpdate: (search: Search) => void): () => void {
      searchRun?.abort();
      const run = new AbortController();
      searchRun = run;
      const stop = () => run.abort();
      const live = () => !run.signal.aborted && !disposed;
      const state: Search = { term, hits: [], pending: 0, missed: 0, done: false, error: null };
      const emit = () => { if (live()) onUpdate({ ...state, hits: [...state.hits] }); };
      void (async () => {
        const listed = await deps.fetchTalks(scope, { query: term, signal: run.signal })
          .catch(() => ({ ok: false, error: { kind: 'failed' } }) as const);
        if (!live()) return;
        if (!listed.ok) { state.error = listed.error; state.done = true; emit(); return; }
        const queue = [...listed.value].sort((a, b) => b.at - a.at);
        state.pending = queue.length;
        emit();
        const worker = async () => {
          for (let talk = queue.shift(); talk && live(); talk = queue.shift()) {
            const read = await library.lines(talk.id);
            if (!live()) return;
            state.pending -= 1;
            if (read.ok) {
              const found = hitsIn(read.value, term, talk.at);
              if (found.length) state.hits = [...state.hits, ...found].sort(byNewest);
            } else state.missed += 1;
            emit();
          }
        };
        await Promise.all(Array.from({ length: Math.min(AT_ONCE, queue.length) }, worker));
        if (!live()) return;
        state.done = true;
        emit();
      })();
      return stop;
    },
    /** Forget what was read: after a deletion elsewhere, the next ask reads again. */
    forget(talkId?: string) {
      if (talkId) lines.delete(talkId); else lines.clear();
      talks = null;
    },
    dispose() {
      disposed = true;
      searchRun?.abort();
      outer.abort();
      lines.clear();
      talks = null;
    },
  };
  return library;
}

export type Library = ReturnType<typeof createLibrary>;
