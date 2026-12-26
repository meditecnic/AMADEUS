import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resultWith, type Desk, type Estimate } from '../workstation/working/estimate';
import { validateHttpResponse, validateWsFrame, type Contract } from './contractValidator';
import { createMockRuntime, type Frame } from './runtime';

const CONTRACT = JSON.parse(readFileSync(resolve(__dirname, '../../../contracts/protocol.v1.json'), 'utf8')) as Contract;

describe('working sheets in dev-mock', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  function table() {
    const mock = createMockRuntime();
    let frames: Frame[] = [];
    const at = (path: string) => new URL(`${path}?session_id=t&scenario=together`, 'http://localhost');
    const socket = mock.connect(new URL('/ws/chat?session_id=t&scenario=together', 'http://localhost'), (frame) => {
      validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', frame);
      frames.push(frame);
    });
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    vi.runAllTimers();
    let conversation = '';
    const say = (content: string, more: Frame = {}) => {
      frames = [];
      const frame = { type: 'chat.send', content, ...more };
      validateWsFrame(CONTRACT, '/ws/chat', 'client_to_server', frame);
      socket.receive(frame);
      vi.runAllTimers();
      conversation = String(frames.find((row) => row.type === 'turn.started')?.conversation_id ?? conversation);
      return frames;
    };
    const ask = <T>(method: string, tail: string, template: string, body?: Frame) => {
      const reply = mock.rest(at(`/api/conversations/${conversation}${tail}`), method, body);
      validateHttpResponse(CONTRACT, method, `/api/conversations/{conversation_id}${template}`, reply.status, reply.body, { contentType: 'application/json' });
      return reply as { status: number; body: T };
    };
    const desk = () => ask<Desk>('GET', '/estimates', '/estimates').body;
    const move = (body: Frame, sheet = desk().estimates[0]) => ask<Estimate>('POST', `/estimates/${sheet.id}/moves`, '/estimates/{estimate_id}/moves', body);
    return { say, desk, move, messages: () => ask<Frame[]>('GET', '/messages', '/messages').body };
  }

  it('keeps her number and the lines face down until yours is locked, and then never moves it', () => {
    const { say, desk, move } = table();
    say('来估一估');
    expect(desk().estimates[0]).toMatchObject({ unit: '公斤', her_guess_down: true, guess: { you: null, her: null }, lines: [], result: { waiting: true } });
    expect(move({ act: 'set', name: '每杯用豆', value: 18 }).status).toBe(422);
    expect(move({ act: 'guess', value: 12 }).body.guess).toEqual({ you: 12, her: 7 });
    expect(move({ act: 'guess', value: 5 }).status).toBe(422);
  });

  it('holds both figures of a disputed line, agrees with the page on what they come to, and undoes', () => {
    const { say, desk, move, messages } = table();
    say('来估一估');
    move({ act: 'guess', value: 12 });
    const filled = move({ act: 'set', name: '每天几杯', value: 2 }).body;
    expect(filled.result).toMatchObject({ answer: { you: 6, her: 6 }, nearer: { you: 'her', her: 'her' } });
    const split = move({ act: 'set', name: '每杯用豆', value: 18 }).body;
    expect(split.result).toEqual(resultWith(filled, '每杯用豆', 18));
    expect(split.result.nearer).toEqual({ you: 'you', her: 'her' });
    expect(desk().score).toEqual({ you: 0, her: 0 });

    say('', { show_sheets: true });
    expect(messages().filter((row) => row.showed)).toHaveLength(1);
    expect(desk().estimates[0].untold).toEqual([]);
    const spoke = say('你错了');
    expect(spoke.find((frame) => frame.type === 'turn.sheets')).toBeTruthy();
    expect(desk().estimates[0].lines.find((row) => row.name === '每杯用豆')).toMatchObject({ value: 18, other: null, by: 'you' });
    expect(desk().score).toEqual({ you: 1, her: 0 });
    expect(move({ act: 'undo' }).status).toBe(200);
  });
});
