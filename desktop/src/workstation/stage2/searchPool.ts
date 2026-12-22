import type { SearchPool, SearchService, SearchServiceId } from './types';

/*
 * Which way a lookup goes, given the pool (types.ts): the first service in your order that has a key and some free
 * allowance left; with no key anywhere, Tavily's keyless mode if you turned it on; then DeepSeek's search if you
 * turned it on; then the model's own search if you allowed it; otherwise none. The page marks the next one with this,
 * and the dev-mock routes its lookups by it, so the two cannot disagree.
 */

export const SEARCH_SERVICE_IDS: SearchServiceId[] = ['tinyfish', 'exa', 'tavily', 'firecrawl'];

export type LookupRoute =
  | { kind: 'service'; service: SearchService }
  | { kind: 'keyless' }
  | { kind: 'deepseek' }
  | { kind: 'paid' }
  | { kind: 'none' };

export const KEYLESS_SENDS = '搜索词会发给 Tavily，Tavily 可能保留这些搜索词，用于改进服务和训练模型。';
export const DEEPSEEK_SENDS = '搜索词和要读的网址会发给 DeepSeek，用你的 DeepSeek 密钥按次计费。';

export const hasAllowance = (service: SearchService) => service.used < service.quota && !service.spent_until;

export function routeLookup(pool: SearchPool): LookupRoute {
  if (!pool.enabled) return { kind: 'none' };
  const keyed = pool.order.map((id) => pool.services[id]).filter((service) => service?.configured);
  const first = keyed.find(hasAllowance);
  if (first) return { kind: 'service', service: first };
  if (!keyed.length && pool.keyless_fallback) return { kind: 'keyless' };
  if (pool.deepseek_fallback) return { kind: 'deepseek' };
  if (pool.paid_fallback && pool.paid_open !== false) return { kind: 'paid' };
  return { kind: 'none' };
}

/** Sources that would work at once if they were turned on, unless a service with a key can take the lookup. */
export function sourcesToOpen(pool: SearchPool): Array<'keyless' | 'deepseek'> {
  if (!pool.enabled || routeLookup(pool).kind === 'service') return [];
  const keyed = Object.values(pool.services).some((service) => service.configured);
  return [...(keyed || pool.keyless_fallback ? [] : ['keyless' as const]), ...(pool.deepseek_fallback === false ? ['deepseek' as const] : [])];
}
