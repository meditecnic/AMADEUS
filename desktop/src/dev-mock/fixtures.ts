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
export const searchSettings = {
  active_provider: 'tavily' as 'tavily' | 'firecrawl',
  providers: {
    tavily: {
      id: 'tavily', label: 'Tavily', configured: false,
      docs_url: 'https://app.tavily.com/home',
      hint: '面向 AI 检索；免费额度按官方控制台为准。',
    },
    firecrawl: {
      id: 'firecrawl', label: 'Firecrawl', configured: false,
      docs_url: 'https://www.firecrawl.dev/app/api-keys',
      hint: 'Search + 页面内容抽取；免费额度按官方控制台为准。',
    },
  },
  fallback: null as string | null,
  fallback_note: '请至少配置一个搜索提供商并设为当前使用。',
  configured: false,
  provider: 'tavily' as 'tavily' | 'firecrawl',
};
