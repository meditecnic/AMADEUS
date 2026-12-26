import { parseMs } from './chartTime';
import type { ChartScope } from './fetchChart';
import type { Place } from './library';
import { fetchDetails, type DetailsLoadResult, type FactDetailsPayload } from './readingDetails';
import type { MemoryChart } from './types';

/** What was noted down from a line, and what became of it. Only what the record itself names as its source counts. */

export type Note = {
  key: string;
  kind: 'fact' | 'experience';
  id: string;
  /** As it was put when this line was said. */
  text: string;
  /** The line that later changed it. */
  later: Place | null;
  /** The line it changes. */
  earlier: Place | null;
};

export type NoteMap = ReadonlyMap<number, Note[]>;

type Row = { version_no?: number; source_message_id: number; conversation_id: string; source_created_at: string | null; source_state: string };

const placeOf = (row: Row | undefined): Place | null => (
  row && row.source_state !== 'deleted' ? { talkId: row.conversation_id, at: parseMs(row.source_created_at) || 0, lineId: row.source_message_id } : null
);

function factNotes(payload: FactDetailsPayload, talkId: string): Array<[number, Note]> {
  const versions = [...payload.versions].sort((a, b) => a.version_no - b.version_no);
  const sourceOf = (at: number) => payload.provenance.find((row) => row.version_no === versions[at]?.version_no);
  return payload.provenance.filter((row) => row.conversation_id === talkId && row.source_state !== 'deleted').map((row) => {
    const at = versions.findIndex((version) => version.version_no === row.version_no);
    return [row.source_message_id, {
      key: `fact:${payload.fact.fact_id}:${row.version_no}`, kind: 'fact', id: payload.fact.fact_id,
      text: versions[at]?.display_text ?? payload.fact.display_text,
      later: placeOf(sourceOf(at + 1)), earlier: at > 0 ? placeOf(sourceOf(at - 1)) : null,
    } satisfies Note];
  });
}

const BEFORE_MS = 60_000;
/** Notes are taken a little after the talk, when it has gone quiet. */
const AFTER_MS = 6 * 3_600_000;
const MOST = 24;

/** Records written about when these lines were said are asked where they came from; the answer decides, not the hour. */
export async function notesFor(
  scope: ChartScope, chart: MemoryChart, talkId: string, from: number, until: number, signal: AbortSignal,
  load: (kind: 'fact' | 'experience', id: string) => Promise<DetailsLoadResult> = (kind, recordId) => fetchDetails({ scope, kind, recordId }, { signal }),
): Promise<NoteMap> {
  const near = (iso: string) => { const at = parseMs(iso); return at >= from - BEFORE_MS && at <= until + AFTER_MS; };
  const asked = [
    ...chart.facts.filter((row) => near(row.created_at) || near(row.updated_at)).map((row) => ['fact', row.id] as const),
    ...chart.experiences.filter((row) => near(row.created_at)).map((row) => ['experience', row.id] as const),
  ].slice(0, MOST);
  const notes = new Map<number, Note[]>();
  const add = (line: number, note: Note) => notes.set(line, [...(notes.get(line) ?? []), note]);
  for (const result of await Promise.all(asked.map(([kind, id]) => load(kind, id)))) {
    if (result.type !== 'ok') continue;
    if ('fact' in result.payload) factNotes(result.payload, talkId).forEach(([line, note]) => add(line, note));
    else {
      const { experience, provenance } = result.payload;
      for (const row of provenance) {
        if (row.conversation_id === talkId && row.source_state !== 'deleted') {
          add(row.source_message_id, { key: `experience:${experience.experience_id}`, kind: 'experience', id: experience.experience_id, text: experience.display_text, later: null, earlier: null });
        }
      }
    }
  }
  return notes;
}

/** Where a record was said: the line behind what it says now, or null when the record names none that is still there. */
export function sourcePlace(result: DetailsLoadResult): Place | null {
  if (result.type !== 'ok') return null;
  const { payload } = result;
  const rows = 'fact' in payload ? payload.provenance.filter((row) => row.version_no === payload.fact.active_version) : payload.provenance;
  return placeOf(rows.find((row) => row.source_state !== 'deleted'));
}
