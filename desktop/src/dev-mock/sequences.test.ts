// Replays the /ws/chat frame sequences the backend replays too (contracts/sequences.v1.json).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type ProtocolContract, validateWsFrame } from './contractValidator';
import { type Frame, createMockRuntime } from './runtime';

type Step = {
  send?: Frame; hold?: boolean; content_length?: number;
  expect?: Frame; capture?: Record<string, string>;
  http?: { method: string; path: string; body?: Frame }; status?: number; code?: string;
};
type Sequence = { name: string; conversations: Record<string, Frame>; steps: Step[] };

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../contracts');
const CONTRACT: ProtocolContract = JSON.parse(fs.readFileSync(path.join(root, 'protocol.v1.json'), 'utf8'));
const SEQUENCES: Sequence[] = JSON.parse(fs.readFileSync(path.join(root, 'sequences.v1.json'), 'utf8')).sequences;

const url = (target: string) => new URL(target, 'http://localhost:1420');

function fill<T>(value: T, names: Record<string, string>): T {
  if (typeof value === 'string') {
    return Object.keys(names).sort((a, b) => b.length - a.length)
      .reduce((text: string, name) => text.split(`$${name}`).join(names[name]), value) as T;
  }
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, fill(item, names)])) as T;
  }
  return value;
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe('shared /ws/chat sequences (contracts/sequences.v1.json)', () => {
  it.each(SEQUENCES.map((sequence) => [sequence.name, sequence] as const))('%s', (_name, sequence) => {
    const mock = createMockRuntime();
    const query = '?session_id=sequence-session&worldline=steins_gate';
    const names: Record<string, string> = {};
    for (const [name, fields] of Object.entries(sequence.conversations)) {
      names[name] = (mock.rest(url(`/api/conversations${query}`), 'POST', fields).body as { id: string }).id;
    }
    const frames: Frame[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=sequence-session'), (frame) => frames.push(frame));
    let read = 0;
    for (const step of sequence.steps) {
      if (step.send) {
        const frame = fill(step.send, names);
        if (step.content_length) frame.content = 'あ'.repeat(step.content_length);
        validateWsFrame(CONTRACT, '/ws/chat', 'client_to_server', frame);
        socket.receive(frame);
      } else if (step.expect) {
        const wanted = fill(step.expect, names);
        vi.advanceTimersByTime(0);
        const at = frames.findIndex((frame, index) => index >= read
          && Object.entries(wanted).every(([key, item]) => frame[key] === item));
        expect(at, `no ${JSON.stringify(wanted)} in ${JSON.stringify(frames.slice(read).map((f) => [f.type, f.code]))}`)
          .toBeGreaterThanOrEqual(0);
        frames.slice(read, at + 1).forEach((frame) => validateWsFrame(CONTRACT, '/ws/chat', 'server_to_client', frame));
        for (const [name, field] of Object.entries(step.capture ?? {})) names[name] = String(frames[at][field]);
        read = at + 1;
      } else if (step.http) {
        const request = fill(step.http, names);
        const reply = mock.rest(url(`${request.path}${query}`), request.method, request.body ?? {});
        expect(reply.status).toBe(step.status);
        if (step.code) expect((reply.body as { detail: { code: string } }).detail.code).toBe(step.code);
      }
    }
    socket.close();
  });

  it('deduplicates send_id on implicit history and draft chat.send', () => {
    const mock = createMockRuntime();
    const query = '?session_id=implicit-send-id&worldline=steins_gate';
    const frames: Frame[] = [];
    const first = mock.connect(url('/ws/chat?session_id=implicit-send-id'), (frame) => frames.push(frame));
    first.receive({ type: 'auth', client: 'desktop', worldline: 'steins_gate', conversation_mode: 'draft' });
    first.receive({ type: 'chat.send', content: 'draft once', send_id: 'draft-1' });
    vi.advanceTimersByTime(0);
    const accepted = frames.find((frame) => frame.type === 'turn.accepted');
    expect(accepted).toMatchObject({ type: 'turn.accepted', task_id: 'draft-1', queued: false });
    expect(accepted?.repeated).toBeUndefined();
    const cid = String(accepted?.conversation_id);
    first.receive({ type: 'chat.send', content: 'draft once', send_id: 'draft-1' });
    vi.advanceTimersByTime(0);
    expect(frames.filter((frame) => frame.type === 'turn.accepted').at(-1)).toMatchObject({
      type: 'turn.accepted', task_id: 'draft-1', conversation_id: cid, queued: false, repeated: true,
    });
    first.close();

    const retryFrames: Frame[] = [];
    const second = mock.connect(url('/ws/chat?session_id=implicit-send-id'), (frame) => retryFrames.push(frame));
    second.receive({ type: 'auth', client: 'desktop', worldline: 'steins_gate', conversation_mode: 'draft' });
    second.receive({ type: 'chat.send', content: 'draft once', send_id: 'draft-1' });
    vi.advanceTimersByTime(0);
    expect(retryFrames.find((frame) => frame.type === 'turn.accepted')).toMatchObject({
      type: 'turn.accepted', task_id: 'draft-1', conversation_id: cid, queued: false, repeated: true,
    });
    const list = mock.rest(url(`/api/conversations${query}`), 'GET').body as Array<{ id: string }>;
    expect(list.filter((row) => row.id === cid)).toHaveLength(1);
    second.close();
  });
});
