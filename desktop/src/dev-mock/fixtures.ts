export const fixedTime = '2026-10-17T12:00:00.000Z';
export const model = {
  id: 'deepseek-chat', request_id: 'deepseek-chat', display_name: 'Mock Chat',
  lifecycle: 'stable', callable: true, source: 'manifest', thinking_control: null as null | Record<string, unknown>,
};
export const providers = [{
  id: 'deepseek', display_name: 'Mock DeepSeek', default_model: model.id,
  source: 'builtin', configured: true, credential_required: true, model_discovery: true,
  tasks: ['chat', 'compression', 'memory', 'models', 'title', 'translation'],
  parameters: ['reasoning_effort', 'temperature', 'tool_choice', 'tools'],
  structured_output: true, tools: true,
  base_url_configurable: false, base_url: null as string | null,
  catalog_version: 1, catalog_verified_at: fixedTime, default_model_capability: model,
  preferred_model_id: model.id as string | null, catalog: [model], enabled: true,
  selector_admission: 'admitted', configuration_version: null as string | null,
  catalog_id: null as string | null, visible_models: null as string[] | null,
}];
export type SearchPoolId = 'tinyfish' | 'exa' | 'tavily' | 'firecrawl' | 'gemini_native';
export type OpenSearchId = 'tavily' | 'firecrawl';
export const isOpen = (id: SearchPoolId): id is OpenSearchId => id === 'tavily' || id === 'firecrawl';
export const firstOpen = (order: readonly SearchPoolId[]): OpenSearchId => order.find(isOpen) ?? 'tavily';
const allowance = (unit: 'requests' | 'credits', period: 'day' | 'month', quota: number | null, cost = 1) => ({
  unit, cost_per_call: cost, period, quota, used_local: null as number | null, resets_at: null as string | null,
  exhausted_until: null as string | null,
});
const service = (id: SearchPoolId, label: string, docs_url: string, hint: string, retains_queries: boolean,
  search: ReturnType<typeof allowance> | null, fetch: ReturnType<typeof allowance> | null, shared_allowance = false) => ({
  id, label, configured: false, available: true, docs_url, hint, retains_queries, shared_allowance,
  sends_to: null as string | null, search, fetch,
});
/** GET /api/search/settings in the contract's shape, opened as the backend opens it: the model's own search is not. */
export const searchSettings = {
  enabled: true,
  active_provider: 'tavily' as OpenSearchId,
  provider: 'tavily' as SearchPoolId,
  fallback: null as string | null,
  fallback_note: '按顺序试已配好的搜索服务，一家没结果或出错就换下一家。',
  order: ['tinyfish', 'exa', 'tavily', 'firecrawl', 'gemini_native'] as SearchPoolId[],
  providers: {
    tinyfish: service('tinyfish', 'TinyFish', 'https://agent.tinyfish.ai/api-keys', '搜索每天免费 12,000 次、每分钟 30 次；读网页每天免费 1,000 个网址。每天 0 点（UTC）重置。', false,
      allowance('requests', 'day', 12000), allowance('requests', 'day', 1000)),
    exa: service('exa', 'Exa', 'https://dashboard.exa.ai/api-keys', '免费层没有零留存，查询可能被 Exa 保留；账户绑卡后超额会扣费。', true,
      allowance('requests', 'month', 1400), null),
    tavily: service('tavily', 'Tavily', 'https://app.tavily.com/home', '搜索和读网页共用每月 1,000 credits；账户绑卡后超额会扣费，免费额度按官方控制台为准。', false,
      allowance('credits', 'month', 1000), allowance('credits', 'month', 1000), true),
    firecrawl: service('firecrawl', 'Firecrawl', 'https://www.firecrawl.dev/app/api-keys', '搜索和读网页共用每月 1,000 credits：搜一次扣 2，读一页扣 1；免费额度按官方控制台为准。', false,
      allowance('credits', 'month', 1000, 2), allowance('credits', 'month', 1000), true),
    gemini_native: service('gemini_native', 'Gemini 自带搜索', 'https://aistudio.google.com/apikey', '用 Gemini 的密钥，每月 5,000 次免费，用完就停在免费池。', false,
      allowance('requests', 'month', 5000), null),
  },
  keyless_fallback: { enabled: false, available: true, scope: 'no_key_only' as const, sends_to: 'tavily' as const, retains_queries: true as const },
  deepseek_search_fallback: { enabled: false, visible: true, available: true, sends_to: 'deepseek' as const },
  model_native_paid_fallback: { enabled: false, available: false },
  configured: false,
};

export function withUsage(search: typeof searchSettings) {
  const copy = structuredClone(search);
  const now = new Date(fixedTime);
  const day = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1)).toISOString();
  const month = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 1)).toISOString();
  for (const row of Object.values(copy.providers)) {
    for (const allowance of [row.search, row.fetch]) {
      if (!allowance) continue;
      allowance.used_local ??= 0;
      allowance.resets_at ??= allowance.period === 'day' ? day : month;
    }
  }
  return copy;
}
const LOOKUP_ASKED = /搜一下|查一下|搜索一下|调查一下|\bsearch\b|\blook up\b/i;

export function mockLookup(content: string, search: typeof searchSettings, turnId: string) {
  if (!search.enabled || !LOOKUP_ASKED.test(content)) return null;
  const keyed = search.order.find((id) => id !== 'gemini_native' && search.providers[id].configured);
  const via = keyed ? search.providers[keyed].label : search.deepseek_search_fallback.enabled ? 'DeepSeek' : null;
  if (!via) {
    const reason = search.deepseek_search_fallback.visible ? 'enable_deepseek_search' : 'add_search_key';
    return { reason, sheet: null };
  }
  const query = content.trim();
  return {
    reason: null,
    sheet: {
      id: `sheet_${turnId}_1`, no: 1, title: query, kind: 'sources' as const, query, via, untrusted: true as const,
      items: [
        { title: '示例来源：公开资料一则', site: 'example.org', url: 'https://example.org/notes/1', excerpt: '这是 dev-mock 给出的示例摘录。', date: '2026-10-16' },
        { title: '只给文字的来源', site: 'example.invalid', url: 'javascript:alert(1)', excerpt: '地址不是 http(s)，只显示文字。' },
      ],
    },
  };
}


/** Try `id` before the other open services, as the backend's `active_provider` alias does. */
export function promote(search: typeof searchSettings, id: OpenSearchId) {
  const slots = search.order.flatMap((item, index) => (isOpen(item) ? [index] : []));
  const ranked = [id, ...slots.map((index) => search.order[index]).filter((item) => item !== id)];
  slots.forEach((slot, index) => { search.order[slot] = ranked[index]; });
  search.active_provider = search.provider = id;
}

export const voiceInputSettings = () => ({
  local_model: {
    id: 'sensevoice-small-int8' as const, state: 'absent' as 'absent' | 'downloading' | 'ready' | 'failed',
    runtime: 'available' as 'available' | 'missing',
    size_bytes: 163 * 1024 * 1024, downloaded_bytes: 0, error: null as string | null, manual_path: null as string | null,
  },
  deepseek_asr_fallback: { enabled: false, visible: true, available: true, sends_to: 'deepseek' as const },
});

const VISION_MODELS = /gemini|gpt-4|gpt-5|gpt-6|claude|vl|vision|deepseek-flash|deepseek-v4-flash/i;

/** GET /api/capabilities: the mock's guess from the model name; the backend reads the models.dev snapshot. */
export const OPT_IN_CAPABILITIES = ['vision', 'ocr', 'web_search', 'web_fetch'] as const;

/** `compatible`: a custom profile, whose ungated abilities stay off until `chosen` turns them on (as the backend). */
export function capabilityManifest(providerId: string, modelId: string, search: typeof searchSettings,
  optIn: { compatible: boolean; chosen: (capability: string) => boolean } = { compatible: false, chosen: () => false }) {
  const manifest = guessedManifest(providerId, modelId, search);
  for (const name of OPT_IN_CAPABILITIES) {
    const found = manifest.capabilities[name];
    if (!optIn.compatible || found.gate !== 'unverified' || (found.state !== 'ready' && found.state !== 'via')) continue;
    const enabled = optIn.chosen(name);
    found.opt_in = { required: true, enabled };
    if (!enabled) { found.state = 'off'; found.reason = 'opt_in_required'; }
  }
  return manifest;
}

function guessedManifest(providerId: string, modelId: string, search: typeof searchSettings) {
  const entry = (state: 'ready' | 'via' | 'off' | 'unavailable', reason: string | null, sendsTo: string[] = [],
    gate: 'verified' | 'unverified' | 'not_applicable' = 'unverified') =>
    ({ state, gate, sends_to: sendsTo, reason: reason as string | null, opt_in: { required: false, enabled: false } });
  const vision = VISION_MODELS.test(modelId);
  const keyed: string[] = search.order.filter((id) => search.providers[id].configured && id !== 'gemini_native');
  const after = [
    ...(!keyed.length && search.keyless_fallback.enabled ? ['tavily'] : []),
    ...(search.deepseek_search_fallback.visible && search.deepseek_search_fallback.enabled ? ['deepseek'] : []),
  ];
  const searchVia = [...keyed, ...after];
  const fetchVia = [...keyed.filter((id) => id === 'tinyfish' || id === 'tavily'), ...after];
  const lookup = (via: string[]) => (!search.enabled ? entry('off', 'search_disabled', [], 'not_applicable')
    : via.length ? entry('ready', null, via, 'not_applicable') : entry('off', 'no_search_key', [], 'not_applicable'));
  return {
    provider_id: providerId,
    model: modelId,
    model_supports: { image_input: vision, pdf_input: vision, source: 'models_dev' as const },
    capabilities: {
      vision: vision ? entry('ready', null) : entry('off', 'model_text_only'),
      ocr: vision ? entry('off', 'model_reads_images') : entry('via', null, ['deepseek']),
      web_search: lookup(searchVia),
      web_fetch: lookup(fetchVia),
      voice_input: entry('off', 'model_absent', [], 'not_applicable'),
      sheets: entry('ready', null, [], 'not_applicable'),
    },
  };
}
