import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CapabilityGroup, CapabilityMarks } from './CapabilityHints';
import { resetCapabilities, useCapabilities, type CapabilityEntry, type CapabilityName } from './capabilities';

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
    expect(screen.getByText('灰着的能力还没验证过，验证通过后才会点亮。')).toBeInTheDocument();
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

    // Turning it off asks nothing.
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
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('false 兼容端点默认关着'));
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

describe('CapabilityMarks', () => {
  it('reads every ability out on the composer bar and opens the settings', async () => {
    const onOpen = vi.fn();
    function Bar() {
      return <CapabilityMarks capabilities={useCapabilities('deepseek', 'deepseek-chat')} onOpen={onOpen} />;
    }
    render(<Bar />);
    const marks = await screen.findByRole('button', { name: '能力' });
    expect(marks).toHaveAttribute('aria-description', expect.stringContaining('看图：未验证'));
    expect(marks.getAttribute('aria-description')).toContain('联网搜索：能用 · 发往 Tavily、Firecrawl');
    await act(async () => { fireEvent.click(marks); });
    expect(onOpen).toHaveBeenCalledTimes(1);
  });
});
