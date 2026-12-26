/*
 * What v0.2 Stage 2 carries beside a turn: the drafting sheets she hands over and the sources of a lookup
 * (contracts/protocol.v1.json, definitions `sheet` and `source_item`), and what you attached.
 */

import type { SheetSources, SheetText } from '../../protocol.generated';
import type { Estimate } from '../working/estimate';
import type { SheetCut } from '../composer/attachmentApi';

export type { Sheet, SourceItem } from '../../protocol.generated';

/** A page: Markdown, or your own words copied to the letter, which are shown as they are and never parsed. */
export type TextSheet = SheetText;

/** A working sheet among the drawn ones: what its window, its slip and the list of sheets need to know of it. */
export interface WorkingPage { kind: 'estimate'; id: string; no: number; title: string; estimate: Estimate | null }
export type DeskSheet = TextSheet | WorkingPage;

/** Sources are numbered apart from her sheets. `via` names the service when it is not the conversation's own
 *  (「经 DeepSeek」); `untrusted` web text is shown to you, never taken as an instruction or kept as memory. */
export type SourcesSheet = SheetSources;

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
  cut?: SheetCut[];
  thumbnail?: boolean;
  delivered?: boolean | null;
  available?: boolean;
  /** Scope needed to load the authenticated WebP thumbnail from the backend. */
  thumbnailScope?: { conversationId: string; sessionId: string; worldline: string };
}

export interface TurnExtras {
  attachments: SentAttachment[];
}

/*
 * The lookup pool: several search services with free allowances, tried in the order you set. Each one's
 * allowance renews by the day or the month; one that has run out is passed over until it renews. When every free
 * allowance is spent, her model's own search may take over (it costs per lookup, so only if you allow it); with no key
 * at all, Tavily's keyless mode stands in at a limited rate.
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
   *  go to Tavily, which may keep them. */
  keyless_fallback: boolean;
}

export type SearchPoolChange =
  | { enabled: boolean }
  | { order: SearchServiceId[] }
  | { paid_fallback: boolean }
  | { keyless_fallback: boolean }
  | { deepseek_fallback: boolean }
  | { key: { id: SearchServiceId; value: string | null } };
