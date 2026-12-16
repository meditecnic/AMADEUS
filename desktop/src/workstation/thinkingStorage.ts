import type { ModelCatalogEntry, ProviderMetadata } from '../components/ProviderControls';

export const THINKING_RETRY_CODES = new Set(['runtime_update_failed', 'invalid_request']);

export function readStoredThinking(providerId: string, modelId: string, lastEnabled = false): string | null {
  if (!providerId || !modelId) return null;
  try {
    const key = `amadeus_pc_reasoning_effort_${providerId}_${modelId}`;
    return localStorage.getItem(lastEnabled ? `${key}_last_enabled` : key);
  } catch {
    return null;
  }
}

export function writeStoredThinking(providerId: string, modelId: string, value: string | null): void {
  if (!providerId || !modelId) return;
  try {
    const key = `amadeus_pc_reasoning_effort_${providerId}_${modelId}`;
    if (value) {
      localStorage.setItem('amadeus_pc_reasoning_effort', value);
      const lastEnabled = value === 'disabled' || value === 'none' ? localStorage.getItem(key) : value;
      localStorage.setItem(key, value);
      if (lastEnabled && lastEnabled !== 'disabled' && lastEnabled !== 'none') {
        localStorage.setItem(`${key}_last_enabled`, lastEnabled);
      }
    } else {
      localStorage.removeItem('amadeus_pc_reasoning_effort');
      localStorage.removeItem(key);
    }
  } catch {
    // LocalStorage may be blocked; session state still tracks the applied value.
  }
}

export function buildProviderFallbackModels(provider: ProviderMetadata | undefined): ModelCatalogEntry[] {
  if (provider?.catalog?.length) return [...provider.catalog];
  if (provider?.default_model_capability) return [provider.default_model_capability];
  return [];
}
