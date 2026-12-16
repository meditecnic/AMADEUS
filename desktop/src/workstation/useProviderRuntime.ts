import { useCallback, useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react';
import { apiFetch } from '../apiBase';
import type { ConversationSummary } from '../components/HistorySidebar';
import {
  resolveThinkingValue,
  thinkingOptionLabel,
  type ModelAlert,
  type ModelCatalogEntry,
  type ModelDiscoveryStatus,
  type ProviderMetadata,
} from '../components/ProviderControls';
import type { CredentialStatus } from '../components/SettingsModal';
import type {
  PendingConversationTarget,
  SessionRuntime,
  SetRuntimeRequest,
  SetRuntimeResult,
} from '../hooks/useAmadeusWS';
import { refreshCapabilities } from './capabilities';
import { chatCheckMessage, requestChatCheck, type ChatCheckState } from './ConnectionCheck';
import { runtimeErrorText } from './errorCopy';
import { adoptShelves, shelved, useModelShelf } from './modelShelf';
import type { ShiftTransaction } from './shiftTransaction';
import {
  buildProviderFallbackModels,
  readStoredThinking,
  THINKING_RETRY_CODES,
  writeStoredThinking,
} from './thinkingStorage';

const readLegacyApiKey = () => {
  try {
    return localStorage.getItem('amadeus_pc_api_key')?.trim() || '';
  } catch {
    return '';
  }
};

type Worldline = 'steins_gate' | 'beta';

export interface RuntimeWSBridge {
  reconnect: () => void;
  setRuntime?: (patch: SetRuntimeRequest) => Promise<SetRuntimeResult>;
  clearConversationEntryErrors?: () => void;
}

type ThinkingWant = { value: string; providerId: string; model: string };

export interface ProviderRuntimeController {
  providers: ProviderMetadata[];
  providersRef: MutableRefObject<ProviderMetadata[]>;
  providerListFailed: boolean;
  providerListLoaded: boolean;
  draftProviderId: string;
  draftProviderIdRef: MutableRefObject<string>;
  model: string;
  modelRef: MutableRefObject<string>;
  activeProviderId: string;
  activeProviderIdRef: MutableRefObject<string>;
  activeProvider: ProviderMetadata | undefined;
  activeModelId: string;
  activeModelIdRef: MutableRefObject<string>;
  availableModels: ModelCatalogEntry[];
  shelvedModels: ModelCatalogEntry[];
  selectableProviders: ProviderMetadata[];
  modelsLoading: boolean;
  modelsDiscoveryStatus: ModelDiscoveryStatus;
  liveRuntime: (SessionRuntime & { scope: string }) | null;
  confirmedRuntimeRef: MutableRefObject<(SessionRuntime & { scope: string }) | null>;
  reasoningEffort: string | null;
  thinkingValue: string | null;
  lastEnabledThinking: string | null;
  credentialChecked: boolean;
  setCredentialChecked: (checked: boolean) => void;
  legacyMigrationPending: boolean;
  credentialStatus: CredentialStatus;
  setCredentialStatus: (status: CredentialStatus) => void;
  credentialConfigured: boolean;
  needsApiKey: boolean;
  providerGone: boolean;
  modelAlert: ModelAlert | null;
  modelApplyError: string | null;
  setModelApplyError: (error: string | null) => void;
  nextTurnNotice: string | null;
  setNextTurnNotice: (notice: string | null) => void;
  pendingConfigReconnect: { providerId: string; seq: number } | null;
  setPendingConfigReconnect: (next: { providerId: string; seq: number } | null) => void;
  queueConfigReconnect: (providerId: string) => void;
  checkFor: (providerId: string, modelId: string) => ChatCheckState | undefined;
  runChatCheck: (providerId: string, modelId: string, version?: number) => Promise<ChatCheckState | null>;
  bumpConfigVersion: (providerId: string) => number;
  loadProviders: (refreshCatalog?: boolean) => Promise<ProviderMetadata[]>;
  loadProviderModels: (providerId: string, refresh?: boolean) => Promise<void>;
  getAuthRuntime: () => SessionRuntime;
  commitRuntime: (runtime: SessionRuntime, scopeWorldline: Worldline, conversationId: string | null) => void;
  invalidatePendingRuntime: () => void;
  applyRuntimeChange: (
    kind: 'provider' | 'model' | 'thinking',
    target: { providerId?: string; model?: string; reasoningEffort?: string | null },
    queued?: boolean,
  ) => Promise<SetRuntimeResult | null>;
  startSwitch: <T>(run: Promise<T>) => Promise<T>;
  changeProvider: (providerId: string, model?: string) => void;
  changeModel: (modelId: string) => void;
  changeThinking: (value: string) => void;
  admitProvider: (
    providerId: string,
    modelId: string,
    version: string | null | undefined,
    admission?: 'admitted' | 'manual',
  ) => Promise<void>;
  reconcileWorldlineThinking: (details: {
    switchedWorldline: Worldline;
    targetProvider: string;
    targetModel: string;
    switchedEffort: string | null | undefined;
    committedWorldlineRef: MutableRefObject<Worldline>;
  }) => void;
}

export function useProviderRuntime({
  locked,
  relocating,
  worldline,
  activeConversationId,
  activeConversation,
  conversationBusy,
  workstationMountedRef,
  latestWorldlineRef,
  activeConversationIdRef,
  conversationEpochRef,
  pendingConversationRef,
  shiftRef,
  wsBridgeRef,
  openConnectionsAt,
  openConnectionRow,
  onConversationRuntimeCommitted,
}: {
  locked: boolean;
  relocating: boolean;
  worldline: Worldline;
  activeConversationId: string | null;
  activeConversation: ConversationSummary | undefined;
  conversationBusy: boolean;
  workstationMountedRef: MutableRefObject<boolean>;
  latestWorldlineRef: MutableRefObject<Worldline>;
  activeConversationIdRef: MutableRefObject<string | null>;
  conversationEpochRef: MutableRefObject<number>;
  pendingConversationRef: MutableRefObject<PendingConversationTarget | null>;
  shiftRef: MutableRefObject<ShiftTransaction | null>;
  wsBridgeRef: MutableRefObject<RuntimeWSBridge>;
  openConnectionsAt: (target: 'key' | 'list') => void;
  openConnectionRow: (providerId: string, focus: 'key' | 'row') => void;
  onConversationRuntimeCommitted: (conversationId: string, providerId: string, model: string) => void;
}): ProviderRuntimeController {
  const [credentialChecked, setCredentialChecked] = useState(false);
  const [credentialStatus, setCredentialStatus] = useState<CredentialStatus>('checking');
  const [legacyMigrationSettled, setLegacyMigrationSettled] = useState(false);
  const migrationInFlightRef = useRef(false);
  const legacyMigrationPending = !locked
    && !legacyMigrationSettled
    && (migrationInFlightRef.current || Boolean(readLegacyApiKey()));
  const [providers, setProviders] = useState<ProviderMetadata[]>([]);
  const providersRef = useRef(providers);
  providersRef.current = providers;
  const [providerListFailed, setProviderListFailed] = useState(false);
  const [providerListLoaded, setProviderListLoaded] = useState(false);
  const [availableModelsState, setAvailableModelsState] = useState<{
    providerId: string;
    models: ModelCatalogEntry[];
  }>({ providerId: '', models: [] });
  const modelShelf = useModelShelf();
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsDiscoveryStatus, setModelsDiscoveryStatus] = useState<ModelDiscoveryStatus>('idle');
  const providerModelsRequestEpochRef = useRef(0);
  const providersRequestEpochRef = useRef(0);

  const [model, setModel] = useState<string>(() => localStorage.getItem('amadeus_pc_model') || 'deepseek-flash');
  const modelRef = useRef(model);
  modelRef.current = model;
  const [draftProviderId, setDraftProviderId] = useState<string>(() => {
    try { return localStorage.getItem('amadeus_pc_provider') || 'deepseek'; } catch { return 'deepseek'; }
  });
  const draftProviderIdRef = useRef(draftProviderId);
  draftProviderIdRef.current = draftProviderId;

  const [confirmedRuntime, setConfirmedRuntime] = useState<(SessionRuntime & { scope: string }) | null>(null);
  const confirmedRuntimeRef = useRef(confirmedRuntime);
  const runtimeRequestSeqRef = useRef(0);
  const thinkingWantRef = useRef<ThinkingWant | null>(null);
  const thinkingBusyRef = useRef(false);
  const [thinkingWant, setThinkingWant] = useState<ThinkingWant | null>(null);
  const switchesOutRef = useRef(0);
  const switchesSettledRef = useRef<Promise<unknown>>(Promise.resolve());

  const [chatChecks, setChatChecks] = useState<Record<string, ChatCheckState>>({});
  const [configVersions, setConfigVersions] = useState<Record<string, number>>({});
  const configVersionsRef = useRef(configVersions);
  configVersionsRef.current = configVersions;

  const [modelApplyError, setModelApplyError] = useState<string | null>(null);
  const [nextTurnNotice, setNextTurnNotice] = useState<string | null>(null);
  const [pendingConfigReconnect, setPendingConfigReconnect] = useState<{ providerId: string; seq: number } | null>(null);

  const checkKey = (providerId: string, modelId: string, version = configVersionsRef.current[providerId] ?? 0) =>
    `${providerId}::${modelId}::${version}`;

  const checkFor = (providerId: string, modelId: string) => chatChecks[checkKey(providerId, modelId)];

  const runChatCheck = useCallback(async (providerId: string, modelId: string, version?: number): Promise<ChatCheckState | null> => {
    if (!providerId || !modelId) return null;
    const key = checkKey(providerId, modelId, version);
    setChatChecks((current) => ({ ...current, [key]: { status: 'checking' } }));
    const result = await requestChatCheck(providerId, modelId);
    setChatChecks((current) => ({ ...current, [key]: result }));
    return key === checkKey(providerId, modelId) ? result : null;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const bumpConfigVersion = useCallback((providerId: string) => {
    const next = (configVersionsRef.current[providerId] ?? 0) + 1;
    configVersionsRef.current = { ...configVersionsRef.current, [providerId]: next };
    setConfigVersions(configVersionsRef.current);
    return next;
  }, []);

  const queueConfigReconnect = useCallback((providerId: string) => {
    setPendingConfigReconnect((current) => ({ providerId, seq: (current?.seq ?? 0) + 1 }));
  }, []);

  const loadProviders = useCallback(async (refreshCatalog = false) => {
    const requestEpoch = ++providersRequestEpochRef.current;
    try {
      const response = await apiFetch('/api/providers');
      if (!response.ok) throw new Error(`provider query failed: ${response.status}`);
      const rows = await response.json() as ProviderMetadata[];
      if (providersRequestEpochRef.current !== requestEpoch) return rows;
      adoptShelves(rows);
      setProviders(rows);
      if (refreshCatalog) {
        setAvailableModelsState((current) => {
          const catalog = rows.find((row) => row.id === current.providerId)?.catalog;
          if (!catalog) return current;
          const updated = new Map(catalog.map((row) => [row.id, row]));
          return { ...current, models: current.models.map((row) => updated.get(row.id) ?? row) };
        });
      }
      setProviderListLoaded(true);
      setProviderListFailed(false);
      return rows;
    } catch (error) {
      if (providersRequestEpochRef.current === requestEpoch) setProviderListFailed(true);
      throw error;
    }
  }, []);

  const writeAdmission = useCallback(async (
    providerId: string,
    admission: 'pending' | 'admitted' | 'manual',
    version: string | null | undefined,
  ): Promise<boolean> => {
    if (!version) return false;
    try {
      const response = await apiFetch(`/api/providers/custom-profiles/${encodeURIComponent(providerId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ selector_admission: admission, expected_configuration_version: version }),
      });
      return response.ok;
    } catch {
      return false;
    } finally {
      await loadProviders().catch(() => undefined);
    }
  }, [loadProviders]);

  const admissionMigratedRef = useRef(false);
  useEffect(() => {
    if (admissionMigratedRef.current || providers.length === 0) return;
    admissionMigratedRef.current = true;
    const read = (key: string): string[] => {
      try {
        const raw = JSON.parse(localStorage.getItem(key) || '[]');
        return Array.isArray(raw) ? raw.filter((x) => typeof x === 'string') : [];
      } catch {
        return [];
      }
    };
    const legacy = [
      ...read('amadeus_pc_pending_providers').map((id) => [id, 'pending'] as const),
      ...read('amadeus_pc_manual_providers').map((id) => [id, 'manual'] as const),
    ];
    if (legacy.length === 0) return;
    void (async () => {
      let ok = true;
      for (const [id, admission] of legacy) {
        const row = providers.find((p) => p.id === id);
        if (!row || row.enabled === false || row.selector_admission !== 'admitted') continue;
        if (!(await writeAdmission(id, admission, row.configuration_version))) ok = false;
      }
      if (!ok) return;
      try {
        localStorage.removeItem('amadeus_pc_pending_providers');
        localStorage.removeItem('amadeus_pc_manual_providers');
      } catch {}
    })();
  }, [providers, writeAdmission]);

  useEffect(() => {
    if (providers.length === 0 || providers.some((provider) => provider.id === draftProviderId)) return;
    const fallback = providers.find((provider) => provider.id === 'deepseek') || providers[0];
    if (!fallback) return;
    setDraftProviderId(fallback.id);
    setModel(fallback.default_model);
    try {
      localStorage.setItem('amadeus_pc_provider', fallback.id);
      localStorage.setItem('amadeus_pc_model', fallback.default_model);
    } catch {}
  }, [draftProviderId, providers]);

  const modelWasStoredRef = useRef(Boolean(localStorage.getItem('amadeus_pc_model')));
  const storedPairCheckedRef = useRef(false);
  useEffect(() => {
    const provider = providers.find((row) => row.id === draftProviderId);
    let foreignModel = false;
    let retiredKimiCode = false;
    if (provider && !storedPairCheckedRef.current) {
      storedPairCheckedRef.current = true;
      foreignModel = !provider.catalog?.some((entry) => entry.id === model)
        && providers.some((row) => row.id !== provider.id && row.catalog?.some((entry) => entry.id === model));
      const base = (provider.base_url ?? '').replace(/\/+$/, '').toLowerCase();
      retiredKimiCode = (base === 'https://api.kimi.com/coding/v1' || base === 'https://api.kimi.ai/coding/v1')
        && (model === 'k3' || model === 'k3-256k')
        && provider.default_model !== 'k3'
        && provider.default_model !== 'k3-256k';
    }
    if (modelWasStoredRef.current && model.trim() && !foreignModel && !retiredKimiCode) return;
    if (!provider?.default_model) return;
    modelWasStoredRef.current = true;
    if (provider.default_model === model) return;
    setModel(provider.default_model);
    try { localStorage.setItem('amadeus_pc_model', provider.default_model); } catch {}
    window.setTimeout(() => wsBridgeRef.current.reconnect(), 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, draftProviderId, providers]);

  const runtimeScope = `${worldline}:${activeConversationId ?? 'draft'}`;
  const liveRuntime = confirmedRuntime?.scope === runtimeScope ? confirmedRuntime : null;
  const activeProviderId = liveRuntime?.providerId || activeConversation?.provider_id || draftProviderId;
  const activeProviderIdRef = useRef(activeProviderId);
  activeProviderIdRef.current = activeProviderId;
  const activeProvider = providers.find((provider) => provider.id === activeProviderId);
  const activeModelId = liveRuntime?.model || activeConversation?.model_id || model;
  const activeModelIdRef = useRef(activeModelId);
  activeModelIdRef.current = activeModelId;
  const credentialConfigured = Boolean(
    activeProvider && (!activeProvider.credential_required || activeProvider.configured),
  );

  const availableModels = useMemo(() => {
    const base = activeProvider?.model_discovery && availableModelsState.providerId === activeProviderId
      ? availableModelsState.models
      : buildProviderFallbackModels(activeProvider);
    if (!activeModelId || base.some((row) => row.id === activeModelId)) return base;
    const fromDiscovery = Boolean(activeProvider?.model_discovery)
      && availableModelsState.providerId === activeProviderId
      && modelsDiscoveryStatus !== 'idle'
      && modelsDiscoveryStatus !== 'credential_missing'
      && modelsDiscoveryStatus !== 'failed';
    const userCustom = activeProviderId === 'custom' || activeProviderId.startsWith('custom:');
    const providerEnabled = activeProvider?.enabled !== false;
    const allowUnverified = !fromDiscovery && userCustom && providerEnabled;
    return [
      ...base,
      {
        id: activeModelId,
        ...(fromDiscovery ? { request_id: activeModelId } : {}),
        display_name: activeModelId,
        lifecycle: allowUnverified ? ('unverified' as const) : ('unavailable' as const),
        callable: allowUnverified,
        source: 'dynamic' as const,
        thinking_control: null,
      },
    ];
  }, [availableModelsState, activeProviderId, activeProvider, activeModelId, modelsDiscoveryStatus]);

  const activeModelCapability = availableModels.find((row) => row.id === activeModelId)
    || (activeProvider?.default_model_capability?.id === activeModelId ? activeProvider.default_model_capability : null);
  const storedReasoningEffort = readStoredThinking(activeProviderId, activeModelId);
  const reasoningEffort = liveRuntime
    ? liveRuntime.reasoningEffort
    : resolveThinkingValue(activeModelCapability?.thinking_control, storedReasoningEffort, storedReasoningEffort);

  const getAuthRuntime = useCallback(() => {
    const providerId = activeProviderIdRef.current;
    const modelId = activeModelIdRef.current;
    const scope = `${latestWorldlineRef.current}:${activeConversationIdRef.current ?? 'draft'}`;
    const runtime = confirmedRuntimeRef.current;
    const effort = runtime?.scope === scope && runtime.model === modelId && runtime.providerId === providerId
      ? runtime.reasoningEffort
      : readStoredThinking(providerId, modelId);
    return { providerId, model: modelId, reasoningEffort: effort };
  }, [activeConversationIdRef, latestWorldlineRef]);

  const commitRuntime = useCallback((runtime: SessionRuntime, scopeWorldline: Worldline, conversationId: string | null) => {
    const { providerId, model: nextModel, reasoningEffort: nextEffort } = runtime;
    modelWasStoredRef.current = true;
    storedPairCheckedRef.current = true;
    const confirmed = { providerId, model: nextModel, reasoningEffort: nextEffort, scope: `${scopeWorldline}:${conversationId ?? 'draft'}` };
    confirmedRuntimeRef.current = confirmed;
    setConfirmedRuntime(confirmed);
    draftProviderIdRef.current = providerId;
    modelRef.current = nextModel;
    activeProviderIdRef.current = providerId;
    activeModelIdRef.current = nextModel;
    setDraftProviderId(providerId);
    setModel(nextModel);
    try {
      localStorage.setItem('amadeus_pc_model', nextModel);
      localStorage.setItem('amadeus_pc_provider', providerId);
    } catch {}
    if (conversationId) {
      onConversationRuntimeCommitted(conversationId, providerId, nextModel);
    }
  }, [onConversationRuntimeCommitted]);

  const invalidatePendingRuntime = useCallback(() => {
    runtimeRequestSeqRef.current += 1;
    setNextTurnNotice(null);
  }, []);

  useEffect(() => {
    if (locked) {
      migrationInFlightRef.current = false;
      setLegacyMigrationSettled(false);
      return undefined;
    }
    let cancelled = false;
    const synchronizeCredential = async () => {
      setCredentialStatus('checking');
      const legacyKey = readLegacyApiKey();
      try {
        if (legacyKey) {
          migrationInFlightRef.current = true;
          const response = await apiFetch('/api/providers/deepseek/credentials', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ api_key: legacyKey }),
          });
          if (!response.ok) throw new Error(`credential migration failed: ${response.status}`);
          try { localStorage.removeItem('amadeus_pc_api_key'); } catch {}
          if (!cancelled) {
            migrationInFlightRef.current = false;
            refreshCapabilities();
            setLegacyMigrationSettled(true);
            await loadProviders();
            if (!cancelled) wsBridgeRef.current.reconnect();
          }
        } else {
          await loadProviders();
        }
      } catch (error) {
        if (!cancelled) setCredentialStatus('error');
        console.warn('Credential synchronization failed:', error);
      } finally {
        migrationInFlightRef.current = false;
        if (!cancelled) {
          setLegacyMigrationSettled(true);
          setCredentialChecked(true);
        }
      }
    };
    void synchronizeCredential();
    return () => {
      cancelled = true;
      migrationInFlightRef.current = false;
    };
  }, [locked, loadProviders, wsBridgeRef]);

  useEffect(() => {
    if (!credentialChecked || !activeProvider || credentialStatus === 'saving') return;
    setCredentialStatus(
      activeProvider.credential_required && !activeProvider.configured ? 'not_configured' : 'configured',
    );
  }, [activeProvider, credentialChecked, credentialStatus]);

  const loadProviderModels = useCallback(async (providerId: string, refresh = false) => {
    const requestEpoch = ++providerModelsRequestEpochRef.current;
    const provider = providersRef.current.find((row) => row.id === providerId);
    const fallback = buildProviderFallbackModels(provider);
    if (!provider?.model_discovery || (provider.credential_required && !provider.configured)) {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setAvailableModelsState({ providerId, models: fallback });
        setModelsLoading(false);
        setModelsDiscoveryStatus(
          provider?.credential_required && !provider.configured ? 'credential_missing' : 'idle',
        );
      }
      return;
    }
    setModelsLoading(true);
    try {
      const response = await apiFetch(
        `/api/providers/${encodeURIComponent(providerId)}/models?refresh=${refresh ? 'true' : 'false'}`,
      );
      if (providerModelsRequestEpochRef.current !== requestEpoch) return;
      if (response.status === 409) {
        setAvailableModelsState({ providerId, models: fallback });
        setModelsDiscoveryStatus('credential_missing');
        return;
      }
      if (!response.ok) throw new Error(`model query failed: ${response.status}`);
      const payload = await response.json() as {
        catalog?: ModelCatalogEntry[];
        discovery_status?: ModelDiscoveryStatus;
        id_only?: boolean;
      };
      if (providerModelsRequestEpochRef.current !== requestEpoch) return;
      const catalog = payload.catalog?.length ? [...payload.catalog] : fallback;
      setAvailableModelsState({ providerId, models: catalog });
      setModelsDiscoveryStatus(
        payload.discovery_status === 'failed_using_cache'
          ? 'failed_using_cache'
          : (payload.id_only ? 'id_only' : (payload.discovery_status || 'live')),
      );
    } catch (error) {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setAvailableModelsState((current) => (
          current.providerId === providerId && current.models.length ? current : { providerId, models: fallback }
        ));
        setModelsDiscoveryStatus('failed');
        console.warn('Provider model discovery failed:', error);
      }
    } finally {
      if (providerModelsRequestEpochRef.current === requestEpoch) {
        setModelsLoading(false);
      }
    }
  }, []);

  const providerDiscoverySignature = activeProvider
    ? [
        activeProvider.id,
        activeProvider.model_discovery ? '1' : '0',
        activeProvider.credential_required ? '1' : '0',
        activeProvider.configured ? '1' : '0',
        activeProvider.enabled === false ? '0' : '1',
        activeProvider.configuration_version ?? '',
      ].join('|')
    : `${activeProviderId}|missing`;

  useEffect(() => {
    if (!locked && !relocating) void loadProviderModels(activeProviderId);
  }, [locked, relocating, activeProviderId, providerDiscoverySignature, loadProviderModels]);

  const thinkingGoesOn = (code: string, sent: string | null | undefined) => {
    const want = thinkingWantRef.current;
    return THINKING_RETRY_CODES.has(code)
      && want !== null
      && want.value !== sent
      && want.providerId === activeProviderIdRef.current
      && want.model === activeModelIdRef.current;
  };

  const applyRuntimeChange = async (
    kind: 'provider' | 'model' | 'thinking',
    target: { providerId?: string; model?: string; reasoningEffort?: string | null },
    queued = false,
  ): Promise<SetRuntimeResult | null> => {
    const setRuntime = wsBridgeRef.current.setRuntime;
    if (relocating || conversationBusy || !setRuntime) return null;
    const originConversationId = activeConversationIdRef.current;
    const originConversationEpoch = conversationEpochRef.current;
    const originWorldline = worldline;
    const originProviderId = activeProviderId;
    const originModelId = activeModelId;
    if (kind === 'provider' && (!target.providerId || target.providerId === originProviderId)) return null;
    if (kind === 'model' && (!target.model || target.model === originModelId)) return null;
    if (kind === 'thinking' && (target.reasoningEffort === undefined || (!queued && target.reasoningEffort === reasoningEffort))) return null;

    const providerName = (id: string) => providersRef.current.find((row) => row.id === id)?.display_name || id;
    const modelName = (providerId: string, modelId: string) => {
      if (providerId === activeProviderIdRef.current) {
        const hit = availableModels.find((row) => row.id === modelId);
        if (hit) return hit.display_name;
      }
      const provider = providersRef.current.find((row) => row.id === providerId);
      return provider?.catalog?.find((row) => row.id === modelId)?.display_name
        || (provider?.default_model_capability?.id === modelId ? provider.default_model_capability.display_name : modelId);
    };
    const fallbackErrorText = () => (
      kind === 'provider'
        ? `没能切换到 ${providerName(target.providerId!)}，这段对话仍在使用 ${providerName(activeProviderIdRef.current)}。`
        : kind === 'model'
          ? `没能切换到 ${modelName(activeProviderIdRef.current, target.model!)}，这段对话仍在使用 ${modelName(activeProviderIdRef.current, activeModelIdRef.current)}。`
          : '没能切换思考档，已保留原配置。'
    );
    const sameScope = () => (
      (originConversationId === null || activeConversationIdRef.current === originConversationId)
      && conversationEpochRef.current === originConversationEpoch
      && latestWorldlineRef.current === originWorldline
      && pendingConversationRef.current === null
      && shiftRef.current === null
    );
    const applyNextTurnNotice = (res: Extract<SetRuntimeResult, { ok: true }>) => {
      if (res.effective === 'next_turn') {
        if (kind === 'model') {
          setNextTurnNotice(`下一轮生效：${modelName(res.providerId, res.model)}（本轮仍用原配置）`);
        } else if (kind === 'thinking') {
          const thinkingOption = activeModelCapability?.thinking_control?.options.find(
            (opt) => opt.value === res.reasoningEffort,
          );
          const thinkingLabel = thinkingOption ? thinkingOptionLabel(thinkingOption) : res.reasoningEffort ?? '默认';
          setNextTurnNotice(`下一轮生效：思考 ${thinkingLabel}（本轮仍用原配置）`);
        } else {
          setNextTurnNotice(`下一轮生效：${providerName(res.providerId)} · ${modelName(res.providerId, res.model)}（本轮仍用原配置）`);
        }
      } else {
        setNextTurnNotice(null);
      }
    };
    const surfaceRuntimeError = (code: string, message?: string) => {
      const currentProvider = providerName(activeProviderIdRef.current);
      const targetProvider = kind === 'provider' ? providerName(target.providerId!) : currentProvider;
      const text = runtimeErrorText(code, {
        kind,
        target: kind === 'model' ? modelName(activeProviderIdRef.current, target.model!) : targetProvider,
        targetProvider,
        currentProvider,
        currentModel: modelName(activeProviderIdRef.current, activeModelIdRef.current),
      }, message);
      if (code === 'runtime_scope_mismatch') return;
      setModelApplyError(text || fallbackErrorText());
      if (code === 'missing_credential') openConnectionsAt('key');
    };
    const reqSeq = ++runtimeRequestSeqRef.current;
    setModelApplyError(null);
    const nextProvider = providersRef.current.find((row) => row.id === target.providerId);
    const expectedModel = target.model ?? nextProvider?.default_model ?? originModelId;
    const result = await setRuntime({
      worldline: originWorldline,
      conversationId: originConversationId,
      providerId: target.providerId ?? originProviderId,
      ...(kind !== 'provider' || target.model ? { model: target.model ?? originModelId } : {}),
      reasoningEffort: target.reasoningEffort !== undefined
        ? target.reasoningEffort
        : readStoredThinking(target.providerId ?? originProviderId, expectedModel),
    });
    if (!workstationMountedRef.current || !sameScope()) return null;

    if (result.ok) {
      commitRuntime(result, originWorldline, activeConversationIdRef.current);
      if (kind === 'thinking' || target.reasoningEffort !== undefined || readStoredThinking(result.providerId, result.model) !== null) {
        writeStoredThinking(result.providerId, result.model, result.reasoningEffort);
      }
    }
    if (runtimeRequestSeqRef.current !== reqSeq) return result;
    if (result.ok) {
      wsBridgeRef.current.clearConversationEntryErrors?.();
      setModelApplyError(null);
      applyNextTurnNotice(result);
    } else if (!(kind === 'thinking' && thinkingGoesOn(result.code, target.reasoningEffort))) {
      surfaceRuntimeError(result.code, result.message);
    }
    return result;
  };
  const applyRuntimeChangeRef = useRef(applyRuntimeChange);
  applyRuntimeChangeRef.current = applyRuntimeChange;

  const startSwitch = <T,>(run: Promise<T>): Promise<T> => {
    thinkingWantRef.current = null;
    setThinkingWant(null);
    switchesOutRef.current += 1;
    const settled = run.then(() => undefined, () => undefined).finally(() => { switchesOutRef.current -= 1; });
    switchesSettledRef.current = Promise.all([switchesSettledRef.current, settled]);
    return run;
  };

  const changeProvider = (providerId: string, nextModel?: string) => {
    void startSwitch(applyRuntimeChange('provider', nextModel ? { providerId, model: nextModel } : { providerId }));
  };

  const changeModel = (modelId: string) => {
    void startSwitch(applyRuntimeChange('model', { model: modelId }));
  };

  const changeThinking = (value: string) => {
    const want = { value, providerId: activeProviderIdRef.current, model: activeModelIdRef.current };
    thinkingWantRef.current = want;
    setThinkingWant(want);
    if (thinkingBusyRef.current) return;
    thinkingBusyRef.current = true;
    void (async () => {
      try {
        let afterConfirmed = false;
        for (;;) {
          while (switchesOutRef.current > 0) await switchesSettledRef.current;
          const pending = thinkingWantRef.current;
          if (!pending || pending.providerId !== activeProviderIdRef.current || pending.model !== activeModelIdRef.current) break;
          const result = await applyRuntimeChangeRef.current('thinking', { reasoningEffort: pending.value }, afterConfirmed);
          if (!result || thinkingWantRef.current?.value === pending.value) break;
          if (!result.ok && !thinkingGoesOn(result.code, pending.value)) break;
          afterConfirmed = result.ok;
        }
      } finally {
        thinkingBusyRef.current = false;
        thinkingWantRef.current = null;
        if (workstationMountedRef.current) setThinkingWant(null);
      }
    })();
  };

  const admitProvider = async (
    providerId: string,
    modelId: string,
    version: string | null | undefined,
    admission: 'admitted' | 'manual' = 'admitted',
  ) => {
    if (!(await writeAdmission(providerId, admission, version))) return;
    if (!workstationMountedRef.current) return;
    runtimeRequestSeqRef.current += 1;
    draftProviderIdRef.current = providerId;
    modelRef.current = modelId;
    if (activeConversationIdRef.current === null) {
      activeProviderIdRef.current = providerId;
      activeModelIdRef.current = modelId;
      confirmedRuntimeRef.current = null;
      setConfirmedRuntime(null);
    }
    setDraftProviderId(providerId);
    setModel(modelId);
    try {
      localStorage.setItem('amadeus_pc_provider', providerId);
      localStorage.setItem('amadeus_pc_model', modelId);
    } catch {}
    setPendingConfigReconnect(null);
    wsBridgeRef.current.reconnect();
  };

  const reconcileWorldlineThinking = useCallback(({
    switchedWorldline,
    targetProvider,
    targetModel,
    switchedEffort,
    committedWorldlineRef,
  }: {
    switchedWorldline: Worldline;
    targetProvider: string;
    targetModel: string;
    switchedEffort: string | null | undefined;
    committedWorldlineRef: MutableRefObject<Worldline>;
  }) => {
    const storedTargetEffort = readStoredThinking(targetProvider, targetModel);
    if (storedTargetEffort === null || switchedEffort === undefined) return;
    const targetProviderRow = providersRef.current.find((row) => row.id === targetProvider);
    const targetCap = targetProviderRow?.catalog?.find((row) => row.id === targetModel)
      ?? (targetProviderRow?.default_model_capability?.id === targetModel
        ? targetProviderRow.default_model_capability
        : null);
    const desiredEffort = targetCap
      ? resolveThinkingValue(targetCap.thinking_control, storedTargetEffort, storedTargetEffort)
      : storedTargetEffort;
    if (desiredEffort === switchedEffort) return;
    void wsBridgeRef.current.setRuntime?.({
      worldline: switchedWorldline,
      conversationId: null,
      reasoningEffort: desiredEffort,
    }).then((res) => {
      if (
        !res?.ok
        || !workstationMountedRef.current
        || pendingConversationRef.current !== null
        || res.providerId !== targetProvider
        || res.model !== targetModel
      ) return;
      const activeShift = shiftRef.current;
      const sameTargetDraft = activeShift
        ? activeShift.to === switchedWorldline
        : (
            activeConversationIdRef.current === null
            && latestWorldlineRef.current === switchedWorldline
            && committedWorldlineRef.current === switchedWorldline
          );
      if (!sameTargetDraft) return;
      commitRuntime(res, switchedWorldline, null);
      writeStoredThinking(res.providerId, res.model, res.reasoningEffort);
    });
  }, [activeConversationIdRef, commitRuntime, latestWorldlineRef, pendingConversationRef, shiftRef, workstationMountedRef, wsBridgeRef]);

  const nextTurnScopeRef = useRef<{ conversation: string | null; worldline: string }>({
    conversation: activeConversationId,
    worldline,
  });
  useEffect(() => {
    const previous = nextTurnScopeRef.current;
    const movedConversation = previous.conversation !== null && previous.conversation !== activeConversationId;
    if (movedConversation || previous.worldline !== worldline) {
      runtimeRequestSeqRef.current += 1;
      setNextTurnNotice(null);
    }
    nextTurnScopeRef.current = { conversation: activeConversationId, worldline };
  }, [activeConversationId, worldline]);

  const pendingProviders = providers.filter((row) => row.selector_admission === 'pending').map((row) => row.id);
  const selectableProviders = providers.filter((row) => (
    (row.enabled !== false && !pendingProviders.includes(row.id)) || row.id === activeProviderId
  ));
  const needsApiKey = credentialChecked && Boolean(activeProvider) && !credentialConfigured;
  const activeCheck = checkFor(activeProviderId, activeModelId);
  const activeProviderName = activeProvider?.display_name || activeProviderId;
  const modelAlert: ModelAlert | null = needsApiKey
    ? {
      label: '填写密钥',
      description: `「${activeProviderName}」还没有密钥，点这里去「系统 → 02 连接」填写。`,
      onClick: () => openConnectionRow(activeProviderId, 'key'),
    }
    : activeCheck?.status === 'failed'
      ? {
        label: '连接异常',
        description: `刚才的连接测试没通过：${chatCheckMessage(activeCheck.code)}点这里去「系统 → 02 连接」查看。`,
        onClick: () => openConnectionRow(activeProviderId, 'row'),
      }
      : null;

  const providerGone = Boolean(activeConversation) && providers.length > 0 && (!activeProvider || activeProvider.enabled === false);
  const shelvedModels = shelved(modelShelf, activeProviderId, availableModels, activeModelId);
  const thinkingValue = thinkingWant && thinkingWant.providerId === activeProviderId && thinkingWant.model === activeModelId
    ? thinkingWant.value
    : reasoningEffort;
  const lastEnabledThinking = readStoredThinking(activeProviderId, activeModelId, true);

  return {
    providers,
    providersRef,
    providerListFailed,
    providerListLoaded,
    draftProviderId,
    draftProviderIdRef,
    model,
    modelRef,
    activeProviderId,
    activeProviderIdRef,
    activeProvider,
    activeModelId,
    activeModelIdRef,
    availableModels,
    shelvedModels,
    selectableProviders,
    modelsLoading,
    modelsDiscoveryStatus,
    liveRuntime,
    confirmedRuntimeRef,
    reasoningEffort,
    thinkingValue,
    lastEnabledThinking,
    credentialChecked,
    setCredentialChecked,
    legacyMigrationPending,
    credentialStatus,
    setCredentialStatus,
    credentialConfigured,
    needsApiKey,
    providerGone,
    modelAlert,
    modelApplyError,
    setModelApplyError,
    nextTurnNotice,
    setNextTurnNotice,
    pendingConfigReconnect,
    setPendingConfigReconnect,
    queueConfigReconnect,
    checkFor,
    runChatCheck,
    bumpConfigVersion,
    loadProviders,
    loadProviderModels,
    getAuthRuntime,
    commitRuntime,
    invalidatePendingRuntime,
    applyRuntimeChange,
    startSwitch,
    changeProvider,
    changeModel,
    changeThinking,
    admitProvider,
    reconcileWorldlineThinking,
  };
}

export function usePendingConfigReconnect({
  runtime,
  hasConnectionTurns,
  conversationBusy,
  hasPendingConversation,
  hasShift,
  relocating,
  reconnect,
}: {
  runtime: Pick<ProviderRuntimeController, 'pendingConfigReconnect' | 'setPendingConfigReconnect' | 'activeProviderId' | 'loadProviderModels'>;
  hasConnectionTurns: boolean;
  conversationBusy: boolean;
  hasPendingConversation: boolean;
  hasShift: boolean;
  relocating: boolean;
  reconnect: () => void;
}) {
  const { pendingConfigReconnect, setPendingConfigReconnect, activeProviderId, loadProviderModels } = runtime;
  useEffect(() => {
    if (!pendingConfigReconnect) return;
    const { providerId } = pendingConfigReconnect;
    if (relocating || providerId !== activeProviderId) {
      setPendingConfigReconnect(null);
      return;
    }
    if (hasConnectionTurns || conversationBusy || hasPendingConversation || hasShift) return;
    setPendingConfigReconnect(null);
    void loadProviderModels(providerId, true);
    reconnect();
  }, [
    pendingConfigReconnect,
    setPendingConfigReconnect,
    activeProviderId,
    hasConnectionTurns,
    conversationBusy,
    hasPendingConversation,
    hasShift,
    relocating,
    loadProviderModels,
    reconnect,
  ]);
}
