import React from 'react';
import { ModelPicker } from '../workstation/ModelPicker';
import { ProviderMark } from '../workstation/ProviderMark';
import { Tip } from '../workstation/Tip';
import type { ModelAbilities } from '../workstation/stage2/types';
import { ThinkingKey, ThinkingSlider } from '../workstation/composer/ThinkingSlider';
import { shelved, useModelShelf } from '../workstation/modelShelf';

export type ModelLifecycle =
  | 'stable'
  | 'preview'
  | 'deprecated'
  | 'retired'
  | 'unavailable'
  | 'unverified';

export interface ModelThinkingOption {
  value: string;
  label: string;
}

export interface ModelThinkingControl {
  kind: 'effort' | 'level';
  label: string;
  native: boolean;
  default: string;
  request_mode: 'thinking_and_effort' | 'openai_reasoning_effort' | 'reasoning_effort' | 'gemini_thinking_level';
  options: ModelThinkingOption[];
  aliases?: Record<string, string>;
}

export type ModelDiscoveryStatus =
  | 'idle'
  | 'loading'
  | 'live'
  | 'cache'
  | 'failed'
  | 'failed_using_cache'
  | 'credential_missing'
  | 'id_only';

export interface ModelCatalogEntry {
  id: string;
  request_id?: string;
  display_name: string;
  display_source?: 'manifest' | 'live_name' | 'request_id' | string;
  lifecycle: ModelLifecycle;
  callable: boolean;
  source: 'manifest' | 'dynamic';
  context_window?: number | null;
  max_output_tokens?: number | null;
  persona_certification?: string;
  evidence?: string[];
  thinking_control: ModelThinkingControl | null;
  thinking_base_url?: string;
  disclosed_version?: string | null;
  compatibility_of?: string | null;
  compatibility_scope?: string | null;
  preferred?: boolean;
}

export interface ProviderMetadata {
  id: string;
  display_name: string;
  default_model: string;
  configured: boolean;
  credential_required: boolean;
  model_discovery: boolean;
  parameters?: string[];
  base_url_configurable?: boolean;
  base_url?: string | null;
  catalog_version: number;
  catalog_verified_at: string;
  default_model_capability: ModelCatalogEntry;
  catalog?: ModelCatalogEntry[];
  preferred_model_id?: string | null;
  source?: 'builtin' | 'user_config' | string;
  enabled?: boolean;
  /** pending = saved but kept out of the chat selector until a check passes or it is enabled by hand. */
  selector_admission?: 'pending' | 'admitted' | 'manual';
  /** Custom connections only; admission writes must quote it. */
  configuration_version?: string | null;
  /** The catalog entry it was connected from (providerCatalog), when it came from one. */
  catalog_id?: string | null;
  /** The models shown in the composer's menu; empty shows them all. */
  visible_models?: string[];
}

/** The one exception the model key may carry beside it: no key yet, or the last connection test failed. */
export interface ModelAlert {
  label: '填写密钥' | '连接异常';
  /** Read out with the button and shown as its tip: what is wrong and where the button goes. */
  description: string;
  onClick: () => void;
}

interface ProviderControlsProps {
  providers: ProviderMetadata[];
  activeProviderId: string;
  activeModelId: string;
  models: ModelCatalogEntry[];
  disabled: boolean;
  /** A running turn keeps its provider and thinking level; the model can still be chosen for the next turn. */
  lockProvider?: boolean;
  onManageConnections?: () => void;
  loadingModels: boolean;
  providersFailed?: boolean;
  providersLoaded?: boolean;
  onRetryProviders?: () => void;
  discoveryStatus?: ModelDiscoveryStatus;
  thinkingValue: string | null;
  thinkingConfirmed?: boolean;
  lastEnabledThinking?: string | null;
  alert?: ModelAlert | null;
  /** A connection was chosen, with the model picked from it (absent: its default). */
  onProviderChange: (providerId: string, modelId?: string) => void;
  onModelChange: (modelId: string) => void;
  onThinkingChange: (value: string) => void;
  onRefreshModels: () => void;
  /** A connection without a key, chosen from「其他连接」: go to where its key is filled in. */
  onConfigureCredential: (providerId: string) => void;
  /** v0.2 Stage 2 preview: what each model can do, marked in the menu. Absent, the menu lists names only. */
  abilitiesOf?: (modelId: string) => ModelAbilities;
  /** The composer is narrow: the thinking level folds into the model's panel. */
  compact?: boolean;
}

export function resolveThinkingValue(
  control: ModelThinkingControl | null | undefined,
  stored: string | null | undefined,
  _current: string | null | undefined,
): string | null {
  if (!control) return null;
  const values = new Set(control.options.map((option) => option.value));
  if (stored !== null && stored !== undefined) {
    if (values.has(stored)) return stored;
    const aliasTarget = control.aliases?.[stored];
    return aliasTarget && values.has(aliasTarget) ? aliasTarget : control.default;
  }
  return control.default;
}

/** The catalog names thinking levels by their request values (LOW / HIGH ...); the composer says them in words. */
const THINKING_WORDS: Record<string, string> = {
  disabled: '关', none: '关', off: '关', enabled: '开', minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高',
};

export function thinkingOptionLabel(option: ModelThinkingOption): string {
  return THINKING_WORDS[option.value] ?? option.label;
}

function fallbackModel(modelId: string): ModelCatalogEntry {
  return {
    id: modelId,
    display_name: modelId,
    lifecycle: 'unavailable',
    callable: false,
    source: 'dynamic',
    thinking_control: null,
  };
}

/** Only what changes whether you can or should use the model is said; catalog bookkeeping (persona evaluation,
 *  compatibility aliases) stays out of the menu. */
export function modelLifecycleSuffix(lifecycle: ModelLifecycle): string {
  return {
    stable: '',
    preview: '（预览）',
    deprecated: '（即将停用）',
    retired: '（已停用）',
    unavailable: '（不可用）',
    unverified: '',
  }[lifecycle];
}

export function modelOptionLabel(model: ModelCatalogEntry): string {
  return `${model.display_name}${modelLifecycleSuffix(model.lifecycle)}`;
}

/** The ID requests are made with, when it is not already the name: a weak second line or a tip, never a label. */
export function modelRequestHint(model: ModelCatalogEntry): string | undefined {
  const requestId = model.request_id || model.id;
  return requestId && requestId !== model.display_name ? requestId : undefined;
}

/** Discovery problems worth a word inside the picker; healthy and in-progress states stay quiet. */
export function discoveryFailureLabel(status: ModelDiscoveryStatus | undefined): string | null {
  switch (status) {
    case 'failed':
      return '模型列表刷新失败';
    case 'failed_using_cache':
      return '模型列表刷新失败，先用上次的';
    default:
      return null;
  }
}

function mergeModels(
  activeModelId: string,
  provider: ProviderMetadata | undefined,
  models: ModelCatalogEntry[],
): ModelCatalogEntry[] {
  const byId = new Map(models.map((row) => [row.id, row]));
  for (const row of provider?.catalog || []) {
    if (!byId.has(row.id)) byId.set(row.id, row);
  }
  if (
    provider?.default_model_capability
    && !byId.has(provider.default_model_capability.id)
  ) {
    byId.set(
      provider.default_model_capability.id,
      provider.default_model_capability,
    );
  }
  if (activeModelId && !byId.has(activeModelId)) {
    byId.set(activeModelId, fallbackModel(activeModelId));
  }
  return Array.from(byId.values());
}

/**
 * The composer's model head, right-anchored after the dotted leader: the thinking level (when the model has one),
 * then a fixed slot holding the provider's mark, the model's name and ▾ hugging each other at its right end. The
 * slot never changes width, so changing the model, the connection or the thinking level moves nothing else on the
 * row; a short name leaves the leader running up to it, and no model leaves a reserved gap. The only exception the
 * row speaks (「填写密钥」/「连接异常」) also stands inside the slot, left of the mark.
 */
export const ProviderControls: React.FC<ProviderControlsProps> = ({
  providers,
  activeProviderId,
  activeModelId,
  models,
  disabled,
  lockProvider = false,
  onManageConnections,
  loadingModels,
  providersFailed = false,
  providersLoaded = false,
  onRetryProviders,
  discoveryStatus,
  thinkingValue,
  thinkingConfirmed,
  lastEnabledThinking,
  alert,
  onProviderChange,
  onModelChange,
  onThinkingChange,
  onRefreshModels,
  onConfigureCredential,
  abilitiesOf,
  compact = false,
}) => {
  const shelf = useModelShelf();
  const activeProvider = providers.find((provider) => provider.id === activeProviderId);
  const discovered = discoveryStatus === 'live' || discoveryStatus === 'cache'
    || discoveryStatus === 'id_only' || discoveryStatus === 'failed_using_cache';
  const modelOptions = mergeModels(activeModelId, discovered ? undefined : activeProvider, models)
    // The menu lists what can be called now; the model in use stays listed whatever its state.
    .filter((model) => model.callable || model.id === activeModelId);
  const activeModel = modelOptions.find((row) => row.id === activeModelId);
  const thinkingControl = activeModel?.thinking_base_url
    && activeModel.thinking_base_url !== activeProvider?.base_url
    ? null
    : activeModel?.thinking_control ?? null;
  const selectedThinking = thinkingConfirmed
    ? thinkingValue : resolveThinkingValue(thinkingControl, thinkingValue, thinkingValue);
  const thinkingOptions = (thinkingControl?.options ?? []).map((option) => ({ value: option.value, label: thinkingOptionLabel(option) }));
  const visibleThinkingOptions = thinkingConfirmed && selectedThinking
    && !thinkingOptions.some(option => option.value === selectedThinking)
    ? [...thinkingOptions, { value: selectedThinking, label: THINKING_WORDS[selectedThinking] ?? selectedThinking }]
    : thinkingOptions;
  const toggleOnly = thinkingOptions.length === 2 && thinkingOptions[0].value === 'disabled'
    && thinkingOptions[1].value === 'enabled';
  const canRestore = (selectedThinking === 'none' || selectedThinking === 'disabled')
    && lastEnabledThinking && thinkingOptions.some(option => option.value === lastEnabledThinking);
  const restoreLast = canRestore ? () => onThinkingChange(lastEnabledThinking!) : undefined;
  const activeSourceLabel = activeProvider?.display_name || activeProviderId;
  const activeSourceName = activeProvider?.enabled === false
    ? `${activeSourceLabel}（已停用/不可用）`
    : activeSourceLabel;
  const activeHint = activeModel ? modelRequestHint(activeModel) : undefined;
  const triggerTitle = activeModel ? [activeModel.display_name, activeHint].filter(Boolean).join('\n') : undefined;

  const thinkingDisabled = disabled || !activeModel?.callable || !thinkingOptions.length;
  const thinkingTitle = thinkingControl?.native
    ? '回答前想多久：档位越高越仔细，也越慢。'
    : '回答前想多久。这个模型没有原生档位，用提示词引导，效果因模型而异。';
  const thinking = Boolean(selectedThinking && thinkingControl && visibleThinkingOptions.length > 1);
  // The model's panel carries the slider at its foot (and is the only place for it when the bar is narrow).
  const panelThinking = thinking ? (
    <div className="ws2-picker-think">
      <ThinkingSlider
        stops={visibleThinkingOptions}
        value={selectedThinking!}
        disabled={thinkingDisabled}
        onChange={(next) => { if (next !== selectedThinking) onThinkingChange(next); }}
        onRestore={restoreLast}
      />
    </div>
  ) : null;
  const marksOf = (model: ModelCatalogEntry) => {
    if (!abilitiesOf) return undefined;
    const can = abilitiesOf(model.id);
    return { vision: can.vision, web: can.web !== 'unsupported', thinking: Boolean(model.thinking_control) };
  };

  const optionOf = (model: ModelCatalogEntry) => ({
    value: model.id,
    label: modelOptionLabel(model),
    triggerLabel: model.display_name,
    disabled: !model.callable,
    hint: modelRequestHint(model),
    marks: marksOf(model),
    context: model.context_window ?? null,
  });
  /** Another connection's models, as its own catalog lists them (its shelf applied); else the one it answers with. */
  const modelsOf = (provider: ProviderMetadata): ModelCatalogEntry[] => {
    const rows = (provider.catalog?.length ? provider.catalog : [provider.default_model_capability]).filter((row) => row && row.callable);
    const kept = shelved(shelf, provider.id, rows, provider.default_model);
    return kept.length ? kept : [provider.default_model_capability].filter(Boolean);
  };

  return (
    <div className="provider-controls" aria-label="对话模型配置">
      {!compact && toggleOnly ? (
        <button type="button" role="switch" aria-label="思考" aria-checked={selectedThinking === 'enabled'}
          className="reasoning-compact reasoning-compact-trigger" disabled={disabled || !activeModel?.callable}
          onClick={() => onThinkingChange(selectedThinking === 'enabled' ? 'disabled' : 'enabled')}>
          思考：{selectedThinking === 'enabled' ? '开' : '关'}
        </button>
      ) : !compact && thinking ? (
        <ThinkingKey
          stops={visibleThinkingOptions}
          value={selectedThinking!}
          disabled={thinkingDisabled}
          title={thinkingTitle}
          onChange={(next) => { if (next !== selectedThinking) onThinkingChange(next); }}
          onRestore={restoreLast}
        />
      ) : null}
      <div className="ws2-model-slot">
        {providersFailed && (
          <Tip label={providersLoaded ? '连接列表刷新失败，点一下重试' : '连接列表加载失败，点一下重试'} side="top">
            <button
              type="button"
              className="ws2-model-alert"
              aria-label={providersLoaded ? '连接列表刷新失败，重试' : '连接列表加载失败，重试'}
              onClick={onRetryProviders}
              disabled={disabled}
            >
              重试
            </button>
          </Tip>
        )}
        {!providersFailed && alert && (
          <Tip label={alert.description} side="top">
            <button
              type="button"
              className="ws2-model-alert"
              aria-label={`${alert.label}（${activeSourceLabel}）`}
              aria-description={alert.description}
              onClick={alert.onClick}
            >
              {alert.label}
            </button>
          </Tip>
        )}
        {providersFailed && !providersLoaded ? (
          <div className="ws2-picker">
            <button type="button" className="ws2-picker-trigger" aria-label="模型" aria-description="连接列表加载失败" disabled>
              <span className="name">模型列表未加载</span>
              <span className="caret" aria-hidden="true">▾</span>
            </button>
          </div>
        ) : (
          <ModelPicker
            value={activeModelId}
            disabled={disabled || modelOptions.length === 0}
            options={modelOptions.map(optionOf)}
            sourceId={activeProviderId}
            foot={panelThinking}
            title={triggerTitle}
            onChange={onModelChange}
            sourceName={activeSourceName}
            sourceMark={activeProvider ? <ProviderMark provider={activeProvider} /> : undefined}
            otherSources={providers
              .filter((provider) => provider.id !== activeProviderId && provider.enabled !== false)
              .map((provider) => ({
                id: provider.id,
                name: provider.display_name || provider.id,
                model: provider.default_model_capability?.display_name || provider.default_model,
                mark: <ProviderMark provider={provider} />,
                needsKey: provider.credential_required && !provider.configured,
                locked: lockProvider,
                models: modelsOf(provider).map(optionOf),
              }))}
            onSource={(providerId, model) => {
              // The connection's own default goes out as before (the backend picks it); another model rides along.
              const row = providers.find((provider) => provider.id === providerId);
              if (model && model !== row?.default_model) onProviderChange(providerId, model);
              else onProviderChange(providerId);
            }}
            onNeedsKey={onConfigureCredential}
            onManage={onManageConnections}
            refresh={activeProvider?.model_discovery ? {
              onRefresh: onRefreshModels,
              loading: loadingModels,
              disabled: disabled || (activeProvider.credential_required && !activeProvider.configured),
              failure: loadingModels ? null : discoveryFailureLabel(discoveryStatus),
            } : undefined}
          />
        )}
      </div>
    </div>
  );
};
