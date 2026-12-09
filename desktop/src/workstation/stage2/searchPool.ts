import type { SearchPool, SearchService, SearchServiceId } from './types';

/*
 * Which way a lookup goes, given the pool (types.ts): the first service in your order that has a key and some free
 * allowance left, except that a question in Chinese goes first to a service marked for Chinese; with no key anywhere,
 * Tavily's keyless mode; with every allowance spent, the model's own search if you allowed it; otherwise none.
 * The page marks the next one with this, and the dev-mock routes its lookups by it, so the two cannot disagree.
 */

export const SEARCH_SERVICE_IDS: SearchServiceId[] = ['tinyfish', 'exa', 'baidu_qianfan', 'tavily', 'firecrawl'];

export type LookupRoute =
  | { kind: 'service'; service: SearchService }
  | { kind: 'keyless' }
  | { kind: 'paid' }
  | { kind: 'none' };

export const hasAllowance = (service: SearchService) => service.used < service.quota;

export function routeLookup(pool: SearchPool, chinese = false): LookupRoute {
  if (!pool.enabled) return { kind: 'none' };
  const keyed = pool.order.map((id) => pool.services[id]).filter((service) => service?.configured);
  const fresh = keyed.filter(hasAllowance);
  const first = (chinese ? fresh.find((service) => service.chinese_first) : undefined) ?? fresh[0];
  if (first) return { kind: 'service', service: first };
  if (!keyed.length && pool.keyless_fallback) return { kind: 'keyless' };
  if (pool.paid_fallback) return { kind: 'paid' };
  return { kind: 'none' };
}

export const isChinese = (text: string) => /[㐀-鿿]/.test(text);
