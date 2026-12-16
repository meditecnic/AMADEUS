import type { SearchPool, SearchPoolChange, SearchService, SearchServiceId } from './stage2/types';
import { SEARCH_SERVICE_IDS } from './stage2/searchPool';

interface Allowance {
  period: 'day' | 'month';
  quota: number | null;
  used_local: number | null;
  resets_at: string | null;
  exhausted_until: string | null;
}

interface ProviderState {
  id: string;
  label: string;
  configured: boolean;
  docs_url?: string;
  search: Allowance | null;
}

export interface SearchSettings {
  enabled: boolean;
  order: string[];
  providers: Record<string, ProviderState | undefined>;
  keyless_fallback: { enabled: boolean };
  deepseek_search_fallback: { enabled: boolean; visible: boolean };
  model_native_paid_fallback: { enabled: boolean; available: boolean };
}

const isPoolSnapshot = (value: unknown): value is SearchSettings => {
  const row = value as Partial<SearchSettings> | null;
  return Boolean(row && Array.isArray(row.order) && row.providers && row.keyless_fallback && row.deepseek_search_fallback
    && row.model_native_paid_fallback && SEARCH_SERVICE_IDS.every((id) => row.providers?.[id]?.search));
};

export function poolFromSettings(settings: unknown): SearchPool | null {
  if (!isPoolSnapshot(settings)) return null;
  const services = {} as Record<SearchServiceId, SearchService>;
  for (const id of SEARCH_SERVICE_IDS) {
    const row = settings.providers[id]!;
    const allowance = row.search!;
    services[id] = {
      id, label: row.label, configured: row.configured, period: allowance.period,
      quota: allowance.quota ?? 0, used: allowance.used_local ?? 0, renews_at: allowance.resets_at ?? '',
      spent_until: allowance.exhausted_until, docs_url: row.docs_url,
    };
  }
  return {
    enabled: settings.enabled,
    order: settings.order.filter((id): id is SearchServiceId => (SEARCH_SERVICE_IDS as string[]).includes(id)),
    services,
    keyless_fallback: settings.keyless_fallback.enabled,
    deepseek_fallback: settings.deepseek_search_fallback.visible ? settings.deepseek_search_fallback.enabled : undefined,
    paid_fallback: settings.model_native_paid_fallback.enabled,
    paid_open: settings.model_native_paid_fallback.available,
  };
}

export interface SettingsRequest {
  path: string;
  init: RequestInit;
}

export function settingsRequest(change: SearchPoolChange, fullOrder: readonly string[]): SettingsRequest {
  if ('key' in change) {
    const { id, value } = change.key;
    return value === null
      ? { path: `/api/search/credential?provider=${encodeURIComponent(id)}`, init: { method: 'DELETE' } }
      : { path: '/api/search/credential', init: json('PUT', { provider: id, api_key: value }) };
  }
  if ('order' in change) {
    const rest = fullOrder.filter((id) => !(change.order as string[]).includes(id));
    return { path: '/api/search/settings', init: json('PATCH', { order: [...change.order, ...rest] }) };
  }
  if ('deepseek_fallback' in change) {
    return { path: '/api/search/settings', init: json('PATCH', { deepseek_search_fallback: change.deepseek_fallback }) };
  }
  if ('paid_fallback' in change) {
    return { path: '/api/search/settings', init: json('PATCH', { model_native_paid_fallback: change.paid_fallback }) };
  }
  return { path: '/api/search/settings', init: json('PATCH', change) };
}

function json(method: string, body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}
