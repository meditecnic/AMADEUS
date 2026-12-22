// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type ProtocolContract, validateWsFrame, validateWsFrameJson } from './contractValidator';
import { createMockRuntime, type Frame } from './runtime';
import type { Reply } from './data';
import type { SearchPool, Sheet, SourcesSheet, TurnExtras } from '../workstation/stage2/types';

/*
 * [511] The drafting scenario: her turns and her sheets travel as contract frames on /ws/chat (validated here frame by
 * frame, strictly), while attachments and the web switch travel only on the dev-mock side channel /__mock/stage2/*.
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

function open(conversationId: string, worldline: 'steins_gate' | 'beta', scenario = 'drafting') {
  const mock = createMockRuntime();
  const frames: Frame[] = [];
  const socket = mock.connect(url('/ws/chat?session_id=s2-session', scenario), (raw) => {
    frames.push(validateWsFrameJson(CONTRACT, '/ws/chat', 'server_to_client', JSON.stringify(raw)) as Frame);
  }, 'stage2-client');
  const send = (frame: Frame) => {
    validateWsFrame(CONTRACT, '/ws/chat', 'client_to_server', frame);
    socket.receive(frame);
  };
  send({ type: 'auth', worldline, conversation_mode: 'history', conversation_id: conversationId });
  vi.advanceTimersByTime(2_000);
  const side = (route: string, method = 'GET', body: unknown = undefined): Reply =>
    mock.stage2(url(`/__mock/stage2/${route}`, scenario), method, body, 'stage2-client');
  const turns = () => (side(`turns?conversation_id=${conversationId}`).body as { turns: Record<string, TurnExtras> }).turns;
  /** One line from her composer: what goes beside it first, then chat.send with nothing but the words. */
  const say = (content: string, compose?: { attachments?: unknown[]; web?: boolean }) => {
    if (compose) expect(side('compose', 'POST', { attachments: [], web: false, ...compose }).status).toBe(200);
    const from = frames.length;
    send({ type: 'chat.send', content });
    vi.advanceTimersByTime(30_000);
    const out = frames.slice(from);
    const started = out.find((frame) => frame.type === 'turn.started');
    const sheets = (out.find((frame) => frame.type === 'turn.completed')?.sheets ?? []) as Sheet[];
    return { out, sheets, turnId: started?.turn_id as string, zh: out.filter((f) => f.type === 'segment.ready').map((f) => f.zh).join('') };
  };
  return { frames, send, side, turns, say };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe('[511] drafting scenario: turns on /ws/chat, extras on /__mock/stage2', () => {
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

  it('sends a web look-up as a status frame naming web_search, then a sources sheet, only when a search service is set up', () => {
    const chat = open('drafting-beta', 'beta');
    const off = chat.say('查一下最近关于时间晶体的报道。', { web: false });
    expect(off.out.some((frame) => frame.type === 'status')).toBe(false);
    expect(off.zh).toContain('还没接上搜索服务');
    expect(off.sheets).toEqual([]);

    const on = chat.say('查一下最近关于时间晶体的报道。', { web: true });
    expect(on.out.find((frame) => frame.type === 'status')).toMatchObject({ tool: 'web_search' });
    expect(chat.turns()[on.turnId].web).toBe(true);
    expect(on.sheets).toMatchObject([{ kind: 'sources', untrusted: true }]);
  });

  it('answers a request for the formulas and for a flowchart with a sheet of each', () => {
    const chat = open('drafting-sg', 'steins_gate');
    expect(chat.say('把跳变的判据写成公式。').sheets).toMatchObject([{ no: 3, text: expect.stringContaining('\\varepsilon') }]);
    expect(chat.say('再画个流程图。').sheets).toMatchObject([{ no: 4, text: expect.stringMatching(/^```mermaid\nflowchart /) }]);
  });

  it('carries a file attachment beside the turn and answers it with a table', () => {
    const chat = open('drafting-sg', 'steins_gate');
    const turn = chat.say('「readings.csv」', { attachments: [{ kind: 'file', name: 'readings.csv', size: 18_000 }] });
    const extras = chat.turns()[turn.turnId];
    expect(extras.attachments).toEqual([{ kind: 'file', name: 'readings.csv', size: 18_000 }]);
    expect(turn.sheets).toMatchObject([{ title: expect.stringContaining('readings.csv') }]);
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

  it('routes look-ups through the search pool in its order, spending the allowance of the service that ran it', () => {
    const chat = open('drafting-sg', 'steins_gate');
    const pool = () => (chat.side('search').body as { pool: SearchPool }).pool;
    const change = (body: unknown) => chat.side('search', 'POST', body);
    const via = (turn: { sheets: Sheet[] }) => (turn.sheets[0] as SourcesSheet).via;
    expect(pool().order).toEqual(['tinyfish', 'exa', 'tavily', 'firecrawl']);

    // The first service with a key and some allowance left runs it, and uses one of its look-ups.
    const before = pool().services.tinyfish.used;
    expect(via(chat.say('查一下最近关于时间晶体的报道。', { web: true }))).toBe('TinyFish');
    expect(pool().services.tinyfish.used).toBe(before + 1);

    // Reordered, the order decides; a key is kept only as saved, never sent back.
    expect(change({ order: ['firecrawl', 'tinyfish', 'exa', 'tavily'] }).status).toBe(200);
    expect(via(chat.say('再查查时间晶体的最新新闻。', { web: true }))).toBe('Firecrawl');
    expect(change({ key: { id: 'tavily', value: 'tvly-secret' } }).status).toBe(200);
    expect(JSON.stringify(chat.side('search').body)).not.toContain('tvly-secret');
    expect(pool().services.tavily.configured).toBe(true);

    // With no key anywhere: nothing, until you turn Tavily's keyless mode on (off by default, U 12-09); then it.
    // With keys but every allowance spent, the paid fallback if allowed.
    for (const id of ['tinyfish', 'exa', 'tavily', 'firecrawl']) change({ key: { id, value: null } });
    expect(pool().keyless_fallback).toBe(false);
    expect(chat.say('查一下时间晶体的来历。', { web: true }).zh).toContain('还没接上搜索服务');
    expect(change({ keyless_fallback: true }).status).toBe(200);
    expect(via(chat.say('查一下时间晶体的出处。', { web: true }))).toBe('Tavily 免密钥');
    change({ key: { id: 'exa', value: 'exa-key' } });
    expect(chat.say('查一下时间晶体的资料。', { web: true }).zh).toContain('免费额度用完了');
    change({ paid_fallback: true });
    expect(via(chat.say('查一下时间晶体的官网。', { web: true }))).toBe('模型自带搜索');

    // Switched off, nothing is looked up.
    change({ enabled: false });
    expect(chat.say('查一下时间晶体的报道。', { web: true }).zh).toContain('联网搜索是关着的');

    for (const bad of [{}, { order: ['exa'] }, { order: ['exa', 'exa', 'tavily', 'tinyfish'] }, { key: { id: 'baidu_qianfan', value: 'x' } },
      { key: { id: 'exa', value: '   ' } }, { enabled: 'yes' }, { keyless_fallback: 'yes' }, { enabled: true, paid_fallback: true }]) {
      expect(change(bad).status).toBe(422);
    }
  });

  it('refuses malformed compose requests and stays off outside the drafting scenario', () => {
    const chat = open('drafting-sg', 'steins_gate');
    expect(chat.side('compose', 'POST', { attachments: 'x', web: false }).status).toBe(422);
    expect(chat.side('compose', 'POST', {
      attachments: Array.from({ length: 9 }, (_, i) => ({ kind: 'file', name: `f${i}.txt`, size: 1 })), web: false,
    }).status).toBe(422);
    expect(chat.side('state').body).toMatchObject({ enabled: true });

    const plain = open('lab-notes', 'steins_gate', 'streaming');
    expect(plain.side('state').body).toEqual({ enabled: false, abilities: {} });
    expect(plain.side('turns?conversation_id=lab-notes').status).toBe(404);
    expect(plain.side('search').status).toBe(404);
  });
});
