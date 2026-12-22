// @vitest-environment node
import { once } from 'node:events';
import fs from 'node:fs';
import { request as httpRequest } from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer, type ViteDevServer } from 'vite';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WebSocket } from 'ws';
import { MOCK_LOCAL_TOKEN } from './auth';
import {
  ContractViolationError,
  parseContractJson,
  type ProtocolContract,
  validateHttpQuery,
  validateHttpRequest,
  validateHttpResponse,
  validateSchema,
  validateWsCloseCode,
  validateWsFrame,
  validateWsFrameJson,
} from './contractValidator';
import type { AssetPackRequestMeta } from './assetPackMock';
import { createDataStore, handleData, type Reply } from './data';
import { createMemoryStore, handleMemory } from './memory';
import { modelsFor } from './providers';
import { createMockRuntime, type Frame } from './runtime';
import { scenarios } from './scenarios';
import { devMockPlugin } from './vite-plugin-mock';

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
 * All 19 server_to_client frame types on /ws/chat that dev-mock emits (excluding audio/TTS
 * streaming frames, heartbeat, and translation repair, which the silent mock intentionally
 * never emits).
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
  'status',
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
  const serialized = reply.body === undefined ? null : parseContractJson(JSON.stringify(reply.body));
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
    const brokenReply = callRest(
      'POST',
      '/api/data/backups/{backup_id}/restore',
      `/api/data/backups/${brokenBackup.id}/restore`,
    );
    expect(brokenReply.status).toBe(400);
    expect(brokenReply.body).toMatchObject({ detail: { code: 'invalid_backup' } });
  }
  const badRestoreId = callRest('POST', '/api/data/backups/{backup_id}/restore', '/api/data/backups/nonexistent-backup/restore');
  expect(badRestoreId.status).toBe(400);
  expect(badRestoreId.body).toMatchObject({ detail: { code: 'invalid_backup_id' } });
  const missingRestoreId = callRest(
    'POST',
    '/api/data/backups/{backup_id}/restore',
    '/api/data/backups/20990101T000000000000Z-manual/restore',
  );
  expect(missingRestoreId.status).toBe(404);
  const badDeleteId = callRest('DELETE', '/api/data/backups/{backup_id}', '/api/data/backups/nonexistent-backup');
  expect(badDeleteId.status).toBe(400);
  expect(badDeleteId.body).toMatchObject({ detail: { code: 'invalid_backup_id' } });
  const missingDeleteId = callRest(
    'DELETE',
    '/api/data/backups/{backup_id}',
    '/api/data/backups/20990101T000000000000Z-manual',
  );
  expect(missingDeleteId.status).toBe(404);
  callRest('DELETE', '/api/data/restore', '/api/data/restore');
  if (validBackup) {
    callRest('POST', '/api/data/backups/{backup_id}/restore', `/api/data/backups/${validBackup.id}/restore`);
    const cleared = callRest('POST', '/api/data/backups/clear-automatic', '/api/data/backups/clear-automatic');
    if (cleared.status === 200) {
      expect((cleared.body as { kept: { id: string; reason: string }[] }).kept).toContainEqual({
        id: validBackup.id,
        reason: 'pending_restore',
      });
    }
    callRest('DELETE', '/api/data/restore', '/api/data/restore');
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
  callRest('POST', '/api/providers/model-catalog/refresh', '/api/providers/model-catalog/refresh');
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
    const optedIn = callRest('PATCH', '/api/capabilities/opt-in', '/api/capabilities/opt-in', {
      body: { provider_id: pid, model: 'kimi-k3.1-pro', capability: 'ocr', enabled: true },
      validateRequest: true,
    });
    expect((optedIn.body as { capabilities: { ocr: { opt_in: unknown } } }).capabilities.ocr.opt_in).toEqual({ required: true, enabled: true });
    callRest('DELETE', '/api/providers/custom-profiles/{provider_id}', `/api/providers/custom-profiles/${pid}`);
  }
  callRest('GET', '/api/search/settings', '/api/search/settings');
  callRest('PATCH', '/api/search/settings', '/api/search/settings', {
    body: { order: ['firecrawl', 'tavily', 'tinyfish', 'exa', 'gemini_native'], keyless_fallback: false },
    validateRequest: true,
  });
  callRest('PUT', '/api/search/credential', '/api/search/credential', {
    body: { provider: 'tavily', api_key: 'mock-search-key' },
    validateRequest: true,
  });
  callRest('DELETE', '/api/search/credential', '/api/search/credential?provider=tavily');
  const capQuery = 'provider_id=deepseek&model=deepseek-chat';
  callRest('GET', '/api/capabilities', `/api/capabilities?${capQuery}`);
  callRest('PATCH', '/api/capabilities/opt-in', '/api/capabilities/opt-in', {
    body: { provider_id: 'deepseek', model: 'deepseek-chat', capability: 'ocr', enabled: true },
    validateRequest: true,
  });
  callRest('GET', '/api/voice/input', '/api/voice/input');
  callRest('PATCH', '/api/voice/input', '/api/voice/input', {
    body: { deepseek_asr_fallback: true },
    validateRequest: true,
  });
  callRest('POST', '/api/voice/input/model/download', '/api/voice/input/model/download');
  callRest('GET', '/api/voice/output', '/api/voice/output');
  callRest('POST', '/api/voice/output/import', '/api/voice/output/import', {
    body: { source_path: 'D:\\kurisu-voice' },
    validateRequest: true,
  });
  callRest('POST', '/api/voice/output/sample', '/api/voice/output/sample', { validateRequest: true });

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
    if (scenarioName === 'rollback') {
      const socket = mock.connect(makeUrl('/ws/chat?session_id=contract-session', scenarioName), (frame) => {
        validateWsFrameJson(CONTRACT, '/ws/chat', 'server_to_client', JSON.stringify(frame));
      }, client);
      socket.receive({ type: 'auth', worldline: 'steins_gate',
        conversation_mode: 'history', conversation_id: sampleConvId });
      vi.runAllTimers();
      const regenerate = (id: number) => callRest(
        'POST', '/api/conversations/{conversation_id}/regenerate',
        `/api/conversations/${sampleConvId}/regenerate?${convQuery}`,
        { body: { message_id: id }, validateRequest: true },
      );
      const last = msgs[msgs.length - 1].id;
      expect(regenerate(msgs[1].id).body).toEqual({ detail: { code: 'stale_message' } });
      expect(regenerate(last).status).toBe(202);
      expect(regenerate(last).body).toEqual({ detail: { code: 'turn_busy' } });
      socket.receive({ type: 'turn.cancel' });
      expect(regenerate(last).status).toBe(202);
      vi.runAllTimers();
      expect(regenerate(last).status).toBe(409);
      socket.close();
    }
    const attachmentsPath = `/api/conversations/${sampleConvId}/attachments`;
    const uploaded = callRest(
      'POST',
      '/api/conversations/{conversation_id}/attachments',
      `${attachmentsPath}?${convQuery}&name=${encodeURIComponent('截图.png')}`,
      { meta: { contentType: 'image/png', rawBody: new Uint8Array([0x89, 0x50, 0x4e, 0x47]) } },
    );
    const docxUploaded = callRest(
      'POST',
      '/api/conversations/{conversation_id}/attachments',
      `${attachmentsPath}?${convQuery}&name=${encodeURIComponent('笔记.docx')}`,
      {
        meta: {
          contentType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          rawBody: ZIP_MAGIC,
        },
      },
    );
    if (!isCorrupt) expect(docxUploaded.status).toBe(422);
    const unsupported = callRest(
      'POST',
      '/api/conversations/{conversation_id}/attachments',
      `${attachmentsPath}?${convQuery}&name=a.zip`,
      { meta: { contentType: 'application/zip', rawBody: ZIP_MAGIC } },
    );
    expect(unsupported.status).toBe(415);
    const attachmentId = uploaded.status === 201 ? (uploaded.body as { id: string }).id : null;
    if (attachmentId) {
      callRest(
        'GET',
        '/api/conversations/{conversation_id}/attachments/{attachment_id}/thumbnail',
        `${attachmentsPath}/${attachmentId}/thumbnail?${convQuery}`,
      );
      callRest(
        'DELETE',
        '/api/conversations/{conversation_id}/attachments/{attachment_id}',
        `${attachmentsPath}/${attachmentId}?${convQuery}`,
      );
      const gone = callRest(
        'GET',
        '/api/conversations/{conversation_id}/attachments/{attachment_id}/thumbnail',
        `${attachmentsPath}/${attachmentId}/thumbnail?${convQuery}`,
      );
      expect(gone.status).not.toBe(200);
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
  const missingJobRetry = callRest('POST', '/api/memory/jobs/{job_id}/retry', `/api/memory/jobs/job-missing/retry?${memQ}`);
  if (!isCorrupt) {
    expect(missingJobRetry.status).toBe(404);
    expect(missingJobRetry.body).toMatchObject({ detail: { code: 'job_not_found' } });
  }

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
    const rawJson = JSON.stringify(rawFrame);
    const frame = validateWsFrameJson(CONTRACT, '/ws/chat', 'server_to_client', rawJson) as Frame;
    frames.push(frame);
    if (typeof frame.type === 'string') observedWsS2c?.add(frame.type);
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
      // Actual WebSocket close code (1012 / 4401) is emitted by vite-plugin-mock.ts
      // and validated live over a real Vite WebSocket connection below.
      closedByServer = true;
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
    const accepted = [...frames].reverse().find((f) => f.type === 'turn.accepted' && f.queued === true) as { task_id?: string } | undefined;
    if (accepted?.task_id) {
      wsSend(socket, { type: 'turn.withdraw', task_id: accepted.task_id });
    }
    wsSend(socket, { type: 'turn.cancel' });

    if (scenarioCfg.transport.closeAfterReadyMs === null) {
      if (scenarioCfg.startDelayTrigger && !scenarioCfg.chatError) {
        wsSend(socket, { type: 'chat.send', content: `pre-start cancel ${scenarioCfg.startDelayTrigger}` });
        wsSend(socket, { type: 'turn.cancel' });
      }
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
  if (!scenarioCfg.authError) {
    const probe = mock.connect(
      makeUrl('/ws/chat?session_id=ws-contract-session', scenarioName),
      sendFrame,
      `${wsClient}-switch-probe`,
    );
    wsSend(probe, { type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
    if (scenarioCfg.transport.readyDelayMs) {
      vi.advanceTimersByTime(scenarioCfg.transport.readyDelayMs);
    }
    wsSend(probe, { type: 'conversation.switch', request_id: 'cs-missing', conversation_id: 'missing-conv' });
    probe.close();
  }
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

  it('matches Python contract_validator.py on cross-language boundary samples (JSON integers, whitespace, Unicode code points)', () => {
    // Mirrored verbatim in backend/tests/test_protocol_contract.py::test_contract_validator_cross_language_boundary_samples.
    // 1. JSON integer semantics: `1.0` parsed from raw JSON is a float -> rejected for integer, accepted for number.
    const floatFrame = parseContractJson(
      '{"type":"turn.started","conversation_id":"c1","turn_id":"t1","generation":1.0}',
    );
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', floatFrame))
      .toThrow(ContractViolationError);
    expect(() => validateWsFrameJson(
      CONTRACT,
      '/ws/chat',
      'server_to_client',
      '{"type":"turn.started","conversation_id":"c1","turn_id":"t1","generation":1.0}',
    )).toThrow(ContractViolationError);

    const intFrame = parseContractJson(
      '{"type":"turn.started","conversation_id":"c1","turn_id":"t1","generation":1}',
    );
    expect(() => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', intFrame)).not.toThrow();

    expect(() => validateSchema(parseContractJson('1.0'), { type: 'number', minimum: 0 }, CONTRACT.definitions))
      .not.toThrow();
    expect(() => validateSchema(true, { type: 'integer' }, CONTRACT.definitions)).toThrow(ContractViolationError);
    expect(() => validateSchema(false, { type: 'number' }, CONTRACT.definitions)).toThrow(ContractViolationError);

    // 2. Whitespace semantics: matches Python str.strip() (rejects U+0085 NEL, U+001C FS, U+00A0 NBSP).
    for (const wsOnly of ['\u0085', '\u001c', '\u00a0', ' \t\r\n']) {
      expect(() => validateHttpQuery(CONTRACT, 'GET', '/api/data/usage', {
        range: 'conversation',
        conversation_id: wsOnly,
      })).toThrow(ContractViolationError);
    }
    expect(() => validateHttpQuery(CONTRACT, 'GET', '/api/data/usage', {
      range: 'conversation',
      conversation_id: '\u0085conv-1\u0085',
    })).not.toThrow();

    // 3. String minLength counts Unicode code points (emoji "😀" is 1 code point, not 2 UTF-16 code units).
    expect(() => validateSchema('😀', { type: 'string', minLength: 1 }, CONTRACT.definitions)).not.toThrow();
    expect(() => validateSchema('😀', { type: 'string', minLength: 2 }, CONTRACT.definitions))
      .toThrow(ContractViolationError);
    expect(() => validateSchema('😀😀', { type: 'string', minLength: 2 }, CONTRACT.definitions)).not.toThrow();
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

describe('chat.send settlement in dev-mock', () => {
  const rejections = new Set((CONTRACT.definitions.chat_send_rejection_code as { enum: string[] }).enum);
  const errors = (frames: Frame[]) => frames.filter(frame => frame.type === 'error');

  it.each(['streaming', 'rollback'])('settles each chat.send once and rejects only with chat_send_rejection_code (%s)', scenario => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    let frames: Frame[] = [];
    const socket = mock.connect(new URL(`/ws/chat?session_id=settle&scenario=${scenario}`, 'http://localhost:1420'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    for (const fields of [
      { content: 'first line' }, { content: 'second line' }, { content: '', attachment_ids: ['att-1'] },
      { content: 'a spoken line, edited', voice_preview_id: 'mock-voice-1' },
      { content: 'elsewhere', conversation_id: 'mock-conv-elsewhere' }, { content: 'fails [MOCK_SEND_FAIL]' },
    ]) {
      frames = [];
      socket.receive({ type: 'chat.send', ...fields });
      const settled = frames.filter(frame => frame.type === 'turn.accepted' || (frame.type === 'error' && rejections.has(String(frame.code))));
      expect(settled).toHaveLength(1);
      expect(errors(frames).every(frame => rejections.has(String(frame.code)))).toBe(true);
    }
    frames = [];
    socket.receive({ type: 'session.set_runtime', request_id: 'rt', provider_id: 'nonexistent' });
    socket.receive({ type: 'conversation.switch', request_id: 'cs', conversation_id: 'missing-conv' });
    socket.receive({ type: 'turn.cancel' });
    vi.runAllTimers();
    expect(errors(frames).some(frame => rejections.has(String(frame.code)))).toBe(false);
    socket.close();
    mock.dispose();
  });
});

describe('dev-mock /ws/voice and /api/voice/input', () => {
  const VOICE_S2C = Object.keys(CONTRACT.websockets['/ws/voice'].server_to_client);

  it('only transcribes, answers every frame the contract lists, and lets the line be sent with chat.send', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const seen = new Set<string>();
    let frames: Frame[] = [];
    let closed = 0;
    const open = () => mock.listenVoice(new URL('/ws/voice?session_id=voice-contract&worldline=beta', BASE_URL), (raw) => {
      const frame = validateWsFrameJson(CONTRACT, '/ws/voice', 'server_to_client', JSON.stringify(raw)) as Frame;
      seen.add(String(frame.type));
      frames.push(frame);
    }, () => { closed += 1; });
    const send = (socket: ReturnType<typeof open>, frame: Frame) => {
      validateWsFrame(CONTRACT, '/ws/voice', 'client_to_server', frame);
      socket.receive(frame);
    };
    const second = 16000 * 2;

    const early = open();
    send(early, { type: 'voice.commit' });
    expect(frames).toEqual([expect.objectContaining({ type: 'voice.error', code: 'unauthorized' })]);
    expect(closed).toBe(1);

    frames = [];
    const voice = open();
    send(voice, { type: 'auth' });
    send(voice, { type: 'ping' });
    // A rate the contract does not list is answered with invalid_audio_format.
    voice.receive({ type: 'voice.start', sample_rate: 11025, channels: 1 });
    send(voice, { type: 'voice.start', sample_rate: 16000, channels: 1 });
    voice.audio(second / 10);
    send(voice, { type: 'voice.commit' });
    voice.audio(second / 2);
    send(voice, { type: 'voice.cancel' });
    voice.audio(second);
    expect(frames.map((frame) => frame.type)).toEqual([
      'voice.ready', 'pong', 'voice.error', 'voice.discarded', 'voice.cancelled', 'voice.error',
    ]);
    expect(frames[0]).toMatchObject({ worldline: 'beta' });
    expect(frames.at(-1)).toMatchObject({ code: 'stt_unavailable' });

    frames = [];
    expect(mock.rest(new URL('/api/voice/input', BASE_URL), 'PATCH', { deepseek_asr_fallback: true }).status).toBe(200);
    voice.audio(second);
    send(voice, { type: 'voice.commit' });
    expect(frames.map((frame) => frame.type)).toEqual(['stt.status', 'stt.final']);
    const final = frames[1];
    expect(final.content).toBeTruthy();
    expect(final.preview_id).toEqual(expect.any(String));

    for (const type of VOICE_S2C) expect(seen, type).toContain(type);

    const chat: Frame[] = [];
    const socket = mock.connect(new URL('/ws/chat?session_id=voice-contract', BASE_URL), (frame) => chat.push(frame));
    socket.receive({ type: 'auth', worldline: 'beta' });
    socket.receive({ type: 'chat.send', content: `${final.content}！`, voice_preview_id: final.preview_id });
    expect(chat.map((frame) => frame.type)).toContain('turn.accepted');
    socket.close();
    mock.dispose();
    vi.useRealTimers();
  });

  it('downloads the model with progress, then refuses a second download as the backend does', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const call = (method: string, pathname: string, body: Frame = {}) => {
      if (method === 'PATCH') validateHttpRequest(CONTRACT, method, pathname, body);
      const wire = wireSerialize(mock.rest(new URL(pathname, BASE_URL), method, body));
      validateHttpResponse(CONTRACT, method, pathname, wire.status, wire.body, { contentType: wire.contentType, headers: wire.headers });
      return wire as { status: number; body: { local_model: { state: string; downloaded_bytes: number; size_bytes: number; manual_path: string | null } } };
    };
    expect(call('GET', '/api/voice/input').body.local_model).toMatchObject({ state: 'absent', downloaded_bytes: 0 });
    expect(call('GET', '/api/voice/input').body.local_model.manual_path).toEqual(expect.any(String));
    expect(call('POST', '/api/voice/input/model/download').status).toBe(202);
    vi.advanceTimersByTime(1000);
    const half = call('GET', '/api/voice/input').body.local_model;
    expect(half.state).toBe('downloading');
    expect(half.downloaded_bytes).toBeGreaterThan(0);
    expect(half.downloaded_bytes).toBeLessThan(half.size_bytes);
    vi.advanceTimersByTime(1500);
    expect(call('GET', '/api/voice/input').body.local_model).toMatchObject({ state: 'ready' });
    expect(call('POST', '/api/voice/input/model/download').status).toBe(409);
    mock.dispose();
    vi.useRealTimers();
  });

  it('[674] validates runtime: missing and unavailable fallback branches across voice settings, capabilities, and /ws/voice', () => {
    const mock = createMockRuntime({ voice: { runtime: 'missing', fallbackAvailable: false } });
    const call = (method: string, pathAndQuery: string, body: Frame = {}) => {
      const [pathOnly] = pathAndQuery.split('?');
      if (method === 'PATCH') validateHttpRequest(CONTRACT, method, pathOnly, body);
      const wire = wireSerialize(mock.rest(new URL(pathAndQuery, BASE_URL), method, body));
      validateHttpResponse(CONTRACT, method, pathOnly, wire.status, wire.body, {
        contentType: wire.contentType,
        headers: wire.headers,
      });
      return wire;
    };

    const initial = call('GET', '/api/voice/input');
    expect(initial.body).toMatchObject({
      local_model: { state: 'absent', runtime: 'missing' },
      deepseek_asr_fallback: { enabled: false, available: false },
    });
    const capBefore = call('GET', '/api/capabilities?provider_id=deepseek&model=deepseek-chat');
    expect((capBefore.body as { capabilities: { voice_input: unknown } }).capabilities.voice_input).toMatchObject({
      state: 'unavailable',
      reason: 'speech_runtime_missing',
    });

    const frames: Frame[] = [];
    const voice = mock.listenVoice(new URL('/ws/voice?session_id=voice-missing-rt', BASE_URL), (raw) => {
      frames.push(validateWsFrameJson(CONTRACT, '/ws/voice', 'server_to_client', JSON.stringify(raw)) as Frame);
    }, () => undefined);
    voice.receive({ type: 'auth' });
    voice.receive({ type: 'voice.start', sample_rate: 16000, channels: 1 });
    voice.audio(16000 * 2);
    expect(frames.at(-1)).toMatchObject({ type: 'voice.error', code: 'stt_unavailable' });
    expect(String(frames.at(-1)?.message)).toContain('运行库');
    expect(String(frames.at(-1)?.message)).not.toContain('没下载');

    const patched = call('PATCH', '/api/voice/input', { deepseek_asr_fallback: true });
    expect(patched.body).toMatchObject({
      local_model: { runtime: 'missing' },
      deepseek_asr_fallback: { enabled: true, available: false },
    });
    const capAfter = call('GET', '/api/capabilities?provider_id=deepseek&model=deepseek-chat');
    expect((capAfter.body as { capabilities: { voice_input: unknown } }).capabilities.voice_input).toMatchObject({
      state: 'unavailable',
      reason: 'speech_runtime_missing',
    });

    voice.audio(16000 * 2);
    voice.receive({ type: 'voice.commit' });
    expect(frames.at(-1)).toMatchObject({ type: 'voice.error', code: 'stt_unavailable' });
    expect(String(frames.at(-1)?.message)).toContain('密钥');
    expect(String(frames.at(-1)?.message)).not.toContain('也没打开');
    mock.dispose();
  });
});

describe('an explicit lookup in dev-mock, as the backend answers it', () => {
  it('without a search key says why under the reply; with one, hands the sources over with the reply and keeps them in history', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const client = 'lookup-client';
    const rest = (method: string, pathAndQuery: string, body: Frame = {}) => {
      const [pathOnly] = pathAndQuery.split('?');
      const wire = wireSerialize(mock.rest(new URL(pathAndQuery, BASE_URL), method, body, client));
      return { ...wire, pathOnly };
    };
    let frames: Frame[] = [];
    const socket = mock.connect(new URL('/ws/chat?session_id=lookup', BASE_URL), (frame) => {
      validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', frame);
      frames.push(frame);
    }, client);
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    vi.runAllTimers();

    frames = [];
    socket.receive({ type: 'chat.send', content: '帮我搜一下今天的新闻' });
    vi.runAllTimers();
    expect(frames.filter((frame) => frame.reason)).toEqual([
      { type: 'status', dsk: 'thinking', state: 'thinking', tool: 'web_search', reason: 'enable_deepseek_search' },
    ]);
    expect(frames.find((frame) => frame.type === 'turn.completed')).not.toHaveProperty('sheets');

    expect(rest('PUT', '/api/search/credential', { provider: 'exa', api_key: 'exa-key' }).status).toBe(200);
    frames = [];
    socket.receive({ type: 'chat.send', content: '再搜一下今天的新闻' });
    vi.runAllTimers();
    expect(frames.some((frame) => frame.reason)).toBe(false);
    const completed = frames.find((frame) => frame.type === 'turn.completed') as { conversation_id: string; sheets: Array<{ via: string }> };
    expect(completed.sheets.map((sheet) => sheet.via)).toEqual(['Exa']);
    const history = rest('GET', `/api/conversations/${completed.conversation_id}/messages?session_id=lookup`);
    validateHttpResponse(CONTRACT, 'GET', '/api/conversations/{conversation_id}/messages', history.status, history.body, {
      contentType: history.contentType, headers: history.headers,
    });
    expect((history.body as Array<{ role: string; sheets?: unknown }>).filter((row) => row.sheets).map((row) => row.role)).toEqual(['assistant']);
    socket.close();
    mock.dispose();
  });
});

describe('dev-mock 30-scenario contract validation against contracts/protocol.v1.json', () => {
  it('covers exactly 30 dev-mock scenarios', () => {
    expect(ALL_SCENARIO_NAMES).toHaveLength(30);
  });

  it.each(ALL_SCENARIO_NAMES)('scenario %s produces contract-valid /ws/chat frames and /api/* responses', (scenarioName) => {
    const frames = exerciseScenario(scenarioName);
    expect(frames.length).toBeGreaterThan(0);
  });

  it('achieves complete 2xx HTTP endpoint (69/70) and /ws/chat frame coverage across all 30 scenarios', () => {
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

    // Exercise the 200 success path of POST /api/memory/jobs/{job_id}/retry with a real seeded retryable failed job.
    const jobStore = createMemoryStore({
      facts: [],
      topics: [],
      jobs: [
        {
          job_id: 'job-retry-1',
          state: 'failed',
          retryable: true,
          attempt_count: 2,
          last_error_code: 'provider_unavailable',
        },
      ],
    });
    const jobScope = 'session_id=contract-session&worldline=steins_gate&identity_mode=self';
    const retried = wireSerialize(
      handleMemory(new URL(`/api/memory/jobs/job-retry-1/retry?${jobScope}`, BASE_URL), 'POST', {}, jobStore)!,
    );
    expect(retried.status).toBe(200);
    expect(retried.body).toMatchObject({ job_id: 'job-retry-1', state: 'pending', last_error_code: null });
    validateHttpResponse(CONTRACT, 'POST', '/api/memory/jobs/{job_id}/retry', retried.status, retried.body, {
      contentType: retried.contentType,
      headers: retried.headers,
    });
    observedHttpSuccess.add('POST /api/memory/jobs/{job_id}/retry');

    const expectedHttp = new Set(
      Object.keys(CONTRACT.http.endpoints).filter((key) => !UNIMPLEMENTED_IN_DEV_MOCK.has(key)),
    );
    expect(observedHttpSuccess).toEqual(expectedHttp);
    expect(observedWsS2c).toEqual(EXPECTED_DEV_MOCK_WS_S2C);
  });

  it('keeps the web search order, per-service keys and the default-off fallbacks apart', () => {
    const mock = createMockRuntime();
    const call = (method: string, pathAndQuery: string, body: Frame = {}) => {
      const [pathOnly] = pathAndQuery.split('?');
      if (Object.keys(body).length) validateHttpRequest(CONTRACT, method, pathOnly, body);
      const wire = wireSerialize(mock.rest(new URL(pathAndQuery, BASE_URL), method, body));
      validateHttpResponse(CONTRACT, method, pathOnly, wire.status, wire.body, {
        contentType: wire.contentType,
        headers: wire.headers,
      });
      return wire;
    };
    const initial = call('GET', '/api/search/settings');
    expect(initial.body).toMatchObject({
      order: ['tinyfish', 'exa', 'tavily', 'firecrawl', 'gemini_native'],
      configured: false,
      keyless_fallback: { enabled: false, scope: 'no_key_only' },
      deepseek_search_fallback: { enabled: false },
      model_native_paid_fallback: { enabled: false },
    });

    const saved = call('PUT', '/api/search/credential', { provider: 'firecrawl', api_key: 'fc-key-1' });
    expect(saved.body).toMatchObject({ configured: true, providers: { firecrawl: { configured: true }, tavily: { configured: false } } });

    const reordered = call('PATCH', '/api/search/settings', {
      order: ['firecrawl', 'tavily', 'tinyfish', 'exa', 'gemini_native'],
    });
    expect(reordered.body).toMatchObject({ order: ['firecrawl', 'tavily', 'tinyfish', 'exa', 'gemini_native'] });
    expect(call('PATCH', '/api/search/settings', { order: ['firecrawl', 'tavily'] }).status).toBe(422);

    const removed = call('DELETE', '/api/search/credential?provider=firecrawl');
    expect(removed.body).toMatchObject({ configured: false, order: ['firecrawl', 'tavily', 'tinyfish', 'exa', 'gemini_native'] });

    expect(call('PUT', '/api/search/credential', { provider: 'exa', api_key: 'exa-key' }).body)
      .toMatchObject({ provider: 'exa', configured: true, providers: { exa: { search: { used_local: 0, quota: 1400 } } } });
    expect(call('PATCH', '/api/search/settings', { deepseek_search_fallback: true }).body)
      .toMatchObject({ deepseek_search_fallback: { enabled: true } });
    const closed = call('PATCH', '/api/search/settings', { model_native_paid_fallback: true });
    expect([closed.status, closed.body]).toEqual([501, { detail: { code: 'not_open' } }]);
    mock.dispose();
  });

  it('keeps a compatible endpoint\'s ungated ability off until it is turned on, per address, and refuses a built-in', () => {
    const mock = createMockRuntime();
    const call = (method: string, pathAndQuery: string, body: Frame = {}) => {
      const [pathOnly] = pathAndQuery.split('?');
      if (Object.keys(body).length) validateHttpRequest(CONTRACT, method, pathOnly, body);
      const wire = wireSerialize(mock.rest(new URL(pathAndQuery, BASE_URL), method, body));
      validateHttpResponse(CONTRACT, method, pathOnly, wire.status, wire.body, { contentType: wire.contentType, headers: wire.headers });
      return wire;
    };
    type Ocr = { capabilities: { ocr: { state: string; reason: string | null; opt_in: { required: boolean; enabled: boolean } } } };
    const pid = (call('POST', '/api/providers/custom-profiles', {
      display_name: 'Aggregator', base_url: 'https://openrouter.ai/api/v1', default_model: 'qwen/qwen4-max',
    }).body as { provider_id: string }).provider_id;
    const ocr = () => (call('GET', `/api/capabilities?provider_id=${encodeURIComponent(pid)}&model=qwen%2Fqwen4-max`).body as Ocr).capabilities.ocr;
    const turn = (enabled: boolean, providerId = pid) => call('PATCH', '/api/capabilities/opt-in',
      { provider_id: providerId, model: 'qwen/qwen4-max', capability: 'ocr', enabled });

    expect(ocr()).toMatchObject({ state: 'off', reason: 'opt_in_required', opt_in: { required: true, enabled: false } });
    expect((turn(true).body as Ocr).capabilities.ocr).toMatchObject({ state: 'via', opt_in: { required: true, enabled: true } });
    expect(ocr().opt_in.enabled).toBe(true);
    expect(mock.rest(new URL(`/api/providers/custom-profiles/${pid}`, BASE_URL), 'PATCH', { base_url: 'https://opencode.ai/zen/go/v1' }).status).toBe(200);
    expect(ocr()).toMatchObject({ state: 'off', opt_in: { required: true, enabled: false } });
    expect(turn(true, 'deepseek').body).toEqual({ detail: { code: 'opt_in_not_required' } });
    expect(turn(true, 'custom:missing').status).toBe(404);
    mock.dispose();
  });

  it('answers an old client that switches by active_provider and reads provider/configured per key', () => {
    const mock = createMockRuntime();
    const call = (method: string, pathAndQuery: string, body: Frame = {}) => {
      const [pathOnly] = pathAndQuery.split('?');
      if (Object.keys(body).length) validateHttpRequest(CONTRACT, method, pathOnly, body);
      const wire = wireSerialize(mock.rest(new URL(pathAndQuery, BASE_URL), method, body));
      validateHttpResponse(CONTRACT, method, pathOnly, wire.status, wire.body, { contentType: wire.contentType, headers: wire.headers });
      return wire;
    };
    expect(call('GET', '/api/search/settings').body).toMatchObject({ active_provider: 'tavily', provider: 'tavily', fallback: null });
    expect(call('PUT', '/api/search/credential', { provider: 'tavily', api_key: 'tvly-1' }).body)
      .toMatchObject({ provider: 'tavily', configured: true });
    expect(call('PUT', '/api/search/credential', { provider: 'firecrawl', api_key: 'fc-1' }).body)
      .toMatchObject({ provider: 'firecrawl', configured: true, active_provider: 'tavily' });
    const switched = call('PATCH', '/api/search/settings', { active_provider: 'firecrawl' }).body as { order: string[] };
    expect(switched).toMatchObject({ active_provider: 'firecrawl', provider: 'firecrawl' });
    expect(switched.order.indexOf('firecrawl')).toBeLessThan(switched.order.indexOf('tavily'));
    expect(call('PATCH', '/api/search/settings', {
      order: ['tavily', 'firecrawl', 'tinyfish', 'exa', 'gemini_native'], active_provider: 'firecrawl',
    }).status).toBe(422);
    expect(call('DELETE', '/api/search/credential?provider=firecrawl').body)
      .toMatchObject({ provider: 'firecrawl', configured: false, active_provider: 'tavily' });
    const capabilities = call('GET', '/api/capabilities?provider_id=deepseek&model=deepseek-chat').body as {
      capabilities: { web_search: { sends_to: string[] } };
    };
    expect(capabilities.capabilities.web_search.sends_to).toEqual(['tavily']);
    mock.dispose();
  });

  it('enforces real-backend semantics for memory job retry and idempotent repeated memory deletions', () => {
    const scopeQ = 'session_id=mem-behav&worldline=steins_gate&identity_mode=self';
    const store = createMemoryStore({
      preset: 'normal',
      facts: [],
      topics: [],
      jobs: [
        { job_id: 'job-retryable', state: 'failed', retryable: true, attempt_count: 2, last_error_code: 'provider_unavailable' },
        { job_id: 'job-permanent', state: 'failed', retryable: false, attempt_count: 1, last_error_code: 'malformed_json' },
      ],
    });

    // Status exposes both failed jobs (without `state` field, matching repository.py).
    const statusBefore = wireSerialize(handleMemory(new URL(`/api/memory/status?${scopeQ}`, BASE_URL), 'GET', {}, store)!);
    expect(statusBefore.status).toBe(200);
    validateHttpResponse(CONTRACT, 'GET', '/api/memory/status', statusBefore.status, statusBefore.body, {
      contentType: statusBefore.contentType,
      headers: statusBefore.headers,
    });
    expect(statusBefore.body).toMatchObject({ failed_count: 2, pending_count: 0 });

    // Nonexistent job returns 404 job_not_found.
    const missing = wireSerialize(handleMemory(new URL(`/api/memory/jobs/no-such-job/retry?${scopeQ}`, BASE_URL), 'POST', {}, store)!);
    expect(missing.status).toBe(404);
    validateHttpResponse(CONTRACT, 'POST', '/api/memory/jobs/{job_id}/retry', missing.status, missing.body, {
      contentType: missing.contentType,
      headers: missing.headers,
    });
    expect(missing.body).toMatchObject({ detail: { code: 'job_not_found' } });

    // Permanent failure stays failed (idempotent no-op).
    const perm = wireSerialize(handleMemory(new URL(`/api/memory/jobs/job-permanent/retry?${scopeQ}`, BASE_URL), 'POST', {}, store)!);
    expect(perm.status).toBe(200);
    validateHttpResponse(CONTRACT, 'POST', '/api/memory/jobs/{job_id}/retry', perm.status, perm.body, {
      contentType: perm.contentType,
      headers: perm.headers,
    });
    expect(perm.body).toMatchObject({ job_id: 'job-permanent', state: 'failed', last_error_code: 'malformed_json' });

    // Retryable failure transitions to pending and clears last_error_code.
    const retried = wireSerialize(handleMemory(new URL(`/api/memory/jobs/job-retryable/retry?${scopeQ}`, BASE_URL), 'POST', {}, store)!);
    expect(retried.status).toBe(200);
    validateHttpResponse(CONTRACT, 'POST', '/api/memory/jobs/{job_id}/retry', retried.status, retried.body, {
      contentType: retried.contentType,
      headers: retried.headers,
    });
    expect(retried.body).toMatchObject({ job_id: 'job-retryable', state: 'pending', last_error_code: null });

    const statusAfter = wireSerialize(handleMemory(new URL(`/api/memory/status?${scopeQ}`, BASE_URL), 'GET', {}, store)!);
    expect(statusAfter.body).toMatchObject({ failed_count: 1, pending_count: 1 });

    // Repeated DELETE on a fact is idempotent (1st -> idempotent: false, 2nd -> 200 idempotent: true).
    const factsList = handleMemory(new URL(`/api/memory/facts?${scopeQ}`, BASE_URL), 'GET', {}, store)!.body as {
      facts: Array<{ fact_id: string; active_version: number }>;
    };
    const targetFact = factsList.facts[0];
    const delFact1 = wireSerialize(
      handleMemory(new URL(`/api/memory/facts/${targetFact.fact_id}?${scopeQ}&expected_version=${targetFact.active_version}`, BASE_URL), 'DELETE', {}, store)!,
    );
    expect(delFact1.status).toBe(200);
    validateHttpResponse(CONTRACT, 'DELETE', '/api/memory/facts/{fact_id}', delFact1.status, delFact1.body, {
      contentType: delFact1.contentType,
      headers: delFact1.headers,
    });
    expect(delFact1.body).toMatchObject({ fact_id: targetFact.fact_id, state: 'deleted', deleted: true, idempotent: false });

    const delFact2 = wireSerialize(
      handleMemory(new URL(`/api/memory/facts/${targetFact.fact_id}?${scopeQ}&expected_version=${targetFact.active_version}`, BASE_URL), 'DELETE', {}, store)!,
    );
    expect(delFact2.status).toBe(200);
    validateHttpResponse(CONTRACT, 'DELETE', '/api/memory/facts/{fact_id}', delFact2.status, delFact2.body, {
      contentType: delFact2.contentType,
      headers: delFact2.headers,
    });
    expect(delFact2.body).toMatchObject({ fact_id: targetFact.fact_id, state: 'deleted', deleted: true, idempotent: true });

    // Repeated DELETE on an experience is also idempotent (1st -> false, 2nd -> 200 true).
    const expList = handleMemory(new URL(`/api/memory/experiences?${scopeQ}`, BASE_URL), 'GET', {}, store)!.body as {
      experiences: Array<{ experience_id: string }>;
    };
    const targetExp = expList.experiences[0];
    const delExp1 = wireSerialize(
      handleMemory(new URL(`/api/memory/experiences/${targetExp.experience_id}?${scopeQ}`, BASE_URL), 'DELETE', {}, store)!,
    );
    expect(delExp1.status).toBe(200);
    validateHttpResponse(CONTRACT, 'DELETE', '/api/memory/experiences/{experience_id}', delExp1.status, delExp1.body, {
      contentType: delExp1.contentType,
      headers: delExp1.headers,
    });
    expect(delExp1.body).toMatchObject({ experience_id: targetExp.experience_id, state: 'deleted', deleted: true, idempotent: false });

    const delExp2 = wireSerialize(
      handleMemory(new URL(`/api/memory/experiences/${targetExp.experience_id}?${scopeQ}`, BASE_URL), 'DELETE', {}, store)!,
    );
    expect(delExp2.status).toBe(200);
    validateHttpResponse(CONTRACT, 'DELETE', '/api/memory/experiences/{experience_id}', delExp2.status, delExp2.body, {
      contentType: delExp2.contentType,
      headers: delExp2.headers,
    });
    expect(delExp2.body).toMatchObject({ experience_id: targetExp.experience_id, state: 'deleted', deleted: true, idempotent: true });
  });

  it('uses current backend built-in default models, capabilities, and refreshed official vendor model lists in providers.ts', () => {
    const mock = createMockRuntime();
    const providersRes = mock.rest(new URL('/api/providers', BASE_URL), 'GET');
    expect(providersRes.status).toBe(200);
    const rows = providersRes.body as Array<{
      id: string;
      default_model: string;
      tasks: string[];
      parameters: string[];
      structured_output: boolean;
      tools: boolean;
    }>;
    const byId = Object.fromEntries(rows.map((r) => [r.id, r]));
    expect(byId.glm.default_model).toBe('glm-5.3');
    expect(byId.openai.default_model).toBe('gpt-6-luna');
    expect(byId.gemini.default_model).toBe('gemini-4-hydrogen');

    // Capabilities & parameters must match backend/app/services/provider_runtime.py.
    const expectedTasks = ['chat', 'compression', 'memory', 'models', 'title', 'translation'];
    for (const id of ['deepseek', 'glm', 'openai', 'gemini']) {
      expect(byId[id].tasks).toEqual(expectedTasks);
      expect(byId[id].structured_output).toBe(true);
      expect(byId[id].tools).toBe(true);
    }
    expect(byId.deepseek.parameters).toEqual(['reasoning_effort', 'temperature', 'tool_choice', 'tools']);
    expect(byId.glm.parameters).toEqual(['reasoning_effort', 'temperature', 'tool_choice', 'tools']);
    expect(byId.openai.parameters).toEqual(['reasoning_effort', 'tool_choice', 'tools']);
    expect(byId.gemini.parameters).toEqual(['reasoning_effort', 'tool_choice', 'tools']);

    const lists = {
      gemini: modelsFor({ id: 'gemini', display_name: 'Gemini', default_model: 'gemini-4-hydrogen', configured: true }),
      moonshot: modelsFor({ id: 'custom:1', display_name: 'Kimi', default_model: '', configured: true, base_url: 'https://api.moonshot.ai/v1' }),
      kimiCode: modelsFor({ id: 'custom:6', display_name: 'Kimi Code', default_model: '', configured: true, base_url: 'https://api.kimi.com/coding/v1' }),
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
    expect(lists.kimiCode).toContain('k3.1-pro');
    expect(lists.kimiCode).not.toContain('k3');
    expect(lists.kimiCode).not.toContain('k3-256k');
    mock.dispose();
  });
});

function rawHttpCall(
  origin: string,
  method: string,
  requestPath: string,
  options: { headers?: Record<string, string>; body?: string } = {},
): Promise<{ status: number; headers: Record<string, string>; rawBytes: Uint8Array }> {
  return new Promise((resolve, reject) => {
    const req = httpRequest(
      `${origin}${requestPath}`,
      { method, headers: options.headers },
      (res) => {
        const chunks: Buffer[] = [];
        res.on('data', (chunk) => chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)));
        res.on('end', () => {
          const headers: Record<string, string> = {};
          for (const [k, v] of Object.entries(res.headers)) {
            if (v !== undefined) headers[k.toLowerCase()] = Array.isArray(v) ? v.join(', ') : v;
          }
          const buf = Buffer.concat(chunks);
          resolve({
            status: res.statusCode ?? 0,
            headers,
            rawBytes: new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength),
          });
        });
      },
    );
    req.on('error', reject);
    if (options.body !== undefined) req.write(options.body);
    req.end();
  });
}

describe('real Vite devMockPlugin wire entry contract validation', () => {
  it('validates live WebSocket close codes (4401, 1012), WS JSON frames, and representative HTTP wire headers/204 empty bodies', async () => {
    let server: ViteDevServer | undefined;
    try {
      server = await createServer({
        configFile: false,
        plugins: [devMockPlugin()],
        server: { host: '127.0.0.1', port: 0 },
        logLevel: 'silent',
      });
      await server.listen();
      const address = server.httpServer!.address() as { port: number };
      const origin = `http://127.0.0.1:${address.port}`;
      const wsOrigin = `ws://127.0.0.1:${address.port}`;
      const authHeaders = { Authorization: `Bearer ${MOCK_LOCAL_TOKEN}` };

      // 1. Live WebSocket close code 4401 from Vite upgrade adapter when token subprotocol is missing.
      const unauthWs = new WebSocket(`${wsOrigin}/ws/chat`, ['amadeus.local.v1']);
      const [unauthCode] = (await once(unauthWs, 'close')) as [number, Buffer];
      validateWsCloseCode(CONTRACT, '/ws/chat', unauthCode);
      expect(unauthCode).toBe(4401);

      // 2. Live WebSocket close code 1012 + live JSON frame from Vite adapter on `transport-close`.
      const closeWs = new WebSocket(
        `${wsOrigin}/ws/chat?scenario=transport-close&session_id=vite-wire-close`,
        ['amadeus.local.v1', `amadeus.token.${MOCK_LOCAL_TOKEN}`],
      );
      await once(closeWs, 'open');
      const readyPromise = once(closeWs, 'message') as Promise<[Buffer]>;
      const closePromise = once(closeWs, 'close') as Promise<[number, Buffer]>;
      closeWs.send(JSON.stringify({ type: 'auth', worldline: 'steins_gate' }));
      const [readyRaw] = await readyPromise;
      const readyFrame = validateWsFrameJson(
        CONTRACT,
        '/ws/chat',
        'server_to_client',
        readyRaw.toString('utf8'),
      ) as Frame;
      expect(readyFrame.type).toBe('session.ready');

      // Read the real close event code emitted by vite-plugin-mock.ts (not a hardcoded literal).
      const [serverCloseCode] = await closePromise;
      validateWsCloseCode(CONTRACT, '/ws/chat', serverCloseCode);
      expect(serverCloseCode).toBe(1012);

      // 2b. /ws/voice over the real plugin: binary audio in, one stt.final with a preview id out.
      const fallbackOn = await rawHttpCall(origin, 'PATCH', '/api/voice/input', {
        headers: { ...authHeaders, 'Content-Type': 'application/json' },
        body: JSON.stringify({ deepseek_asr_fallback: true }),
      });
      expect(fallbackOn.status).toBe(200);
      const voiceWs = new WebSocket(`${wsOrigin}/ws/voice?session_id=vite-wire-voice`, ['amadeus.local.v1', `amadeus.token.${MOCK_LOCAL_TOKEN}`]);
      await once(voiceWs, 'open');
      const voiceFrames: Frame[] = [];
      const pong = new Promise<void>((resolve) => {
        voiceWs.on('message', (raw: Buffer) => {
          const frame = validateWsFrameJson(CONTRACT, '/ws/voice', 'server_to_client', raw.toString('utf8')) as Frame;
          voiceFrames.push(frame);
          if (frame.type === 'pong') resolve();
        });
      });
      voiceWs.send(JSON.stringify({ type: 'auth' }));
      voiceWs.send(JSON.stringify({ type: 'voice.start', sample_rate: 16000, channels: 1 }));
      voiceWs.send(Buffer.alloc(16000));
      voiceWs.send(JSON.stringify({ type: 'voice.commit' }));
      voiceWs.send(JSON.stringify({ type: 'ping' }));
      await pong;
      expect(voiceFrames.map((frame) => frame.type)).toEqual(['voice.ready', 'stt.status', 'stt.final', 'pong']);
      voiceWs.close();

      // 3. Representative real HTTP responses directly from Vite middleware (real status, headers, raw bytes).
      const unauthHttp = await rawHttpCall(origin, 'GET', '/api/providers');
      expect(unauthHttp.status).toBe(401);
      validateHttpResponse(
        CONTRACT,
        'GET',
        '/api/providers',
        unauthHttp.status,
        parseContractJson(Buffer.from(unauthHttp.rawBytes).toString('utf8')),
        { headers: unauthHttp.headers },
      );

      const healthRes = await rawHttpCall(origin, 'GET', '/health', { headers: authHeaders });
      expect(healthRes.status).toBe(200);
      expect(healthRes.headers['content-type']).toContain('application/json');
      validateHttpResponse(
        CONTRACT,
        'GET',
        '/health',
        healthRes.status,
        parseContractJson(Buffer.from(healthRes.rawBytes).toString('utf8')),
        { headers: healthRes.headers },
      );

      // Real 201 create -> real 204 DELETE with empty wire body & stripped Content-Type header.
      const createdRes = await rawHttpCall(origin, 'POST', '/api/conversations', {
        headers: { ...authHeaders, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          session_id: 'vite-wire-http',
          worldline: 'steins_gate',
          identity_mode: 'self',
          provider_id: 'deepseek',
          model_id: 'deepseek-chat',
        }),
      });
      expect(createdRes.status).toBe(201);
      const createdBody = parseContractJson(Buffer.from(createdRes.rawBytes).toString('utf8')) as { id: string };
      validateHttpResponse(CONTRACT, 'POST', '/api/conversations', createdRes.status, createdBody, {
        headers: createdRes.headers,
      });

      const deletedRes = await rawHttpCall(
        origin,
        'DELETE',
        `/api/conversations/${encodeURIComponent(createdBody.id)}?session_id=vite-wire-http&worldline=steins_gate`,
        { headers: authHeaders },
      );
      expect(deletedRes.status).toBe(204);
      expect(deletedRes.rawBytes.byteLength).toBe(0);
      expect(deletedRes.headers['content-type']).toBeUndefined();
      validateHttpResponse(CONTRACT, 'DELETE', '/api/conversations/{conversation_id}', deletedRes.status, deletedRes.rawBytes, {
        headers: deletedRes.headers,
      });

      // Real binary ZIP export with Content-Type and Content-Disposition headers from Vite middleware.
      const exportRes = await rawHttpCall(
        origin,
        'GET',
        '/api/data/export?kind=conversations&format=json&worldline=all',
        { headers: authHeaders },
      );
      expect(exportRes.status).toBe(200);
      expect(exportRes.headers['content-type']).toContain('application/zip');
      expect(exportRes.headers['content-disposition']).toMatch(/^attachment; filename="/);
      expect(Array.from(exportRes.rawBytes.slice(0, 4))).toEqual([0x50, 0x4b, 0x03, 0x04]);
      validateHttpResponse(CONTRACT, 'GET', '/api/data/export', exportRes.status, exportRes.rawBytes, {
        headers: exportRes.headers,
      });

      // Real 400 invalid_backup_id on both backup endpoints over Vite HTTP entry.
      const badRestore = await rawHttpCall(origin, 'POST', '/api/data/backups/not-a-valid-id/restore', {
        headers: authHeaders,
      });
      expect(badRestore.status).toBe(400);
      const badRestoreBody = parseContractJson(Buffer.from(badRestore.rawBytes).toString('utf8'));
      validateHttpResponse(CONTRACT, 'POST', '/api/data/backups/{backup_id}/restore', badRestore.status, badRestoreBody, {
        headers: badRestore.headers,
      });
      expect(badRestoreBody).toMatchObject({ detail: { code: 'invalid_backup_id' } });

      const badDelete = await rawHttpCall(origin, 'DELETE', '/api/data/backups/not-a-valid-id', {
        headers: authHeaders,
      });
      expect(badDelete.status).toBe(400);
      const badDeleteBody = parseContractJson(Buffer.from(badDelete.rawBytes).toString('utf8'));
      validateHttpResponse(CONTRACT, 'DELETE', '/api/data/backups/{backup_id}', badDelete.status, badDeleteBody, {
        headers: badDelete.headers,
      });
      expect(badDeleteBody).toMatchObject({ detail: { code: 'invalid_backup_id' } });
    } finally {
      await server?.close();
    }
  }, 15_000);
});
