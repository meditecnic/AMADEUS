import { mockMemoryForTurn } from './chatMemory';
import { createAssetPackStore, handleAssetPack, type AssetPackRequestMeta } from './assetPackMock';
import {
  bindMockAttachments,
  copyMockAttachments,
  eraseMockAttachments,
  handleAttachments,
  type MockAttachment,
  type StoredMockAttachment,
} from './attachments';
import { createDataStore, dataUnavailable, handleData, type Reply } from './data';
import {
  capabilityManifest, firstOpen, fixedTime, isOpen, mockLookup, model, promote, searchSettings, withUsage,
  type OpenSearchId, type SearchPoolId,
} from './fixtures';
import { createMemoryStore, handleMemory } from './memory';
import { createProviderStore, handleProviders, modelsFor } from './providers';
import { brokenReplies, scenarios, selectScenario, type Scenario } from './scenarios';
import { createDraftingStore, type Script } from './drafting';
import { createEstimates } from './estimates';
import type { ReplyEnding } from '../protocol.generated';
import type { Sheet } from '../workstation/stage2/types';
import { createVoiceInput, type VoiceInputOptions } from './voice';
import { draftingGemini, draftingSearch, draftingSeed } from './drafting-fixture';

export type Frame = Record<string, unknown>;
const RECORDED_DELAY_MS = 1500;
const DRAWING_STEPS = 12;
type HistoryMessage = {
  id?: number;
  turn_id?: string;
  role: string;
  content: string;
  translation?: string;
  attachments?: MockAttachment[];
  sheets?: Sheet[];
  ending?: ReplyEnding;
  showed?: ReturnType<ReturnType<typeof createEstimates>['tell']>;
};
type Conversation = {
  id: string; title: string; title_source: string; is_default: boolean; is_pinned: boolean;
  provider_id: string; model_id: string; identity_mode: string; last_active_at: string; created_at: string;
  messages: HistoryMessage[];
};
type MockTurn = {
  replacing?: HistoryMessage;
  id: string;
  worldline: 'steins_gate' | 'beta';
  conversation: Conversation;
  content: string;
  attachmentIds?: string[];
  queued: boolean;
  generation?: number;
  cancelled?: boolean;
  hidden?: boolean;
  reported?: boolean;
  /** drafting: her reply, picked when the line arrived (drafting.ts). */
  script?: Script;
  /** together: the line only shows her the sheets. */
  shows?: boolean;
  /** When the sheets of the script are all drawn. */
  drawn?: boolean;
  /** Her reply as far as it is said, and its sentences; once it has ended, the stored one. */
  reply?: HistoryMessage;
  said?: Said[];
  stopped?: boolean;
  /** The line that came next broke into it. */
  cut?: Cut;
};
/** A sentence, and whether its subtitle is there. */
type Said = { ja: string; zh: string; subtitled?: boolean };
type Cut = { turn_id: string; said?: number; heard?: number };
const readCut = (value: unknown): Cut | null | 'invalid' => {
  if (value === undefined) return null;
  const cut = value as Cut;
  const count = (item: unknown) => item === undefined || (Number.isInteger(item) && Number(item) >= 0);
  return cut && typeof cut.turn_id === 'string' && cut.turn_id && count(cut.said) && count(cut.heard) ? cut : 'invalid';
};
const ok = (body: unknown, status = 200): Reply => ({ status, body });
const fail = (status: number, code: string): Reply => ok({ detail: { code } }, status);
const worldlineOf = (value: unknown) => value === 'beta' ? 'beta' : 'steins_gate';
const MAX_USER_MESSAGE_LENGTH = 8000;
const withSheets = (sheets: Sheet[]) => (sheets.length ? { sheets } : {});
const summary = ({ messages: _messages, ...conversation }: Conversation) => ({ ...conversation });

/** Synthesize a tiny valid silent PCM WAV (mono 16-bit) as base64 for dev-mock replay. */
function makeMockSilentWavBase64(durationSec = 0.8, sampleRate = 16000): string {
  const numSamples = Math.round(sampleRate * durationSec);
  const dataSize = numSamples * 2;
  const buf = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buf);
  const writeStr = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i += 1) view.setUint8(offset + i, s.charCodeAt(i));
  };
  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, 'data');
  view.setUint32(40, dataSize, true);
  const bytes = new Uint8Array(buf);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  return btoa(binary);
}
const MOCK_WAV_B64 = makeMockSilentWavBase64(0.8);
const SILENT_WAV_CACHE = new Map<number, string>();
function replayWavFor(durationSec?: number): string {
  if (!durationSec) return MOCK_WAV_B64;
  let cached = SILENT_WAV_CACHE.get(durationSec);
  if (!cached) {
    cached = makeMockSilentWavBase64(durationSec, 8000);
    SILENT_WAV_CACHE.set(durationSec, cached);
  }
  return cached;
}

/** Stands in for her voice: a soft tone that rises and falls as long as the sentence would take to say. */
const TONES = new Map<string, string>();
function toneFor(text: string): string {
  const known = TONES.get(text);
  if (known) return known;
  const rate = 8000;
  const samples = Math.round(rate * Math.max(0.6, Array.from(text).length * 0.14));
  const view = new DataView(new ArrayBuffer(44 + samples * 2));
  const header = atob(makeMockSilentWavBase64(0, rate));
  for (let i = 0; i < 44; i += 1) view.setUint8(i, header.charCodeAt(i));
  view.setUint32(4, 36 + samples * 2, true);
  view.setUint32(40, samples * 2, true);
  for (let i = 0; i < samples; i += 1) {
    const t = i / rate;
    const edge = Math.min(1, i / 400, (samples - i) / 400);
    const level = 0.12 * edge * (0.55 + 0.45 * Math.sin(2 * Math.PI * 3.5 * t));
    view.setInt16(44 + i * 2, Math.round(32767 * level * Math.sin(2 * Math.PI * 220 * t)), true);
  }
  let binary = '';
  for (let i = 0; i < view.byteLength; i += 1) binary += String.fromCharCode(view.getUint8(i));
  const tone = btoa(binary);
  TONES.set(text, tone);
  return tone;
}

export function createMockRuntime(options: { assetPackMovable?: boolean; voice?: VoiceInputOptions } = {}) {
  const clients = new Map<string, {
    memory: ReturnType<typeof createMemoryStore>;
    conversations: Map<string, Conversation[]>;
    selectedConversations: Map<string, string>;
    search: typeof searchSettings;
    data: ReturnType<typeof createDataStore>;
    providers: ReturnType<typeof createProviderStore>;
    assetPack: ReturnType<typeof createAssetPackStore>;
    busyConversations: Set<string>;
    sealedConversations: Map<string, 'delete' | 'forget'>;
    regenerate: Map<string, (turn: MockTurn) => boolean>;
    erasers: Set<(conversationId: string) => void>;
    savedVoices: Map<string, Frame[]>;
    replayCache: Map<string, 'original' | 'synthesized'>;
    attachments: Map<string, StoredMockAttachment[]>;
    nextMessageId: number;
    drafting: ReturnType<typeof createDraftingStore>;
    estimates: ReturnType<typeof createEstimates>;
    voice: ReturnType<typeof createVoiceInput>;
    trial: { available: boolean; persona: 'grounded' | 'usual'; old_talk: boolean; pacing: boolean };
  }>();
  const manifestFor = (current: { search: typeof searchSettings; voice: ReturnType<typeof createVoiceInput> }, providerId: string, modelId: string) => {
    const manifest = capabilityManifest(providerId, modelId, current.search);
    manifest.capabilities.voice_input = current.voice.capability();
    return manifest;
  };
  let counter = 0;

  function state(name: string, client: string) {
    const key = JSON.stringify([client, name]);
    let current = clients.get(key);
    if (!current) {
      current = {
        memory: createMemoryStore(scenarios[name].memory),
        conversations: new Map(),
        selectedConversations: new Map(),
        search: scenarios[name].drafting ? draftingSearch() : structuredClone(searchSettings),
        providers: createProviderStore(scenarios[name].drafting ? { gemini: draftingGemini } : undefined),
        assetPack: createAssetPackStore(options.assetPackMovable ?? true),
        // The passcode lives with the client, so setting one on the system page holds at the next login
        data: createDataStore(scenarios[name].data, scenarios[name].login.passcodeSet ? scenarios[name].login.password : null),
        busyConversations: new Set(),
        sealedConversations: new Map(),
        regenerate: new Map(),
        erasers: new Set(),
        savedVoices: new Map(),
        replayCache: new Map(),
        attachments: new Map(),
        nextMessageId: 100,
        drafting: createDraftingStore(scenarios[name].drafting ? draftingSeed : {}),
        estimates: createEstimates(),
        voice: createVoiceInput(Date.now, options.voice),
        trial: { available: Boolean(scenarios[name].trial), persona: scenarios[name].trial ? 'grounded' : 'usual', old_talk: true, pacing: true },
      };
      clients.set(key, current);
    }
    return current;
  }

  function conversations(name: string, client: string, session: string, worldline: string) {
    const clientState = state(name, client);
    const scopes = clientState.conversations;
    const key = JSON.stringify([session, worldline]);
    let rows = scopes.get(key);
    if (!rows) {
      const listed = scenarios[name].conversations.filter(row => row.worldline === worldline);
      rows = listed.map((row, index) => ({
        ...makeConversation(row.identity_mode), id: row.id, title: row.title,
        model_id: row.model_id ?? model.id,
        // listed newest first: the first row was opened last
        created_at: new Date(Date.parse(fixedTime) - (index + 1) * 3_600_000).toISOString(),
        messages: structuredClone(row.messages).map((msg: HistoryMessage) => ({
          ...msg,
          id: msg.id ?? ++clientState.nextMessageId,
          ...(msg.role === 'assistant' ? withSheets(clientState.drafting.sheetsOf(row.id, msg.turn_id)) : {}),
        })),
      }));
      scopes.set(key, rows);
    }
    return rows;
  }

  function makeConversation(identityMode = 'okabe'): Conversation {
    return {
      id: `mock-conversation-${++counter}`, title: '新会话', title_source: 'auto',
      is_default: false, is_pinned: false, provider_id: 'deepseek', model_id: model.id,
      identity_mode: identityMode, last_active_at: fixedTime, created_at: new Date().toISOString(), messages: [],
    };
  }

  function rest(
    url: URL,
    method: string,
    body: Frame = {},
    client = 'default',
    cookies = '',
    meta?: AssetPackRequestMeta,
  ): Reply {
    const reply = respond(url, method, body, client, cookies, meta);
    const path = decodeURIComponent(url.pathname);
    const delay = scenarios[selectScenario(url, cookies)].delays.find(item => item.method === method && path.startsWith(item.pathPrefix));
    return delay ? { ...reply, delayMs: delay.ms } : reply;
  }

  function respond(
    url: URL,
    method: string,
    body: Frame,
    client: string,
    cookies: string,
    meta?: AssetPackRequestMeta,
  ): Reply {
    const name = selectScenario(url, cookies);
    const scenario = scenarios[name];
    const path = decodeURIComponent(url.pathname);
    const scriptedError = scenario.errors.find(error => error.method === method && path.startsWith(error.pathPrefix));
    if (scriptedError) return ok(scriptedError.body, scriptedError.status);

    // Data, passcode, usage, export, location, diagnostics; a corrupt store closes the rest.
    const clientState = state(name, client);
    const data = clientState.data;
    const unavail = dataUnavailable(data, path);
    if (unavail) return unavail;
    if (
      data.status === 'corrupt' &&
      ((path === '/api/data/asset-pack/install' && method === 'POST') ||
        (path === '/api/data/asset-pack' && method === 'DELETE'))
    ) {
      return fail(409, 'data_unavailable');
    }
    const handled = handleAssetPack(url, method, body, clientState.assetPack, meta) ?? handleData(url, method, body, data);
    if (handled) return handled;
    // Passcode login. No passcode by default; `login.passcodeSet` makes the scenario's password the passcode.
    if (path === '/api/auth/login' && method === 'POST') {
      const value = typeof body.passcode === 'string' ? body.passcode : null;
      const egg = value !== null && value.normalize('NFKD').replace(/\p{M}/gu, '').trim().toLowerCase().replace(/\s+/g, ' ') === 'gott wurfelt nicht';
      const accepted = !scenario.login.forceFailure && (data.passcode === null || value === data.passcode);
      return accepted ? ok({ status: 'success', easter_egg: egg }) : ok({ detail: { code: 'invalid_passcode' } }, 401);
    }
    if (path === '/health') return ok({ status: 'ok' });
    if (path === '/health/dependencies') {
      return ok({
        status: 'degraded',
        dependencies: {
          database: { ok: true },
          soul: { ok: true },
          embedding: { ok: true },
          search: { ok: false },
          stt: { ok: false },
          tts: { ok: false },
          diagnostics: { state: 'ready', ok: true },
        },
      });
    }
    if (path.startsWith('/api/providers')) {
      const reply = handleProviders(path, method, body, state(name, client).providers, scenario.models);
      if (reply) return reply;
    }
    if (path === '/api/search/settings') {
      const search = state(name, client).search;
      if (method === 'PATCH') {
        const active = body.active_provider as OpenSearchId | undefined;
        if (Array.isArray(body.order)) {
          const order = body.order as SearchPoolId[];
          if ([...order].sort().join() !== [...searchSettings.order].sort().join()) return fail(422, 'invalid_order');
          if (active && active !== firstOpen(order)) return fail(422, 'invalid_order');
          search.order = order;
          search.active_provider = search.provider = firstOpen(order);
        }
        if (active) promote(search, active);
        if (typeof body.enabled === 'boolean') search.enabled = body.enabled;
        for (const toggle of ['keyless_fallback', 'deepseek_search_fallback'] as const) {
          if (typeof body[toggle] === 'boolean') search[toggle].enabled = body[toggle] as boolean;
        }
      }
      return method === 'GET' || method === 'PATCH' ? ok(withUsage(search)) : fail(405, 'method_not_allowed');
    }
    // Credentials are never retained, echoed, or sent to a real service.
    if (path === '/api/search/credential' && (method === 'PUT' || method === 'DELETE')) {
      const search = state(name, client).search;
      const raw = method === 'PUT' ? body.provider : url.searchParams.get('provider');
      const provider = (['tinyfish', 'exa', 'tavily', 'firecrawl'] as const).find((id) => id === raw) ?? 'tavily';
      if (method === 'DELETE') {
        search.providers[provider].configured = false;
        const next = search.order.find((id) => isOpen(id) && search.providers[id].configured);
        if (search.active_provider === provider && next) promote(search, next as OpenSearchId);
      } else if (typeof body.api_key === 'string' && body.api_key.trim()) {
        search.providers[provider].configured = true;
        if (isOpen(provider) && !search.providers[search.active_provider].configured) promote(search, provider);
      }
      search.configured = Object.values(search.providers).some((row) => row.configured);
      return ok({ ...withUsage(search), provider, configured: search.providers[provider].configured });
    }
    if (path === '/api/capabilities' && method === 'GET') {
      const providerId = url.searchParams.get('provider_id') ?? '';
      const modelId = url.searchParams.get('model') ?? '';
      if (!providerId || !modelId) return fail(422, 'provider_and_model_required');
      return ok(manifestFor(state(name, client), providerId, modelId));
    }
    const voice = state(name, client).voice;
    if (path === '/api/trial/options') {
      const options = state(name, client).trial;
      if (method === 'PATCH') {
        if (!options.available) return fail(404, 'not_a_trial_copy');
        Object.assign(options, body);
      }
      return ok({ ...options });
    }
    if (path === '/api/voice/output' && method === 'GET') return ok(voice.output.read());
    if (path === '/api/voice/output/import' && method === 'POST') {
      const result = voice.output.importFolder(String(body.source_path ?? ''));
      return result.status === 200 ? ok(result.body) : fail(result.status, result.code);
    }
    if (path === '/api/voice/output/sample' && method === 'POST') {
      if (!voice.output.read().references.neutral) return fail(409, 'no_reference');
      const raw = Uint8Array.from(atob(makeMockSilentWavBase64(0.4, 8000)), (char) => char.charCodeAt(0));
      return { status: 200, body: null, raw, headers: { 'Content-Type': 'audio/wav' } };
    }
    if (path === '/api/voice/input') {
      if (method === 'GET') return ok(voice.read());
      if (method !== 'PATCH') return fail(405, 'method_not_allowed');
      const enabled = body.deepseek_asr_fallback;
      if (enabled === undefined || enabled === null) return ok(voice.read());
      return typeof enabled === 'boolean' ? ok(voice.setFallback(enabled)) : fail(422, 'invalid_voice_input_settings');
    }
    if (path === '/api/voice/input/model/download' && method === 'POST') {
      const started = voice.download();
      return started.status === 409 ? fail(409, 'voice_model_ready') : ok(started.body, 202);
    }
    if (path === '/api/worldlines/summary') {
      if (method !== 'GET') return fail(405, 'method_not_allowed');
      const sessionId = url.searchParams.get('session_id')?.trim();
      if (!sessionId) return fail(422, 'session_id_required');
      const result: Record<string, { conversations: number; memories: number; last_active_at: string | null }> = {};
      for (const wl of ['steins_gate', 'beta'] as const) {
        const convRows = conversations(name, client, sessionId, wl);
        let memories = 0;
        for (const mode of ['self', 'okabe'] as const) {
          const memScope = clientState.memory.scope(JSON.stringify([sessionId, wl, mode]), wl);
          memories += memScope.facts.length + memScope.experiences.length;
        }
        const lastActiveAt = convRows.map(row => row.last_active_at || '').filter(Boolean).sort().pop() ?? null;
        result[wl] = {
          conversations: convRows.length,
          memories,
          last_active_at: lastActiveAt,
        };
      }
      return ok(result);
    }
    if (path.startsWith('/api/memory/')) return handleMemory(url, method, body, state(name, client).memory)!;
    if (!path.startsWith('/api/conversations') && !path.startsWith('/api/saved-voices')) return fail(404, 'mock_route_not_found');

    const session = String(body.session_id ?? url.searchParams.get('session_id') ?? 'default');
    const worldline = worldlineOf(body.worldline ?? url.searchParams.get('worldline'));
    const rows = conversations(name, client, session, worldline);
    if (path.startsWith('/api/saved-voices')) {
      const scope = JSON.stringify([session, worldline]);
      const saved = clientState.savedVoices.get(scope) ?? [];
      const voiceBytes = () => atob(replayWavFor(scenario.replayDurationSec)).length;
      clientState.savedVoices.set(scope, saved);
      const cid = url.searchParams.get('conversation_id');
      const mid = url.searchParams.get('message_id');
      if (path === '/api/saved-voices') {
        const items = saved.filter(row => (cid === null || row.conversation_id === cid)
          && (mid === null || row.message_id === Number(mid)));
        if (method === 'GET') return ok({ count: items.length, items });
        if (method !== 'POST') return fail(405, 'method_not_allowed');
        if (cid === null || mid === null) return fail(422, 'invalid_request');
        if (items.length) return ok(items[0]);
        const conversation = rows.find(row => row.id === cid);
        const message = conversation?.messages.find(msg => msg.id === Number(mid) && msg.role === 'assistant');
        if (!conversation || !message) return fail(404, 'message_not_found');
        const cacheKey = `${cid}:${mid}`;
        const source = clientState.replayCache.get(cacheKey) ?? 'synthesized';
        clientState.replayCache.set(cacheKey, source);
        const item = {
          id: `voice-${++counter}`, conversation_id: cid, conversation_title: conversation.title,
          message_id: message.id, worldline, identity_mode: conversation.identity_mode,
          ja: message.content.replace(/\[EMO:[^\]]+\]/gi, '').trim(), zh: message.translation ?? '',
          spoken_at: conversation.last_active_at, saved_at: new Date().toISOString(), source,
        };
        saved.unshift(item);
        data.savedVoiceBytes += voiceBytes();
        return ok(item);
      }
      const match = path.match(/^\/api\/saved-voices\/([^/]+)(\/audio)?$/);
      const index = saved.findIndex(row => row.id === match?.[1]);
      if (!match || index < 0) return fail(404, 'saved_voice_not_found');
      if (match[2] && method === 'GET') return ok({ segments: [replayWavFor(scenario.replayDurationSec)] });
      if (!match[2] && method === 'DELETE') {
        saved.splice(index, 1);
        data.savedVoiceBytes -= voiceBytes();
        return ok({ deleted: true });
      }
      return fail(405, 'method_not_allowed');
    }
    if (path === '/api/conversations') {
      const sealed = state(name, client).sealedConversations;
      if (method === 'GET') {
        const query = url.searchParams.get('query')?.trim().toLowerCase();
        if (!query) {
          const owner = JSON.stringify([url.searchParams.get('session_id'), url.searchParams.get('worldline')]);
          const selected = state(name, client).selectedConversations.get(owner);
          return ok(rows.filter(row => sealed.get(row.id) !== 'delete').sort((a, b) => Number(b.is_pinned) - Number(a.is_pinned))
            .map(row => ({ ...summary(row), is_selected: row.id === selected })));
        }
        return ok(rows.flatMap(row => {
          if (sealed.has(row.id)) return [];
          const hit = [...row.messages].reverse()
            .filter(msg => ['user', 'assistant'].includes(msg.role))
            .flatMap(msg => [msg.content, msg.translation])
            .find(text => text?.toLowerCase().includes(query));
          if (!hit) return row.title.toLowerCase().includes(query) ? [summary(row)] : [];
          const pos = hit.toLowerCase().indexOf(query);
          const start = Math.max(0, pos - 10);
          const end = pos + Math.min(48, query.length) + 20;
          const excerpt = (start ? '…' : '') + hit.slice(start, end) + (end < hit.length ? '…' : '');
          return [{ ...summary(row), match_snippet: excerpt }];
        }));
      }
      if (method === 'POST') {
        const conversation = makeConversation(body.identity_mode === 'self' ? 'self' : 'okabe');
        conversation.provider_id = String(body.provider_id ?? 'deepseek');
        conversation.model_id = String(body.model_id ?? model.id);
        if (body.reuse_empty && !body.title) {
          const existing = rows.find(row => row.identity_mode === conversation.identity_mode
            && row.title_source === 'auto' && row.title === '新会话' && !row.is_pinned && !row.messages.length
            && !clientState.attachments.get(row.id)?.length && !sealed.has(row.id) && !clientState.busyConversations.has(row.id));
          if (existing) {
            Object.assign(existing, {
              provider_id: conversation.provider_id, model_id: conversation.model_id, last_active_at: conversation.last_active_at,
            });
            rows.unshift(...rows.splice(rows.indexOf(existing), 1));
            return ok(summary(existing), 201);
          }
        }
        rows.unshift(conversation);
        return ok(summary(conversation), 201);
      }
      return fail(405, 'method_not_allowed');
    }
    const usingProvider = (providerId: unknown) => (['steins_gate', 'beta'] as const)
      .flatMap((line) => conversations(name, client, session, line)).filter(row => row.provider_id === providerId);
    if (path === '/api/conversations/count' && method === 'GET') {
      return ok({ count: usingProvider(url.searchParams.get('provider_id')).length });
    }
    if (path === '/api/conversations/move-runtime' && method === 'POST') {
      const using = usingProvider(body.from_provider_id);
      for (const row of using) Object.assign(row, { provider_id: String(body.provider_id), model_id: String(body.model_id ?? model.id) });
      return ok({ moved: using.length });
    }
    const replayMatch = path.match(/^\/api\/conversations\/([^/]+)\/messages\/(\d+)\/replay$/);
    if (replayMatch && method === 'POST') {
      const conversation = rows.find(row => row.id === replayMatch[1]);
      if (!conversation) return fail(404, 'conversation_not_found');
      const msgId = Number(replayMatch[2]);
      const targetMsg = conversation.messages.find((msg) => msg.id === msgId);
      if (!targetMsg || targetMsg.role !== 'assistant') return fail(404, 'message_not_found');
      const replayWav = replayWavFor(scenario.replayDurationSec);
      const cacheKey = `${conversation.id}:${msgId}`;
      const existing = clientState.replayCache.get(cacheKey);
      if (existing) {
        return ok({ message_id: msgId, source: existing, cached: true, segments: [replayWav] });
      }
      clientState.replayCache.set(cacheKey, 'synthesized');
      return { ...ok({ message_id: msgId, source: 'synthesized', cached: false, segments: [replayWav] }), delayMs: 120 };
    }
    const estimateReply = clientState.estimates.handle(path, method, body, rows);
    if (estimateReply) return estimateReply;
    const attachmentReply = handleAttachments(path, method, url, rows, clientState, meta);
    if (attachmentReply) return attachmentReply;
    const regenerate = path.match(/^\/api\/conversations\/([^/]+)\/regenerate$/);
    if (regenerate && method === 'POST') {
      const conversation = rows.find(row => row.id === regenerate[1]);
      if (typeof body.message_id !== 'number' || !Number.isInteger(body.message_id)
        || body.message_id < 1 || Object.keys(body).length !== 1) return fail(422, 'stale_message');
      if (!conversation) return fail(404, 'stale_message');
      if (clientState.busyConversations.has(conversation.id) || clientState.sealedConversations.has(conversation.id)) {
        return fail(409, 'turn_busy');
      }
      const [user, target] = conversation.messages.slice(-2);
      if (user?.role !== 'user' || target?.role !== 'assistant' || target.id !== body.message_id) {
        return fail(409, 'stale_message');
      }
      const enqueue = clientState.regenerate.get(session);
      if (!enqueue) return fail(501, 'not_open');
      const id = `regen-${conversation.id}-${++counter}`;
      if (!enqueue({ id, worldline, conversation, content: user.content, replacing: target, queued: false, reported: true })) {
        return fail(409, 'stale_message');
      }
      return ok({ turn_id: id }, 202);
    }
    const match = path.match(/^\/api\/conversations\/([^/]+)(?:\/(messages|forget|truncate))?$/);
    const conversation = rows.find(row => row.id === match?.[1]);
    if (!conversation || !match) return fail(404, 'conversation_not_found');
    if (match[2] === 'messages' && method === 'GET') return ok(structuredClone(conversation.messages));
    const truncating = match[2] === 'truncate' && method === 'POST';
    const removing = (match[2] === 'forget' && method === 'POST') || (!match[2] && method === 'DELETE');
    if (truncating && clientState.busyConversations.has(conversation.id)) return fail(409, 'conversation_busy');
    if ((truncating || removing) && clientState.sealedConversations.has(conversation.id)) {
      return fail(409, 'conversation_erasure_pending');
    }
    if (removing) {
      clientState.erasers.forEach((erase) => erase(conversation.id));
      clientState.estimates.erase(conversation.id);
      if (scenarios[name].erasureStuck) {
        clientState.sealedConversations.set(conversation.id, match[2] === 'forget' ? 'forget' : 'delete');
        return fail(409, 'conversation_erasure_pending');
      }
    }
    if (truncating) {
      const fromId = Number(body.from_message_id);
      const expectedLastId = Number(body.expected_last_message_id);
      const lastId = conversation.messages.length ? Number(conversation.messages[conversation.messages.length - 1].id ?? 0) : 0;
      if (lastId !== expectedLastId) return fail(409, 'conversation_changed');
      const cutIndex = conversation.messages.findIndex((msg) => msg.id === fromId);
      if (cutIndex < 0 || conversation.messages[cutIndex].role !== 'user') return fail(422, 'invalid_truncate_point');
      const attachments = copyMockAttachments(clientState, conversation.id, fromId, (body.keep_attachments ?? []) as string[]);
      const removed = conversation.messages.splice(cutIndex);
      const removedIds = new Set<number>();
      removed.forEach((msg) => {
        if (msg.id) {
          clientState.replayCache.delete(`${conversation.id}:${msg.id}`);
          removedIds.add(msg.id);
        }
      });
      eraseMockAttachments(clientState, conversation.id, removedIds);
      clientState.estimates.erase(conversation.id, removed.flatMap((msg) => msg.sheets ?? []).filter((sheet) => sheet.kind === 'estimate'));
      return ok({ messages_deleted: removed.length, summaries_deleted: 0, core_facts_deleted: 0, episodic_deleted: 0, attachments });
    }
    const eraseConversationDiaries = (conversationId: string) => {
      for (const mode of ['self', 'okabe'] as const) {
        const memScope = clientState.memory.scope(JSON.stringify([session, worldline, mode]), worldline);
        for (const diary of memScope.diaries) {
          if (diary.conversation_id === conversationId && !diary.deleted) {
            diary.deleted = true;
            diary.body_ja = null;
            diary.body_zh = null;
            diary.verified_phrases_json = null;
          }
        }
      }
    };
    if (match[2] === 'forget' && method === 'POST') {
      const messagesDeleted = conversation.messages.length;
      conversation.messages = [];
      eraseMockAttachments(clientState, conversation.id);
      if (body.forget_long_term === true) eraseConversationDiaries(conversation.id);
      return ok({ messages_deleted: messagesDeleted, summaries_deleted: 0 });
    }
    if (!match[2] && method === 'PATCH') {
      for (const key of ['title', 'provider_id', 'model_id'] as const) {
        if (typeof body[key] === 'string') conversation[key] = body[key];
      }
      if (typeof body.is_pinned === 'boolean') conversation.is_pinned = body.is_pinned;
      return ok(summary(conversation));
    }
    if (!match[2] && method === 'DELETE') {
      rows.splice(rows.indexOf(conversation), 1);
      eraseMockAttachments(clientState, conversation.id);
      eraseConversationDiaries(conversation.id);
      return { status: 204, body: null };
    }
    return fail(405, 'method_not_allowed');
  }

  function connect(url: URL, send: (frame: Frame) => void, client = 'default', cookies = '', closeTransport?: () => void) {
    const name = selectScenario(url, cookies);
    const scenario: Scenario = scenarios[name];
    const session = url.searchParams.get('session_id') || 'default';
    let worldline: MockTurn['worldline'] = 'steins_gate';
    let conversationId: string | null = null;
    let identityMode = 'okabe';
    let enableTts = false;
    let authenticated = false;
    let authPending = false;
    let selectedProviderId = 'deepseek';
    let selectedModel = model.id;
    let selectedReasoningEffort: string | null = null;
    let closed = false;
    let generation = 0;
    const lanes = new Map<string, MockTurn[]>();
    const turnOf = new WeakMap<HistoryMessage, MockTurn>();
    const boxOf = (turn: MockTurn) => `${turn.worldline}:${turn.conversation.identity_mode}`;
    let confirmed = true;
    const timers = new Set<ReturnType<typeof setTimeout>>();
    const lifecycleTimers = new Set<ReturnType<typeof setTimeout>>();
    const emit = (frame: Frame) => { if (!closed) send(frame); };
    const clearTimers = () => { timers.forEach(clearTimeout); timers.clear(); };
    const schedule = (delay: number, callback: () => void, lifecycle = false) => {
      const queue = lifecycle ? lifecycleTimers : timers;
      const timer = setTimeout(() => { queue.delete(timer); if (!closed) callback(); }, delay);
      queue.add(timer);
    };
    const close = () => {
      closed = true;
      clearTimers();
      lifecycleTimers.forEach(clearTimeout);
      lifecycleTimers.clear();
      for (const lane of lanes.values()) {
        for (const turn of lane) state(name, client).busyConversations.delete(turn.conversation.id);
      }
      lanes.clear();
      state(name, client).erasers.delete(erase);
      const channels = state(name, client).regenerate;
      if (channels.get(session) === regenerate) channels.delete(session);
    };
    const currentRows = () => conversations(name, client, session, worldline);
    const selectionKey = (wl: string) => JSON.stringify([session, wl]);
    const providerRowFor = (providerId: string) => state(name, client).providers.rows.find(row => row.id === providerId);
    const catalogEntryFor = (providerId: string, modelId: string) => {
      if (providerId === 'deepseek') {
        return scenario.models.find(entry => entry.id === modelId) ?? null;
      }
      const row = providerRowFor(providerId);
      const catalog = Array.isArray(row?.catalog) ? row.catalog as Array<Record<string, unknown>> : [];
      const fromCatalog = catalog.find(entry => entry.id === modelId);
      if (fromCatalog) return fromCatalog;
      const def = row?.default_model_capability as Record<string, unknown> | undefined;
      if (def && def.id === modelId) return def;
      return null;
    };
    const normalizeReasoningEffort = (providerId: string, modelId: string, requested: string | null): string | null => {
      const entry = catalogEntryFor(providerId, modelId) as {
        thinking_control?: {
          default?: string;
          options?: Array<{ value: string }>;
          aliases?: Record<string, string>;
        } | null;
      } | null;
      const control = entry?.thinking_control;
      if (!control || !Array.isArray(control.options) || control.options.length === 0) return null;
      const values = new Set(control.options.map(option => option.value));
      if (requested !== null) {
        if (values.has(requested)) return requested;
        const aliased = control.aliases?.[requested];
        if (aliased && values.has(aliased)) return aliased;
      }
      return typeof control.default === 'string' && values.has(control.default)
        ? control.default
        : control.options[0].value;
    };
    const runtimeError = (requestId: unknown, code: string, message: string) => {
      emit({
        type: 'session.runtime_error',
        request_id: typeof requestId === 'string' ? requestId : '',
        code,
        message,
      });
    };
    const scope = (turn: MockTurn) => ({
      conversation_id: turn.conversation.id, turn_id: turn.id, generation: turn.generation,
    });
    const active = () => [...lanes.values()].flat().find(
      turn => turn.worldline === worldline && turn.generation !== undefined && turn.conversation.id === conversationId,
    );
    const pendingStart = () => [...lanes.values()].map(lane => lane[0]).find(
      turn => turn && turn.worldline === worldline && turn.generation === undefined && !turn.cancelled && turn.conversation.id === conversationId,
    );
    const hide = () => {
      const turn = active();
      if (turn && !turn.hidden) {
        turn.hidden = true;
        publish(turn);
      }
    };
    const publish = (turn: MockTurn) => {
      const matching = (lanes.get(boxOf(turn)) ?? []).filter(item => item.conversation === turn.conversation);
      const running = matching.some(item => item.generation !== undefined);
      const queued = matching.filter(item => item.generation === undefined && item.queued).map(item => item.id);
      const id = turn.conversation.id;
      const busy = state(name, client).busyConversations;
      if (running || queued.length) busy.add(id);
      else busy.delete(id);
      if (turn.queued || turn.hidden || turn.reported) {
        matching.forEach(item => { item.reported = true; });
        emit({ type: 'conversation.turn_state', worldline: turn.worldline, conversation_id: id, running, queued });
      }
    };
    const remove = (turn: MockTurn) => {
      const lane = lanes.get(boxOf(turn));
      if (!lane?.includes(turn)) return;
      lane.splice(lane.indexOf(turn), 1);
      publish(turn);
      const next = lane[0];
      if (next && next.generation === undefined) start(next);
    };
    function erase(id: string) {
      for (const lane of lanes.values()) {
        const leaving = lane.filter(item => item.conversation.id === id);
        if (!leaving.length) continue;
        leaving.forEach(turn => lane.splice(lane.indexOf(turn), 1));
        publish(leaving[0]);
        for (const turn of leaving) {
          const started = turn.generation !== undefined;
          emit({ type: 'turn.cancelled', ...scope(turn), generation: turn.generation ?? generation, reason: started ? 'stopped' : 'erased' });
        }
        const next = lane[0];
        if (next && next.generation === undefined) start(next);
      }
    }
    state(name, client).erasers.add(erase);

    function regenerate(turn: MockTurn) {
      if (conversationId !== turn.conversation.id || worldline !== turn.worldline) return false;
      const lane = lanes.get(boxOf(turn)) ?? [];
      lanes.set(boxOf(turn), lane);
      turn.queued = lane.length > 0;
      lane.push(turn);
      if (turn.queued) publish(turn);
      else start(turn);
      return true;
    }

    /** Only the sentences the client had let out were said. */
    function trim(turn: MockTurn, cut: Cut | null) {
      if (cut?.said === undefined || cut.said >= turn.said!.length) return false;
      turn.said!.length = cut.said;
      retell(turn);
      return true;
    }

    function retell(turn: MockTurn) {
      turn.reply!.content = turn.said!.map((sentence) => sentence.ja).join('');
      turn.reply!.translation = turn.said!.map((sentence) => (sentence.subtitled ? sentence.zh : '')).join('');
    }

    /** A reply that is complete already ends in its stored row, without a frame. */
    function cutStored(conversation: Conversation, cut: Cut, reason: 'stopped' | 'cut_in') {
      const last = conversation.messages[conversation.messages.length - 1];
      if (last?.role !== 'assistant' || last.turn_id !== cut.turn_id || last.ending) return;
      const turn = turnOf.get(last);
      if (!turn) return;
      turn.stopped = reason === 'stopped';
      if (trim(turn, cut)) last.ending = { reason };
    }

    /** The reply ends where it is, or was never begun, and is kept with the reason. */
    function leaveUnfinished(turn: MockTurn, ending: ReplyEnding, sheets: Sheet[] = []) {
      const { conversation } = turn;
      if (turn.replacing) {
        if (ending.reason !== 'stopped' && !turn.replacing.content) turn.replacing.ending = ending;
        emit({ type: 'turn.cancelled', ...scope(turn), ...(ending.reason === 'stopped' ? { reason: 'stopped' } : { reason: 'failed', ending }) });
      } else {
        trim(turn, turn.cut ?? null);
        turn.stopped = ending.reason === 'stopped';
        const row = Object.assign(turn.reply!, withSheets(sheets), { id: ++state(name, client).nextMessageId, ending });
        conversation.messages.push(row);
        conversation.last_active_at = new Date().toISOString();
        if (row.content && ending.reason !== 'stopped' && ending.reason !== 'cut_in' && !turn.hidden) {
          emit({ type: 'turn.completed', ...scope(turn), segment_count: 1, ending, ...withSheets(sheets) });
        } else {
          emit({ type: 'turn.history_saved', ...scope(turn), ending });
        }
      }
      remove(turn);
    }

    function start(turn: MockTurn) {
      turn.generation = generation;
      turn.hidden = worldline !== turn.worldline || conversationId !== turn.conversation.id;
      publish(turn);
      const clientState = state(name, client);
      const original = turn.replacing ? turn.conversation.messages.slice(-2)[0] : undefined;
      const userId = original?.id ?? ++clientState.nextMessageId;
      const boundAttachments = turn.attachmentIds?.length
        ? bindMockAttachments(clientState, turn.conversation.id, turn.attachmentIds, userId)
        : [];
      const assistant: HistoryMessage = turn.reply = { turn_id: original ? original.turn_id : turn.id, role: 'assistant', content: '', translation: '' };
      const showed = original ? [] : clientState.estimates.tell(turn.conversation.id);
      const play = scenario.together && !original
        ? clientState.estimates.begin(turn.conversation.id, turn.id, turn.content, Boolean(showed.length || turn.shows)) : null;
      if (play) turn.script = play;
      if (!original) turn.conversation.messages.push({
        id: userId,
        turn_id: turn.id,
        role: 'user',
        content: turn.content,
        ...(boundAttachments.length ? { attachments: boundAttachments } : {}),
        ...(showed.length ? { showed } : {}),
      });
      if (!turn.hidden) emit({ type: 'turn.started', ...scope(turn) });
      turn.said = [];
      turnOf.set(assistant, turn);
      if (turn.cut) { leaveUnfinished(turn, { reason: 'cut_in' }); return; }
      const running = () => lanes.get(boxOf(turn))?.[0] === turn;
      let elapsed = scenario.slowReplyTrigger && turn.content.includes(scenario.slowReplyTrigger) ? scenario.slowReplyMs ?? 0 : 0;
      const pause = scenario.pauseAfterFirstTrigger && turn.content.includes(scenario.pauseAfterFirstTrigger)
        ? scenario.pauseAfterFirstMs ?? 0 : 0;
      const sentences = turn.script?.sentences ?? scenario.dialogue.sentences;
      // What she does before her first line is said with the contract's own status frame (its `tool` is a free
      // string), one act after another, then cleared: a lookup searches, reads and weighs; a sheet is drafted.
      const lookup = turn.script ? null : mockLookup(turn.content, clientState.search, turn.id);
      if (lookup?.reason && !turn.hidden) emit({ type: 'status', dsk: 'thinking', state: 'thinking', tool: 'web_search', reason: lookup.reason });
      const acts = turn.script?.acts ?? (turn.script?.searchMs ? [{ tool: 'web_search', ms: turn.script.searchMs }]
        : lookup?.sheet ? [{ tool: 'web_search', ms: 400 }] : []);
      const pages = (turn.script?.sheets ?? []).filter((sheet) => sheet.kind === 'text');
      const draw = (part: number) => {
        if (!running() || original) return;
        turn.drawn = part >= 1;
        if (turn.hidden) return;
        emit({ type: 'turn.sheets', ...scope(turn), sheets: pages.map((sheet) => (part < 1
          ? { ...sheet, text: sheet.text.slice(0, Math.ceil(sheet.text.length * part)), drawing: true } : sheet)) });
      };
      acts.forEach((act, i) => {
        const say = () => {
          if (running() && !turn.hidden) emit({ type: 'status', dsk: 'thinking', state: 'thinking', ...(act.tool ? { tool: act.tool } : {}), ...(act.query ? { query: act.query } : {}) });
        };
        if (i === 0 && elapsed === 0) say(); else schedule(elapsed, say);
        if (act.tool === 'draw_sheet') {
          for (let step = 1; step <= DRAWING_STEPS; step += 1) schedule(elapsed + (act.ms * step) / DRAWING_STEPS, () => draw(step / DRAWING_STEPS));
        }
        elapsed += act.ms;
      });
      if (acts.length) {
        schedule(elapsed, () => {
          if (running() && play?.hand) {
            play.hand();
            if (!turn.hidden) emit({ type: 'turn.sheets', ...scope(turn), sheets: play.sheets });
          }
          if (running() && !turn.hidden) emit({ type: 'status', dsk: 'thinking', state: 'thinking' });
        });
      }
      const subtitleDelay = scenario.lateSubtitleTrigger && turn.content.includes(scenario.lateSubtitleTrigger)
        ? scenario.lateSubtitleMs ?? 0 : scenario.subtitleDelayMs;
      const burst = Boolean(scenario.burstTrigger && turn.content.includes(scenario.burstTrigger));
      const broken = brokenReplies.find((item) => turn.content.includes(item.trigger));
      let voiced = 0;
      (broken ? sentences.slice(0, broken.sentences) : sentences).forEach((sentence, segmentId) => {
        elapsed += burst && segmentId ? 20 : sentence.delayMs + (segmentId === 1 ? pause : 0);
        schedule(elapsed, () => {
          if (!running()) return;
          const said: Said = { ja: sentence.ja, zh: sentence.zh };
          turn.said!.push(said);
          if (turn.hidden || original) { said.subtitled = true; retell(turn); return; }
          retell(turn);
          emit({ type: 'segment.ready', ...scope(turn), segment_id: segmentId, ja: sentence.ja, emotion: sentence.emotion });
          schedule(subtitleDelay, () => {
            said.subtitled = true;
            retell(turn);
            if (turn.stopped || !turn.said!.includes(said) || conversationId !== turn.conversation.id || worldline !== turn.worldline) return;
            emit({
              type: 'segment.translated', ...scope(turn), segment_id: segmentId, zh: sentence.zh,
              ...(sentence.zh ? {} : { translation_error: 'translation_empty' }),
            });
          });
        });
        if (!scenario.fakeVoiceMs || !enableTts || original) return;
        voiced = Math.max(voiced, elapsed) + scenario.fakeVoiceMs;
        schedule(voiced, () => {
          if (!running() || turn.hidden) return;
          emit({ type: 'segment.audio', ...scope(turn), segment_id: segmentId, ja: sentence.ja, emotion: sentence.emotion, data: toneFor(sentence.ja) });
        });
      });
      const memory = mockMemoryForTurn(turn.content, turn.worldline);
      schedule(Math.max(elapsed + (burst ? 20 : scenario.dialogue.completionDelayMs), voiced), () => {
        if (!running()) return;
        if (broken) { leaveUnfinished(turn, broken.ending); return; }
        assistant.id = ++clientState.nextMessageId;
        const sheets = lookup?.sheet ? [lookup.sheet as Sheet] : turn.script?.sheets ?? [];
        Object.assign(assistant, withSheets(sheets));
        if (turn.replacing) {
          clientState.replayCache.delete(`${turn.conversation.id}:${turn.replacing.id}`);
          turn.conversation.messages.pop();
        }
        turn.conversation.messages.push(assistant);
        turn.conversation.last_active_at = new Date().toISOString();
        if (turn.hidden || original) {
          emit({ type: 'turn.history_saved', ...scope(turn) });
        } else {
          if (memory.referenced) emit({ type: 'memory.referenced', ...scope(turn), items: memory.referenced });
          clientState.replayCache.set(`${turn.conversation.id}:${assistant.id}`, 'original');
          emit({ type: 'turn.completed', ...scope(turn), segment_count: sentences.length, ...withSheets(sheets) });
        }
        remove(turn);
        if (!original && memory.recorded) {
          schedule(RECORDED_DELAY_MS, () => {
            if (conversationId !== turn.conversation.id || worldline !== turn.worldline) return;
            emit({
              type: 'memory.recorded', conversation_id: turn.conversation.id, turn_id: turn.id,
              source_message_id: userId, changes: memory.recorded,
            });
          });
        }
      });
    }

    function receive(frame: Frame) {
      if (closed) return;
      // Real backend /ws/chat treats ping as a silent keep-alive (no pong frame).
      if (frame.type === 'ping') return;
      if (frame.type === 'auth') {
        if (authPending || authenticated) return;
        if (scenario.authError) { emit({ type: 'error', message: scenario.authError, recoverable: false }); return; }
        worldline = worldlineOf(frame.worldline);
        enableTts = frame.enable_tts === true;
        identityMode = frame.default_identity_mode === 'self' ? 'self' : 'okabe';
        conversationId = typeof frame.conversation_id === 'string' ? frame.conversation_id : null;
        const existingConv = conversationId ? currentRows().find(row => row.id === conversationId) : undefined;
        selectedProviderId = existingConv?.provider_id
          || (typeof frame.provider_id === 'string' && frame.provider_id.trim() ? frame.provider_id.trim() : 'deepseek');
        selectedModel = existingConv?.model_id
          || (typeof frame.model === 'string' && frame.model.trim() ? frame.model.trim() : model.id);
        // The drafting scenario's mock connection only knows its own three models: a placeholder the page
        // starts with (a real DeepSeek knows it) would leave the composer without the model's thinking steps.
        if (scenario.drafting && selectedProviderId === 'deepseek' && scenario.models
          && !scenario.models.some((row) => row.id === selectedModel)) selectedModel = model.id;
        selectedReasoningEffort = normalizeReasoningEffort(
          selectedProviderId,
          selectedModel,
          (!existingConv || ((!frame.provider_id || frame.provider_id === selectedProviderId) && (!frame.model || frame.model === selectedModel)))
            && typeof frame.reasoning_effort === 'string' ? frame.reasoning_effort.trim() || null : null,
        );
        if (conversationId && !existingConv) {
          emit({ type: 'error', message: '会话不存在。', recoverable: false });
          return;
        }
        if (conversationId) state(name, client).selectedConversations.set(selectionKey(worldline), conversationId);
        authPending = true;
        const ready = () => {
          authPending = false;
          authenticated = true;
          state(name, client).regenerate.set(session, regenerate);
          emit({
            type: 'session.ready', conversation_mode: conversationId ? 'history' : 'draft',
            conversation_id: conversationId, worldline, generation: ++generation,
            emotion: 'neutral',
            provider_id: selectedProviderId, model: selectedModel, reasoning_effort: selectedReasoningEffort,
          });
          if (scenario.transport.closeAfterReadyMs !== null) schedule(scenario.transport.closeAfterReadyMs, () => {
            close();
            closeTransport?.();
          }, true);
        };
        if (scenario.transport.readyDelayMs) schedule(scenario.transport.readyDelayMs, ready, true);
        else ready();
        return;
      }
      if (!authenticated) {
        if (frame.type === 'session.set_runtime') {
          runtimeError(frame.request_id, 'unauthenticated', '请先完成连接认证。');
          return;
        }
        if (frame.type === 'chat.send') {
          emit({ type: 'error', code: 'send_not_ready', recoverable: true, message: '连接还没准备好，请稍后再发。' });
          return;
        }
        emit({ type: 'error', message: '请先发送 auth。', recoverable: false });
        return;
      }
      if (frame.type === 'session.set_runtime') {
        for (const field of ['request_id', 'provider_id', 'model', 'reasoning_effort'] as const) {
          if (field !== 'request_id' && !(field in frame)) continue;
          const value = frame[field];
          if (field === 'reasoning_effort' && value === null) continue;
          if (typeof value !== 'string' || !value.trim()) {
            runtimeError(frame.request_id, 'invalid_request', `${field} 必须是非空字符串。`);
            return;
          }
        }
        if ('worldline' in frame) {
          if (frame.worldline !== 'steins_gate' && frame.worldline !== 'beta') {
            runtimeError(frame.request_id, 'invalid_request', 'worldline 必须是有效的世界线。');
            return;
          }
          if (frame.worldline !== worldline) {
            runtimeError(frame.request_id, 'runtime_scope_mismatch', '当前会话或世界线已切换，本次模型设置未生效。');
            return;
          }
        }
        if ('conversation_id' in frame) {
          const expectedConversationId = frame.conversation_id;
          if (expectedConversationId !== null && (typeof expectedConversationId !== 'string' || !expectedConversationId.trim())) {
            runtimeError(frame.request_id, 'invalid_request', 'conversation_id 必须是非空字符串或 null。');
            return;
          }
          const normalizedExpected = expectedConversationId === null ? null : expectedConversationId.trim();
          if (normalizedExpected !== conversationId) {
            runtimeError(frame.request_id, 'runtime_scope_mismatch', '当前会话或世界线已切换，本次模型设置未生效。');
            return;
          }
        }
        if (frame.read_only === true) {
          emit({
            type: 'session.runtime_updated', request_id: frame.request_id,
            provider_id: selectedProviderId, model: selectedModel, reasoning_effort: selectedReasoningEffort,
            effective: 'immediate',
          });
          return;
        }
        const requestId = String(frame.request_id).trim();
        const nextProviderId = typeof frame.provider_id === 'string' ? frame.provider_id.trim() : selectedProviderId;
        const providerChanged = nextProviderId !== selectedProviderId;
        const running = Boolean(active());
        if (running && providerChanged) {
          runtimeError(requestId, 'provider_busy', '请等当前回复结束后再切换供应商。');
          return;
        }
        const clientState = state(name, client);
        const providerRow = providerRowFor(nextProviderId);
        if (!providerRow || providerRow.enabled === false) {
          runtimeError(requestId, 'unknown_provider', '请求的模型供应商不存在。');
          return;
        }
        const nextModelId = typeof frame.model === 'string'
          ? frame.model.trim()
          : (providerChanged ? providerRow.default_model : selectedModel);
        if (providerRow.id === 'deepseek') {
          const entry = scenario.models.find(item => item.id === nextModelId);
          if (!entry || entry.callable === false) {
            runtimeError(requestId, 'model_unavailable', '请求的模型当前不可用。');
            return;
          }
        } else if (providerRow.source === 'builtin') {
          const known = new Set([providerRow.default_model, ...modelsFor(providerRow)]);
          if (!known.has(nextModelId)) {
            runtimeError(requestId, 'model_unavailable', '请求的模型当前不可用。');
            return;
          }
        } else if (nextModelId === 'unavailable') {
          runtimeError(requestId, 'model_unavailable', '请求的模型当前不可用。');
          return;
        }
        if (providerRow.credential_required && !providerRow.configured) {
          runtimeError(requestId, 'missing_credential', '请先在设置中保存供应商凭据。');
          return;
        }
        if (clientState.providers.refused.has(providerRow.id)) {
          runtimeError(requestId, 'runtime_update_failed', '无法更新会话设置，请稍后再试。');
          return;
        }
        const requestedEffort = 'reasoning_effort' in frame
          ? (typeof frame.reasoning_effort === 'string' ? frame.reasoning_effort.trim() : null)
          : selectedReasoningEffort;
        const effectiveEffort = normalizeReasoningEffort(providerRow.id, nextModelId, requestedEffort);
        if (conversationId !== null && ('provider_id' in frame || 'model' in frame)) {
          const targetConv = currentRows().find(row => row.id === conversationId);
          if (!targetConv) {
            runtimeError(requestId, 'runtime_update_failed', '无法更新会话设置，请稍后再试。');
            return;
          }
          targetConv.provider_id = providerRow.id;
          targetConv.model_id = nextModelId;
        }
        selectedProviderId = providerRow.id;
        selectedModel = nextModelId;
        selectedReasoningEffort = effectiveEffort;
        emit({
          type: 'session.runtime_updated',
          request_id: requestId,
          provider_id: providerRow.id,
          model: nextModelId,
          reasoning_effort: effectiveEffort,
          effective: running ? 'next_turn' : 'immediate',
        });
      } else if (frame.type === 'config_update') {
        if (frame.default_identity_mode === 'self' || frame.default_identity_mode === 'okabe') identityMode = frame.default_identity_mode;
        emit({ type: 'config_applied', reasoning_effort: frame.reasoning_effort ?? null });
      } else if (frame.type === 'conversation.switch') {
        const requestId = typeof frame.request_id === 'string' ? frame.request_id : '';
        const target = currentRows().find(row => row.id === frame.conversation_id
          && !state(name, client).sealedConversations.has(row.id));
        if (!target) {
          confirmed = false;
          emit({
            type: 'conversation.switch_error',
            request_id: requestId,
            code: 'conversation_not_found',
            message: '请求的会话不存在或不属于当前世界线。',
          });
        } else {
          hide();
          confirmed = true;
          conversationId = target.id;
          state(name, client).selectedConversations.set(selectionKey(worldline), target.id);
          selectedProviderId = target.provider_id;
          selectedModel = target.model_id;
          const requestedEffort = 'reasoning_effort' in frame
            ? (typeof frame.reasoning_effort === 'string' && frame.reasoning_effort.trim() ? frame.reasoning_effort.trim() : null)
            : selectedReasoningEffort;
          const effectiveEffort = normalizeReasoningEffort(selectedProviderId, selectedModel, requestedEffort);
          if ('reasoning_effort' in frame) selectedReasoningEffort = effectiveEffort;
          emit({
            type: 'conversation.switched',
            request_id: requestId,
            conversation_id: conversationId,
            worldline,
            generation: ++generation,
            emotion: 'neutral',
            reasoning_effort: effectiveEffort,
          });
        }
      } else if (frame.type === 'worldline.switch') {
        const requestId = typeof frame.request_id === 'string' ? frame.request_id : '';
        const target = worldlineOf(frame.target_worldline);
        const requestedEffort = 'reasoning_effort' in frame
          ? (typeof frame.reasoning_effort === 'string' && frame.reasoning_effort.trim() ? frame.reasoning_effort.trim() : null)
          : selectedReasoningEffort;
        const hasExplicitEffort = 'reasoning_effort' in frame;
        schedule(scenario.shift.delayMs, () => {
          if (scenario.shift.fail) {
            confirmed = false;
            emit({
              type: 'worldline.switch_error',
              request_id: requestId,
              code: scenario.shift.code,
              message: scenario.shift.message,
            });
          } else {
            hide();
            confirmed = true;
            worldline = target;
            conversationId = null;
            const targetSelectedId = state(name, client).selectedConversations.get(selectionKey(worldline));
            const targetSelected = targetSelectedId
              ? currentRows().find(row => row.id === targetSelectedId)
              : undefined;
            if (targetSelected) {
              selectedProviderId = targetSelected.provider_id;
              selectedModel = targetSelected.model_id;
            }
            const effectiveEffort = normalizeReasoningEffort(selectedProviderId, selectedModel, requestedEffort);
            if (hasExplicitEffort) selectedReasoningEffort = effectiveEffort;
            emit({
              type: 'worldline.switched',
              request_id: requestId,
              worldline,
              conversation_mode: conversationId ? 'history' : 'draft',
              conversation_id: conversationId,
              generation: ++generation,
              emotion: 'neutral',
              provider_id: selectedProviderId,
              model: selectedModel,
              reasoning_effort: effectiveEffort,
            });
          }
        });
      } else if (frame.type === 'turn.cancel') {
        const read = readCut(frame.cut);
        const cut = read === 'invalid' ? null : read;
        const open = conversationId ? currentRows().find((row) => row.id === conversationId) : undefined;
        if (cut && open) cutStored(open, cut, 'stopped');
        const turn = active();
        if (cut && (turn ?? pendingStart())?.id !== cut.turn_id) {
          emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' });
          return;
        }
        if (turn && cut) turn.cut = cut;
        if (!turn) {
          const pending = pendingStart();
          if (!pending) return;
          pending.cancelled = true;
          emit({ type: 'turn.cancelled', conversation_id: pending.conversation.id, turn_id: pending.id, generation, reason: 'stopped' });
          emit({ type: 'status', dsk: 'idle', state: 'cancelled', tts: 'idle' });
          remove(pending);
          return;
        }
        const { drafting } = state(name, client);
        const drawn = turn.script && !turn.replacing ? drafting.stopped(turn.conversation.id, turn.id, Boolean(turn.drawn)) : [];
        leaveUnfinished(turn, { reason: 'stopped' }, [
          ...drawn.filter((sheet) => sheet.kind === 'text'), ...(turn.script?.sheets ?? []).filter((sheet) => sheet.kind === 'estimate'),
        ]);
      } else if (frame.type === 'turn.withdraw') {
        for (const lane of lanes.values()) {
          const turn = lane.find(item => item.id === frame.task_id && item.generation === undefined);
          if (!turn) continue;
          remove(turn);
          emit({ type: 'turn.cancelled', ...scope(turn), generation, reason: 'withdrawn' });
        }
      } else if (frame.type === 'chat.send' && typeof frame.content === 'string') {
        const trimmed = frame.content.trim();
        const rawIds = Array.isArray(frame.attachment_ids)
          ? frame.attachment_ids.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
          : [];
        if (frame.attachment_ids !== undefined && (!Array.isArray(frame.attachment_ids) || rawIds.length !== frame.attachment_ids.length)) {
          emit({ type: 'error', code: 'send_invalid', recoverable: true, message: '附件无效，请重新添加。' });
          return;
        }
        const attachmentIds = [...new Set(rawIds)];
        if (!trimmed && !attachmentIds.length && frame.show_sheets !== true) {
          emit({ type: 'error', code: 'send_invalid', recoverable: true, message: '发送的内容不能为空' });
          return;
        }
        const wanted = typeof frame.conversation_id === 'string' ? frame.conversation_id : null;
        const removed = conversationId !== null && !currentRows().some(row => row.id === conversationId);
        const sendWorldline = wanted !== null && frame.worldline !== undefined ? worldlineOf(frame.worldline) : worldline;
        const targetRows = conversations(name, client, session, sendWorldline);
        if (wanted !== null && !targetRows.some(row => row.id === wanted)) {
          emit({ type: 'error', code: 'send_conversation_not_found', recoverable: true, message: '请求的会话不存在或不属于当前世界线。' });
          return;
        }
        if (wanted === null && (removed || !confirmed)) {
          emit({ type: 'error', code: 'send_conversation_mismatch', recoverable: true, message: '这条消息属于另一个会话，没有发出。' });
          return;
        }
        if (Array.from(trimmed).length > MAX_USER_MESSAGE_LENGTH) {
          emit({ type: 'error', code: 'send_too_long', recoverable: true, message: '消息太长了，请分几次发（上限 8000 字）。' });
          return;
        }
        const targetId = wanted ?? conversationId;
        if (targetId && state(name, client).sealedConversations.has(targetId)) {
          emit({ type: 'error', code: 'send_erasure_pending', recoverable: true, message: '这个会话正在清除，请稍后再试。' });
          return;
        }
        if (scenario.chatError && (!scenario.chatErrorTrigger || trimmed.includes(scenario.chatErrorTrigger))) {
          emit({ type: 'error', code: 'send_failed', message: scenario.chatError, recoverable: true });
          return;
        }
        const sendId = typeof frame.send_id === 'string' ? frame.send_id : null;
        if (frame.send_id !== undefined && (sendId === null || !/^[A-Za-z0-9-]{1,80}$/.test(sendId))) {
          emit({ type: 'error', code: 'send_invalid', recoverable: true, message: 'send_id 不合规' });
          return;
        }
        let conversation = targetRows.find(row => row.id === targetId);
        if (!conversation && sendId !== null) {
          const activeTurn = [...lanes.values()].flat().find((item) => item.id === sendId && item.worldline === sendWorldline);
          conversation = activeTurn?.conversation ?? targetRows.find((row) => row.messages.some((msg) => msg.turn_id === sendId));
          if (conversation) {
            conversationId = conversation.id;
          }
        }
        if (!conversation) {
          if (attachmentIds.length) {
            emit({ type: 'error', code: 'send_invalid', recoverable: true, message: '附件无效或未绑定到当前会话。' });
            return;
          }
          conversation = makeConversation(identityMode);
          conversation.provider_id = selectedProviderId;
          conversation.model_id = selectedModel;
          currentRows().unshift(conversation);
          conversationId = conversation.id;
          state(name, client).selectedConversations.set(selectionKey(worldline), conversationId);
        }
        if (sendId !== null && (conversation.messages.some((row) => row.turn_id === sendId)
          || [...lanes.values()].some((lane) => lane.some((item) => item.id === sendId)))) {
          emit({
            type: 'turn.accepted', task_id: sendId, conversation_id: conversation.id, worldline: sendWorldline,
            queued: false, repeated: true,
          });
          return;
        }
        if (attachmentIds.length) {
          const available = state(name, client).attachments.get(conversation.id) ?? [];
          const allUnbound = attachmentIds.every((id) => available.some((row) => row.id === id && row.messageId === undefined));
          if (!allUnbound) {
            emit({ type: 'error', code: 'send_invalid', recoverable: true, message: '附件无效或已发送。' });
            return;
          }
        }
        const cut = readCut(frame.cut);
        if (cut === 'invalid') {
          emit({ type: 'error', code: 'send_invalid', recoverable: true, message: 'cut 不合规' });
          return;
        }
        const turn: MockTurn = {
          id: sendId ?? `mock-turn-${++counter}`,
          worldline: sendWorldline,
          conversation,
          content: trimmed,
          ...(attachmentIds.length ? { attachmentIds } : {}),
          ...(frame.show_sheets === true ? { shows: true } : {}),
          queued: false,
        };
        const lane = lanes.get(boxOf(turn)) ?? [];
        lanes.set(boxOf(turn), lane);
        const broken = cut && lane.find((item) => item.id === cut.turn_id && item.conversation === conversation && !item.replacing);
        if (broken) broken.cut = cut;
        else if (cut) cutStored(conversation, cut, 'cut_in');
        const queued = turn.queued = lane.some((item) => !item.cut);
        if (scenario.drafting) {
          const { attachments, drafting, search } = state(name, client);
          turn.script = drafting.begin(conversation.id, turn.id, {
            content: turn.content, modelId: conversation.model_id, search,
            attachments: (attachments.get(conversation.id) ?? []).filter((row) => attachmentIds.includes(row.id)),
          });
        }
        lane.push(turn);
        emit({ type: 'turn.accepted', task_id: turn.id, conversation_id: conversation.id, worldline: sendWorldline, queued });
        if (broken) {
          if (queued) publish(turn);
          if (broken.generation !== undefined) leaveUnfinished(broken, { reason: 'cut_in' });
        } else if (queued) {
          publish(turn);
        } else if (scenario.startDelayTrigger && turn.content.includes(scenario.startDelayTrigger) && (scenario.startDelayMs ?? 0) > 0) {
          state(name, client).busyConversations.add(conversation.id);
          schedule(scenario.startDelayMs!, () => {
            if (!turn.cancelled && lanes.get(boxOf(turn))?.[0] === turn && turn.generation === undefined) {
              start(turn);
            }
          });
        } else {
          start(turn);
        }
      } else if (frame.type === 'chat.send') {
        emit({ type: 'error', code: 'send_invalid', recoverable: true, message: '发送的内容不能为空' });
      }
      // voice.stop answers nothing: the client has stopped playing by itself.
    }
    return { receive, close };
  }

  function listenVoice(url: URL, send: (frame: Frame) => void, close: () => void, client = 'default', cookies = '') {
    return state(selectScenario(url, cookies), client).voice.listen(url, send, close);
  }

  return { rest, connect, listenVoice, dispose() { clients.clear(); } };
}
