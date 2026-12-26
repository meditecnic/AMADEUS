import { fixedTime, model, providers as fixtureProviders, takes } from './fixtures';
import type { Reply } from './data';

/*
 * The providers routes the connections page uses (ConnectionsPanel.tsx): the built-ins (DeepSeek with a key, the
 * others without), custom profiles at an address, a model list per service and a one-sentence check. No key
 * is kept: saving one only marks the service configured, and a key containing "bad" marks it as one the service
 * will refuse, so the failure words can be seen.
 */

type Row = Record<string, unknown> & { id: string; display_name: string; default_model: string; configured: boolean };
/** `polls`: how often the page has asked since the sign-in page opened; the mock person agrees at the second. */
type ChatGPT = { state: 'signed_out' | 'waiting' | 'connected'; email: string | null; known: boolean; problem: null; polls: number };
export type ProviderStore = { rows: Row[]; refused: Set<string>; versions: number; chatgpt: ChatGPT };

const ok = (body: unknown, status = 200): Reply => ({ status, body });
const fail = (status: number, code: string): Reply => ok({ detail: { code } }, status);

const FULL_TASKS = ['chat', 'compression', 'memory', 'models', 'title', 'translation'];
const RESPONSES_PARAMETERS = ['reasoning_effort', 'tool_choice', 'tools'];
const COMPATIBLE_REASONING_PARAMETERS = ['reasoning_effort', 'temperature', 'tool_choice', 'tools'];
const COMPATIBLE_PARAMETERS = ['temperature', 'tool_choice', 'tools'];

const builtin = (
  id: string,
  name: string,
  defaultModel: string,
  parameters: string[] = COMPATIBLE_PARAMETERS,
): Row => ({
  id, display_name: name, default_model: defaultModel, source: 'builtin', configured: false, credential_required: true,
  model_discovery: true, tasks: [...FULL_TASKS], parameters: [...parameters], structured_output: true, tools: true,
  base_url_configurable: false, base_url: null, catalog_version: 1, catalog_verified_at: fixedTime,
  default_model_capability: { ...model, id: defaultModel, request_id: defaultModel, display_name: defaultModel, ...takes(defaultModel) },
  preferred_model_id: defaultModel, catalog: [], enabled: true, selector_admission: 'admitted',
  configuration_version: null, catalog_id: null, visible_models: null,
});

/** `ready`: built-ins that start with a key and this catalog (the drafting scenario's second connection). */
export function createProviderStore(ready: Record<string, unknown[]> = {}): ProviderStore {
  const withKey = (row: Row): Row => (ready[row.id]
    ? { ...row, configured: true, catalog: structuredClone(ready[row.id]), default_model_capability: structuredClone(ready[row.id][0]) }
    : row);
  return {
    rows: [
      ...structuredClone(fixtureProviders).map((row) => ({ ...row, source: 'builtin', configuration_version: null }) as Row),
      builtin('glm', 'GLM', 'glm-5.3', COMPATIBLE_REASONING_PARAMETERS),
      builtin('openai', 'OpenAI', 'gpt-6-luna', RESPONSES_PARAMETERS),
      builtin('chatgpt', 'ChatGPT', '', RESPONSES_PARAMETERS),
      withKey(builtin('gemini', 'Gemini', 'gemini-4-hydrogen', RESPONSES_PARAMETERS)),
    ],
    refused: new Set(),
    versions: 0,
    chatgpt: { state: 'signed_out', email: null, known: false, problem: null, polls: 0 },
  };
}

/** A plausible list for the address, so the suggestion and the shelf have something to work with. */
export function modelsFor(row: Row): string[] {
  const url = String(row.base_url ?? '');
  if (row.id === 'glm' || row.id === 'openai') return [row.default_model];
  if (row.id === 'chatgpt') return ['gpt-6.2-sol', 'gpt-6-luna'];
  if (row.id === 'gemini') return [row.default_model, 'gemini-4-neon'];
  if (/moonshot/.test(url)) return ['kimi-k3.1-pro', 'kimi-k3.1-pro-highspeed', 'kimi-k3'];
  if (/api\.kimi\.(com|ai)\/coding/.test(url)) return ['k3.1-pro', 'k3.1-pro-highspeed', 'kimi-for-coding', 'kimi-for-coding-highspeed'];
  if (/dashscope/.test(url)) return ['qwen4-max', 'qwen3.8-flash', 'qwen3.7-plus', 'text-embedding-v4'];
  if (/siliconflow/.test(url)) return ['deepseek-ai/DeepSeek-V3.2', 'Qwen/Qwen3.6-27B', 'zai-org/GLM-5.1', 'moonshotai/Kimi-K2.6', 'BAAI/bge-m3'];
  if (/openrouter/.test(url)) return ['anthropic/claude-sonnet-5.5', 'openai/gpt-6.2-astra', 'google/gemini-4-neon', 'deepseek/deepseek-v4.1-flash', 'qwen/qwen4-max', 'x-ai/grok-4.7', 'meta-llama/llama-4-maverick', 'mistralai/mistral-large-4-0'];
  if (/11434|1234/.test(url)) return ['qwen3.8', 'gemma4'];
  return ['model-a', 'model-b'];
}

function handleChatGPT(path: string, method: string, store: ProviderStore, row: Row): Reply | null {
  const { chatgpt } = store;
  if (path.endsWith('/credentials')) return fail(409, 'sign_in_required');
  if (path.endsWith('/sign-in') && method === 'POST') {
    if (row.configured) return fail(409, 'already_signed_in');
    Object.assign(chatgpt, { state: 'waiting', polls: 0 });
  } else if (path.endsWith('/sign-in') && method === 'DELETE') {
    if (chatgpt.state === 'waiting') chatgpt.state = 'signed_out';
  } else if (path.endsWith('/account') && method === 'DELETE') {
    row.configured = false;
    chatgpt.state = 'signed_out';
  } else if (path.endsWith('/account')) {
    if (chatgpt.state === 'waiting' && ++chatgpt.polls >= 2) {
      Object.assign(chatgpt, { state: 'connected', email: 'mock@example.invalid', known: true });
      const [first] = modelsFor(row);
      Object.assign(row, { configured: true, default_model: first,
        default_model_capability: { ...model, id: first, request_id: first, display_name: first, ...takes(first) } });
    }
  } else return null;
  const { polls: _polls, ...account } = chatgpt;
  return ok(account);
}

export function handleProviders(path: string, method: string, body: Record<string, unknown>, store: ProviderStore, catalog: unknown[]): Reply | null {
  const find = (id: string) => store.rows.find((row) => row.id === id);
  if (path === '/api/providers/model-catalog/refresh' && method === 'POST') {
    return ok({ catalog_version: 2, catalog_verified_at: fixedTime });
  }
  if (path === '/api/providers' && method === 'GET') {
    return ok(structuredClone(store.rows.map((row) => (row.id === 'deepseek' ? { ...row, catalog } : row))));
  }
  if (path === '/api/providers/custom-profiles' && method === 'POST') {
    const url = String(body.base_url ?? '').trim().replace(/\/+$/, '');
    if (!/^https?:\/\/[^/?#\s]+/.test(url)) return fail(422, 'invalid_provider_configuration');
    store.versions += 1;
    const id = `custom:00000000-0000-4000-8000-${String(store.versions).padStart(12, '0')}`;
    const row: Row = {
      ...builtin(id, String(body.display_name ?? 'Custom'), String(body.default_model ?? 'default')),
      credential_required: false, base_url_configurable: true, base_url: url, source: 'user_config',
      selector_admission: 'pending', configuration_version: `v${store.versions}`,
    };
    store.rows.push(row);
    return ok({ provider_id: id, display_name: row.display_name, base_url: url, default_model: row.default_model, enabled: true,
      selector_admission: 'pending', configuration_version: row.configuration_version, source: 'user_config', created_at_utc: fixedTime });
  }
  const plan = path.startsWith('/api/providers/chatgpt/') && handleChatGPT(path, method, store, find('chatgpt')!);
  if (plan) return plan;
  // One call: make or reuse the connection (same address and label), keep the key, read the list.
  if (path === '/api/providers/connect' && method === 'POST') {
    const stepFail = (status: number, code: string, step: string) => ok({ detail: { code, step } }, status);
    const key = String(body.api_key ?? '');
    let row: Row | undefined;
    let made = false;
    if (typeof body.provider_id === 'string') {
      row = find(body.provider_id);
      const allowedCustom = Boolean(
        row && row.source === 'user_config' && row.id !== 'custom' && row.id.startsWith('custom:') && row.enabled !== false,
      );
      if (!row || (row.source !== 'builtin' && !allowedCustom)) return stepFail(422, 'invalid_provider_configuration', 'save');
    } else {
      const url = String(body.base_url ?? '').trim().replace(/\/+$/, '');
      if (!/^https?:\/\/[^/?#\s]+/.test(url) || (body.display_name !== undefined && !String(body.display_name).trim())) {
        return stepFail(422, 'invalid_provider_configuration', 'save');
      }
      const label = typeof body.catalog_id === 'string' ? body.catalog_id : null;
      row = store.rows.find((r) => r.source === 'user_config' && r.enabled !== false && r.base_url === url
        && (r.catalog_id ?? null) === label && (!body.display_name || r.display_name === String(body.display_name).trim()));
      if (row?.configured && key) return stepFail(409, 'connection_exists', 'save');
      if (!row) {
        store.versions += 1;
        row = {
          ...builtin(`custom:00000000-0000-4000-8000-${String(store.versions).padStart(12, '0')}`, String(body.display_name ?? 'Custom'), ''),
          credential_required: false, base_url_configurable: true, base_url: url, source: 'user_config', catalog_id: label,
          selector_admission: 'pending', configuration_version: `v${store.versions}`,
        };
        store.rows.push(row);
        made = true;
      }
    }
    // A key containing "bad" is one the service refuses: nothing is kept of this attempt.
    if (key.includes('bad')) {
      if (made) store.rows.splice(store.rows.indexOf(row), 1);
      return stepFail(401, 'credential_rejected', 'list');
    }
    if (row.credential_required && !row.configured && !key) {
      return stepFail(409, 'credential_missing', 'list');
    }
    const firstBuiltin = row.source === 'builtin' && row.configuration_version === null;
    if (firstBuiltin) row.configuration_version = `v${++store.versions}`;
    if (key) { row.configured = true; store.refused.delete(row.id); }
    const hasModel = !made && Boolean(row.default_model);
    const checked = firstBuiltin && hasModel;
    return ok({
      provider_id: row.id, models: row.id === 'deepseek' ? (catalog as { id: string }[]).map((m) => m.id) : modelsFor(row), models_listed: true,
      model_id: hasModel ? row.default_model : null,
      check: { ok: checked, code: checked ? 'ok' : hasModel ? 'not_checked' : 'model_selection_required' },
      configuration_version: row.configuration_version ?? null,
    });
  }
  const settings = /^\/api\/providers\/([^/]+)\/settings$/.exec(path);
  if (settings && method === 'PATCH') {
    const row = find(decodeURIComponent(settings[1]));
    if (!row) return fail(404, 'provider_not_found');
    row.visible_models = Array.isArray(body.visible_models) ? body.visible_models.filter((id): id is string => typeof id === 'string') : [];
    return ok({ provider_id: row.id, visible_models: row.visible_models });
  }
  const profile = /^\/api\/providers\/custom-profiles\/([^/]+)$/.exec(path);
  if (profile) {
    const row = find(profile[1]);
    if (!row || row.enabled === false) return fail(404, 'unknown_profile');
    if (method === 'DELETE') { row.enabled = false; row.configured = false; store.refused.delete(row.id); return ok({ provider_id: row.id, enabled: false, configured: false }); }
    if (method === 'PATCH') {
      // As the backend does: the admission goes with the expected version and nothing else; name, address and
      // model go on their own. A request mixing the two is refused.
      const admitting = 'selector_admission' in body || 'expected_configuration_version' in body;
      if (admitting) {
        const others = Object.keys(body).some((key) => key !== 'selector_admission' && key !== 'expected_configuration_version');
        if (typeof body.selector_admission !== 'string' || typeof body.expected_configuration_version !== 'string' || others) {
          return fail(422, 'invalid_provider_configuration');
        }
        if (body.expected_configuration_version !== row.configuration_version) return fail(409, 'configuration_changed');
      }
      if (typeof body.base_url === 'string') row.base_url = body.base_url.trim().replace(/\/+$/, '');
      if (typeof body.default_model === 'string') row.default_model = body.default_model;
      if (typeof body.display_name === 'string') row.display_name = body.display_name;
      if (typeof body.selector_admission === 'string') row.selector_admission = body.selector_admission;
      store.versions += 1;
      row.configuration_version = `v${store.versions}`;
      return ok({ provider_id: row.id, display_name: row.display_name, base_url: row.base_url, default_model: row.default_model, enabled: true,
        selector_admission: row.selector_admission, configuration_version: row.configuration_version, source: 'user_config', created_at_utc: fixedTime });
    }
  }
  const credentials = /^\/api\/providers\/([^/]+)\/credentials$/.exec(path);
  if (credentials) {
    const row = find(credentials[1]);
    if (!row) return fail(404, 'provider_not_found');
    if (method === 'POST') {
      row.configured = true;
      // The key itself is dropped here; only whether the service would refuse it is kept.
      if (String(body.api_key ?? '').includes('bad')) store.refused.add(row.id); else store.refused.delete(row.id);
      return ok({ provider_id: row.id, configured: true });
    }
    if (method === 'DELETE') { row.configured = false; store.refused.delete(row.id); return ok({ provider_id: row.id, configured: false }); }
  }
  const models = /^\/api\/providers\/([^/]+)\/models$/.exec(path);
  if (models && method === 'GET') {
    const row = find(models[1]);
    if (!row) return fail(404, 'provider_not_found');
    if (row.id === 'deepseek') {
      const ids = (catalog as Array<{ id: string }>).map((entry) => entry.id);
      return ok({
        provider_id: row.id,
        models: ids,
        catalog_version: Number(row.catalog_version ?? 1),
        catalog_verified_at: String(row.catalog_verified_at ?? fixedTime),
        catalog,
        cache_hit: false,
        discovery_status: 'live',
        preferred_model_id: (row.preferred_model_id as string | null) ?? ids[0] ?? null,
        id_only: false,
      });
    }
    if (row.credential_required && !row.configured) return fail(409, 'credential_missing');
    if (store.refused.has(row.id)) return fail(502, 'provider_unavailable');
    const ids = modelsFor(row);
    // A built-in given a catalog of its own (the drafting scenario's Gemini) answers with it.
    const own = Array.isArray(row.catalog) ? row.catalog as unknown[] : [];
    return ok({
      provider_id: row.id,
      models: ids,
      catalog_version: Number(row.catalog_version ?? 1),
      catalog_verified_at: String(row.catalog_verified_at ?? fixedTime),
      catalog: own.length ? own : ids.map((id) => ({ ...model, id, request_id: id, display_name: id, ...takes(id) })),
      cache_hit: false,
      discovery_status: 'live',
      preferred_model_id: (row.preferred_model_id as string | null) ?? ids[0] ?? null,
      id_only: !own.length,
    });
  }
  const check = /^\/api\/providers\/([^/]+)\/chat-check$/.exec(path);
  if (check && method === 'POST') {
    const row = find(check[1]);
    if (!row) return fail(404, 'provider_not_found');
    if (row.credential_required && !row.configured) return fail(409, 'credential_missing');
    if (store.refused.has(row.id)) return fail(401, 'credential_rejected');
    return ok({ ok: true, provider_id: row.id, model_id: body.model_id });
  }
  return null;
}
