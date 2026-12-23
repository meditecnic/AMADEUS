import type { ConversationSummary } from '../components/HistorySidebar';
import { normalizeIdentityMode, type IdentityMode } from '../components/SettingsModal';

/**
 * "No.03": a conversation's number on its worldline, in the order the conversations were opened (the oldest is 01),
 * as the original numbers its save slots. It holds while the list reorders by activity. Rows without a creation time
 * count by their last activity.
 */
export function conversationNumbers(rows: readonly ConversationSummary[]): Map<string, number> {
  const opened = (c: ConversationSummary) => Date.parse(c.created_at ?? c.last_active_at) || 0;
  const order = [...rows].sort((a, b) => opened(a) - opened(b) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  return new Map(order.map((c, i) => [c.id, i + 1]));
}

/** The number the next one opened would get: a blank one waiting to be reused keeps its own. */
export function nextConversationNumber(rows: readonly ConversationSummary[], identityMode: IdentityMode): number {
  const blank = rows.find((row) => (
    row.title_source === 'auto' && row.title === '新会话' && !row.is_pinned
    && normalizeIdentityMode(row.identity_mode) === normalizeIdentityMode(identityMode)
  ));
  return (blank && conversationNumbers(rows).get(blank.id)) ?? rows.length + 1;
}

/** Pinned first, then the latest used: the order the server lists them in. */
export function inListOrder(rows: readonly ConversationSummary[]): ConversationSummary[] {
  const time = (iso?: string) => Date.parse(iso ?? '') || 0;
  return [...rows].sort((a, b) => (
    Number(b.is_pinned) - Number(a.is_pinned)
    || time(b.last_active_at) - time(a.last_active_at)
    || time(b.created_at) - time(a.created_at)
  ));
}

export const conversationNo = (n: number) => `No.${String(n).padStart(2, '0')}`;
