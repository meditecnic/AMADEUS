import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useAmadeusWS, type UseAmadeusWSParams } from './useAmadeusWS';

/* The sheets she draws (`turn.sheets`), a reply's sources (turn.completed `sheets`) and the lookups it asked for that could not run (status `reason`). */

class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = FakeWebSocket.OPEN;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send() {}
  close() {
    this.readyState = 3;
  }
  emit(payload: object) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

const params: UseAmadeusWSParams = {
  sessionId: 'session-lookup', conversationId: 'c', systemPrompt: 'prompt', worldline: 'steins_gate', enableTts: false,
  sovitsUrl: '', providerId: 'deepseek', model: 'deepseek-v4-flash', reasoningEffort: 'high',
};

const turn = { conversation_id: 'c', turn_id: 't1', generation: 1 };
const sources = {
  id: 'sheet_1', no: 1, title: '科技动态', kind: 'sources', query: '科技动态', via: 'Exa', untrusted: true,
  items: [{ title: '一条来源', site: 'news.example', url: 'https://news.example/a', excerpt: '摘录。' }],
};

function setup() {
  const hook = renderHook(() => useAmadeusWS(params));
  const socket = FakeWebSocket.instances[0];
  act(() => socket.onopen?.());
  act(() => socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'c', worldline: 'steins_gate' }));
  act(() => { hook.result.current.sendChat('帮我搜一下今天的新闻'); });
  act(() => {
    socket.emit({ type: 'turn.accepted', task_id: 't1', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
    socket.emit({ type: 'turn.started', ...turn });
  });
  return { ...hook, socket };
}

const page = { id: 'p1', no: 1, title: '清单', kind: 'text', text: '- 一\n- 二', original: false };
const half = { ...page, text: '- 一', drawing: true };

const reply = (hook: ReturnType<typeof setup>) => hook.result.current.messages.find((m) => m.role === 'assistant');

describe('what a reply hands over about its lookups', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeWebSocket);
  });
  afterEach(() => {
    FakeWebSocket.instances = [];
    vi.unstubAllGlobals();
    vi.useRealTimers();
    try { localStorage.clear(); } catch {}
  });

  it('keeps the sources turn.completed brings on the reply', () => {
    const hook = setup();
    act(() => {
      hook.socket.emit({ type: 'status', dsk: 'thinking', state: 'thinking', tool: 'web_search' });
      hook.socket.emit({ type: 'segment.ready', ...turn, segment_id: 0, ja: '調べたわ。', zh: '查过了。', emotion: 'neutral' });
      hook.socket.emit({ type: 'turn.completed', ...turn, segment_count: 1, sheets: [sources] });
    });
    expect(reply(hook)?.sheets).toEqual([sources]);
    expect(reply(hook)?.lookupMissed).toBeUndefined();
    hook.unmount();
  });

  it('shows a sheet while she writes it, and keeps the finished one', () => {
    const hook = setup();
    act(() => hook.socket.emit({ type: 'turn.sheets', ...turn, sheets: [half] }));
    expect(reply(hook)?.sheets).toEqual([half]);
    act(() => hook.socket.emit({ type: 'turn.sheets', ...turn, turn_id: 'another', sheets: [] }));
    expect(reply(hook)?.sheets).toEqual([half]);
    act(() => {
      hook.socket.emit({ type: 'segment.ready', ...turn, segment_id: 0, ja: '書いたわ。', zh: '写好了。', emotion: 'neutral' });
      hook.socket.emit({ type: 'turn.completed', ...turn, segment_count: 1, sheets: [page, sources] });
    });
    expect(reply(hook)?.sheets).toEqual([page, sources]);
    hook.unmount();
  });

  it('a stopped reply keeps the sheets she had finished and drops the one she had not', () => {
    const hook = setup();
    act(() => {
      hook.socket.emit({ type: 'turn.sheets', ...turn, sheets: [page, { ...half, id: 'p2', no: 2 }] });
      hook.socket.emit({ type: 'turn.history_saved', ...turn });
    });
    expect(reply(hook)?.sheets).toEqual([page]);
    hook.unmount();
  });

  it('shows what a lookup sends out for as long as it runs', () => {
    const hook = setup();
    const status = { type: 'status', dsk: 'thinking', state: 'thinking' };
    act(() => hook.socket.emit({ ...status, tool: 'web_search', query: '曼彻斯特 天气' }));
    expect(hook.result.current).toMatchObject({ activeTool: 'web_search', activeQuery: '曼彻斯特 天气' });
    act(() => hook.socket.emit(status));
    expect(hook.result.current).toMatchObject({ activeTool: null, activeQuery: null });
    hook.unmount();
  });

  it('says nothing about a failed lookup once another one brought sources', () => {
    const hook = setup();
    act(() => {
      hook.socket.emit({ type: 'status', dsk: 'thinking', state: 'thinking', tool: 'web_search', reason: 'lookup_failed' });
      hook.socket.emit({ type: 'segment.ready', ...turn, segment_id: 0, ja: '調べたわ。', zh: '查过了。', emotion: 'neutral' });
      hook.socket.emit({ type: 'turn.completed', ...turn, segment_count: 1, sheets: [sources] });
    });
    expect(reply(hook)?.sheets).toEqual([sources]);
    expect(reply(hook)?.lookupMissed).toBeUndefined();
    hook.unmount();
  });

  it('a lookup that could not run is not shown as something she is doing, and is said under the finished reply', () => {
    const hook = setup();
    act(() => hook.socket.emit({ type: 'status', dsk: 'thinking', state: 'thinking', tool: 'web_search', reason: 'add_search_key' }));
    expect(hook.result.current.activeTool).toBeNull();
    act(() => {
      hook.socket.emit({ type: 'segment.ready', ...turn, segment_id: 0, ja: '今は調べられないわ。', zh: '现在查不了。', emotion: 'neutral' });
      hook.socket.emit({ type: 'turn.completed', ...turn, segment_count: 1 });
    });
    expect(reply(hook)?.lookupMissed).toEqual([{ tool: 'web_search', reason: 'add_search_key' }]);
    expect(reply(hook)?.sheets).toBeUndefined();
    hook.unmount();
  });
});
