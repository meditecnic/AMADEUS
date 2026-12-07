// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ContractViolationError,
  type ProtocolContract,
  validateHttpQuery,
  validateHttpRequest,
  validateHttpResponse,
  validateSchema,
  validateWsCloseCode,
  validateWsFrame,
} from './contractValidator';
import type { AssetPackRequestMeta } from './assetPackMock';
import { createDataStore, handleData, type Reply } from './data';
import { modelsFor } from './providers';
import { createMockRuntime, type Frame } from './runtime';
import { scenarios } from './scenarios';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const CONTRACT_PATH = path.resolve(__dirname, '../../../contracts/protocol.v1.json');
const CONTRACT: ProtocolContract = JSON.parse(fs.readFileSync(CONTRACT_PATH, 'utf8'));

const BASE_URL = 'http://localhost:1420';
const ALL_SCENARIO_NAMES = Object.keys(scenarios);
const ZIP_MAGIC = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x00, 0x00]);

/**
 * Only the deprecated legacy singleton custom-provider route is unimplemented in dev-mock;
 * every other endpoint declared in contracts/protocol.v1.json (69/70) is exercised below.
 */
const UNIMPLEMENTED_IN_DEV_MOCK = new Set(['PATCH /api/providers/custom/configuration']);

/**
 * All 18 server_to_client frame types on /ws/chat that dev-mock emits (excluding audio/TTS
 * streaming frames, heartbeat, translation repair, status, and legacy v1 frames that the
 * silent v2 mock intentionally never emits).
 */
const EXPECTED_DEV_MOCK_WS_S2C = new Set([
  'session.ready',
  'session.runtime_updated',
  'session.runtime_error',
  'conversation.switched',
  'conversation.switch_error',
  'worldline.switched',
  'worldline.switch_error',
  'turn.accepted',
  'conversation.turn_state',
  'turn.started',
  'segment.ready',
  'turn.completed',
  'turn.cancelled',
  'turn.history_saved',
  'memory.referenced',
  'memory.recorded',
  'config_applied',
  'error',
]);

function wireSerialize(reply: Reply): {
  status: number;
  body: unknown;
  headers: Record<string, string>;
  contentType: string | null;
} {
  const headers: Record<string, string> = {};
  for (const [k, v] of Object.entries(reply.headers ?? {})) {
    headers[k] = v;
  }
  if (reply.status === 204) {
    return { status: 204, body: null, headers, contentType: null };
  }
  if (reply.raw !== undefined) {
    const ct = headers['Content-Type'] ?? headers['content-type'] ?? null;
    return { status: reply.status, body: reply.raw, headers, contentType: ct };
  }
  const ct = headers['Content-Type'] ?? headers['content-type'] ?? 'application/json; charset=utf-8';
  headers['Content-Type'] = ct;
  const serialized = reply.body === undefined ? null : JSON.parse(JSON.stringify(reply.body));
  return { status: reply.status, body: serialized, headers, contentType: ct };
}

function makeUrl(pathAndQuery: string, scenario: string): URL {
  const u = new URL(pathAndQuery, BASE_URL);
  u.searchParams.set('scenario', scenario);
  return u;
}

function queryParamsOf(
  u: URL,
  coercions: Record<string, 'int' | 'bool'> = {},
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of u.searchParams.entries()) {
    if (k === 'scenario') continue;
    const mode = coercions[k];
    if (mode === 'int') out[k] = Number(v);
    else if (mode === 'bool') out[k] = v === 'true';
    else out[k] = v;
  }
  return out;
}

function exerciseScenario(
  scenarioName: string,
  observedHttp?: Set<string>,
  observedWsS2c?: Set<string>,
) {
  vi.useFakeTimers();
  const mock = createMockRuntime();
  const client = `client-${scenarioName}`;
  const scenarioCfg = scenarios[scenarioName];
  const isCorrupt = scenarioCfg.data?.status === 'corrupt';

  const callRest = (
    method: string,
    pathTemplate: string,
    actualPathAndQuery: string,
    options: {
      body?: Frame;
      meta?: AssetPackRequestMeta;
      validateRequest?: boolean;
      queryCoercions?: Record<string, 'int' | 'bool'>;
      skipQueryValidation?: boolean;
      useCookieScenario?: boolean;
    } = {},
  ) => {
    const body = options.body ?? {};
    const u = options.useCookieScenario
      ? new URL(actualPathAndQuery, BASE_URL)
      : makeUrl(actualPathAndQuery, scenarioName);
    const cookies = options.useCookieScenario
      ? `amadeus_mock_scenario=${encodeURIComponent(scenarioName)}`
      : '';
    if (!options.skipQueryValidation && u.searchParams.size > (options.useCookieScenario ? 0 : 1)) {
      validateHttpQuery(CONTRACT, method, pathTemplate, queryParamsOf(u, options.queryCoercions));
    }
    if (options.validateRequest) {
      validateHttpRequest(CONTRACT, method, pathTemplate, body);
    }
    const reply = mock.rest(u, method, body, client, cookies, options.meta);
    const wire = wireSerialize(reply);
    validateHttpResponse(CONTRACT, method, pathTemplate, wire.status, wire.body, {
      contentType: wire.contentType,
      headers: wire.headers,
    });
    if (wire.status >= 200 && wire.status < 300) {
      observedHttp?.add(`${method.toUpperCase()} ${pathTemplate}`);
    }
    return wire;
  };

  // --- 1. Health & Auth ---
  callRest('GET', '/health', '/health');
  callRest('GET', '/health/dependencies', '/health/dependencies');
  callRest('GET', '/api/auth/state', '/api/auth/state');
  callRest('POST', '/api/auth/login', '/api/auth/login', {
    body: { passcode: scenarioCfg.login.password },
    validateRequest: true,
  });
  callRest('POST', '/api/auth/login', '/api/auth/login', {
    body: { passcode: 'wrong-passcode' },
    validateRequest: true,
  });
  callRest('PUT', '/api/auth/passcode', '/api/auth/passcode', {
    body: { current: scenarioCfg.login.password, new: 'new-pass-1' },
    validateRequest: true,
  });
  callRest('PUT', '/api/auth/passcode', '/api/auth/passcode', {
    body: { current: 'wrong', new: 'x' },
    validateRequest: true,
  });
  callRest('PUT', '/api/auth/passcode', '/api/auth/passcode', {
    body: { current: 'new-pass-1', new: null },
    validateRequest: true,
  });

  // --- 2. Data, Backups, Usage, Export, Location, Disk, Diagnostics ---
  callRest('GET', '/api/data/status', '/api/data/status');
  const backupsRes = callRest('GET', '/api/data/backups', '/api/data/backups');
  const createdBackupRes = callRest('POST', '/api/data/backups', '/api/data/backups');
  const backupList = Array.isArray(backupsRes.body)
    ? (backupsRes.body as Array<{ id: string; can_restore: boolean }>)
    : [];
  const brokenBackup = backupList.find((b) => !b.can_restore);
  const validBackup = backupList.find((b) => b.can_restore);
  if (brokenBackup) {
    // Known contract gap in contracts/protocol.v1.json (reported to C):
    // Real backend (backend/app/services/backups.py:124 -> routers/data.py:18) returns HTTP 400
    // `invalid_backup` when validating a corrupt backup, while protocol.v1.json omits 400 from
    // POST /api/data/backups/{backup_id}/restore error_statuses ([404, 409, 422, 500]).
    const brokenReply = wireSerialize(
      mock.rest(makeUrl(`/api/data/backups/${brokenBackup.id}/restore`, scenarioName), 'POST', {}, client),
    );
    expect(brokenReply.status).toBe(400);
    validateSchema(
      brokenReply.body,
      CONTRACT.definitions.http_error_envelope,
      CONTRACT.definitions,
      'POST /api/data/backups/{backup_id}/restore:400:error',
    );
    expect(brokenReply.body).toMatchObject({ detail: { code: 'invalid_backup' } });
  }
  callRest('POST', '/api/data/backups/{backup_id}/restore', '/api/data/backups/nonexistent-backup/restore');
  callRest('DELETE', '/api/data/restore', '/api/data/restore');
  if (validBackup) {
    callRest('POST', '/api/data/backups/{backup_id}/restore', `/api/data/backups/${validBackup.id}/restore`);
    callRest('DELETE', '/api/data/backups/{backup_id}', `/api/data/backups/${validBackup.id}`);
    callRest('DELETE', '/api/data/restore', '/api/data/restore');
  }
  if (
    createdBackupRes.status === 200
    && createdBackupRes.body
    && typeof (createdBackupRes.body as { id?: string }).id === 'string'
  ) {
    callRest(
      'DELETE',
      '/api/data/backups/{backup_id}',
      `/api/data/backups/${(createdBackupRes.body as { id: string }).id}`,
    );
  }
  callRest('POST', '/api/data/restore-result/ack', '/api/data/restore-result/ack');
  callRest('GET', '/api/data/usage', '/api/data/usage?range=month&tz=0', { queryCoercions: { tz: 'int' } });
  callRest('GET', '/api/data/usage', '/api/data/usage?range=all&tz=480', { queryCoercions: { tz: 'int' } });
  callRest('GET', '/api/data/usage', '/api/data/usage?range=conversation&conversation_id=lab-notes&tz=0', { queryCoercions: { tz: 'int' } });
  callRest('GET', '/api/data/usage', '/api/data/usage?range=conversation', { skipQueryValidation: true });
  callRest('GET', '/api/data/export', '/api/data/export?kind=conversations&format=json&worldline=all');
  callRest('GET', '/api/data/export', '/api/data/export?kind=conversations&format=md&worldline=sg');
  callRest('GET', '/api/data/export', '/api/data/export?kind=memory&format=json&worldline=beta');
  callRest('GET', '/api/data/export', '/api/data/export?kind=memory&format=md&worldline=all', {
    skipQueryValidation: true,
  });
  callRest('GET', '/api/data/location', '/api/data/location');
  callRest('GET', '/api/data/disk', '/api/data/disk');
  callRest('POST', '/api/data/location/check', '/api/data/location/check', {
    body: { path: 'D:\\AmadeusDataNew' },
    validateRequest: true,
  });
  callRest('POST', '/api/data/location/check', '/api/data/location/check', {
    body: { path: 'relative/path' },
    validateRequest: true,
  });
  callRest('POST', '/api/data/location/check', '/api/data/location/check', {
    body: { path: 'D:\\OneDrive\\Amadeus' },
    validateRequest: true,
  });
  callRest('DELETE', '/api/data/location/previous', '/api/data/location/previous', { useCookieScenario: true });
  callRest('POST', '/api/diagnostics/bundle', '/api/diagnostics/bundle');

  // --- 3. Asset Pack ---
  callRest('GET', '/api/data/asset-pack', '/api/data/asset-pack');
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/manifest.json');
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/assets/images/kurisu_normal1.png');
  callRest('POST', '/api/data/asset-pack/inspect', '/api/data/asset-pack/inspect', {
    body: { source_path: '/tmp/amadeus-pack' },
    validateRequest: true,
  });
  callRest('POST', '/api/data/asset-pack/inspect', '/api/data/asset-pack/inspect', {
    body: { source_path: '/tmp/incomplete-pack' },
    validateRequest: true,
  });
  callRest('POST', '/api/data/asset-pack/inspect', '/api/data/asset-pack/inspect', {
    meta: { rawBody: ZIP_MAGIC, contentType: 'application/zip' },
  });
  callRest('POST', '/api/data/asset-pack/install', '/api/data/asset-pack/install', {
    body: { source_path: '/tmp/incomplete-pack' },
    validateRequest: true,
  });
  callRest('POST', '/api/data/asset-pack/install', '/api/data/asset-pack/install', {
    body: { source_path: '/tmp/amadeus-pack' },
    validateRequest: true,
  });
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/manifest.json');
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/assets/images/kurisu_normal1.png');
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/audio/bgm/Amadeus.ogg');
  callRest('GET', '/api/asset-pack/{path}', '/api/asset-pack/does-not-exist.txt');
  callRest('DELETE', '/api/data/asset-pack', '/api/data/asset-pack', { useCookieScenario: true });

  // --- 4. Providers & Search ---
  callRest('GET', '/api/providers', '/api/providers');
  callRest('GET', '/api/providers/{provider_id}/models', '/api/providers/deepseek/models');
  callRest('GET', '/api/providers/{provider_id}/models', '/api/providers/openai/models');
  callRest('POST', '/api/providers/connect', '/api/providers/connect', {
    body: { provider_id: 'openai', api_key: 'mock-valid-key' },
    validateRequest: true,
  });
  callRest('POST', '/api/providers/connect', '/api/providers/connect', {
    body: { provider_id: 'glm', api_key: 'mock-bad-key' },
    validateRequest: true,
  });
  callRest('POST', '/api/providers/connect', '/api/providers/connect', {
    body: { base_url: 'https://openrouter.ai/api/v1', display_name: 'OpenRouter', api_key: 'mock-or-key', catalog_id: 'openrouter' },
    validateRequest: true,
  });
  callRest('GET', '/api/providers/{provider_id}/models', '/api/providers/openai/models');
  callRest('POST', '/api/providers/{provider_id}/chat-check', '/api/providers/openai/chat-check', {
    body: { model_id: 'gpt-6-luna' },
    validateRequest: true,
  });
  callRest('PATCH', '/api/providers/{provider_id}/settings', '/api/providers/openai/settings', {
    body: { visible_models: ['gpt-6-luna'] },
    validateRequest: true,
  });
  callRest('POST', '/api/providers/{provider_id}/credentials', '/api/providers/gemini/credentials', {
    body: { api_key: 'mock-key' },
    validateRequest: true,
  });
  callRest('DELETE', '/api/providers/{provider_id}/credentials', '/api/providers/gemini/credentials');
  const customProfRes = callRest('POST', '/api/providers/custom-profiles', '/api/providers/custom-profiles', {
    body: {
      display_name: 'Mock Moonshot',
      base_url: 'https://api.moonshot.ai/v1',
      default_model: 'kimi-k3.1-pro',
    },
    validateRequest: true,
  });
  if (
    customProfRes.status === 200
    && customProfRes.body
    && typeof (customProfRes.body as { provider_id?: string }).provider_id === 'string'
  ) {
    const pid = (customProfRes.body as { provider_id: string; configuration_version: string }).provider_id;
    const cfgVer = (customProfRes.body as { configuration_version: string }).configuration_version;
    callRest('PATCH', '/api/providers/custom-profiles/{provider_id}', `/api/providers/custom-profiles/${pid}`, {
      body: { selector_admission: 'admitted', expected_configuration_version: cfgVer },
      validateRequest: true,
    });
    callRest('PATCH', '/api/providers/custom-profiles/{provider_id}', `/api/providers/custom-profiles/${pid}`, {
      body: { display_name: 'Mock Moonshot Updated' },
      validateRequest: true,
    });
    callRest('DELETE', '/api/providers/custom-profiles/{provider_id}', `/api/providers/custom-profiles/${pid}`);
  }
  callRest('GET', '/api/search/settings', '/api/search/settings');
  callRest('PATCH', '/api/search/settings', '/api/search/settings', {
    body: { active_provider: 'firecrawl' },
    validateRequest: true,
  });
  callRest('PUT', '/api/search/credential', '/api/search/credential', {
    body: { provider: 'tavily', api_key: 'mock-search-key' },
    validateRequest: true,
  });
  callRest('DELETE', '/api/search/credential', '/api/search/credential?provider=tavily');

  // --- 5. Worldlines & Conversations ---
  const convQuery = 'session_id=contract-session&worldline=steins_gate';
  callRest('GET', '/api/worldlines/summary', '/api/worldlines/summary?session_id=contract-session');
  callRest('GET', '/api/worldlines/summary', '/api/worldlines/summary', { skipQueryValidation: true });
  const convListRes = callRest('GET', '/api/conversations', `/api/conversations?${convQuery}`);
  const convCreatedRes = callRest('POST', '/api/conversations', '/api/conversations', {
    body: {
      session_id: 'contract-session',
      worldline: 'steins_gate',
      identity_mode: 'self',
      provider_id: 'deepseek',
      model_id: 'deepseek-chat',
    },
    validateRequest: true,
  });
  const seededConvs = Array.isArray(convListRes.body) ? (convListRes.body as Array<{ id: string }>) : [];
  const createdId = convCreatedRes.status === 201 ? (convCreatedRes.body as { id: string }).id : null;
  const sampleConvId = seededConvs[0]?.id ?? createdId;
  if (sampleConvId) {
    const msgsRes = callRest(
      'GET',
      '/api/conversations/{conversation_id}/messages',
      `/api/conversations/${sampleConvId}/messages?${convQuery}`,
    );
    callRest('PATCH', '/api/conversations/{conversation_id}', `/api/conversations/${sampleConvId}?${convQuery}`, {
      body: { title: 'Contract Title', is_pinned: true },
      validateRequest: true,
    });
    const msgs = Array.isArray(msgsRes.body) ? (msgsRes.body as Array<{ id: number; role: string }>) : [];
    const assistantMsg = msgs.find((m) => m.role === 'assistant');
    if (assistantMsg) {
      callRest(
        'POST',
        '/api/conversations/{conversation_id}/messages/{message_id}/replay',
        `/api/conversations/${sampleConvId}/messages/${assistantMsg.id}/replay?${convQuery}`,
      );
    }
    const userMsg = msgs.find((m) => m.role === 'user');
    const lastMsg = msgs.at(-1);
    if (userMsg && lastMsg) {
      callRest(
        'POST',
        '/api/conversations/{conversation_id}/truncate',
        `/api/conversations/${sampleConvId}/truncate?${convQuery}`,
        {
          body: { from_message_id: userMsg.id, expected_last_message_id: lastMsg.id },
          validateRequest: true,
        },
      );
    }
  }
  if (createdId) {
    callRest('POST', '/api/conversations/{conversation_id}/forget', `/api/conversations/${createdId}/forget?${convQuery}`, {
      body: { forget_long_term: false },
      validateRequest: true,
    });
    callRest(
      'DELETE',
      '/api/conversations/{conversation_id}',
      `/api/conversations/${createdId}?${convQuery}&forget_long_term=true`,
      { queryCoercions: { forget_long_term: 'bool' } },
    );
  }

  // --- 6. Memory ---
  const memQ = 'session_id=contract-session&worldline=steins_gate&identity_mode=self';
  callRest('GET', '/api/memory/status', `/api/memory/status?${memQ}`);
  callRest('GET', '/api/memory/chart', `/api/memory/chart?${memQ}`);
  const factsRes = callRest('GET', '/api/memory/facts', `/api/memory/facts?${memQ}&limit=10&offset=0`, {
    queryCoercions: { limit: 'int', offset: 'int' },
  });
  const expRes = callRest('GET', '/api/memory/experiences', `/api/memory/experiences?${memQ}&limit=10&offset=0`, {
    queryCoercions: { limit: 'int', offset: 'int' },
  });
  callRest('GET', '/api/memory/topics', `/api/memory/topics?${memQ}`);
  const createdTopicRes = callRest('POST', '/api/memory/topics', `/api/memory/topics?${memQ}`, {
    body: { display_label: 'Contract Topic' },
    validateRequest: true,
  });
  if (
    createdTopicRes.status === 200
    && createdTopicRes.body
    && typeof (createdTopicRes.body as { topic_id?: string }).topic_id === 'string'
  ) {
    const tid = (createdTopicRes.body as { topic_id: string }).topic_id;
    callRest('PATCH', '/api/memory/topics/{topic_id}', `/api/memory/topics/${tid}?${memQ}`, {
      body: { display_label: 'Contract Topic Renamed' },
      validateRequest: true,
    });
    callRest('DELETE', '/api/memory/topics/{topic_id}', `/api/memory/topics/${tid}?${memQ}`);
  }
  const facts =
    (factsRes.status === 200 ? (factsRes.body as { facts?: Array<{ fact_id: string; active_version: number }> }).facts : [])
    ?? [];
  if (facts[0]) {
    const fid = facts[0].fact_id;
    callRest('GET', '/api/memory/facts/{fact_id}/details', `/api/memory/facts/${fid}/details?${memQ}`);
    callRest('PATCH', '/api/memory/facts/{fact_id}/presentation', `/api/memory/facts/${fid}/presentation?${memQ}`, {
      body: { is_pinned: true },
      validateRequest: true,
    });
    callRest('PATCH', '/api/memory/facts/{fact_id}', `/api/memory/facts/${fid}?${memQ}`, {
      body: { display_text: 'Updated contract fact', expected_version: facts[0].active_version },
      validateRequest: true,
    });
    callRest(
      'DELETE',
      '/api/memory/facts/{fact_id}',
      `/api/memory/facts/${fid}?${memQ}&expected_version=${facts[0].active_version + 1}`,
      { queryCoercions: { expected_version: 'int' } },
    );
  }
  const exps =
    (expRes.status === 200 ? (expRes.body as { experiences?: Array<{ experience_id: string }> }).experiences : []) ?? [];
  if (exps[0]) {
    const eid = exps[0].experience_id;
    callRest('GET', '/api/memory/experiences/{experience_id}/details', `/api/memory/experiences/${eid}/details?${memQ}`);
    callRest(
      'PATCH',
      '/api/memory/experiences/{experience_id}/presentation',
      `/api/memory/experiences/${eid}/presentation?${memQ}`,
      { body: { is_pinned: true }, validateRequest: true },
    );
    callRest('DELETE', '/api/memory/experiences/{experience_id}', `/api/memory/experiences/${eid}?${memQ}`);
  }
  const diariesRes = callRest('GET', '/api/memory/diaries', `/api/memory/diaries?${memQ}`);
  const diaries =
    (diariesRes.status === 200 ? (diariesRes.body as { diaries?: Array<{ diary_id: string }> }).diaries : []) ?? [];
  if (diaries[0]) {
    callRest('DELETE', '/api/memory/diaries/{diary_id}', `/api/memory/diaries/${diaries[0].diary_id}?${memQ}`);
  }
  const obsRes = callRest('GET', '/api/memory/observations', `/api/memory/observations?${memQ}`);
  const observations =
    (obsRes.status === 200 ? (obsRes.body as { observations?: Array<{ observation_id: string; status: string }> }).observations : [])
    ?? [];
  const cand1 = observations.find((o) => o.status === 'candidate');
  const cand2 = observations.find((o) => o.status === 'candidate' && o.observation_id !== cand1?.observation_id);
  if (cand1) {
    callRest(
      'POST',
      '/api/memory/observations/{observation_id}/confirm',
      `/api/memory/observations/${cand1.observation_id}/confirm?${memQ}`,
    );
  }
  if (cand2) {
    callRest(
      'POST',
      '/api/memory/observations/{observation_id}/ignore',
      `/api/memory/observations/${cand2.observation_id}/ignore?${memQ}`,
    );
  }
  callRest('POST', '/api/memory/jobs/{job_id}/retry', `/api/memory/jobs/job-1/retry?${memQ}`);

  // --- 7. Location move (runs last since relocating turns subsequent non-data routes into 503) ---
  callRest('POST', '/api/data/location/move', '/api/data/location/move', {
    body: { path: 'D:\\OneDrive\\WarnTarget', acknowledge_warnings: false },
    validateRequest: true,
  });
  callRest('POST', '/api/data/location/move', '/api/data/location/move', {
    body: { path: 'D:\\AmadeusMoved', acknowledge_warnings: false },
    validateRequest: true,
  });
  if (!isCorrupt) {
    // Once relocating, non-data routes return 503 data_relocating, which must also fit http_error_envelope.
    const relocatingReply = callRest('GET', '/api/conversations', `/api/conversations?${convQuery}`);
    expect(relocatingReply.status).toBe(503);
  }

  // --- 8. WebSocket /ws/chat ---
  const wsClient = `ws-${scenarioName}`;
  const frames: Frame[] = [];
  const sendFrame = (rawFrame: Frame) => {
    const frame = JSON.parse(JSON.stringify(rawFrame)) as Frame;
    frames.push(frame);
    if (typeof frame.type === 'string') observedWsS2c?.add(frame.type);
    validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', frame);
  };
  const wsSend = (socket: ReturnType<typeof mock.connect>, frame: Frame) => {
    validateWsFrame(CONTRACT, '/ws/chat', 'client_to_server', frame);
    socket.receive(frame);
  };
  let closedByServer = false;
  const socket = mock.connect(
    makeUrl('/ws/chat?session_id=ws-contract-session', scenarioName),
    sendFrame,
    wsClient,
    '',
    () => {
      closedByServer = true;
      validateWsCloseCode(CONTRACT, '/ws/chat', 1012);
    },
  );

  // Unauthenticated frames
  wsSend(socket, { type: 'session.set_runtime', request_id: 'unauth-1', model: 'deepseek-chat' });
  wsSend(socket, { type: 'chat.send', content: 'before auth' });

  // Authenticate
  wsSend(socket, {
    type: 'auth',
    worldline: 'steins_gate',
    conversation_mode: 'draft',
    provider_id: 'deepseek',
    model: 'deepseek-chat',
  });
  if (scenarioCfg.transport.readyDelayMs) {
    vi.advanceTimersByTime(scenarioCfg.transport.readyDelayMs);
  }

  if (!scenarioCfg.authError) {
    const beforePing = frames.length;
    wsSend(socket, { type: 'ping' });
    expect(frames.length).toBe(beforePing);

    wsSend(socket, { type: 'config_update', default_identity_mode: 'self', reasoning_effort: null });
    wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-ro', read_only: true });
    wsSend(socket, {
      type: 'session.set_runtime',
      request_id: 'rt-ok',
      worldline: 'steins_gate',
      conversation_id: null,
      model: 'deepseek-chat',
      reasoning_effort: null,
    });
    wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-bad-prov', provider_id: 'nonexistent' });
    wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-missing-cred', provider_id: 'openai' });
    wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-bad-model', model: 'does-not-exist' });
    wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-scope-mismatch', worldline: 'beta', model: 'deepseek-chat' });
    wsSend(socket, { type: 'conversation.switch', request_id: 'cs-missing', conversation_id: 'missing-conv' });

    // Start a turn, exercise mid-reply runtime errors/updates, queueing, withdraw, and cancel
    wsSend(socket, { type: 'chat.send', content: '记住小黑其实改喝拿铁了' });
    if (scenarioCfg.chatErrorTrigger) {
      wsSend(socket, { type: 'chat.send', content: `trigger ${scenarioCfg.chatErrorTrigger}` });
    }
    if (!scenarioCfg.chatError) {
      wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-busy', provider_id: 'openai' });
      wsSend(socket, { type: 'session.set_runtime', request_id: 'rt-next', model: 'deepseek-chat', reasoning_effort: null });
    }
    wsSend(socket, { type: 'chat.send', content: 'queued follow-up' });
    const accepted = frames.find((f) => f.type === 'turn.accepted') as { task_id?: string } | undefined;
    if (accepted?.task_id) {
      wsSend(socket, { type: 'turn.withdraw', task_id: accepted.task_id });
    }
    wsSend(socket, { type: 'turn.cancel' });

    if (scenarioCfg.transport.closeAfterReadyMs === null) {
      // Complete a memory-triggering turn to validate segment.ready, memory.referenced, turn.completed, memory.recorded
      wsSend(socket, { type: 'chat.send', content: '记住这件事，其实我改喝拿铁了' });
      vi.runAllTimers();
      const createdConv = frames.find((f) => f.type === 'turn.started')?.conversation_id;
      if (typeof createdConv === 'string') {
        wsSend(socket, { type: 'conversation.switch', request_id: 'cs-ok', conversation_id: createdConv });
      }
      // Exercise background hidden turn -> conversation.turn_state + turn.history_saved on worldline shift
      wsSend(socket, { type: 'chat.send', content: 'background turn before shift' });
      wsSend(socket, { type: 'worldline.switch', request_id: 'wl-1', target_worldline: 'beta' });
      vi.runAllTimers();
    } else {
      vi.runAllTimers();
      expect(closedByServer).toBe(true);
    }
  }

  socket.close();
  mock.dispose();
  return frames;
}

afterEach(() => {
  vi.useRealTimers();
});

describe('contract validator negative self-tests', () => {
  it('fails on unknown WS frame types, missing required fields, wrong types, extra fields, bad enums, and bad close codes', () => {
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', { type: 'pong' }))
      .toThrow(ContractViolationError);
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', { type: 'session.ready' }))
      .toThrow(ContractViolationError);
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', {
      type: 'turn.started',
      conversation_id: 'c1',
      turn_id: 't1',
      generation: 'not-an-int',
    })).toThrow(ContractViolationError);
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', {
      type: 'turn.started',
      conversation_id: 'c1',
      turn_id: 't1',
      generation: 1,
      extra_field: true,
    })).toThrow(ContractViolationError);
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', {
      type: 'worldline.switch_error',
      request_id: 'r1',
      code: 'mock_shift_failed',
      message: 'failed',
    })).toThrow(ContractViolationError);
    expect(() => validateWsCloseCode(CONTRACT, '/ws/chat', 4999)).toThrow(ContractViolationError);
    expect(() => validateWsCloseCode(CONTRACT, '/ws/chat', 4401)).not.toThrow();
    expect(() => validateWsCloseCode(CONTRACT, '/ws/chat', 1012)).not.toThrow();
  });

  it('fails on undocumented HTTP statuses, wrong media types, missing required headers, non-empty 204 bodies, and bad query constraints', () => {
    expect(() => validateHttpResponse(CONTRACT, 'GET', '/health', 418, { detail: { code: 'teapot' } }))
      .toThrow(ContractViolationError);
    expect(() => validateHttpResponse(CONTRACT, 'GET', '/health', 200, { ok: true, mode: 'dev-mock' }))
      .toThrow(ContractViolationError);
    expect(() => validateHttpResponse(CONTRACT, 'DELETE', '/api/conversations/{conversation_id}', 204, { ok: true }))
      .toThrow(ContractViolationError);
    expect(() => validateHttpResponse(CONTRACT, 'GET', '/api/data/export', 200, ZIP_MAGIC, {
      contentType: 'application/json',
    })).toThrow(ContractViolationError);
    expect(() => validateHttpResponse(CONTRACT, 'GET', '/api/asset-pack/{path}', 206, new Uint8Array([1, 2]), {
      contentType: 'audio/ogg',
      headers: {},
    })).toThrow(ContractViolationError);
    expect(() => validateHttpResponse(CONTRACT, 'GET', '/api/conversations', 503, { error: 'wrong_envelope' }))
      .toThrow(ContractViolationError);
    expect(() => validateHttpQuery(CONTRACT, 'GET', '/api/data/export', { kind: 'memory', format: 'md' }))
      .toThrow(ContractViolationError);
  });

  it('catches an intentionally corrupted frame emitted from a live dev-mock scenario', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const emitted: Frame[] = [];
    const socket = mock.connect(makeUrl('/ws/chat?session_id=neg', 'streaming'), (frame) => emitted.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    const ready = emitted.find((f) => f.type === 'session.ready');
    expect(ready).toBeDefined();
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', ready)).not.toThrow();

    // Intentionally drop a required field and add an unexpected field -> validator must reject.
    const { emotion: _removed, ...missingEmotion } = ready!;
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', missingEmotion))
      .toThrow(ContractViolationError);
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', { ...ready, drift_field: 'boom' }))
      .toThrow(ContractViolationError);
    socket.close();
    mock.dispose();
  });
});

describe('dev-mock 28-scenario contract validation against contracts/protocol.v1.json', () => {
  it('covers exactly 28 dev-mock scenarios', () => {
    expect(ALL_SCENARIO_NAMES).toHaveLength(28);
  });

  it.each(ALL_SCENARIO_NAMES)('scenario %s produces contract-valid /ws/chat frames and /api/* responses', (scenarioName) => {
    const frames = exerciseScenario(scenarioName);
    expect(frames.length).toBeGreaterThan(0);
  });

  it('achieves complete 2xx HTTP endpoint (69/70) and /ws/chat frame coverage across all 28 scenarios', () => {
    const observedHttpSuccess = new Set<string>();
    const observedWsS2c = new Set<string>();
    for (const name of ALL_SCENARIO_NAMES) {
      exerciseScenario(name, observedHttpSuccess, observedWsS2c);
    }
    // Also exercise the 200 success path of DELETE /api/data/location/previous (default scenarios start with previousPath=null).
    const relocatedStore = createDataStore({
      location: { previousPath: 'C:\\Users\\lab\\AppData\\Roaming\\AmadeusOld', previousExists: true },
    }, null);
    const deletePrev = wireSerialize(handleData(new URL('/api/data/location/previous', BASE_URL), 'DELETE', {}, relocatedStore)!);
    expect(deletePrev.status).toBe(200);
    validateHttpResponse(CONTRACT, 'DELETE', '/api/data/location/previous', deletePrev.status, deletePrev.body, {
      contentType: deletePrev.contentType,
      headers: deletePrev.headers,
    });
    observedHttpSuccess.add('DELETE /api/data/location/previous');

    const expectedHttp = new Set(
      Object.keys(CONTRACT.http.endpoints).filter((key) => !UNIMPLEMENTED_IN_DEV_MOCK.has(key)),
    );
    expect(observedHttpSuccess).toEqual(expectedHttp);
    expect(observedWsS2c).toEqual(EXPECTED_DEV_MOCK_WS_S2C);
  });

  it('uses current backend built-in default models and refreshed official vendor model lists in providers.ts', () => {
    const mock = createMockRuntime();
    const providersRes = mock.rest(new URL('/api/providers', BASE_URL), 'GET');
    expect(providersRes.status).toBe(200);
    const rows = providersRes.body as Array<{ id: string; default_model: string }>;
    const defaults = Object.fromEntries(rows.map((r) => [r.id, r.default_model]));
    expect(defaults.glm).toBe('glm-5.3');
    expect(defaults.openai).toBe('gpt-6-luna');
    expect(defaults.gemini).toBe('gemini-4-hydrogen');

    const lists = {
      gemini: modelsFor({ id: 'gemini', display_name: 'Gemini', default_model: 'gemini-4-hydrogen', configured: true }),
      moonshot: modelsFor({ id: 'custom:1', display_name: 'Kimi', default_model: '', configured: true, base_url: 'https://api.moonshot.ai/v1' }),
      dashscope: modelsFor({ id: 'custom:2', display_name: 'Qwen', default_model: '', configured: true, base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1' }),
      siliconflow: modelsFor({ id: 'custom:3', display_name: 'SF', default_model: '', configured: true, base_url: 'https://api.siliconflow.cn/v1' }),
      openrouter: modelsFor({ id: 'custom:4', display_name: 'OR', default_model: '', configured: true, base_url: 'https://openrouter.ai/api/v1' }),
      local: modelsFor({ id: 'custom:5', display_name: 'Ollama', default_model: '', configured: false, base_url: 'http://127.0.0.1:11434/v1' }),
    };
    const allIds = Object.values(lists).flat();
    for (const stale of [
      'glm-5.2', 'gpt-5.6-luna', 'gemini-3.6-flash', 'gemini-3.5-flash',
      'kimi-k2-turbo-preview', 'kimi-k2-0905-preview', 'zai-org/GLM-4.6',
      'anthropic/claude-sonnet-4.5', 'openai/gpt-5.1', 'google/gemini-3-pro',
    ]) {
      expect(allIds).not.toContain(stale);
    }
    expect(lists.openrouter).toContain('anthropic/claude-sonnet-5.5');
    expect(lists.moonshot).toContain('kimi-k3.1-pro');
  });
});
