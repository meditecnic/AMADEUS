import { useEffect, useState, type MutableRefObject, type RefObject } from 'react';
import { apiFetch } from '../apiBase';
import {
  normalizeIdentityMode,
  persistIdentityMode,
  persistSelfName,
  SettingsModal,
  type IdentityMode,
  type WebSearchProviderId,
} from '../components/SettingsModal';
import type { UseAmadeusWSReturn } from '../hooks/useAmadeusWS';
import { refreshCapabilities, serviceName } from './capabilities';
import { countConversations, moveConversations } from './connectApi';
import type { DataRelocationState } from './DataPanel';
import type { SearchPool, SearchPoolChange } from './stage2/types';
import type { MenuSection } from './SystemMenu';
import type { ProviderRuntimeController } from './useProviderRuntime';
import type { SearchSettingsController } from './useSearchSettings';
import type { WorkstationPlaybackController } from './useWorkstationPlayback';
import { useWorldlineLedger } from './worldlineLedger';
import { WorkstationSystemMenu } from './WorkstationSystemMenu';

export interface SettingsOverlayProps {
  open: boolean;
  entering: boolean;
  section: MenuSection;
  onSection: (section: MenuSection) => void;
  onClose: () => void;
  returnFocusRef: RefObject<HTMLButtonElement | null>;
  updateMark: boolean;
  relocation: DataRelocationState | null;
  onRelocationChange: (state: DataRelocationState | null) => void;
  markDataRelocating: (path?: string) => void;
  flagIfRelocating: (response: Response) => Promise<void>;
  worldline: 'steins_gate' | 'beta';
  onWorldlineChange: (wl: 'steins_gate' | 'beta') => void;
  latestWorldlineRef: MutableRefObject<'steins_gate' | 'beta'>;
  sessionId: string;
  activeConversationId: string | null;
  presentationScope: string;
  presentationScopeRef: MutableRefObject<string | null>;
  shiftActive: boolean;
  turnActive: boolean;
  isSynthesizing: boolean;
  conversationBusy: boolean;
  systemPrompt: string;
  onSystemPromptChange: (prompt: string) => void;
  defaultIdentityMode: IdentityMode;
  onDefaultIdentityModeChange: (mode: IdentityMode) => void;
  selfName: string;
  onSelfNameChange: (name: string) => void;
  providerRuntime: ProviderRuntimeController;
  playback: WorkstationPlaybackController;
  searchSettings: SearchSettingsController;
  stage2Pool?: { pool: SearchPool; update: (change: SearchPoolChange) => Promise<boolean> };
  onShift: (to: 'steins_gate' | 'beta') => void;
  onClearAltCapabilities: () => void;
  updateConfig: UseAmadeusWSReturn['updateConfig'];
  reconnect: () => void;
  onAssetPackNotice: (text: string, kind?: 'info' | 'error') => void;
  onConversationsMoved: () => void;
}

export function SettingsOverlay({
  open,
  entering,
  section,
  onSection,
  onClose,
  returnFocusRef,
  updateMark,
  relocation,
  onRelocationChange,
  markDataRelocating,
  flagIfRelocating,
  worldline,
  onWorldlineChange,
  latestWorldlineRef,
  sessionId,
  activeConversationId,
  presentationScope,
  presentationScopeRef,
  shiftActive,
  turnActive,
  isSynthesizing,
  conversationBusy,
  systemPrompt,
  onSystemPromptChange,
  defaultIdentityMode,
  onDefaultIdentityModeChange,
  selfName,
  onSelfNameChange,
  providerRuntime,
  playback,
  searchSettings,
  stage2Pool,
  onShift,
  onClearAltCapabilities,
  updateConfig,
  reconnect,
  onAssetPackNotice,
  onConversationsMoved,
}: SettingsOverlayProps) {
  const relocating = Boolean(relocation);
  const [menuMounted, setMenuMounted] = useState(false);
  if (open && !menuMounted) setMenuMounted(true);

  useEffect(() => {
    if (entering || menuMounted || typeof window.requestIdleCallback !== 'function') return undefined;
    const id = window.requestIdleCallback(() => setMenuMounted(true), { timeout: 6000 });
    return () => window.cancelIdleCallback(id);
  }, [entering, menuMounted]);

  const [apiKey, setApiKey] = useState('');
  const worldlineLedger = useWorldlineLedger(sessionId, open && section === 'worldline' && !relocating);

  const handleSaveSettings = async (newSettings: {
    worldline: 'steins_gate' | 'beta';
    apiKey: string;
    webSearchApiKey: string;
    webSearchProvider: WebSearchProviderId;
    systemPrompt: string;
    enableBgm: boolean;
    bgmVolume: number;
    enableSfx: boolean;
    sfxVolume: number;
    identityMode: IdentityMode;
    selfName: string;
    baseUrl: string;
    model: string;
    reasoningEffort: string | null;
  }) => {
    const savedRuntimeScope = presentationScope;
    providerRuntime.setCredentialStatus('saving');
    try {
      if (newSettings.worldline !== worldline) {
        onWorldlineChange(newSettings.worldline);
      }

      let providerConfigurationChanged = false;
      if (
        providerRuntime.activeProvider?.base_url_configurable &&
        newSettings.baseUrl.trim() &&
        (
          newSettings.baseUrl.trim().replace(/\/+$/, '') !== providerRuntime.activeProvider.base_url?.replace(/\/+$/, '') ||
          (newSettings.model && newSettings.model !== providerRuntime.activeProvider.default_model)
        )
      ) {
        const endpoint = providerRuntime.activeProviderId === 'custom'
          ? '/api/providers/custom/configuration'
          : `/api/providers/custom-profiles/${encodeURIComponent(providerRuntime.activeProviderId)}`;
        const response = await apiFetch(endpoint, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            base_url: newSettings.baseUrl.trim(),
            default_model: newSettings.model.trim() || providerRuntime.activeProvider.default_model,
            display_name: providerRuntime.activeProvider.display_name,
          }),
        });
        if (!response.ok) {
          await flagIfRelocating(response);
          playback.setAudioError('provider_config_save_failed');
          providerRuntime.setCredentialStatus('error');
          throw new Error('provider_config_save_failed');
        }
        providerConfigurationChanged = true;
        await providerRuntime.loadProviders();
      }

      let credentialChanged = false;
      if (newSettings.apiKey.trim()) {
        const response = await apiFetch(`/api/providers/${encodeURIComponent(providerRuntime.activeProviderId)}/credentials`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ api_key: newSettings.apiKey.trim() }),
        });
        if (!response.ok) {
          await flagIfRelocating(response);
          playback.setAudioError('credential_save_failed');
          providerRuntime.setCredentialStatus('error');
          throw new Error('credential_save_failed');
        }
        credentialChanged = true;
        providerRuntime.setCredentialChecked(true);
        try { localStorage.removeItem('amadeus_pc_api_key'); } catch {}
      }

      if (newSettings.webSearchApiKey.trim()) {
        await searchSettings.saveKeyFromSettings(newSettings.webSearchProvider, newSettings.webSearchApiKey.trim());
      } else if (newSettings.webSearchProvider !== searchSettings.activeProvider) {
        searchSettings.setActiveProvider(newSettings.webSearchProvider);
      }
      searchSettings.setApiKey('');
      setApiKey('');
      onSystemPromptChange(newSettings.systemPrompt);
      playback.applySettingsAudio({
        enableBgm: newSettings.enableBgm,
        bgmVolume: newSettings.bgmVolume,
        enableSfx: newSettings.enableSfx,
        sfxVolume: newSettings.sfxVolume,
      });
      const nextIdentityMode = normalizeIdentityMode(newSettings.identityMode);
      onDefaultIdentityModeChange(nextIdentityMode);
      onSelfNameChange(newSettings.selfName);

      if (newSettings.worldline === latestWorldlineRef.current && savedRuntimeScope === presentationScopeRef.current) {
        const changedEffort = newSettings.reasoningEffort !== providerRuntime.reasoningEffort;
        if (newSettings.model && newSettings.model !== providerRuntime.activeModelId) {
          await providerRuntime.startSwitch(
            providerRuntime.applyRuntimeChange('model', { model: newSettings.model, reasoningEffort: newSettings.reasoningEffort }),
          );
        } else if (changedEffort) {
          await providerRuntime.applyRuntimeChange('thinking', { reasoningEffort: newSettings.reasoningEffort });
        }
      }

      try {
        persistIdentityMode(nextIdentityMode);
        persistSelfName(newSettings.selfName);
        if (newSettings.reasoningEffort) {
          localStorage.setItem('amadeus_pc_reasoning_effort', newSettings.reasoningEffort);
        } else {
          localStorage.removeItem('amadeus_pc_reasoning_effort');
        }
      } catch (e) {
        console.warn('LocalStorage save failed:', e);
      }

      if (credentialChanged || providerConfigurationChanged) {
        onClearAltCapabilities();
        refreshCapabilities(providerRuntime.activeProviderId === 'deepseek' ? undefined : providerRuntime.activeProviderId);
        await providerRuntime.loadProviders();
        reconnect();
      } else {
        const configPatch: Parameters<typeof updateConfig>[0] = {
          identityMode: nextIdentityMode,
          selfName: newSettings.selfName,
        };
        if (newSettings.systemPrompt !== systemPrompt) {
          configPatch.systemPrompt = newSettings.systemPrompt;
        }
        if (newSettings.worldline === worldline) {
          configPatch.worldline = newSettings.worldline;
        }
        updateConfig(configPatch);
      }
      providerRuntime.setCredentialStatus(newSettings.apiKey.trim() || providerRuntime.credentialConfigured ? 'configured' : 'not_configured');
    } catch (error) {
      providerRuntime.setCredentialStatus('error');
      throw error;
    }
  };

  return (
    <WorkstationSystemMenu
      open={open}
      mounted={menuMounted}
      section={section}
      onSection={onSection}
      onClose={onClose}
      returnFocusRef={returnFocusRef}
      updateMark={updateMark}
      relocation={relocation}
      onRelocationChange={onRelocationChange}
      worldline={{
        worldline,
        busy: shiftActive || relocating,
        ledger: worldlineLedger,
        onShift,
      }}
      connections={{
        providers: providerRuntime.providers,
        activeProviderId: providerRuntime.activeProviderId,
        activeModelId: providerRuntime.activeModelId,
        locked: turnActive || isSynthesizing || conversationBusy || relocating,
        relocating,
        onRelocating: () => markDataRelocating(),
        checkFor: providerRuntime.checkFor,
        onCheck: providerRuntime.runChatCheck,
        onUse: providerRuntime.changeProvider,
        onAdmit: providerRuntime.admitProvider,
        onReload: providerRuntime.loadProviders,
        countConversations: (providerId) => countConversations(sessionId, providerId),
        moveConversations: async (from, to) => {
          await moveConversations(sessionId, from, to.providerId, to.modelId);
          onConversationsMoved();
        },
        onConfigChanged: (providerId) => {
          providerRuntime.bumpConfigVersion(providerId);
          onClearAltCapabilities();
          refreshCapabilities(providerId === 'deepseek' ? undefined : providerId);
          if (providerId === providerRuntime.activeProviderIdRef.current) {
            providerRuntime.queueConfigReconnect(providerId);
          }
        },
        pool: stage2Pool,
      }}
      sound={{
        ...playback.soundPanelProps,
        voiceOn: playback.enableTts && !playback.voiceMuted,
        onVoiceOn: (on) => { playback.setVoice({ enableTts: on }); updateConfig({ enableTts: on }); },
      }}
      voiceOutput={{
        address: playback.sovitsUrl,
        onAddress: (sovitsUrl) => { playback.setVoice({ sovitsUrl }); updateConfig({ sovitsUrl }); },
        volume: playback.voiceVolume,
        voiceOn: playback.enableTts && !playback.voiceMuted,
        relocating,
      }}
      usage={{
        conversationId: activeConversationId,
        providerName: (id) => providerRuntime.providers.find((row) => row.id === id)?.display_name ?? serviceName(id),
        relocating,
      }}
      about={{ relocating, onRelocating: () => markDataRelocating() }}
      settings={(
        <SettingsModal
          variant="embedded"
          tab="basic"
          active={section === 'character'}
          isOpen={open}
          onClose={onClose}
          worldline={worldline}
          sessionId={sessionId}
          apiKey={apiKey}
          credentialConfigured={providerRuntime.credentialConfigured}
          credentialStatus={providerRuntime.credentialStatus}
          webSearchApiKey={searchSettings.apiKey}
          webSearchConfigured={searchSettings.configured}
          webSearchStatus={searchSettings.credentialStatus}
          webSearchActiveProvider={searchSettings.activeProvider}
          webSearchProviders={searchSettings.providers}
          onSelectWebSearchProvider={searchSettings.selectProvider}
          systemPrompt={systemPrompt}
          enableBgm={playback.enableBgm}
          bgmVolume={playback.bgmVolume}
          enableSfx={playback.enableSfx}
          sfxVolume={playback.sfxVolume}
          identityMode={defaultIdentityMode}
          selfName={selfName}
          providerDisplayName={providerRuntime.activeProvider?.display_name || serviceName(providerRuntime.activeProviderId)}
          providerBaseUrl={providerRuntime.activeProvider?.base_url}
          providerDefaultModel={providerRuntime.activeProvider?.default_model}
          credentialRequired={providerRuntime.activeProvider?.credential_required !== false}
          baseUrlConfigurable={Boolean(providerRuntime.activeProvider?.base_url_configurable)}
          modelOptions={providerRuntime.availableModels}
          reasoningEffort={providerRuntime.reasoningEffort}
          customProfiles={providerRuntime.providers
            .filter((row) => row.source === 'user_config' || row.id === 'custom' || row.id.startsWith('custom:'))
            .map((row) => ({
              id: row.id,
              display_name: row.display_name,
              default_model: row.default_model,
              base_url: row.base_url,
              enabled: row.enabled !== false,
              configured: Boolean(row.configured),
            }))}
          onCreateCustomProfile={async (input) => {
            if (relocating) throw new Error('data_relocating');
            const response = await apiFetch('/api/providers/custom-profiles', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(input),
            });
            if (!response.ok) {
              await flagIfRelocating(response);
              throw new Error('profile_create_failed');
            }
            const created = await response.json() as { provider_id: string; default_model?: string; configuration_version?: string | null };
            await providerRuntime.loadProviders();
            if (!created.default_model) return;
            const result = await providerRuntime.runChatCheck(created.provider_id, created.default_model, providerRuntime.bumpConfigVersion(created.provider_id));
            if (result?.status === 'ok') await providerRuntime.admitProvider(created.provider_id, created.default_model, created.configuration_version);
          }}
          onDisableCustomProfile={async (providerId) => {
            if (relocating) throw new Error('data_relocating');
            const response = await apiFetch(`/api/providers/custom-profiles/${encodeURIComponent(providerId)}`,
              { method: 'DELETE' },
            );
            if (!response.ok) {
              await flagIfRelocating(response);
              throw new Error('profile_disable_failed');
            }
            refreshCapabilities(providerId);
            await providerRuntime.loadProviders();
            void providerRuntime.loadProviderModels(providerId, true);
          }}
          onSaveSettings={async (settings) => {
            if (!('apiKey' in settings)) {
              await handleSaveSettings({
                worldline,
                apiKey: '',
                webSearchApiKey: '',
                webSearchProvider: searchSettings.activeProvider,
                systemPrompt,
                enableBgm: playback.enableBgm,
                bgmVolume: playback.bgmVolume,
                enableSfx: playback.enableSfx,
                sfxVolume: playback.sfxVolume,
                identityMode: defaultIdentityMode,
                selfName,
                baseUrl: '',
                model: '',
                reasoningEffort: providerRuntime.reasoningEffort,
                ...settings,
              });
              return;
            }
            await handleSaveSettings(settings);
            if (section !== 'connections') return;
            const version = providerRuntime.bumpConfigVersion(providerRuntime.activeProviderId);
            void providerRuntime.runChatCheck(providerRuntime.activeProviderId, settings.model || providerRuntime.activeModelId, version);
          }}
          onClearWebSearchCredential={searchSettings.clearCredential}
        />
      )}
      character={{
        relocating,
        onNotice: onAssetPackNotice,
      }}
    />
  );
}
