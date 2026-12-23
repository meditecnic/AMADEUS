import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProviderMetadata } from '../components/ProviderControls';
import { CapabilityGroup } from './CapabilityHints';
import { ConnectionsPanel, type ConnectionsPanelProps } from './ConnectionsPanel';
import { CAPABILITY_NAMES, refreshCapabilities, resetCapabilities, useCapabilities, type Capabilities, type CapabilityEntry, type CapabilityName } from './capabilities';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const entry = (state: CapabilityEntry['state'], reason: string | null = null, sendsTo: string[] = []): CapabilityEntry =>
  ({ state, sends_to: sendsTo, reason });

type Answer = Partial<Record<CapabilityName, CapabilityEntry>>;
const manifest = (providerId: string, model: string, answer: Answer) => ({
  provider_id: providerId, model,
  model_supports: { image_input: null, pdf_input: null, source: 'unknown' },
  capabilities: {
    vision: entry('unavailable', 'not_open'), ocr: entry('unavailable', 'not_open'),
    web_search: entry('off', 'no_search_key'), web_fetch: entry('unavailable', 'not_open'),
    voice_input: entry('unavailable', 'not_open'), sheets: entry('unavailable', 'not_open'),
    ...answer,
  },
});

let answers: Record<string, Answer>;

beforeEach(() => {
  resetCapabilities();
  answers = {
    'deepseek/deepseek-chat': {
      vision: entry('ready', null, ['deepseek']),
      ocr: entry('via', null, ['deepseek']),
      web_search: entry('ready', null, ['tavily', 'firecrawl']),
    },
    'deepseek/deepseek-reasoner': { vision: entry('off', 'model_text_only') },
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname !== '/api/capabilities') throw new Error(`unexpected fetch: ${url}`);
    const id = url.searchParams.get('provider_id')!;
    const model = url.searchParams.get('model')!;
    return json(200, manifest(id, model, answers[`${id}/${model}`] ?? {}));
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const rows = () => within(screen.getByRole('list', { name: '能力' })).getAllByRole('listitem');

function SecondReader({ capabilities, onOpen }: { capabilities: Capabilities; onOpen: () => void }) {
  if (!capabilities.manifest) return null;
  const said = CAPABILITY_NAMES.map(capabilities.hint).map((hint) => `${hint.label}：${hint.text}`).join('；');
  return <button type="button" aria-label="能力" aria-description={said} onClick={onOpen} />;
}
const row = (label: string) => rows().find((item) => item.textContent?.startsWith(label))!;

describe('CapabilityGroup', () => {
  it('names a custom destination on the capability row', async () => {
    answers['custom:relay/m'] = { vision: entry('ready', null, ['custom:relay']) };
    render(<CapabilityGroup providerId="custom:relay" modelId="m" providerName="备用接入" modelName="m" />);
    await screen.findByRole('list', { name: '能力' });
    expect(row('看图')).toHaveTextContent('发往 备用接入');
    expect(row('看图')).not.toHaveTextContent('custom:');
  });

  it('says what each ability does for the model in use: ready, via whom, or why it is off', async () => {
    render(<div className="ws2"><CapabilityGroup providerId="deepseek" modelId="deepseek-chat" providerName="DeepSeek" modelName="DeepSeek Chat" /></div>);
    await screen.findByRole('list', { name: '能力' });
    expect(rows()).toHaveLength(6);
    expect(row('看图')).toHaveTextContent('看图能用 · 发往 DeepSeek');
    expect(row('读文件')).toHaveTextContent('读文件经 DeepSeek 处理');
    expect(row('联网搜索')).toHaveTextContent('联网搜索能用 · 发往 Tavily、Firecrawl');
    expect(row('读网页')).toHaveTextContent('读网页还没开放');
    expect(within(row('联网搜索')).getByText('Tavily +1')).toBeVisible();
    expect(within(row('读文件')).getByText('DeepSeek')).toBeVisible();
  });
});

function Probe({ providerId, model }: { providerId: string; model: string }) {
  const capabilities = useCapabilities(providerId, model);
  return <p data-testid="probe">{capabilities.manifest ? `${capabilities.usable('vision')} ${capabilities.hint('vision').text}` : 'loading'}</p>;
}

describe('useCapabilities', () => {
  it('follows the model: another model reads its own manifest, never the last one', async () => {
    const { rerender } = render(<Probe providerId="deepseek" model="deepseek-reasoner" />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('false 这个模型只读文字'));
    rerender(<Probe providerId="deepseek" model="deepseek-chat" />);
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 能用 · 发往 DeepSeek'));
  });
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

describe('reading the abilities again', () => {
  it('drops what the old address allowed until the new address answers, in both the settings and the composer', async () => {
    let baseUrl = 'https://a.example/v1';
    const byEndpoint: Record<string, boolean> = { 'https://a.example/v1': true, 'https://b.example/v1': false };
    let holdNextGet: ReturnType<typeof deferred<Response>> | null = null;
    let getCount = 0;

    const currentManifest = () => manifest('custom:abc', 'qwen4-max', {
      vision: byEndpoint[baseUrl]
        ? entry('ready', null, ['custom:abc'])
        : entry('off', 'model_text_only'),
    });

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost');
      const method = init?.method ?? 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined;
      if (url.pathname === '/api/capabilities' && method === 'GET') {
        getCount += 1;
        if (holdNextGet) {
          const gate = holdNextGet;
          holdNextGet = null;
          return gate.promise;
        }
        return json(200, currentManifest());
      }
      if (url.pathname === '/api/providers/custom-profiles/custom%3Aabc' && method === 'PATCH') {
        baseUrl = String(body!.base_url);
        return json(200, { provider_id: 'custom:abc', base_url: baseUrl, configuration_version: `v-${baseUrl}` });
      }
      if (url.pathname === '/api/providers/connect' && method === 'POST') {
        return json(200, { provider_id: 'custom:abc', models: ['qwen4-max'], models_listed: true, model_id: 'qwen4-max', check: { ok: true, code: 'ok' } });
      }
      if (url.pathname === '/api/providers/model-catalog/refresh' && method === 'POST') {
        return json(200, { catalog_verified_at: '2026-12-15T10:00:00Z' });
      }
      throw new Error(`unexpected fetch: ${method} ${url}`);
    }));

    function Harness() {
      const [urlState, setUrlState] = useState(baseUrl);
      const capabilities = useCapabilities('custom:abc', 'qwen4-max');
      const provider: ProviderMetadata = {
        id: 'custom:abc',
        display_name: 'OpenRouter',
        source: 'user_config',
        base_url: urlState,
        default_model: 'qwen4-max',
        configured: true,
        credential_required: true,
        model_discovery: false,
        configuration_version: `v-${urlState}`,
      } as ProviderMetadata;
      const panelProps: ConnectionsPanelProps = {
        providers: [provider],
        activeProviderId: 'custom:abc',
        activeModelId: 'qwen4-max',
        locked: false,
        checkFor: () => undefined,
        onCheck: vi.fn(async () => null),
        onUse: vi.fn(),
        onAdmit: vi.fn(async () => undefined),
        onReload: vi.fn(async () => { setUrlState(baseUrl); }),
        onConfigChanged: vi.fn(),
        search: {
          active: 'tavily',
          providers: { tavily: { id: 'tavily', label: 'Tavily', configured: false } },
          onSelect: vi.fn(async () => undefined),
          onSaveKey: vi.fn(async () => undefined),
          onClear: vi.fn(async () => undefined),
        },
      };
      return (
        <div className="ws2">
          <div data-testid="composer-usable">{String(capabilities.usable('vision'))}</div>
          <SecondReader capabilities={capabilities} onOpen={vi.fn()} />
          <ConnectionsPanel {...panelProps} />
        </div>
      );
    }

    render(<Harness />);
    await waitFor(() => expect(screen.getByTestId('composer-usable')).toHaveTextContent('true'));
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：能用'));

    fireEvent.click(within(screen.getByRole('region', { name: /^已接入/ })).getByRole('button', { name: /OpenRouter/ }));
    fireEvent.click(screen.getByRole('button', { name: '修改' }));
    fireEvent.change(screen.getByLabelText('服务地址'), { target: { value: 'https://b.example/v1' } });

    const nextGet = deferred<Response>();
    holdNextGet = nextGet;
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(screen.getByTestId('composer-usable')).toHaveTextContent('false'));
    expect(screen.queryByRole('list', { name: '能力' })).toBeNull();

    nextGet.resolve(json(200, currentManifest()));
    await waitFor(() => expect(row('看图')).toHaveTextContent('这个模型只读文字'));
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：这个模型只读文字'));
    expect(getCount).toBe(2);

    fireEvent.click(screen.getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('OpenRouter 的新密钥'), { target: { value: 'sk-new-key-123456' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(getCount).toBe(3));

    fireEvent.click(screen.getByRole('button', { name: '刷新型号信息' }));
    await waitFor(() => expect(getCount).toBe(4));
  });

  it('a failed refresh leaves nothing usable and offers a retry', async () => {
    let phase: 'ok' | 'fail' | 'recovered' = 'ok';
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/capabilities') {
        if (phase === 'fail') return json(500, { detail: { code: 'internal_error' } });
        return json(200, manifest('custom:abc', 'm1', {
          vision: entry('ready', null, ['custom:abc']),
        }));
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    render(
      <div className="ws2">
        <Probe providerId="custom:abc" model="m1" />
        <CapabilityGroup providerId="custom:abc" modelId="m1" providerName="OpenRouter" modelName="m1" />
      </div>,
    );
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 能用'));

    phase = 'fail';
    act(() => { refreshCapabilities(); });

    await waitFor(() => expect(screen.getByText(/读不到这个模型的能力/)).toBeInTheDocument());
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    expect(screen.queryByRole('list', { name: '能力' })).toBeNull();

    phase = 'recovered';
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 能用'));
  });
});
