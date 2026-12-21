import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProviderMetadata } from '../components/ProviderControls';
import { CapabilityGroup } from './CapabilityHints';
import { ConnectionsPanel, type ConnectionsPanelProps } from './ConnectionsPanel';
import { SystemMenu } from './SystemMenu';
import { CAPABILITY_NAMES, refreshCapabilities, resetCapabilities, useCapabilities, type Capabilities, type CapabilityEntry, type CapabilityName } from './capabilities';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const entry = (state: CapabilityEntry['state'], reason: string | null = null, gate: CapabilityEntry['gate'] = 'not_applicable',
  sendsTo: string[] = [], optIn = { required: false, enabled: false }): CapabilityEntry =>
  ({ state, gate, sends_to: sendsTo, reason, opt_in: optIn });

type Answer = Partial<Record<CapabilityName, CapabilityEntry>>;
const manifest = (providerId: string, model: string, answer: Answer) => ({
  provider_id: providerId, model,
  model_supports: { image_input: null, pdf_input: null, source: 'unknown' },
  capabilities: {
    vision: entry('unavailable', 'not_open', 'unverified'), ocr: entry('unavailable', 'not_open', 'unverified'),
    web_search: entry('off', 'no_search_key'), web_fetch: entry('unavailable', 'not_open', 'unverified'),
    voice_input: entry('unavailable', 'not_open'), sheets: entry('unavailable', 'not_open'),
    ...answer,
  },
});

let answers: Record<string, Answer>;
let optIns: Record<string, boolean>;
let calls: { url: string; method: string; body?: Record<string, unknown> }[];

beforeEach(() => {
  resetCapabilities();
  calls = [];
  optIns = {};
  answers = {
    'deepseek/deepseek-chat': {
      vision: entry('ready', null, 'unverified'),
      ocr: entry('via', null, 'unverified', ['deepseek']),
      web_search: entry('ready', null, 'not_applicable', ['tavily', 'firecrawl']),
    },
    'deepseek/deepseek-reasoner': { vision: entry('off', 'model_text_only', 'unverified') },
  };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : undefined;
    calls.push({ url: url.pathname + url.search, method, body });
    const compatible = (id: string, model: string): Answer => ({
      vision: optIns[`${id}/${model}`]
        ? entry('ready', null, 'unverified', [], { required: true, enabled: true })
        : entry('off', 'opt_in_required', 'unverified', [], { required: true, enabled: false }),
    });
    if (url.pathname === '/api/capabilities' && method === 'GET') {
      const id = url.searchParams.get('provider_id')!;
      const model = url.searchParams.get('model')!;
      return json(200, manifest(id, model, id.startsWith('custom:') ? compatible(id, model) : answers[`${id}/${model}`] ?? {}));
    }
    if (url.pathname === '/api/capabilities/opt-in' && method === 'PATCH') {
      const id = String(body!.provider_id);
      const model = String(body!.model);
      if (!id.startsWith('custom:')) return json(409, { detail: { code: 'opt_in_not_required' } });
      optIns[`${id}/${model}`] = body!.enabled === true;
      return json(200, manifest(id, model, compatible(id, model)));
    }
    throw new Error(`unexpected fetch: ${method} ${url}`);
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const rows = () => within(screen.getByRole('list', { name: '能力' })).getAllByRole('listitem');

/** Another reader of the same capabilities beside the settings (the composer's attach menu and voice key read them so):
 *  it reads every ability out, and asks for the settings when pressed. */
function CapabilityMarks({ capabilities, onOpen }: { capabilities: Capabilities; onOpen: () => void }) {
  if (!capabilities.manifest) return null;
  const said = CAPABILITY_NAMES.map(capabilities.hint).map((hint) => `${hint.label}：${hint.text}`).join('；');
  return <button type="button" aria-label="能力" aria-description={said} onClick={onOpen} />;
}
const row = (label: string) => rows().find((item) => item.textContent?.startsWith(label))!;

describe('CapabilityGroup', () => {
  it('says what each ability does for the model in use: ready, via whom, greyed as unverified, or why it is off', async () => {
    render(<div className="ws2"><CapabilityGroup providerId="deepseek" modelId="deepseek-chat" providerName="DeepSeek" modelName="DeepSeek Chat" /></div>);
    await screen.findByRole('list', { name: '能力' });
    expect(rows()).toHaveLength(6);
    expect(row('看图')).toHaveTextContent('看图未验证');
    expect(row('读文件')).toHaveTextContent('读文件未验证 · 经 DeepSeek 处理');
    expect(row('联网搜索')).toHaveTextContent('联网搜索能用 · 发往 Tavily、Firecrawl');
    expect(row('读网页')).toHaveTextContent('读网页还没开放');
    expect(screen.queryByRole('button', { name: /^自行打开/ })).toBeNull();
    // Under each name only where the content goes; with nothing to switch on, no note under the row.
    expect(within(row('联网搜索')).getByText('Tavily +1')).toBeVisible();
    expect(within(row('读文件')).getByText('DeepSeek')).toBeVisible();
    expect(screen.queryByText(/灰着的能力还没验证过/)).toBeNull();
  });

  it('on a compatible endpoint offers to turn an unverified ability on, says the risk first, and keeps the choice', async () => {
    render(<div className="ws2"><CapabilityGroup providerId="custom:abc" modelId="qwen4-max" providerName="OpenRouter" modelName="qwen4-max" /></div>);
    const toggle = await screen.findByRole('button', { name: '自行打开看图' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(row('看图')).toHaveTextContent('兼容端点默认关着');
    fireEvent.click(toggle);
    const dialog = await screen.findByRole('alertdialog', { name: '在「OpenRouter」上打开看图？' });
    expect(dialog).toHaveTextContent('打开后由你自己承担这些风险');
    expect(calls.some((call) => call.method === 'PATCH')).toBe(false);
    fireEvent.click(within(dialog).getByRole('button', { name: '仍然打开' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true'));
    expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ provider_id: 'custom:abc', model: 'qwen4-max', capability: 'vision', enabled: true });
    expect(row('看图')).toHaveTextContent('看图未验证 · 已自行打开');

    fireEvent.click(screen.getByRole('button', { name: '自行打开看图' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false'));
    expect(optIns['custom:abc/qwen4-max']).toBe(false);
  });
});

function Probe({ providerId, model }: { providerId: string; model: string }) {
  const capabilities = useCapabilities(providerId, model);
  return <p data-testid="probe">{capabilities.manifest ? `${capabilities.usable('vision')} ${capabilities.hint('vision').text}` : 'loading'}</p>;
}

describe('useCapabilities', () => {
  it('follows the model: another model reads its own manifest, never the last one', async () => {
    const { rerender } = render(<Probe providerId="custom:abc" model="m1" />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('false 未验证 · 兼容端点默认关着'));
    optIns['custom:abc/m2'] = true;
    rerender(<Probe providerId="custom:abc" model="m2" />);
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 未验证 · 已自行打开'));
  });

  it('a switch turned in the settings is seen by every other reader of the same model at once', async () => {
    render(
      <div className="ws2">
        <Probe providerId="custom:abc" model="m1" />
        <CapabilityGroup providerId="custom:abc" modelId="m1" providerName="OpenRouter" modelName="m1" />
      </div>,
    );
    fireEvent.click(await screen.findByRole('button', { name: '自行打开看图' }));
    fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '仍然打开' }));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 未验证 · 已自行打开'));
    expect(calls.filter((call) => call.method === 'GET')).toHaveLength(1);
  });
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

describe('P1-2 / P1-3 / P2-2 regressions', () => {
  it('P1-2: changing a custom connection base URL drops stale opt-in state and confirm dialog until the new endpoint loads, and updates both settings and composer', async () => {
    let baseUrl = 'https://a.example/v1';
    const byEndpoint: Record<string, boolean> = { 'https://a.example/v1': true, 'https://b.example/v1': false };
    let holdNextGet: ReturnType<typeof deferred<Response>> | null = null;
    let getCount = 0;

    const currentManifest = () => manifest('custom:abc', 'qwen4-max', {
      vision: byEndpoint[baseUrl]
        ? entry('ready', null, 'unverified', [], { required: true, enabled: true })
        : entry('off', 'opt_in_required', 'unverified', [], { required: true, enabled: false }),
      ocr: entry('off', 'opt_in_required', 'unverified', ['deepseek'], { required: true, enabled: false }),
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
          <CapabilityMarks capabilities={capabilities} onOpen={vi.fn()} />
          <ConnectionsPanel {...panelProps} />
        </div>
      );
    }

    render(<Harness />);
    expect(await screen.findByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('true');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证 · 已自行打开'));

    fireEvent.click(screen.getByRole('button', { name: '自行打开读文件' }));
    expect(await screen.findByRole('alertdialog', { name: '在「OpenRouter」上打开读文件？' })).toBeInTheDocument();

    fireEvent.click(within(screen.getByRole('region', { name: /^已接入/ })).getByRole('button', { name: /OpenRouter/ }));
    fireEvent.click(screen.getByRole('button', { name: '修改' }));
    fireEvent.change(screen.getByLabelText('服务地址'), { target: { value: 'https://b.example/v1' } });

    const nextGet = deferred<Response>();
    holdNextGet = nextGet;
    fireEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(screen.getByTestId('composer-usable')).toHaveTextContent('false'));
    expect(screen.queryByRole('button', { name: '自行打开看图' })).toBeNull();
    expect(screen.queryByRole('alertdialog')).toBeNull();

    nextGet.resolve(json(200, currentManifest()));
    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false'));
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证'));
    expect(getCount).toBe(2);

    fireEvent.click(screen.getByRole('button', { name: '更换' }));
    fireEvent.change(screen.getByLabelText('OpenRouter 的新密钥'), { target: { value: 'sk-new-key-123456' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(getCount).toBe(3));

    fireEvent.click(screen.getByRole('button', { name: '刷新型号信息' }));
    await waitFor(() => expect(getCount).toBe(4));
  });

  it('P1-3: a failed refresh (500) makes usable() false, hides stale switches, and offers retry', async () => {
    let phase: 'ok' | 'fail' | 'recovered' = 'ok';
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/capabilities') {
        if (phase === 'fail') return json(500, { detail: { code: 'internal_error' } });
        return json(200, manifest('custom:abc', 'm1', {
          vision: entry('ready', null, 'unverified', [], { required: true, enabled: true }),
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
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 未验证 · 已自行打开'));
    expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');

    phase = 'fail';
    act(() => { refreshCapabilities(); });

    await waitFor(() => expect(screen.getByText(/读不到这个模型的能力/)).toBeInTheDocument());
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    expect(screen.queryByRole('button', { name: '自行打开看图' })).toBeNull();

    phase = 'recovered';
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('true 未验证 · 已自行打开'));
    expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('P1-3: a late earlier GET returning enabled cannot overwrite a newer PATCH that turned the ability off', async () => {
    let enabled = true;
    let getCount = 0;
    const delayedGet = deferred<Response>();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost');
      const method = init?.method ?? 'GET';
      if (url.pathname === '/api/capabilities' && method === 'GET') {
        getCount += 1;
        if (getCount === 2) return delayedGet.promise;
        return json(200, manifest('custom:abc', 'm1', {
          vision: enabled
            ? entry('ready', null, 'unverified', [], { required: true, enabled: true })
            : entry('off', 'opt_in_required', 'unverified', [], { required: true, enabled: false }),
        }));
      }
      if (url.pathname === '/api/capabilities/opt-in' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body)) as { enabled: boolean };
        enabled = body.enabled;
        return json(200, manifest('custom:abc', 'm1', {
          vision: enabled
            ? entry('ready', null, 'unverified', [], { required: true, enabled: true })
            : entry('off', 'opt_in_required', 'unverified', [], { required: true, enabled: false }),
        }));
      }
      throw new Error(`unexpected fetch: ${method} ${url}`);
    }));

    function Controller() {
      const capabilities = useCapabilities('custom:abc', 'm1');
      return (
        <>
          <div data-testid="usable">{String(capabilities.usable('vision'))}</div>
          <button type="button" onClick={() => { void capabilities.setOptIn('vision', false); }}>关掉看图</button>
          <CapabilityMarks capabilities={capabilities} onOpen={vi.fn()} />
        </>
      );
    }

    render(
      <div className="ws2">
        <Controller />
        <CapabilityGroup providerId="custom:abc" modelId="m1" providerName="OpenRouter" modelName="m1" />
      </div>,
    );
    await waitFor(() => expect(screen.getByTestId('usable')).toHaveTextContent('true'));

    act(() => { refreshCapabilities(); });
    await waitFor(() => expect(getCount).toBe(2));
    fireEvent.click(screen.getByRole('button', { name: '关掉看图' }));

    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false'));
    expect(screen.getByTestId('usable')).toHaveTextContent('false');

    await act(async () => {
      delayedGet.resolve(json(200, manifest('custom:abc', 'm1', {
        vision: entry('ready', null, 'unverified', [], { required: true, enabled: true }),
      })));
      await Promise.resolve();
    });

    expect(screen.getByTestId('usable')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证'));
  });

  it('P2-2: opt_in_required stays unusable while showing unverified and sends_to in composer bar, settings, and confirm dialog', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/capabilities') {
        return json(200, manifest('custom:abc', 'qwen/qwen4-max', {
          vision: entry('off', 'model_text_only', 'unverified'),
          ocr: entry('off', 'opt_in_required', 'unverified', ['deepseek'], { required: true, enabled: false }),
          web_search: entry('off', 'no_search_key', 'not_applicable'),
          sheets: entry('unavailable', 'not_open', 'not_applicable'),
        }));
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    function BarAndProbe() {
      const capabilities = useCapabilities('custom:abc', 'qwen/qwen4-max');
      return (
        <>
          <div data-testid="ocr-usable">{String(capabilities.usable('ocr'))}</div>
          <CapabilityMarks capabilities={capabilities} onOpen={vi.fn()} />
        </>
      );
    }

    render(
      <div className="ws2">
        <BarAndProbe />
        <CapabilityGroup providerId="custom:abc" modelId="qwen/qwen4-max" providerName="OpenRouter" modelName="qwen/qwen4-max" />
      </div>,
    );

    const toggle = await screen.findByRole('button', { name: '自行打开读文件' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('ocr-usable')).toHaveTextContent('false');

    expect(row('读文件')).toHaveTextContent('未验证');
    expect(row('读文件')).toHaveTextContent('DeepSeek');
    expect(row('看图')).toHaveTextContent('这个模型只读文字');
    expect(row('看图')).not.toHaveTextContent('未验证');
    expect(row('联网搜索')).toHaveTextContent('还没填搜索服务的密钥');
    expect(row('图纸')).toHaveTextContent('还没开放');

    const marks = screen.getByRole('button', { name: '能力' });
    expect(marks.getAttribute('aria-description')).toContain('读文件：未验证');
    expect(marks.getAttribute('aria-description')).toContain('DeepSeek');

    fireEvent.click(toggle);
    const dialog = await screen.findByRole('alertdialog', { name: '在「OpenRouter」上打开读文件？' });
    expect(dialog).toHaveTextContent('DeepSeek');
  });
});

describe('[634] opt-in PATCH racing with refresh', () => {
  function setupRaceHarness() {
    let enabled = true;
    let getCount = 0;
    let holdGet: ReturnType<typeof deferred<Response>> | null = null;
    const patchGate = deferred<void>();

    const currentManifest = () => manifest('custom:abc', 'qwen4-max', {
      vision: enabled
        ? entry('ready', null, 'unverified', ['deepseek'], { required: true, enabled: true })
        : entry('off', 'opt_in_required', 'unverified', ['deepseek'], { required: true, enabled: false }),
    });

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost');
      const method = init?.method ?? 'GET';
      if (url.pathname === '/api/capabilities' && method === 'GET') {
        getCount += 1;
        if (holdGet) {
          const gate = holdGet;
          holdGet = null;
          return gate.promise;
        }
        return json(200, currentManifest());
      }
      if (url.pathname === '/api/capabilities/opt-in' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body)) as { enabled: boolean };
        await patchGate.promise;
        enabled = body.enabled;
        return json(200, currentManifest());
      }
      if (url.pathname === '/api/providers/model-catalog/refresh' && method === 'POST') {
        return json(200, { catalog_verified_at: '2026-12-15T11:00:00Z' });
      }
      throw new Error(`unexpected fetch: ${method} ${url}`);
    }));

    function Harness() {
      const [menuOpen, setMenuOpen] = useState(true);
      const capabilities = useCapabilities('custom:abc', 'qwen4-max');
      const provider: ProviderMetadata = {
        id: 'custom:abc',
        display_name: 'OpenRouter',
        source: 'user_config',
        base_url: 'https://a.example/v1',
        default_model: 'qwen4-max',
        configured: true,
        credential_required: true,
        model_discovery: false,
        configuration_version: 'v1',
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
        onReload: vi.fn(async () => undefined),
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
          <CapabilityMarks capabilities={capabilities} onOpen={() => setMenuOpen(true)} />
          <SystemMenu open={menuOpen} section="connections" onSection={vi.fn()} onClose={() => setMenuOpen(false)}>
            <SystemMenu.Pane section="connections">
              <ConnectionsPanel {...panelProps} />
            </SystemMenu.Pane>
          </SystemMenu>
        </div>
      );
    }

    return {
      Harness,
      patchGate,
      getCount: () => getCount,
      holdNextGet: () => {
        const gate = deferred<Response>();
        holdGet = gate;
        return gate;
      },
      snapshotResponse: () => json(200, currentManifest()),
    };
  }

  it('reopening connections from composer marks while an opt-in off PATCH is in flight settles both settings and composer to off without looping', async () => {
    const { Harness, patchGate, getCount, holdNextGet, snapshotResponse } = setupRaceHarness();
    render(<Harness />);

    expect(await screen.findByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('true');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证 · 已自行打开 · 发往 DeepSeek'));

    fireEvent.click(screen.getByRole('button', { name: '自行打开看图' }));

    fireEvent.click(screen.getByRole('button', { name: /^返回对话/ }));
    fireEvent.click(screen.getByRole('button', { name: '能力' }));

    await waitFor(() => expect(getCount()).toBe(2));
    expect(await screen.findByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('true');

    const reread = holdNextGet();
    await act(async () => {
      patchGate.resolve();
      await Promise.resolve();
    });

    await waitFor(() => expect(screen.getByTestId('composer-usable')).toHaveTextContent('false'));
    expect(screen.queryByRole('button', { name: '自行打开看图' })).toBeNull();
    expect(getCount()).toBe(3);

    reread.resolve(snapshotResponse());
    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false'));
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证 · 发往 DeepSeek · 兼容端点默认关着'));

    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(getCount()).toBe(3);
  });

  it('refreshing model catalog while an opt-in off PATCH is in flight settles both settings and composer to off without looping', async () => {
    const { Harness, patchGate, getCount, holdNextGet, snapshotResponse } = setupRaceHarness();
    render(<Harness />);

    expect(await screen.findByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('true');

    fireEvent.click(screen.getByRole('button', { name: '自行打开看图' }));
    fireEvent.click(screen.getByRole('button', { name: '刷新型号信息' }));

    await waitFor(() => expect(getCount()).toBe(2));
    expect(await screen.findByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('true');

    const reread = holdNextGet();
    await act(async () => {
      patchGate.resolve();
      await Promise.resolve();
    });

    await waitFor(() => expect(screen.getByTestId('composer-usable')).toHaveTextContent('false'));
    expect(screen.queryByRole('button', { name: '自行打开看图' })).toBeNull();
    expect(getCount()).toBe(3);

    reread.resolve(snapshotResponse());
    await waitFor(() => expect(screen.getByRole('button', { name: '自行打开看图' })).toHaveAttribute('aria-pressed', 'false'));
    expect(screen.getByTestId('composer-usable')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: '能力' })).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证 · 发往 DeepSeek · 兼容端点默认关着'));

    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 30)); });
    expect(getCount()).toBe(3);
  });
});
