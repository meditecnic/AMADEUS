// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type ProtocolContract, validateWsFrame, validateWsFrameJson } from './contractValidator';
import { createMockRuntime, type Frame } from './runtime';
import type { Sheet, SourcesSheet } from '../workstation/stage2/types';

/*
 * [511] The drafting scenario: her turns and her sheets travel as contract frames on /ws/chat (validated here frame by
 * frame, strictly), attachments and search settings through the same /api routes as in the shipped app.
 */

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CONTRACT: ProtocolContract = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, '../../../contracts/protocol.v1.json'), 'utf8'),
);
const BASE = 'http://localhost:1420';

function url(pathAndQuery: string, scenario = 'drafting') {
  const u = new URL(pathAndQuery, BASE);
  u.searchParams.set('scenario', scenario);
  return u;
}

function open(conversationId: string, worldline: 'steins_gate' | 'beta') {
  const mock = createMockRuntime();
  const frames: Frame[] = [];
  const socket = mock.connect(url('/ws/chat?session_id=s2-session'), (raw) => {
    frames.push(validateWsFrameJson(CONTRACT, '/ws/chat', 'server_to_client', JSON.stringify(raw)) as Frame);
  }, 'drafting-client');
  const send = (frame: Frame) => {
    validateWsFrame(CONTRACT, '/ws/chat', 'client_to_server', frame);
    socket.receive(frame);
  };
  send({ type: 'auth', worldline, conversation_mode: 'history', conversation_id: conversationId });
  vi.advanceTimersByTime(2_000);
  const rest = (method: string, path: string, body: Frame = {}, meta?: Parameters<typeof mock.rest>[5]) =>
    mock.rest(url(path), method, body, 'drafting-client', '', meta);
  const say = (content: string, attachmentIds: string[] = []) => {
    const from = frames.length;
    send({ type: 'chat.send', content, ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}) });
    vi.advanceTimersByTime(30_000);
    const out = frames.slice(from);
    const sheets = (out.find((frame) => frame.type === 'turn.completed')?.sheets ?? []) as Sheet[];
    return { out, sheets, zh: out.filter((f) => f.type === 'segment.ready').map((f) => f.zh).join('') };
  };
  return { frames, send, rest, say };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe('[511] drafting scenario', () => {
  it('writes a sheet for a code request, growing in turn.sheets, and keeps casual lines bare', () => {
    const chat = open('drafting-sg', 'steins_gate');
    const casual = chat.say('今天有点累。');
    expect(casual.out.map((frame) => frame.type)).toContain('turn.completed');
    expect(casual.sheets).toEqual([]);

    const code = chat.say('帮我写个脚本，找出读数跳变的时刻。');
    // The seeded conversation has sheets 01 and 02.
    expect(code.sheets).toMatchObject([{ kind: 'text', no: 3 }]);
    const grown = code.out.filter((frame) => frame.type === 'turn.sheets').map((frame) => (frame.sheets as Sheet[])[0]);
    expect(grown.length).toBeGreaterThan(2);
    expect(grown[0]).toMatchObject({ id: code.sheets[0].id, drawing: true });
    expect(grown[grown.length - 1]).toEqual(code.sheets[0]);
  });

  it('sends a web look-up as a status frame naming web_search, then a sources sheet, unless looking up is switched off', () => {
    const chat = open('drafting-beta', 'beta');
    const on = chat.say('查一下最近关于时间晶体的报道。');
    expect(on.out.find((frame) => frame.type === 'status')).toMatchObject({ tool: 'web_search' });
    expect(on.sheets).toMatchObject([{ kind: 'sources', untrusted: true }]);

    chat.rest('PATCH', '/api/search/settings', { enabled: false });
    const off = chat.say('查一下最近关于时间晶体的报道。');
    expect(off.out.some((frame) => frame.type === 'status')).toBe(false);
    expect(off.zh).toContain('联网搜索是关着的');
    expect(off.sheets).toEqual([]);
  });

  it('answers a request for the formulas and for a flowchart with a sheet of each', () => {
    const chat = open('drafting-sg', 'steins_gate');
    expect(chat.say('把跳变的判据写成公式。').sheets).toMatchObject([{ no: 3, text: expect.stringContaining('\\varepsilon') }]);
    expect(chat.say('再画个流程图。').sheets).toMatchObject([{ no: 4, text: expect.stringMatching(/^```mermaid\nflowchart /) }]);
  });

  it('answers an attached file with a table', () => {
    const chat = open('drafting-sg', 'steins_gate');
    const uploaded = chat.rest(
      'POST', '/api/conversations/drafting-sg/attachments?session_id=s2-session&worldline=steins_gate&name=readings.csv', {},
      { contentType: 'text/csv', rawBody: new TextEncoder().encode('time,value\n23:30,1.02\n') },
    );
    const { id } = uploaded.body as { id: string };
    expect(chat.say('', [id]).sheets).toMatchObject([{ title: expect.stringContaining('readings.csv') }]);
  });

  it('drops the sheet of a turn stopped before it was finished', () => {
    const chat = open('drafting-sg', 'steins_gate');
    const from = chat.frames.length;
    chat.send({ type: 'chat.send', content: '列个表对比一下这四台。' });
    vi.advanceTimersByTime(400);
    chat.send({ type: 'turn.cancel' });
    vi.advanceTimersByTime(30_000);
    expect(chat.frames.slice(from).map((frame) => frame.type)).toContain('turn.history_saved');
    expect(chat.frames.slice(from).some((frame) => frame.type === 'turn.completed')).toBe(false);
    expect(chat.say('再列个表对比一下这四台。').sheets).toMatchObject([{ no: 3 }]);
  });

  it('routes look-ups through the search services in their order, spending from the one that ran it', () => {
    const chat = open('drafting-sg', 'steins_gate');
    type Row = { configured: boolean; search: { used_local: number; cost_per_call: number } };
    const settings = () => chat.rest('GET', '/api/search/settings').body as { order: string[]; providers: Record<string, Row> };
    const change = (body: Frame) => expect(chat.rest('PATCH', '/api/search/settings', body).status).toBe(200);
    const via = (turn: { sheets: Sheet[] }) => (turn.sheets[0] as SourcesSheet).via;

    const before = settings().providers.tinyfish.search;
    expect(via(chat.say('查一下最近关于时间晶体的报道。'))).toBe('TinyFish');
    expect(settings().providers.tinyfish.search.used_local).toBe(before.used_local + before.cost_per_call);

    change({ order: ['firecrawl', 'tinyfish', 'exa', 'tavily', 'gemini_native'] });
    expect(via(chat.say('再查查时间晶体的最新新闻。'))).toBe('Firecrawl');

    // Exa alone has a key, and its allowance is spent; then DeepSeek's own search, if you turn it on.
    for (const id of ['tinyfish', 'firecrawl']) chat.rest('DELETE', `/api/search/credential?provider=${id}`);
    expect(chat.say('查一下时间晶体的资料。').zh).toContain('免费额度用完了');
    change({ deepseek_search_fallback: true });
    expect(via(chat.say('查一下时间晶体的官网。'))).toBe('DeepSeek');
    change({ deepseek_search_fallback: false });

    // No key anywhere: nothing, until Tavily's keyless mode is on (off by default, U 12-09).
    chat.rest('DELETE', '/api/search/credential?provider=exa');
    expect(chat.say('查一下时间晶体的来历。').zh).toContain('还没接上搜索服务');
    change({ keyless_fallback: true });
    expect(via(chat.say('查一下时间晶体的出处。'))).toBe('Tavily 免密钥');
  });
});
