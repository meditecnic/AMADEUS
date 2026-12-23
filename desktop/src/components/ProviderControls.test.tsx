import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { chooseConnection } from '../test/modelDeck';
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
  it('keeps a missing connection id out of the model menu', () => {
    render(<ProviderControls
      providers={providers} activeProviderId="custom:missing" activeModelId={flashModel.id} models={[flashModel]}
      disabled={false} loadingModels={false} thinkingValue={null} onProviderChange={vi.fn()} onModelChange={vi.fn()}
      onThinkingChange={vi.fn()} onRefreshModels={vi.fn()} onConfigureCredential={vi.fn()}
    />);
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('custom:missing');
    expect(screen.queryByRole('button', { name: 'custom:missing' })).toBeNull();
  });

  it('renders MiniMax M3 as a switch and M4 as a five-level menu', () => {
    const base = flashModel.thinking_control!;
    const m3: ModelCatalogEntry = {
      ...flashModel, id: 'MiniMax-M3', display_name: 'MiniMax M3',
      thinking_control: { ...base, default: 'enabled', options: [
        { value: 'disabled', label: 'OFF' }, { value: 'enabled', label: 'ON' },
      ] },
    };
    const m4: ModelCatalogEntry = {
      ...m3, id: 'MiniMax-M4', display_name: 'MiniMax M4',
      thinking_control: { ...base, default: 'max', options:
        ['low', 'medium', 'high', 'xhigh', 'max'].map(value => ({ value, label: value.toUpperCase() })),
      },
    };
    const onThinkingChange = vi.fn();
    const props = {
      providers, activeProviderId: 'custom', models: [m3, m4], disabled: false, loadingModels: false,
      thinkingValue: null, onProviderChange: vi.fn(), onModelChange: vi.fn(),
      onThinkingChange, onRefreshModels: vi.fn(), onConfigureCredential: vi.fn(),
    };
    const { rerender } = render(<ProviderControls {...props} activeModelId={m3.id} />);
    const toggle = screen.getByRole('switch', { name: '思考' });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('思考：on');
    fireEvent.click(toggle);
    expect(onThinkingChange).toHaveBeenCalledWith('disabled');

    rerender(<ProviderControls {...props} activeModelId={m4.id} />);
    expect(screen.queryByRole('switch', { name: '思考' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    for (const name of ['low', 'medium', 'high', 'xhigh', 'max']) {
      expect(screen.getByRole('option', { name })).toBeInTheDocument();
    }
    expect(screen.queryByRole('option', { name: 'off' })).toBeNull();

    fireEvent.keyDown(screen.getByRole('listbox', { name: '思考' }), { key: 'Escape' });
    rerender(<ProviderControls {...props} models={[flashModel]} activeModelId={flashModel.id} thinkingValue="disabled" />);
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：off');
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    expect(screen.getByRole('listbox', { name: '思考' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '恢复上次档位' })).toBeNull();
  });

  it('opens the level slip from the word beside the name and closes it from the word, Esc, or focus moving on', () => {
    render(
      <div>
        <ProviderControls
          providers={providers} activeProviderId="deepseek" activeModelId="deepseek-v4-flash" models={[flashModel]}
          disabled={false} loadingModels={false} thinkingValue="high" onProviderChange={vi.fn()} onModelChange={vi.fn()}
          onThinkingChange={vi.fn()} onRefreshModels={vi.fn()} onConfigureCredential={vi.fn()}
        />
        <button type="button">elsewhere</button>
      </div>,
    );
    const word = screen.getByRole('button', { name: '思考' });
    fireEvent.click(word);
    expect(screen.getByRole('listbox', { name: '思考' })).toBeInTheDocument();
    fireEvent.click(word);
    expect(word).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(word);
    fireEvent.keyDown(screen.getByRole('listbox', { name: '思考' }), { key: 'Escape' });
    expect(word).toHaveAttribute('aria-expanded', 'false');
    expect(word).toHaveFocus();

    fireEvent.click(word);
    fireEvent.blur(screen.getByRole('listbox', { name: '思考' }), { relatedTarget: screen.getByRole('button', { name: 'elsewhere' }) });
    expect(word).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows no level for a model whose control is not native: no prompt-guided stand-in', () => {
    const guided: ModelCatalogEntry = {
      ...openAiModel, id: 'guided', display_name: 'Guided',
      thinking_control: { ...openAiModel.thinking_control!, native: false },
    };
    render(
      <ProviderControls
        providers={[{ ...providers[1], configured: true, default_model: guided.id, default_model_capability: guided }]}
        activeProviderId="openai" activeModelId={guided.id} models={[guided]} disabled={false} loadingModels={false}
        thinkingValue="high" onProviderChange={vi.fn()} onModelChange={vi.fn()} onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()} onConfigureCredential={vi.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: '思考' })).toBeNull();
    expect(screen.queryByRole('switch', { name: '思考' })).toBeNull();
  });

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
    // A ready connection is its own group; one without a key goes under「其他连接」and leads to its key.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    chooseConnection('OpenAI-compatible', 'local-model');
    // One without its key keeps a quiet tile on the rail; looked at, it offers the way to its key.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name: 'OpenAI' }));
    fireEvent.click(screen.getByRole('button', { name: '填写密钥' }));
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(screen.getByRole('option', { name: 'DeepSeek-V4-Pro' }));
    // The catalog refresh lives at the end of the panel's search row, not on the composer row.
    expect(screen.queryByRole('button', { name: '刷新模型列表' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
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

    expect(onProviderChange).toHaveBeenCalledTimes(1);
    expect(onProviderChange).toHaveBeenCalledWith('custom');
    expect(onConfigureCredential).toHaveBeenCalledWith('openai');
    expect(onModelChange).toHaveBeenCalledWith('deepseek-v4-pro');
    expect(onRefreshModels).toHaveBeenCalledTimes(1);
  });

  it('says only a missing key or a failed test beside the model, and only when told to', () => {
    const onClick = vi.fn();
    const props = {
      providers, activeProviderId: 'deepseek', activeModelId: 'deepseek-v4-flash', models: [flashModel], disabled: false,
      loadingModels: false, thinkingValue: 'high', onProviderChange: vi.fn(), onModelChange: vi.fn(), onThinkingChange: vi.fn(),
      onRefreshModels: vi.fn(), onConfigureCredential: vi.fn(),
    };
    const { rerender } = render(<ProviderControls {...props} />);
    // Healthy: no probe, no 尚未测试 / 测试已通过, no refresh glyph on the row.
    expect(screen.queryByText(/尚未测试|测试已通过|填写密钥|连接异常/)).toBeNull();
    expect(document.querySelector('.ws2-model-alert')).toBeNull();
    rerender(<ProviderControls {...props} alert={{ label: '连接异常', description: '刚才的连接测试没通过。', onClick }} />);
    const alert = screen.getByRole('button', { name: '连接异常（DeepSeek）' });
    expect(alert).toHaveTextContent('连接异常');
    expect(alert.closest('.ws2-model-slot')).not.toBeNull();
    fireEvent.click(alert);
    expect(onClick).toHaveBeenCalledTimes(1);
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
    expect(screen.getByRole('button', { name: '思考' })).toBeDisabled();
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

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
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

    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：medium');
    fireEvent.click(screen.getByRole('button', { name: '思考' }));
    expect(screen.getByRole('listbox', { name: '思考' })).toBeInTheDocument();
    expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual(['off', 'low', 'medium', 'high', 'xhigh', 'max']);
    fireEvent.click(screen.getByRole('option', { name: 'max' }));
    expect(onThinkingChange).toHaveBeenCalledWith('max');
  });

  it('keeps the thinking level out of the model deck: it is set from its own key beside the name (U 12-21)', () => {
    const onThinkingChange = vi.fn();
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={onThinkingChange}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();
    expect(screen.queryByRole('listbox', { name: '思考' })).toBeNull();
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');
    expect(onThinkingChange).not.toHaveBeenCalled();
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

    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：high');
    // The note is a workstation tip on hover/focus and stays available to assistive tech as a description.
    expect(screen.getByRole('button', { name: '思考' })).toHaveAttribute('aria-description', '回答前想多久：档位越高越仔细，也越慢。');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    // The menu lists what can be called now; catalog bookkeeping never reaches it.
    const listed = within(screen.getByRole('listbox', { name: '模型' }));
    expect(listed.getAllByRole('option')).toHaveLength(1);
    expect(listed.getByRole('option', { name: 'DeepSeek V4 Flash' })).toBeInTheDocument();
    expect(screen.queryByText(/人格未评估|兼容 ID|不可用/)).toBeNull();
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
    expect(screen.getByRole('button', { name: '思考' })).toBeInTheDocument();
    rerender(controls({ ...profile, base_url: 'https://api.x.ai/v1' }));
    expect(screen.queryByRole('button', { name: '思考' })).not.toBeInTheDocument();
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
    const thinkingBtn = screen.getByRole('button', { name: '思考' });
    expect(thinkingBtn).toBeEnabled();
    fireEvent.click(thinkingBtn);
    fireEvent.click(screen.getByRole('option', { name: 'low' }));
    expect(onThinkingChange).toHaveBeenCalledWith('low');

    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('button', { name: '刷新模型列表' })).toHaveClass('is-loading');
    // Mid-reply another connection can be looked at, not chosen.
    fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name: 'OpenAI-compatible' }));
    expect(screen.getByText('回复中暂不可切换')).toBeInTheDocument();
    expect(within(screen.getByRole('listbox', { name: '模型' })).getAllByRole('option')[0]).toHaveAttribute('aria-disabled', 'true');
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
    // No thinking control and no placeholder reserving its width.
    expect(screen.queryByRole('button', { name: '思考' })).toBeNull();
    expect(document.querySelector('.reasoning-unavailable, .reasoning-compact')).toBeNull();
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
            catalog: [{ ...unverified, id: 'deepseek-old', display_name: 'deepseek-old', callable: true }],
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

    // A healthy refresh says nothing.
    expect(screen.queryByText('已刷新')).toBeNull();
    const trigger = screen.getByRole('button', { name: '模型' });
    expect(trigger.querySelector('.ws2-pmark')).toHaveAttribute('aria-hidden', 'true');
    expect(trigger.querySelector('.name')).toHaveTextContent(/^DeepSeek-V4\.1-Flash$/);
    expect(trigger.querySelector('.name')?.nextElementSibling).toBeNull();
    // The request ID is a tip on the key, never part of its name.
    expect(trigger).toHaveAttribute('aria-description', 'DeepSeek-V4.1-Flash\ndeepseek-flash');
    fireEvent.click(trigger);
    expect(screen.getByRole('option', { name: 'DeepSeek-V4.1-Flash' })).toBeEnabled();
    // A compatibility alias is listed by its name, without「（兼容 ID）」; an unevaluated model is not listed at all.
    const compatible = screen.getByRole('option', { name: 'deepseek-v4-flash（即将停用）' });
    expect(compatible).toBeEnabled();
    expect(screen.queryByRole('option', { name: /deepseek-next/ })).toBeNull();
    expect(screen.queryByRole('option', { name: 'deepseek-old' })).toBeNull();
    expect(screen.queryByText(/兼容 ID|人格未评估|GET \/models|请求 ID/)).toBeNull();
    fireEvent.click(compatible);
    expect(onModelChange).toHaveBeenCalledWith('deepseek-v4-flash');
    // Another connection is looked at on the rail, with the model it answers with.
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    fireEvent.click(within(screen.getByRole('group', { name: '连接' })).getByRole('button', { name: 'OpenAI' }));
    expect(within(screen.getByRole('listbox', { name: '模型' })).getByRole('option', { name: 'GPT-5.6 Luna' })).toBeInTheDocument();
  });

  it('says the request ID beside a row only when it differs from the name', () => {
    render(
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[flashModel, { ...flashModel, id: 'deepseek-v4-pro', request_id: 'deepseek-v4-pro', display_name: 'deepseek-v4-pro' }]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );
    expect(screen.getByRole('button', { name: '模型' })).toHaveAttribute('aria-description', 'DeepSeek V4 Flash\ndeepseek-v4-flash');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    const named = screen.getByRole('option', { name: 'DeepSeek V4 Flash' });
    expect(named).toHaveAttribute('aria-description', 'deepseek-v4-flash');
    expect(screen.getByRole('option', { name: 'deepseek-v4-pro' })).not.toHaveAttribute('aria-description');
  });

  it('reads out what each model can do, and looking things up only once a search service is set up', () => {
    const deck = (searchReady: boolean) => (
      <ProviderControls
        providers={providers}
        activeProviderId="deepseek"
        activeModelId="deepseek-v4-flash"
        models={[
          { ...flashModel, takes_images: true, takes_tools: true },
          { ...flashModel, id: 'words', request_id: 'words', display_name: 'words', takes_images: false, takes_tools: false, thinking_control: null },
        ]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
        searchReady={searchReady}
      />
    );
    const { rerender } = render(deck(false));
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    const flash = screen.getByRole('option', { name: 'DeepSeek V4 Flash' });
    expect(flash).toHaveAccessibleDescription(/能看图、思考/);
    expect(screen.getByRole('option', { name: 'words' })).toHaveAccessibleDescription('只读文字');
    rerender(deck(true));
    expect(flash).toHaveAccessibleDescription(/能看图、联网、思考/);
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

    // The failure is said inside the panel, by the refresh it concerns; the composer row stays quiet.
    expect(screen.queryByText(/刷新失败/)).toBeNull();
    expect(screen.getByRole('button', { name: '模型' })).toHaveTextContent('DeepSeek V4 Flash');
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByText('模型列表刷新失败')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '刷新模型列表' })).toHaveClass('is-failed');
  });

  it('labels compatibility aliases by their name and lifecycle only', () => {
    expect(modelOptionLabel({
      ...flashModel,
      display_name: 'deepseek-v4-flash',
      lifecycle: 'deprecated',
      compatibility_of: 'deepseek-flash',
    })).toBe('deepseek-v4-flash（即将停用）');
    expect(modelOptionLabel({ ...flashModel, display_name: 'deepseek-next', lifecycle: 'unverified' })).toBe('deepseek-next');
  });

  it('renders a plain model without a thinking placeholder, and puts the level of a thinking model right after its name', () => {
    const plainModel: ModelCatalogEntry = {
      ...openAiModel,
      id: 'plain-model',
      display_name: 'Plain Model',
      thinking_control: null,
    };
    const { container, rerender } = render(
      <ProviderControls
        providers={[{ ...providers[1], configured: true, default_model: plainModel.id, default_model_capability: plainModel }]}
        activeProviderId="openai"
        activeModelId={plainModel.id}
        models={[openAiModel, plainModel]}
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
    expect(screen.queryByRole('button', { name: '思考' })).toBeNull();
    expect(container.querySelector('.reasoning-unavailable, .reasoning-compact')).toBeNull();
    expect(screen.getByRole('button', { name: '模型' }).querySelector('.name')).toHaveTextContent(/^Plain Model$/);

    rerender(
      <ProviderControls
        providers={[{ ...providers[1], configured: true, default_model: openAiModel.id, default_model_capability: openAiModel }]}
        activeProviderId="openai"
        activeModelId={openAiModel.id}
        models={[openAiModel, plainModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="high"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );
    const level = screen.getByRole('button', { name: '思考' });
    expect(level).toHaveTextContent('思考：high');
    expect(screen.getByRole('button', { name: '模型' }).compareDocumentPosition(level) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    rerender(
      <ProviderControls
        providers={[{ ...providers[1], configured: true, default_model: openAiModel.id, default_model_capability: openAiModel }]}
        activeProviderId="openai"
        activeModelId={openAiModel.id}
        models={[openAiModel, plainModel]}
        disabled={false}
        loadingModels={false}
        thinkingValue="xhigh"
        onProviderChange={vi.fn()}
        onModelChange={vi.fn()}
        onThinkingChange={vi.fn()}
        onRefreshModels={vi.fn()}
        onConfigureCredential={vi.fn()}
      />,
    );
    expect(screen.getByRole('button', { name: '思考' })).toHaveTextContent('思考：xhigh');
  });
});
