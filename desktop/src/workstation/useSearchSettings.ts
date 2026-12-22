import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { apiFetch } from '../apiBase';
import type {
  CredentialStatus,
  WebSearchProviderId,
  WebSearchProviderInfo,
  WebSearchSettingsSnapshot,
} from '../components/SettingsModal';
import { revalidateCapabilities } from './capabilities';
import type { SearchPoolPreview } from './SearchPool';
import { poolFromSettings, settingsRequest } from './searchSettings';
import type { SearchPool, SearchPoolChange } from './stage2/types';

export interface SearchGroupBinding {
  active: WebSearchProviderId;
  providers: Partial<Record<WebSearchProviderId, WebSearchProviderInfo>>;
  onSelect: (id: WebSearchProviderId) => Promise<void>;
  onSaveKey: (id: WebSearchProviderId, key: string) => Promise<void>;
  onClear: (id: WebSearchProviderId) => Promise<void>;
}

export interface SearchSettingsController {
  apiKey: string;
  setApiKey: (value: string) => void;
  configured: boolean;
  credentialStatus: CredentialStatus;
  activeProvider: WebSearchProviderId;
  setActiveProvider: (provider: WebSearchProviderId) => void;
  providers: Partial<Record<WebSearchProviderId, WebSearchProviderInfo>>;
  pool: SearchPool | null;
  poolBinding: SearchPoolPreview | undefined;
  searchBinding: SearchGroupBinding;
  bumpUsage: () => void;
  selectProvider: (provider: WebSearchProviderId) => Promise<void>;
  saveKey: (provider: WebSearchProviderId, key: string) => Promise<void>;
  saveKeyFromSettings: (provider: WebSearchProviderId, key: string) => Promise<void>;
  clearCredential: (provider: WebSearchProviderId) => Promise<void>;
  updatePool: (change: SearchPoolChange) => Promise<boolean>;
  initialSynced: boolean;
}

const firstProviderInOrder = (order: readonly string[]): WebSearchProviderId =>
  (order.find((id) => id === 'tavily' || id === 'firecrawl') as WebSearchProviderId | undefined) ?? 'tavily';

export const SearchSettingsContext = createContext<SearchSettingsController | null>(null);

export function useSearchSettingsContext(): SearchSettingsController | null {
  return useContext(SearchSettingsContext);
}

export function useSearchSettings({
  enabled,
  onRelocating,
}: {
  enabled: boolean;
  onRelocating?: (response: Response) => Promise<void>;
}): SearchSettingsController {
  const [apiKey, setApiKey] = useState('');
  const [configured, setConfigured] = useState(false);
  const [credentialStatus, setCredentialStatus] = useState<CredentialStatus>('checking');
  const [activeProvider, setActiveProvider] = useState<WebSearchProviderId>('tavily');
  const [providers, setProviders] = useState<Partial<Record<WebSearchProviderId, WebSearchProviderInfo>>>({});
  const orderRef = useRef<string[]>([]);
  const [pool, setPool] = useState<SearchPool | null>(null);
  const [usageTick, setUsageTick] = useState(0);
  const [initialSynced, setInitialSynced] = useState(false);

  const applySnapshot = useCallback((settings: WebSearchSettingsSnapshot) => {
    const order = settings.order || [];
    const active = firstProviderInOrder(order);
    const nextProviders = settings.providers || {};
    orderRef.current = order;
    setPool(poolFromSettings(settings));
    setActiveProvider(active);
    setProviders(nextProviders);
    const activeConfigured = Boolean(nextProviders[active]?.configured);
    const anyConfigured = Boolean(
      settings.configured
      || activeConfigured
      || Object.values(nextProviders).some((row) => row?.configured),
    );
    setConfigured(activeConfigured || anyConfigured);
    setCredentialStatus(activeConfigured ? 'configured' : 'not_configured');
  }, []);

  useEffect(() => {
    if (!enabled) {
      setInitialSynced(false);
      return undefined;
    }
    let cancelled = false;
    const load = async () => {
      if (!usageTick) setCredentialStatus('checking');
      try {
        const response = await apiFetch('/api/search/settings');
        if (!response.ok) throw new Error(`web search settings query failed: ${response.status}`);
        const settings = await response.json() as WebSearchSettingsSnapshot;
        if (!cancelled) applySnapshot(settings);
      } catch (error) {
        if (!cancelled) setCredentialStatus('error');
        console.warn('Web Search credential synchronization failed:', error);
      } finally {
        if (!cancelled) setInitialSynced(true);
      }
    };
    void load();
    return () => { cancelled = true; };
  }, [enabled, applySnapshot, usageTick]);

  const updatePool = useCallback(async (change: SearchPoolChange) => {
    const { path, init } = settingsRequest(change, orderRef.current);
    const response = await apiFetch(path, init);
    if (!response.ok) {
      await onRelocating?.(response);
      return false;
    }
    applySnapshot(await response.json() as WebSearchSettingsSnapshot);
    revalidateCapabilities();
    return true;
  }, [applySnapshot, onRelocating]);

  const selectProvider = useCallback(async (provider: WebSearchProviderId) => {
    setCredentialStatus('saving');
    const response = await apiFetch('/api/search/settings', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order: [provider, ...orderRef.current.filter((id) => id !== provider)] }),
    });
    if (!response.ok) {
      setCredentialStatus('error');
      throw new Error('web_search_provider_switch_failed');
    }
    applySnapshot(await response.json() as WebSearchSettingsSnapshot);
    revalidateCapabilities();
  }, [applySnapshot]);

  const saveKey = useCallback(async (provider: WebSearchProviderId, key: string) => {
    const response = await apiFetch('/api/search/credential', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, api_key: key }),
    });
    if (!response.ok) throw new Error('web_search_credential_save_failed');
    applySnapshot(await response.json() as WebSearchSettingsSnapshot);
    revalidateCapabilities();
  }, [applySnapshot]);

  const saveKeyFromSettings = useCallback(async (provider: WebSearchProviderId, key: string) => {
    const response = await apiFetch('/api/search/credential', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, api_key: key }),
    });
    if (!response.ok) {
      await onRelocating?.(response);
      setCredentialStatus('error');
      throw new Error('web_search_credential_save_failed');
    }
    applySnapshot(await response.json() as WebSearchSettingsSnapshot);
    revalidateCapabilities();
    setActiveProvider(provider);
  }, [applySnapshot, onRelocating]);

  const clearCredential = useCallback(async (provider: WebSearchProviderId) => {
    setCredentialStatus('saving');
    const response = await apiFetch(`/api/search/credential?provider=${encodeURIComponent(provider)}`, {
      method: 'DELETE',
    });
    if (!response.ok) {
      setCredentialStatus('error');
      throw new Error('web_search_credential_clear_failed');
    }
    setApiKey('');
    applySnapshot(await response.json() as WebSearchSettingsSnapshot);
    revalidateCapabilities();
  }, [applySnapshot]);

  const bumpUsage = useCallback(() => setUsageTick((value) => value + 1), []);

  const searchBinding = useMemo<SearchGroupBinding>(() => ({
    active: activeProvider,
    providers,
    onSelect: selectProvider,
    onSaveKey: saveKey,
    onClear: clearCredential,
  }), [activeProvider, providers, selectProvider, saveKey, clearCredential]);

  const poolBinding = useMemo<SearchPoolPreview | undefined>(
    () => (pool ? { pool, update: updatePool } : undefined),
    [pool, updatePool],
  );

  return useMemo(() => ({
    apiKey,
    setApiKey,
    configured,
    credentialStatus,
    activeProvider,
    setActiveProvider,
    providers,
    pool,
    poolBinding,
    searchBinding,
    bumpUsage,
    selectProvider,
    saveKey,
    saveKeyFromSettings,
    clearCredential,
    updatePool,
    initialSynced,
  }), [
    apiKey,
    configured,
    credentialStatus,
    activeProvider,
    providers,
    pool,
    poolBinding,
    searchBinding,
    bumpUsage,
    selectProvider,
    saveKey,
    saveKeyFromSettings,
    clearCredential,
    updatePool,
    initialSynced,
  ]);
}
