import type { SearchPool, SearchService, SearchServiceId } from './types';

/*
 * Which way a lookup goes, given the pool (types.ts): the first service in your order that has a key and some free
 * allowance left; with no key anywhere, Tavily's keyless mode if you turned it on; with every allowance spent, the
 * model's own search if you allowed it; otherwise none. The page marks the next one with this, and the dev-mock routes its lookups by it,
 * so the two cannot disagree.
 */

export const SEARCH_SERVICE_IDS: SearchServiceId[] = ['tinyfish', 'exa', 'tavily', 'firecrawl'];

export type LookupRoute =
  | { kind: 'service'; service: SearchService }
  | { kind: 'keyless' }
  | { kind: 'paid' }
  | { kind: 'none' };

export const hasAllowance = (service: SearchService) => service.used < service.quota;

export function routeLookup(pool: SearchPool): LookupRoute {
  if (!pool.enabled) return { kind: 'none' };
  const keyed = pool.order.map((id) => pool.services[id]).filter((service) => service?.configured);
  const first = keyed.find(hasAllowance);
  if (first) return { kind: 'service', service: first };
  if (!keyed.length && pool.keyless_fallback) return { kind: 'keyless' };
  if (pool.paid_fallback) return { kind: 'paid' };
  return { kind: 'none' };
}
