/*
 * What v0.2 Stage 2 will carry beside a turn: the drafting sheets she hands over (code, a table, formulas, a diagram,
 * the sources of a lookup), what you attached, and whether the turn could look things up. The sheet shapes match
 * contracts/protocol.v1.json (definitions `sheet`, `source_item`); the dev-mock prototype ([511]) still feeds them over
 * its own side channel (dev-mock/stage2.ts) until the backend sends them.
 */

export type SheetKind = 'code' | 'table' | 'math' | 'diagram' | 'sources';

interface SheetBase {
  /** Stable within a conversation. */
  id: string;
  /** Her sheets are numbered through the conversation: SHEET 01, 02, … */
  no: number;
  title: string;
}

export interface CodeSheet extends SheetBase {
  kind: 'code';
  /** As written on the tag: Python, TypeScript, Shell … */
  language: string;
  text: string;
}

export interface TableSheet extends SheetBase {
  kind: 'table';
  columns: string[];
  rows: string[][];
  /** Per column; numbers line up on the right. */
  align?: Array<'left' | 'right'>;
  note?: string;
}

/** Display formulas, LaTeX; a blank line between two starts the next one. */
export interface MathSheet extends SheetBase {
  kind: 'math';
  tex: string;
  note?: string;
}

/** A diagram in Mermaid's text form (flowchart, sequence …), drawn on the sheet. */
export interface DiagramSheet extends SheetBase {
  kind: 'diagram';
  syntax: 'mermaid';
  source: string;
}

export interface SourceItem {
  title: string;
  site: string;
  url: string;
  date?: string;
  excerpt: string;
}

export interface SourcesSheet extends SheetBase {
  kind: 'sources';
  query: string;
  /** The service that ran the lookup when it is not the conversation's own (「经 DeepSeek」). */
  via?: string;
  /** Web text: shown to you, never taken as an instruction or kept as memory. */
  untrusted: true;
  items: SourceItem[];
}

export type Sheet = CodeSheet | TableSheet | MathSheet | DiagramSheet | SourcesSheet;

export type AttachmentKind = 'image' | 'file' | 'paste';

/** What went out with a line of yours: never the bytes, only what the line shows. */
export interface SentAttachment {
  id?: string;
  kind: AttachmentKind;
  name: string;
  mime?: string;
  size: number;
  pages?: number | null;
  /** A long paste: how many characters it held. */
  chars?: number;
  thumbnail?: boolean;
  delivered?: boolean | null;
  available?: boolean;
  /** Scope needed to load the authenticated WebP thumbnail from the backend. */
  thumbnailScope?: { conversationId: string; sessionId: string; worldline: string };
}

export interface TurnExtras {
  attachments: SentAttachment[];
  /** The turn was allowed to look things up. */
  web: boolean;
  /** Only once her reply is complete; a stopped reply hands over nothing. */
  sheets: Sheet[];
}

/** Web lookup for a model: ready, done by another service (named), or not available. */
export type WebAbility = 'ready' | 'via' | 'unsupported';

export interface ModelAbilities {
  vision: boolean;
  web: WebAbility;
  /** With web = 'via': who does the lookup. */
  via?: string;
}

export interface Stage2State {
  enabled: boolean;
  /** By model id; a model missing here is treated as text-only, no lookup. */
  abilities: Record<string, ModelAbilities>;
}

export interface ComposeRequest {
  attachments: SentAttachment[];
  web: boolean;
}

/*
 * The lookup pool (U 12-09): several search services with free allowances, tried in the order you set. Each one's
 * allowance renews by the day or the month; one that has run out is passed over until it renews. When every free
 * allowance is spent, her model's own search may take over (it costs per lookup, so only if you allow it); with no key
 * at all, Tavily's keyless mode stands in at a limited rate. Draft fields for the Stage 2 contract
 * (design/20261209-511-stage2-asks.md §1.4), fed here by the dev-mock only.
 */

export type SearchServiceId = 'tinyfish' | 'exa' | 'tavily' | 'firecrawl';

export interface SearchService {
  id: SearchServiceId;
  label: string;
  /** A key is saved (it is never sent back). */
  configured: boolean;
  /** How often the free allowance renews. */
  period: 'day' | 'month';
  /** Free lookups per period, and how many this period has used. */
  quota: number;
  used: number;
  /** When the allowance next renews (ISO 8601). */
  renews_at: string;
  /** The service said this key's allowance is gone: passed over until then (ISO 8601), whatever the count says. */
  spent_until?: string | null;
  docs_url?: string;
}

export interface SearchPool {
  /** Looking things up at all. */
  enabled: boolean;
  order: SearchServiceId[];
  services: Record<SearchServiceId, SearchService>;
  /** When every free allowance is spent: the model's own search, charged per lookup. */
  paid_fallback: boolean;
  /** False where the model's own search is not open yet: its switch is not shown. */
  paid_open?: boolean;
  /** When the free pool has nothing left: DeepSeek's own search, charged per lookup. Absent without a DeepSeek key. */
  deepseek_fallback?: boolean;
  /** With no key saved anywhere: Tavily's keyless mode, at a limited rate. Off until you turn it on: the search words
   *  go to Tavily, which may keep them (U 12-09). */
  keyless_fallback: boolean;
}

export type SearchPoolChange =
  | { enabled: boolean }
  | { order: SearchServiceId[] }
  | { paid_fallback: boolean }
  | { keyless_fallback: boolean }
  | { deepseek_fallback: boolean }
  | { key: { id: SearchServiceId; value: string | null } };

/** The prototype's side channel. Production has none: every Stage 2 control stays out of the page. */
export interface Stage2Source {
  state(): Promise<Stage2State>;
  /** Sent just before chat.send: what goes with the next line. */
  compose(request: ComposeRequest): Promise<boolean>;
  turns(conversationId: string): Promise<Record<string, TurnExtras>>;
  /** The lookup pool, and a change to it (answered with the pool as it now stands, or null if refused). */
  searchPool?(): Promise<SearchPool | null>;
  updateSearchPool?(change: SearchPoolChange): Promise<SearchPool | null>;
}
