import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ProviderControls,
  modelOptionLabel,
  resolveThinkingValue,
  type ModelCatalogEntry,
  type ProviderMetadata,
} from './ProviderControls';

const flashModel: ModelCatalogEntry = {
  id: 'deepseek-v4-flash',
  display_name: 'DeepSeek V4 Flash',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: {
    kind: 'effort',
    label: '推理强度',
    native: true,
    default: 'high',
    request_mode: 'thinking_and_effort',
    options: [
      { value: 'disabled', label: 'OFF' },
      { value: 'low', label: 'LOW' },
      { value: 'high', label: 'HIGH' },
      { value: 'max', label: 'MAX' },
    ],
    aliases: { none: 'disabled', minimal: 'low', medium: 'high', xhigh: 'high', ultra: 'max' },
  },
};

const openAiModel: ModelCatalogEntry = {
  id: 'gpt-5.6-luna',
  display_name: 'GPT-5.6 Luna',
  lifecycle: 'stable',
  callable: true,
  source: 'manifest',
  thinking_control: {
    kind: 'effort',
    label: '推理强度',
    native: true,
    default: 'medium',
    request_mode: 'reasoning_effort',
    options: [
      { value: 'none', label: 'OFF' },
      { value: 'low', label: 'LOW' },
      { value: 'medium', label: 'MEDIUM' },
      { value: 'high', label: 'HIGH' },
      { value: 'xhigh', label: 'XHIGH' },
      { value: 'max', label: 'MAX' },
    ],
  },
};

const providers: ProviderMetadata[] = [
  {
    id: 'deepseek', display_name: 'DeepSeek', default_model: 'deepseek-v4-flash',
    configured: true, model_discovery: true,
    credential_required: true,
    catalog_version: 1,
    catalog_verified_at: '2026-07-29',
    default_model_capability: flashModel,
  },
  {
    id: 'openai', display_name: 'OpenAI', default_model: 'gpt-5.6-luna',
    configured: false, model_discovery: true,
    credential_required: true,
    catalog_version: 1,
    catalog_verified_at: '2026-07-29',
    default_model_capability: openAiModel,
  },
  {
    id: 'custom', display_name: 'OpenAI-compatible', default_model: 'local-model',
    configured: false, model_discovery: true, credential_required: false,
    catalog_version: 1,
    catalog_verified_at: '2026-07-29',
    default_model_capability: {
      id: 'local-model',
      display_name: 'local-model',
      lifecycle: 'unverified',
      callable: true,
      source: 'dynamic',
      thinking_control: null,
    },
  },
];

afterEach(cleanup);

describe('ProviderControls', () => {
  it('routes provider, model, refresh, and credential actions', () => {
    const onProviderChange = vi.fn();
    const onModelChange = vi.fn();
    const onRefreshModels = vi.fn();
    const onConfigureCredential = vi.fn();
    const { rerender } = render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[
          flashModel,
          {
            ...flashModel,
            id: 'deepseek-v4-pro',
            display_name: 'DeepSeek-V4-Pro',
          },
        ]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={onProviderChange}
        onModelChange={onModelChange}
        onThinkingChange={vi.fn()}
        onRefreshModels={onRefreshModels}
        onConfigureCredential={onConfigureCredential}
      />
    );

    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('button', { name: /^OpenAI\b(?!-compatible)/ }));
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek-V4-Pro' }));
    fireEvent.click(screen.getByRole('button', { name: '刷新模型列表' }));
    rerender(
      <ProviderControls
        providers={providers}
        activeProviderId="openai"
        activeModelId="gpt-5.6-luna"
        models={[openAiModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="medium"
        onProviderChange={onProviderChange}
        onModelChange={onModelChange}
        onThinkingChange={vi.fn()}
        onRefreshModels={onRefreshModels}
        onConfigureCredential={onConfigureCredential}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: '配置 OpenAI 密钥' }));

    expect(onProviderChange).toHaveBeenCalledWith('openai');
    expect(onModelChange).toHaveBeenCalledWith('deepseek-v4-pro');
    expect(onRefreshModels).toHaveBeenCalledTimes(1);
    expect(onConfigureCredential).toHaveBeenCalledTimes(1);
    expect(screen.getByText('填写密钥')).toBeInTheDocument();
  });

  it('locks model and thinking controls when disabled and omits duplicate provider select', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel]}
        disabled
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );

    expect(screen.queryByRole('button', { name: '模型供应商' })).toBeNull();
    expect(screen.getByRole('button', { name: '模型' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '推理强度' })).toBeDisabled();
  });

  it('allows local custom model discovery without forcing a credential', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="custom"
        activeModelId="local-model"
        models={[providers[2].default_model_capability!]}
        disabled={false}
        loadingModels={false}
        thinkingValue={null}
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );

    expect(screen.getByRole('button', { name: '刷新模型列表' })).toBeEnabled();
    expect(screen.queryByText('填写密钥')).not.toBeInTheDocument();
  });

  it('renders compact backend-owned thinking menu without provider-name heuristics', () => {
    const onThinkingChange = vi.fn();
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="openai"
        activeModelId="gpt-5.6-luna"
        models={[openAiModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="medium"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={onThinkingChange}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );

    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent(
      '推理强度 · MEDIUM',
    );
    fireEvent.click(screen.getByRole('button', { name: '推理强度' }));
    expect(screen.getByRole('listbox', { name: '推理强度' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('option', { name: 'MAX' }));
    expect(onThinkingChange).toHaveBeenCalledWith('max');
  });

  it('labels native DeepSeek effort and blocks unavailable or unverified models', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[
          flashModel,
          {
            ...flashModel,
            id: 'deepseek-v4-pro',
            display_name: 'DeepSeek-V4-Pro',
            lifecycle: 'unavailable',
            callable: false,
          },
          {
            ...flashModel,
            id: 'deepseek-next',
            display_name: 'deepseek-next',
            lifecycle: 'unverified',
            callable: false,
            source: 'dynamic',
            thinking_control: null,
          },
        ]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );

    expect(screen.getByRole('button', { name: '推理强度' })).toHaveTextContent(
      '推理强度 · HIGH',
    );
    // The note is a workstation tip on hover/focus and stays available to assistive tech as a description.
    expect(screen.getByRole('button', { name: '推理强度' })).toHaveAttribute('aria-description', '供应商原生模型控制。');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('option', {
      name: 'DeepSeek-V4-Pro（不可用）',
    })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', {
      name: 'deepseek-next（人格未评估）',
    })).toHaveAttribute('aria-disabled', 'true');
  });

  it('falls back to the backend default when a stored value is invalid', () => {
    expect(resolveThinkingValue(openAiModel.thinking_control, 'legacy-x', 'high')).toBe(
      'medium',
    );
    expect(resolveThinkingValue(openAiModel.thinking_control, 'max', 'high')).toBe(
      'max',
    );
    expect(resolveThinkingValue(flashModel.thinking_control, null, null)).toBe(
      'high',
    );
    expect(resolveThinkingValue(flashModel.thinking_control, 'low', null)).toBe(
      'low',
    );
    expect(resolveThinkingValue(flashModel.thinking_control, 'xhigh', 'high')).toBe(
      'high',
    );
    expect(resolveThinkingValue(flashModel.thinking_control, 'none', 'high')).toBe('disabled');
    expect(resolveThinkingValue(null, 'high', 'high')).toBeNull();
  });

  it('hides a cached control when its custom connection changes address', () => {
    const cachedModel: ModelCatalogEntry = {
      ...openAiModel,
      source: 'dynamic',
      thinking_base_url: 'https://api.openai.com/v1',
    };
    const profile: ProviderMetadata = {
      ...providers[2],
      id: 'custom:fixture',
      base_url: cachedModel.thinking_base_url,
      default_model: cachedModel.id,
      default_model_capability: cachedModel,
    };
    const controls = (provider: ProviderMetadata) => (
      <ProviderControls
        providers={[provider]}
        activeProviderId={provider.id}
        activeModelId={cachedModel.id}
        models={[cachedModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="medium"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );
    const { rerender } = render(controls(profile));
    expect(screen.getByRole('button', { name: '推理强度' })).toBeInTheDocument();
    rerender(controls({ ...profile, base_url: 'https://api.x.ai/v1' }));
    expect(screen.queryByRole('button', { name: '推理强度' })).not.toBeInTheDocument();
  });

  it('marks disabled custom providers as non-selectable unavailable options', () => {
    render(
      <ProviderControls
        providers={[
          ...providers,
          {
            id: 'custom:dead',
            display_name: 'Dead Link',
            default_model: 'gone',
            configured: false,
            model_discovery: false,
            credential_required: false,
            catalog_version: 1,
            catalog_verified_at: '2026-07-29',
            source: 'user_config',
            enabled: false,
            default_model_capability: {
              id: 'gone',
              display_name: 'gone',
              lifecycle: 'unavailable',
              callable: false,
              source: 'dynamic',
              thinking_control: null,
            },
          },
        ]}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    // Disabled other providers are excluded from「其他连接」so they cannot be switched to.
    expect(screen.queryByRole('button', { name: /Dead Link/ })).toBeNull();
  });

  it('does not insert 刷新中 text while loadingModels is true and keeps thinking enabled during lockProvider', () => {
    const onThinkingChange = vi.fn();
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel]}
        disabled={false}
        lockProvider
        loadingModels
        discoveryStatus="loading"
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={onThinkingChange}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );

    expect(screen.queryByText('刷新中')).toBeNull();
    expect(screen.getByRole('button', { name: '刷新模型列表' })).toHaveClass('is-loading');
    const thinkingBtn = screen.getByRole('button', { name: '推理强度' });
    expect(thinkingBtn).toBeEnabled();
    fireEvent.click(thinkingBtn);
    fireEvent.click(screen.getByRole('option', { name: 'LOW' }));
    expect(onThinkingChange).toHaveBeenCalledWith('low');

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getAllByText('回复中暂不可切换').length).toBeGreaterThan(0);
  });

  it('fails closed when the active model is absent from the backend catalog', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="missing-pinned-model"
        models={[flashModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue={null}
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('option', {
      name: 'missing-pinned-model（不可用）',
    })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByText('当前模型未声明思考控制')).toBeInTheDocument();
  });

  it('shows official names in the searchable model picker while selecting by request ID', () => {
    const onModelChange = vi.fn();
    const currentFlash: ModelCatalogEntry = {
      id: 'deepseek-flash',
      request_id: 'deepseek-flash',
      display_name: 'DeepSeek-V4.1-Flash',
      display_source: 'manifest',
      lifecycle: 'stable',
      callable: true,
      source: 'manifest',
      disclosed_version: 'DeepSeek-V4.1-Flash-1017',
      preferred: true,
      thinking_control: flashModel.thinking_control,
    };
    const alias: ModelCatalogEntry = {
      id: 'deepseek-v4-flash',
      request_id: 'deepseek-v4-flash',
      display_name: 'deepseek-v4-flash',
      lifecycle: 'deprecated',
      callable: true,
      source: 'manifest',
      compatibility_of: 'deepseek-flash',
      compatibility_scope: 'official_direct',
      disclosed_version: 'DeepSeek-V4.1-Flash-1017',
      thinking_control: flashModel.thinking_control,
    };
    const unverified: ModelCatalogEntry = {
      id: 'deepseek-next',
      request_id: 'deepseek-next',
      display_name: 'deepseek-next',
      display_source: 'request_id',
      lifecycle: 'unverified',
      callable: false,
      source: 'dynamic',
      thinking_control: null,
    };
    render(
      <ProviderControls
        providers={[
          {
            ...providers[0],
            default_model: 'deepseek-flash',
            default_model_capability: currentFlash,
            preferred_model_id: 'deepseek-flash',
          },
          { ...providers[1], configured: true },
        ]}
        activeProviderId="deepseek"
        activeModelId="deepseek-flash"
        models={[currentFlash, alias, unverified]}
        searchable
        disabled={false}
        loadingModels={false}
        discoveryStatus="live"
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={onModelChange}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );

    expect(screen.getByText('已刷新')).toBeInTheDocument();
    const trigger = screen.getByRole('button', { name: '模型' });
    expect(trigger).toHaveTextContent(/^DeepSeek-V4\.1-Flash▾$/);
    expect(trigger).toHaveAttribute('aria-description', expect.stringContaining('请求 ID：deepseek-flash'));
    fireEvent.click(trigger);
    expect(screen.getByRole('option', { name: 'DeepSeek-V4.1-Flash' })).toBeEnabled();
    expect(screen.getByRole('button', { name: /^OpenAI/ })).toHaveTextContent('GPT-5.6 Luna');
    const compatible = screen.getByRole('option', { name: 'deepseek-v4-flash（兼容 ID）' });
    expect(compatible).toBeEnabled();
    expect(screen.getByRole('option', { name: 'deepseek-next（人格未评估）' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    expect(compatible).toHaveAttribute(
      'aria-description',
      expect.stringContaining('请求 ID：deepseek-v4-flash'),
    );
    fireEvent.click(compatible);
    expect(onModelChange).toHaveBeenCalledWith('deepseek-v4-flash');
  });

  it('keeps a saved alias visible when discovery fails', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel]}
        disabled={false}
        loadingModels={false}
        discoveryStatus="failed"
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );

    expect(screen.getByText('刷新失败')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek V4 Flash');
  });

  it('labels compatibility aliases without rewriting their request id', () => {
    expect(modelOptionLabel({
      ...flashModel,
      display_name: 'deepseek-v4-flash',
      lifecycle: 'deprecated',
      compatibility_of: 'deepseek-flash',
    })).toBe('deepseek-v4-flash（兼容 ID）');
  });
});
