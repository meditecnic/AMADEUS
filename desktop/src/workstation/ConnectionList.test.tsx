import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ProviderMetadata } from '../components/ProviderControls';
import { ConnectionsPanel, normalizeCustomBaseUrl, type ConnectionsPanelProps } from './ConnectionsPanel';
import { SystemMenu } from './SystemMenu';

const row = (id: string, display_name: string, extra: Partial<ProviderMetadata> = {}) =>
  ({ id, display_name, default_model: 'm', configured: true, credential_required: true, ...extra }) as ProviderMetadata;

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

function makePanelProps(overrides: Partial<ConnectionsPanelProps> = {}): ConnectionsPanelProps {
  return {
    providers: [],
    activeProviderId: '',
    activeModelId: '',
    locked: false,
    checkFor: () => undefined,
    onCheck: vi.fn(async () => null),
    onUse: vi.fn(),
    onAdmit: vi.fn(async () => undefined),
    onReload: vi.fn(async () => undefined),
    onConfigChanged: vi.fn(),
    search: {
      active: 'tavily',
      providers: { tavily: { id: 'tavily', label: 'Tavily', configured: false } },
      onSelect: vi.fn(async () => undefined),
      onSaveKey: vi.fn(async () => undefined),
      onClear: vi.fn(async () => undefined),
    },
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('normalizeCustomBaseUrl', () => {
  it('strips /chat/completions suffixes case-insensitively and trailing slashes while preserving /v1', () => {
    expect(normalizeCustomBaseUrl('  https://gateway.local/v1/chat/completions  ')).toBe('https://gateway.local/v1');
    expect(normalizeCustomBaseUrl('https://gateway.local/v1/CHAT/Completions///')).toBe('https://gateway.local/v1');
    expect(normalizeCustomBaseUrl('https://gateway.local/chat/completions/chat/completions/')).toBe('https://gateway.local');
    expect(normalizeCustomBaseUrl('http://127.0.0.1:8080/v1///')).toBe('http://127.0.0.1:8080/v1');
    expect(normalizeCustomBaseUrl('   /chat/completions/  ')).toBe('');
  });
});

describe('ConnectionsPanel custom service onboarding', () => {
  it('only refreshes public model information on click and keeps the old list on failure', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(json(200, { catalog_verified_at: '2026-12-09T06:00:00Z' }))
      .mockResolvedValueOnce(json(502, { detail: { code: 'model_catalog_refresh_failed' } }));
    vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => (
      String(input).endsWith('/api/voice/input') ? Promise.resolve(json(404, {})) : fetcher(input, init)));
    const onReload = vi.fn(async () => undefined);
    render(<ConnectionsPanel {...makePanelProps({ onReload })} />);
    expect(fetcher).not.toHaveBeenCalled();
    const refresh = screen.getByRole('button', { name: '刷新型号信息' });
    fireEvent.click(refresh);
    expect(refresh).toBeDisabled();
    expect(await screen.findByText(/型号信息已刷新/)).toBeInTheDocument();
    expect(onReload).toHaveBeenCalledWith(true);
    expect(fetcher.mock.calls[0][0]).toMatch(/\/api\/providers\/model-catalog\/refresh$/);
    expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST' });
    fireEvent.click(refresh);
    expect(await screen.findByText(/刷新失败，继续使用上次型号信息。/)).toBeInTheDocument();
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it('connects to Meta with its own mark and suggests Muse Ember 1.1', async () => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => json(200, {
      provider_id: 'custom:meta',
      models: ['muse-ember-1.0', 'muse-ember-1.1', 'muse-spark-1.3-contributor'],
      models_listed: true,
      model_id: null,
      check: { ok: false, code: 'model_selection_required' },
    }));
    vi.stubGlobal('fetch', fetcher);
    render(<ConnectionsPanel {...makePanelProps()} />);

    fireEvent.click(screen.getByRole('button', { name: /全部服务商/ }));
    const catalog = screen.getByRole('dialog', { name: '全部服务商' });
    fireEvent.change(within(catalog).getByRole('searchbox', { name: '搜索服务商' }), { target: { value: 'Meta' } });
    const overseas = within(catalog).getByRole('region', { name: '海外服务商' });
    const choice = within(overseas).getByRole('button', { name: /^Meta/ });
    expect(choice.querySelector('svg title')).toHaveTextContent('Meta');
    expect(choice).not.toHaveTextContent('未评估');
    fireEvent.click(choice);

    const dialog = screen.getByRole('dialog', { name: '接入 Meta' });
    const next = within(dialog).getByRole('button', { name: '下一步' });
    expect(next).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText(/^API 密钥/), { target: { value: 'fake-key' } });
    fireEvent.click(next);

    expect(await within(dialog).findByRole('button', { name: '模型' })).toHaveTextContent('muse-ember-1.1');
    const sent = fetcher.mock.calls.filter(([, init]) => init?.method === 'POST');
    expect(sent[0][0]).toBe('/api/providers/connect');
    expect(JSON.parse(String(sent[0][1]?.body))).toEqual({
      base_url: 'https://api.meta.ai/v1', display_name: 'Meta', catalog_id: 'meta', api_key: 'fake-key',
    });
  });

  it('says before connecting what a service does with the talk, and leaves the choice to the person', () => {
    render(<ConnectionsPanel {...makePanelProps()} />);
    fireEvent.click(screen.getByRole('button', { name: /全部服务商/ }));
    fireEvent.click(within(screen.getByRole('dialog', { name: '全部服务商' })).getByRole('button', { name: /^Command Code/ }));
    const dialog = screen.getByRole('dialog', { name: '接入 Command Code' });
    expect(within(dialog).getByText(/最多在它那里保留 30 天/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '隐私政策 ↗' })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText(/^API 密钥/), { target: { value: 'k' } });
    expect(within(dialog).getByRole('button', { name: '下一步' })).toBeEnabled();
  });

  it('leaves a plan untagged in the list and says before the key is given what its terms are for', () => {
    render(<ConnectionsPanel {...makePanelProps()} />);
    fireEvent.click(screen.getByRole('button', { name: /全部服务商/ }));
    const list = within(screen.getByRole('dialog', { name: '全部服务商' }));
    expect(list.queryByText(/^(可在这里用|面向编程)$/)).toBeNull();
    expect(list.getByText('暂时接不了')).toBeInTheDocument();
    fireEvent.click(list.getByRole('button', { name: /^OpenCode Go/ }));
    const dialog = within(screen.getByRole('dialog', { name: '接入 OpenCode Go' }));
    expect(dialog.getByText(/会监测不像编程工具发出的流量/)).toBeInTheDocument();
    expect(dialog.getByLabelText(/^API 密钥/)).toHaveValue('');
  });

  it('uses the checked model when a built-in key cannot access the default', async () => {
    const onUse = vi.fn();
    const onCheck = vi.fn(async () => ({ status: 'ok' as const, at: 1 }));
    vi.stubGlobal('fetch', vi.fn(async () => json(200, {
      provider_id: 'deepseek', models: ['deepseek-next'], models_listed: true,
      model_id: null, check: { ok: false, code: 'model_selection_required' },
    })));
    render(<ConnectionsPanel {...makePanelProps({ onUse, onCheck })} />);
    fireEvent.click(screen.getByRole('button', { name: /深度求索/ }));
    const dialog = screen.getByRole('dialog', { name: '接入 DeepSeek' });
    fireEvent.change(within(dialog).getByLabelText(/^API 密钥/), { target: { value: 'fake-key' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '下一步' }));

    fireEvent.click(await within(dialog).findByRole('button', { name: '试一下并接入' }));
    expect(onCheck).toHaveBeenCalledWith('deepseek', 'deepseek-next');
    fireEvent.click(await within(dialog).findByRole('button', { name: '现在就用它' }));
    expect(onUse).toHaveBeenCalledWith('deepseek', 'deepseek-next');
  });

  it.each(['ok', 'rate_limited', 'discovery_timeout'])('keeps the named connection after %s', async (code) => {
    const removed: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') removed.push(String(input));
      return json(200, {
        provider_id: 'custom:green', models: ['chat'], models_listed: true, model_id: 'chat',
        check: { ok: false, code: 'model_selection_required' }, configuration_version: 'v1',
      });
    }));
    const props = makePanelProps({
      onCheck: async () => code === 'ok' ? { status: 'ok', at: 1 } : { status: 'failed', code, at: 1 },
    });
    render(<ConnectionsPanel {...props} />);
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const sheet = within(screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' }));
    fireEvent.change(sheet.getByLabelText('名称'), { target: { value: '备用接入' } });
    fireEvent.change(sheet.getByLabelText(/^服务地址/), { target: { value: 'https://relay.example/v1' } });
    fireEvent.click(sheet.getByRole('button', { name: '下一步' }));
    fireEvent.click(await sheet.findByRole('button', { name: '试一下并接入' }));
    if (code === 'ok') {
      expect(await sheet.findByText(/备用接入 出现在对话的模型菜单里了/)).toBeVisible();
    } else {
      expect(await sheet.findByText(/还没测通/)).toBeVisible();
      expect(sheet.queryByRole('button', { name: '现在就用它' })).toBeNull();
      expect(props.onAdmit).not.toHaveBeenCalled();
    }
    fireEvent.click(sheet.getByRole('button', { name: '完成' }));
    expect(removed).toEqual([]);
    expect(props.onReload).toHaveBeenCalled();
  });

  it('allows keyless custom OpenAI-compatible services and strips /chat/completions on blur and submit', async () => {
    const connectBodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        connectBodies.push(JSON.parse(String(init.body)));
        return json(200, {
          provider_id: 'custom:gw',
          models: ['local-qwen'],
          model_id: 'local-qwen',
          check: { ok: false, code: 'model_selection_required' },
          configuration_version: 'v1',
        });
      }
      return json(404, {});
    }));

    render(<ConnectionsPanel {...makePanelProps()} />);
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));

    const dialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    expect(within(dialog).getByText('无密钥的自建或本地网关服务可留空。')).toBeInTheDocument();

    const nextBtn = within(dialog).getByRole('button', { name: '下一步' });
    expect(nextBtn).toBeDisabled();

    const urlInput = within(dialog).getByLabelText(/^服务地址/) as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: 'https://gateway.local/v1/chat/completions/' } });
    fireEvent.blur(urlInput);
    expect(urlInput.value).toBe('https://gateway.local/v1');
    expect(nextBtn).toBeEnabled();

    fireEvent.click(nextBtn);
    await waitFor(() => expect(connectBodies).toHaveLength(1));
    expect(connectBodies[0]).toEqual({ base_url: 'https://gateway.local/v1', display_name: 'gateway.local' });
    expect('api_key' in connectBodies[0]).toBe(false);
    expect(await within(dialog).findByText('未填密钥（无密钥服务）')).toBeInTheDocument();
  });

  it('normalizes /chat/completions on direct submit without prior blur and on inline base_url edits', async () => {
    const connectBodies: Array<Record<string, unknown>> = [];
    const patchBodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        connectBodies.push(JSON.parse(String(init.body)));
        return json(200, {
          provider_id: 'custom:gw',
          models: ['local-model'],
          model_id: 'local-model',
          check: { ok: false, code: 'model_selection_required' },
          configuration_version: 'v1',
        });
      }
      if (url === '/api/providers/custom-profiles/custom%3Agw' && init?.method === 'PATCH') {
        patchBodies.push(JSON.parse(String(init.body)));
        return json(200, { provider_id: 'custom:gw', configuration_version: 'v2' });
      }
      return json(200, { models: ['local-model'], catalog: [] });
    }));

    const existingCustom = row('custom:gw', 'Local Gateway', {
      source: 'user_config',
      base_url: 'https://old.local/v1',
      credential_required: false,
      configured: false,
    });
    render(<ConnectionsPanel {...makePanelProps({ providers: [existingCustom], activeProviderId: 'custom:gw', activeModelId: 'local-model' })} />);

    // Open existing custom row and edit its base URL with /chat/completions suffix.
    fireEvent.click(screen.getByRole('button', { name: /Local Gateway/ }));
    fireEvent.click(screen.getByRole('button', { name: '修改' }));
    const inlineUrl = screen.getByLabelText('服务地址') as HTMLInputElement;
    fireEvent.change(inlineUrl, { target: { value: 'https://edited.local/v1/chat/completions///' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(patchBodies).toHaveLength(1));
    expect(patchBodies[0]).toEqual({ base_url: 'https://edited.local/v1' });

    // Open Add custom dialog and submit directly without blurring URL field first.
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const dialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    const urlInput = within(dialog).getByLabelText(/^服务地址/) as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: 'https://direct.local/v1/CHAT/COMPLETIONS' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '下一步' }));

    await waitFor(() => expect(connectBodies).toHaveLength(1));
    expect(connectBodies[0]).toEqual({ base_url: 'https://direct.local/v1', display_name: 'direct.local' });
  });

  it('keeps API key required for named cloud catalog providers such as DeepSeek and SiliconFlow', () => {
    render(<ConnectionsPanel {...makePanelProps()} />);

    fireEvent.click(screen.getByRole('button', { name: /深度求索/ }));
    const deepseekDialog = screen.getByRole('dialog', { name: '接入 DeepSeek' });
    expect(within(deepseekDialog).queryByText('无密钥的自建或本地网关服务可留空。')).not.toBeInTheDocument();
    expect(within(deepseekDialog).getByRole('button', { name: '下一步' })).toBeDisabled();
    fireEvent.change(within(deepseekDialog).getByLabelText(/^API 密钥/), { target: { value: 'sk-test-123' } });
    expect(within(deepseekDialog).getByRole('button', { name: '下一步' })).toBeEnabled();
    fireEvent.click(within(deepseekDialog).getByRole('button', { name: '取消' }));

    fireEvent.click(screen.getByRole('button', { name: /硅基流动/ }));
    const sfDialog = screen.getByRole('dialog', { name: '接入 硅基流动' });
    expect(within(sfDialog).queryByText('无密钥的自建或本地网关服务可留空。')).not.toBeInTheDocument();
    expect(within(sfDialog).getByRole('button', { name: '下一步' })).toBeDisabled();
    fireEvent.change(within(sfDialog).getByLabelText(/^API 密钥/), { target: { value: 'sk-sf-456' } });
    expect(within(sfDialog).getByRole('button', { name: '下一步' })).toBeEnabled();
  });

  it('B03: uses SalieriSelect instead of native <select> in KeySheet pick step and lets Escape close dropdown before sheet', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        return json(200, {
          provider_id: 'custom:gw',
          models: ['model-alpha', 'model-beta'],
          model_id: 'model-alpha',
          check: { ok: false, code: 'model_selection_required' },
          configuration_version: 'v1',
        });
      }
      return json(404, {});
    }));

    const { container } = render(<div className="ws2"><ConnectionsPanel {...makePanelProps()} /></div>);
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));

    const dialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    fireEvent.change(within(dialog).getByLabelText(/^服务地址/), { target: { value: 'https://gateway.local/v1' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '下一步' }));

    const modelTrigger = await within(dialog).findByRole('button', { name: '模型' });
    expect(dialog.querySelector('select')).toBeNull();
    expect(modelTrigger).toHaveTextContent('model-alpha');

    // Open SalieriSelect dropdown; Escape closes dropdown first without closing KeySheet.
    fireEvent.click(modelTrigger);
    const listbox = screen.getByRole('listbox', { name: '模型' });
    expect(listbox).toBeInTheDocument();
    fireEvent.keyDown(listbox, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' })).toBeInTheDocument();

    // Reopen and pick second model.
    fireEvent.click(modelTrigger);
    fireEvent.click(screen.getByRole('option', { name: 'model-beta' }));
    expect(modelTrigger).toHaveTextContent('model-beta');
    expect(container.querySelector('.salieri-select-menu.am-popover.leaving')).not.toBeNull();
  });

  it('T31: plays exit presence when cancelling remove-connection ConfirmDialog', () => {
    const existingCustom = row('custom:gw', 'Local Gateway', {
      source: 'user_config',
      base_url: 'https://old.local/v1',
      credential_required: false,
      configured: false,
    });
    const { container } = render(
      <div className="ws2">
        <ConnectionsPanel {...makePanelProps({ providers: [existingCustom], activeProviderId: 'deepseek' })} />
      </div>,
    );

    fireEvent.click(screen.getByRole('button', { name: /Local Gateway/ }));
    fireEvent.click(screen.getByRole('button', { name: '移除这个接入' }));
    const alertDialog = screen.getByRole('alertdialog', { name: '移除「Local Gateway」？' });
    fireEvent.click(within(alertDialog).getByRole('button', { name: '取消' }));

    expect(screen.queryByRole('alertdialog')).toBeNull();
    const scrim = container.querySelector('.ws2-dialog-scrim.leaving');
    expect(scrim).not.toBeNull();
    expect(scrim).toHaveAttribute('data-presence', 'leaving');
    expect(scrim).toHaveAttribute('inert');

    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        scrim!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'ws2-dialog-out' }));
      }
    });
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
  });

  it('P2: Escape closes open KeySheet SalieriSelect even when focus moved elsewhere, without closing SystemMenu or KeySheet', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/providers/connect' && init?.method === 'POST') {
        return json(200, {
          provider_id: 'custom:gw',
          models: ['model-alpha', 'model-beta'],
          model_id: 'model-alpha',
          check: { ok: false, code: 'model_selection_required' },
          configuration_version: 'v1',
        });
      }
      return json(404, {});
    }));

    const onSystemClose = vi.fn();
    render(
      <div className="ws2">
        <SystemMenu open={true} section="connections" onSection={vi.fn()} onClose={onSystemClose}>
          <ConnectionsPanel {...makePanelProps()} />
        </SystemMenu>
      </div>,
    );

    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const dialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    fireEvent.change(within(dialog).getByLabelText(/^服务地址/), { target: { value: 'https://gateway.local/v1' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '下一步' }));

    const modelTrigger = await within(dialog).findByRole('button', { name: '模型' });
    fireEvent.click(modelTrigger);
    expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();

    // Move keyboard focus outside the dropdown (onto the sheet close button), then press Escape.
    const sheetCloseBtn = within(dialog).getByRole('button', { name: '关闭' });
    sheetCloseBtn.focus();
    fireEvent.keyDown(sheetCloseBtn, { key: 'Escape' });

    // Only the topmost dropdown closes; KeySheet and SystemMenu both remain open.
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' })).toBeInTheDocument();
    expect(onSystemClose).not.toHaveBeenCalled();

    // Second Escape closes KeySheet without closing SystemMenu.
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '接入 OpenAI 兼容服务' })).toBeNull();
    expect(onSystemClose).not.toHaveBeenCalled();

    // Third Escape finally closes SystemMenu.
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onSystemClose).toHaveBeenCalledTimes(1);
  });

  it('removing a connection old conversations use asks once which model they get, and moves them before it goes', async () => {
    const gateway = row('custom:gw', 'Local Gateway', { source: 'user_config', base_url: 'https://old.local/v1', credential_required: false });
    const deepseek = row('deepseek', 'DeepSeek', { default_model: 'deepseek-flash' });
    const calls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'DELETE') calls.push(`remove ${String(input)}`);
      return json(200, { models: [] });
    }));
    const onUse = vi.fn();
    render(
      <div className="ws2">
        <ConnectionsPanel
          {...makePanelProps({
            providers: [deepseek, gateway],
            activeProviderId: 'custom:gw',
            onUse,
            countConversations: async () => 3,
            moveConversations: async (from, to) => { calls.push(`move ${from} ${to.providerId} ${to.modelId}`); },
          })}
        />
      </div>,
    );
    fireEvent.click(screen.getByRole('button', { name: /Local Gateway/ }));
    fireEvent.click(screen.getByRole('button', { name: '移除这个接入' }));
    const dialog = screen.getByRole('alertdialog', { name: '移除「Local Gateway」？' });
    expect(await within(dialog).findByText(/有 3 段对话在用它/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '这些对话以后改用' }));
    fireEvent.click(screen.getByRole('option', { name: /DeepSeek/ }));
    expect(within(dialog).getByText(/之前的内容会发给「DeepSeek/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: '移除' }));
    await waitFor(() => expect(onUse).toHaveBeenCalledWith('deepseek', 'deepseek-flash'));
    expect(calls).toEqual(['move custom:gw deepseek deepseek-flash', 'remove /api/providers/custom-profiles/custom%3Agw']);
  });

  it('P2: successfully removing a non-active custom connection still plays ConfirmDialog exit transition after row unmounts', async () => {
    const deepseek = row('deepseek', 'DeepSeek', { default_model: 'deepseek-flash' });
    const existingCustom = row('custom:gw', 'Local Gateway', {
      source: 'user_config',
      base_url: 'https://old.local/v1',
      credential_required: false,
      configured: false,
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/providers/custom-profiles/custom%3Agw' && init?.method === 'DELETE') {
        return json(200, { status: 'deleted' });
      }
      return json(200, { models: [] });
    });
    vi.stubGlobal('fetch', fetchMock);

    function Harness() {
      const [providers, setProviders] = useState<ProviderMetadata[]>([deepseek, existingCustom]);
      return (
        <div className="ws2">
          <ConnectionsPanel
            {...makePanelProps({
              providers,
              activeProviderId: 'deepseek',
              activeModelId: 'deepseek-flash',
              onReload: async () => {
                setProviders([deepseek]);
              },
            })}
          />
        </div>
      );
    }

    const { container } = render(<Harness />);
    fireEvent.click(screen.getByRole('button', { name: /Local Gateway/ }));
    fireEvent.click(screen.getByRole('button', { name: '移除这个接入' }));
    const alertDialog = screen.getByRole('alertdialog', { name: '移除「Local Gateway」？' });
    fireEvent.click(within(alertDialog).getByRole('button', { name: '移除' }));

    // Row disappears on reload, live alertdialog closes, yet leaving scrim remains for exit animation.
    await waitFor(() => expect(screen.queryByRole('button', { name: /Local Gateway/ })).toBeNull());
    expect(screen.queryByRole('alertdialog')).toBeNull();
    const scrim = container.querySelector('.ws2-dialog-scrim.leaving');
    expect(scrim).not.toBeNull();
    expect(scrim).toHaveAttribute('data-presence', 'leaving');
    expect(scrim).toHaveAttribute('inert');
    expect(scrim).toHaveAttribute('aria-hidden', 'true');

    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        scrim!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'ws2-dialog-out' }));
      }
    });
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
  });

  it('T29 & C24: folds ConnectedRow bidirectionally with .ws2-fold and shows concise C24 copy', () => {
    const deepseek = row('deepseek', 'DeepSeek', { default_model: 'deepseek-flash' });
    const { container } = render(
      <div className="ws2">
        <ConnectionsPanel {...makePanelProps({ providers: [deepseek], activeProviderId: 'deepseek' })} />
      </div>,
    );

    // C24 copy updates
    expect(screen.getByText('密钥仅存本机，只在请求对应服务商时发送。')).toBeInTheDocument();
    expect(screen.getByText('可选，供她查资料时使用。')).toBeInTheDocument();

    const toggle = container.querySelector('.ws2-cx-row .main') as HTMLButtonElement;
    const fold = container.querySelector('.ws2-cx-row .ws2-fold') as HTMLElement;
    expect(fold).not.toBeNull();
    expect(fold).not.toHaveClass('is-open');
    expect(fold).toHaveAttribute('aria-hidden', 'true');
    expect(fold).toHaveAttribute('inert');

    // Expand
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(fold).toHaveClass('is-open');
    expect(fold).toHaveAttribute('aria-hidden', 'false');
    expect(fold).not.toHaveAttribute('inert');

    // Collapse keeps the fold mounted so CSS Grid 1fr -> 0fr plays smoothly.
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(fold).not.toHaveClass('is-open');
    expect(fold).toHaveAttribute('aria-hidden', 'true');
    expect(fold).toHaveAttribute('inert');
  });

  it('T30 / [399] P1 #2 / [403] #1: Sheet plays PresenceModal exit (including reduced-fade), ignores Escape while leaving, and resets input on reopen', () => {
    const onSystemClose = vi.fn();
    const { container } = render(
      <div className="ws2">
        <SystemMenu open={true} section="connections" onSection={vi.fn()} onClose={onSystemClose}>
          <ConnectionsPanel {...makePanelProps()} />
        </SystemMenu>
      </div>,
    );

    // 1) Catalog Sheet (全部服务商) enter & exit presence
    fireEvent.click(screen.getByRole('button', { name: /全部服务商/ }));
    const catalogDialog = screen.getByRole('dialog', { name: '全部服务商' });
    const catalogScrim = catalogDialog.closest('.ws2-dialog-scrim')!;
    expect(catalogScrim).toHaveAttribute('data-presence', 'open');
    expect(catalogScrim).toHaveAttribute('data-reduced-fade', 'in');

    fireEvent.click(within(catalogDialog).getByRole('button', { name: '关闭' }));
    expect(screen.queryByRole('dialog', { name: '全部服务商' })).toBeNull();
    const leavingCatalog = container.querySelector('.ws2-dialog-scrim.leaving')!;
    expect(leavingCatalog).not.toBeNull();
    expect(leavingCatalog).toHaveAttribute('data-presence', 'leaving');
    expect(leavingCatalog).toHaveAttribute('data-reduced-fade', 'out');
    expect(leavingCatalog).toHaveAttribute('inert');
    expect(leavingCatalog).toHaveAttribute('aria-hidden', 'true');

    // Reduced-motion exit completes via amadeus-fade-out on the scrim itself.
    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        leavingCatalog.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'amadeus-fade-out' }));
      }
    });
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();

    // 2) Connect Sheet (接入服务商): type text, Escape to leave, second Escape passes to SystemMenu, reopen resets input
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const connectDialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    const nameInput = within(connectDialog).getByLabelText('名称') as HTMLInputElement;
    fireEvent.change(nameInput, { target: { value: '旧草稿名称' } });
    expect(nameInput.value).toBe('旧草稿名称');

    // First Escape closes ConnectSheet into leaving state (SystemMenu stays open).
    fireEvent.keyDown(nameInput, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '接入 OpenAI 兼容服务' })).toBeNull();
    expect(container.querySelector('.ws2-dialog-scrim.leaving')).not.toBeNull();
    expect(onSystemClose).not.toHaveBeenCalled();

    // Pressing Escape again while ConnectSheet is still leaving does NOT swallow Escape — SystemMenu receives it.
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onSystemClose).toHaveBeenCalledTimes(1);

    // Reopen before exit finishes: PresenceModal generation/resetKey mounts fresh KeySheet with blank input.
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const reopenedDialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    expect((within(reopenedDialog).getByLabelText('名称') as HTMLInputElement).value).toBe('');
  });

  it('rework 1 #3: hides connection sheets and releases Escape when switching away from 02 or closing SystemMenu', () => {
    const onSystemClose = vi.fn();

    function Harness() {
      const [open, setOpen] = useState(true);
      const [section, setSection] = useState<'connections' | 'sound'>('connections');
      return (
        <div className="ws2">
          <button type="button" onClick={() => setOpen(false)}>force-close-menu</button>
          <button type="button" onClick={() => setOpen(true)}>force-open-menu</button>
          <SystemMenu
            open={open}
            section={section}
            onSection={(s) => setSection(s as 'connections' | 'sound')}
            onClose={() => { onSystemClose(); setOpen(false); }}
          >
            <SystemMenu.Pane section="connections">
              <ConnectionsPanel {...makePanelProps()} />
            </SystemMenu.Pane>
            <SystemMenu.Pane section="sound">
              <div data-testid="sound-section-body">声音分区</div>
            </SystemMenu.Pane>
          </SystemMenu>
        </div>
      );
    }

    const { container } = render(<Harness />);
    const nav = screen.getByRole('navigation', { name: '系统菜单' });

    // Open "全部服务商" in 02 连接.
    fireEvent.click(screen.getByRole('button', { name: /全部服务商/ }));
    expect(screen.getByRole('dialog', { name: '全部服务商' })).toBeInTheDocument();

    // Simulate keyboard navigation: Tab to 03 声音 and activate it.
    const soundBtn = within(nav).getByRole('button', { name: /声音/ });
    soundBtn.focus();
    fireEvent.click(soundBtn);

    // Drawer and scrim must vanish immediately from 03 声音, focus must stay on 03 声音, and Escape closes SystemMenu directly.
    expect(screen.queryByRole('dialog', { name: '全部服务商' })).toBeNull();
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
    expect(document.activeElement).toBe(soundBtn);

    fireEvent.keyDown(soundBtn, { key: 'Escape' });
    expect(onSystemClose).toHaveBeenCalledTimes(1);

    // Reopen menu and return to 02 连接: old catalog drawer stays closed.
    fireEvent.click(screen.getByRole('button', { name: 'force-open-menu' }));
    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));
    expect(screen.queryByRole('dialog', { name: '全部服务商' })).toBeNull();

    // Open ConnectSheet, enter draft text, switch away to 03 声音, switch back and reopen -> draft must be reset.
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const connectDialog = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    fireEvent.change(within(connectDialog).getByLabelText('名称'), { target: { value: '切走前的草稿' } });
    fireEvent.click(within(nav).getByRole('button', { name: /声音/ }));
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();

    fireEvent.click(within(nav).getByRole('button', { name: /连接/ }));
    expect(screen.queryByRole('dialog', { name: '接入 OpenAI 兼容服务' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '其他 OpenAI 兼容服务' }));
    const reopened = screen.getByRole('dialog', { name: '接入 OpenAI 兼容服务' });
    expect((within(reopened).getByLabelText('名称') as HTMLInputElement).value).toBe('');

    // Closing SystemMenu while a sheet is open must also unmount the sheet and stop intercepting Escape.
    fireEvent.click(screen.getByRole('button', { name: 'force-close-menu' }));
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
    const afterEscape = vi.fn();
    window.addEventListener('keydown', afterEscape);
    try {
      const ev = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true });
      window.dispatchEvent(ev);
      expect(ev.defaultPrevented).toBe(false);
      expect(afterEscape).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener('keydown', afterEscape);
    }
  });
});

describe('ConnectionsPanel search service', () => {
  it('offers only the services whose key can be entered here, even when the backend lists more', () => {
    const providers = {
      tinyfish: { id: 'tinyfish', label: 'TinyFish', configured: false },
      exa: { id: 'exa', label: 'Exa', configured: false },
      tavily: { id: 'tavily', label: 'Tavily', configured: false },
      firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: true },
    } as unknown as ConnectionsPanelProps['search']['providers'];
    const props = makePanelProps();
    render(<ConnectionsPanel {...props} search={{ ...props.search, providers }} />);
    const choices = within(screen.getByRole('radiogroup', { name: '搜索服务' })).getAllByRole('radio');
    expect(choices.map((choice) => choice.textContent?.replace(' ·', ''))).toEqual(['Tavily', 'Firecrawl']);
  });

  it("says that an upgrade month's local count includes the migration reserve", () => {
    const reserve = '从旧版升级的那个月，本机用量含迁移预留（按旧版两家合并的次数预留），不是这家实扣。';
    const providers = {
      tavily: { id: 'tavily', label: 'Tavily', configured: true, hint: `每月 1,000 credits。${reserve}` },
      firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: false, hint: `搜一次扣 2。${reserve}` },
    } as ConnectionsPanelProps['search']['providers'];
    const props = makePanelProps();
    render(<ConnectionsPanel {...props} search={{ ...props.search, active: 'tavily', providers }} />);
    expect(within(screen.getByRole('region', { name: '联网搜索' })).getByText(/迁移预留/)).toBeInTheDocument();
  });
});

describe('ConnectionSheet keyboard focus containment', () => {
  it('traps Tab and Shift+Tab inside ConnectWizardSheet without breaking SalieriSelect Escape layering', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(200, {
      provider_id: 'deepseek',
      models: ['deepseek-chat', 'deepseek-reasoner'],
      models_listed: true,
      model_id: 'deepseek-chat',
      check: { ok: false, code: 'model_selection_required' },
    })));
    render(
      <div className="ws2">
        <button type="button">后台按钮</button>
        <ConnectionsPanel {...makePanelProps()} />
      </div>,
    );

    fireEvent.click(screen.getByRole('button', { name: /深度求索/ }));
    const dialog = screen.getByRole('dialog', { name: '接入 DeepSeek' });
    const closeBtn = within(dialog).getByRole('button', { name: '关闭' });
    const cancelBtn = within(dialog).getByRole('button', { name: '取消' });

    closeBtn.focus();
    const shiftTab = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true });
    closeBtn.dispatchEvent(shiftTab);
    expect(shiftTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(cancelBtn);

    const forwardTab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    cancelBtn.dispatchEvent(forwardTab);
    expect(forwardTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.change(within(dialog).getByLabelText(/^API 密钥/), { target: { value: 'sk-test-key' } });
    fireEvent.click(within(dialog).getByRole('button', { name: '下一步' }));
    const modelTrigger = await within(dialog).findByRole('button', { name: '模型' });
    fireEvent.click(modelTrigger);
    expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('listbox', { name: '模型' })).toBeNull();
    expect(screen.getByRole('dialog', { name: '接入 DeepSeek' })).toBeInTheDocument();
  });
});
