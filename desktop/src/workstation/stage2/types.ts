/*
 * What v0.2 Stage 2 will carry beside a turn: the drafting sheets she hands over (code, a table, the sources of a
 * lookup), what you attached, and whether the turn could look things up. None of it is on the wire yet
 * (contracts/protocol.v1.json is frozen through Stage 1); the dev-mock prototype ([511]) feeds these shapes over its
 * own side channel (dev-mock/stage2.ts), and the Stage 2 contract PR decides the real fields.
 */

export type SheetKind = 'code' | 'table' | 'sources';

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
  /** The service that ran the lookup when it is not the conversation's own (「经 DeepSeek 处理」). */
  via?: string;
  items: SourceItem[];
}

export type Sheet = CodeSheet | TableSheet | SourcesSheet;

export type AttachmentKind = 'image' | 'file' | 'paste';

/** What went out with a line of yours: never the bytes, only what the line shows. */
export interface SentAttachment {
  kind: AttachmentKind;
  name: string;
  size: number;
  /** A long paste: how many characters it held. */
  chars?: number;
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

/** The prototype's side channel. Production has none: every Stage 2 control stays out of the page. */
export interface Stage2Source {
  state(): Promise<Stage2State>;
  /** Sent just before chat.send: what goes with the next line. */
  compose(request: ComposeRequest): Promise<boolean>;
  turns(conversationId: string): Promise<Record<string, TurnExtras>>;
}
