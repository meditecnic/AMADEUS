import { resolveTruncateTarget } from '../workstation/MessageMenu';
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useAmadeusWS, type UseAmadeusWSParams } from './useAmadeusWS';


class FakeWebSocket {
  static OPEN = 1;
  static instances: FakeWebSocket[] = [];
  readyState = FakeWebSocket.OPEN;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;

  constructor(public url: string) {
    FakeWebSocket.instances.push(this);
  }

  send(payload: string) { this.sent.push(payload); }
  close() { this.readyState = 3; }
  emit(payload: object) { this.onmessage?.({ data: JSON.stringify(payload) }); }
}


const params: UseAmadeusWSParams = {
  sessionId: 'session-one',
  conversationId: 'conversation-one',
  systemPrompt: 'prompt',
  worldline: 'steins_gate',
  enableTts: true,
  sovitsUrl: '',
  providerId: 'deepseek',
  model: 'deepseek-v4-flash',
  reasoningEffort: 'high',
};


describe('useAmadeusWS', () => {
  it('emits one local-send cue only for an actual outgoing chat frame', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onLocalSend = vi.fn();
    const h = renderHook(() => useAmadeusWS({ ...params, onLocalSend }));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_id: 'conversation-one', worldline: 'steins_gate', generation: 1 }));
    act(() => h.result.current.sendChat(' '));
    expect(onLocalSend).not.toHaveBeenCalled();
    act(() => h.result.current.sendChat('hello'));
    expect(onLocalSend).toHaveBeenCalledTimes(1);
    expect(socket.sent.map(s => JSON.parse(s)).filter(f => f.type === 'chat.send')).toHaveLength(1);
    expect(h.result.current.messages.filter(m => m.role === 'user')).toHaveLength(1);
    act(() => socket.emit({ type: 'turn.started', turn_id: 'one', conversation_id: 'conversation-one', generation: 2 }));
    expect(onLocalSend).toHaveBeenCalledTimes(1);
    socket.readyState = 3;
    act(() => h.result.current.sendChat('closed'));
    expect(onLocalSend).toHaveBeenCalledTimes(1);
    h.unmount();
  });

  afterEach(() => {
    FakeWebSocket.instances = [];
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it('uses persisted turn identity after a rejected send, cancellation, and overlapping history responses', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onTurnHistorySaved = vi.fn();
    const rejectedAccepted = vi.fn();
    const h = renderHook(() => useAmadeusWS({ ...params, onTurnHistorySaved } as UseAmadeusWSParams));
    const socket = FakeWebSocket.instances[0];
    const conversation_id = 'conversation-one';
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_id, worldline: 'steins_gate', generation: 1 }));
    const send = h.result.current.sendChat as (text: string, onAccepted?: () => void) => boolean;
    act(() => send('rejected question', rejectedAccepted));
    act(() => socket.emit({ type: 'error', code: 'send_too_long', recoverable: true, message: 'too long' }));
    act(() => send('stopped question'));
    act(() => socket.emit({ type: 'turn.accepted', task_id: 'stopped', queued: false, conversation_id, worldline: 'steins_gate' }));
    act(() => socket.emit({ type: 'turn.started', conversation_id, turn_id: 'stopped', generation: 2 }));
    act(() => h.result.current.cancelTurn());
    act(() => socket.emit({ type: 'turn.cancelled', conversation_id, turn_id: 'stopped', generation: 2 }));
    expect(onTurnHistorySaved).not.toHaveBeenCalled();
    act(() => socket.emit({ type: 'turn.history_saved', conversation_id, turn_id: 'stopped', generation: 2 }));
    expect(onTurnHistorySaved).toHaveBeenCalledWith(conversation_id);

    act(() => send('new question'));
    act(() => socket.emit({ type: 'status', state: 'cancelled', dsk: 'idle', tts: 'idle' }));
    act(() => socket.emit({ type: 'turn.accepted', task_id: 'new', queued: false, conversation_id, worldline: 'steins_gate' }));
    act(() => socket.emit({ type: 'turn.started', conversation_id, turn_id: 'new', generation: 3 }));
    const stoppedRows = [
      { id: 2, role: 'user', turn_id: 'stopped', content: 'stopped question' },
      { id: 3, role: 'assistant', turn_id: 'stopped', content: '中断。', translation: '已停止。' },
    ];
    const allRows = [...stoppedRows,
      { id: 4, role: 'user', turn_id: 'new', content: 'new question' },
      { id: 5, role: 'assistant', turn_id: 'new', content: '新しい。' },
    ];
    act(() => socket.emit({ type: 'segment.ready', conversation_id, turn_id: 'new', generation: 3, segment_id: 0, ja: '新しい。' }));
    act(() => socket.emit({ type: 'turn.completed', conversation_id, turn_id: 'new', generation: 3 }));
    act(() => h.result.current.hydrateMessageIds!(allRows));
    act(() => h.result.current.hydrateMessageIds!(stoppedRows));
    const messages = h.result.current.messages;
    const user = (content: string) => messages.find((m) => m.role === 'user' && m.content === content)!;
    expect(rejectedAccepted).not.toHaveBeenCalled();
    expect(messages.find((m) => m.role === 'user' && m.content === 'rejected question')).toBeUndefined();
    expect(resolveTruncateTarget(messages, user('stopped question').id, 'edit')).toMatchObject({
      fromMessageId: 2, expectedLastMessageId: 5, deletedTurns: 2,
    });
    expect(user('new question').dbId).toBe(4);
    expect(messages.find((m) => m.role === 'assistant' && m.turnId === 'stopped')).toMatchObject({
      dbId: 3, content: '中断。', translation: '已停止。',
    });
    h.unmount();
  });

  it('leaves the assistant ID unset when two history rows share its turn and role', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    const turn = { conversation_id: 'conversation-one', turn_id: 'ambiguous-turn', generation: 2 };
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_id: turn.conversation_id, worldline: 'steins_gate', generation: 1 }));
    act(() => result.current.sendChat('one question'));
    act(() => socket.emit({ type: 'turn.accepted', task_id: turn.turn_id, queued: false, conversation_id: turn.conversation_id, worldline: 'steins_gate' }));
    act(() => socket.emit({ type: 'turn.started', ...turn }));
    act(() => socket.emit({ type: 'segment.ready', ...turn, segment_id: 0, ja: '答え。' }));
    act(() => socket.emit({ type: 'turn.completed', ...turn }));
    act(() => result.current.hydrateMessageIds!([
      { id: 1, role: 'user', turn_id: turn.turn_id, content: 'one question' },
      { id: 2, role: 'assistant', turn_id: turn.turn_id, content: '答え。' },
      { id: 3, role: 'assistant', turn_id: turn.turn_id, content: '別の答え。' },
    ]));
    expect(result.current.messages).toHaveLength(2);
    const [user, assistant] = result.current.messages;
    expect(user).toMatchObject({ role: 'user', dbId: 1, content: 'one question' });
    expect(assistant.dbId).toBeUndefined();
    expect(assistant).toMatchObject({ role: 'assistant', content: '答え。' });
    unmount();
  });

  it('invokes sendChat onRejected on a send rejection or when the session is taken away, and not after acceptance', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_id: 'conversation-one', worldline: 'steins_gate', generation: 1 }));

    const onAcceptedErr = vi.fn();
    const onRejectedErr = vi.fn();
    act(() => result.current.sendChat('rejected-by-server', onAcceptedErr, onRejectedErr));
    act(() => socket.emit({ type: 'error', code: 'send_conversation_busy', recoverable: true, message: 'busy' }));
    expect(onRejectedErr).toHaveBeenCalledOnce();
    expect(onAcceptedErr).not.toHaveBeenCalled();
    expect(result.current.messages.find((m) => m.role === 'user' && m.content === 'rejected-by-server')).toBeUndefined();

    const onAcceptedOk = vi.fn();
    const onRejectedOk = vi.fn();
    act(() => result.current.sendChat('accepted-turn', onAcceptedOk, onRejectedOk));
    act(() => socket.emit({ type: 'turn.accepted', task_id: 'ok-1', queued: false, conversation_id: 'conversation-one', worldline: 'steins_gate' }));
    act(() => socket.emit({ type: 'turn.started', conversation_id: 'conversation-one', turn_id: 'ok-1', generation: 2 }));
    act(() => socket.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'boom' }));
    expect(onAcceptedOk).toHaveBeenCalledOnce();
    expect(onRejectedOk).not.toHaveBeenCalled();
    expect(result.current.messages.find((m) => m.role === 'user' && m.content === 'accepted-turn')).toBeDefined();

    const onRejectedClose = vi.fn();
    act(() => result.current.sendChat('dropped-before-start', undefined, onRejectedClose));
    act(() => socket.onclose?.({ code: 4409 }));
    expect(onRejectedClose).toHaveBeenCalledOnce();
    expect(result.current.messages.find((m) => m.role === 'user' && m.content === 'dropped-before-start')).toBeUndefined();
    unmount();
  });

  it('authenticates a fresh workstation in draft mode without activating history', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, conversationId: null }));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());

    const auth = JSON.parse(socket.sent[0]);
    expect(auth).toMatchObject({
      type: 'auth',
      conversation_mode: 'draft',
      provider_id: 'deepseek',
      model: 'deepseek-v4-flash',
    });
    expect(auth).not.toHaveProperty('conversation_id');
    expect(result.current.messages).toEqual([]);
    unmount();
  });

  it('treats a session as ready only after session.ready, and rejected when auth is answered with an error', () => {
    // An open socket is not proof of a usable session.
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, conversationId: null }));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    expect(result.current.status).toBe('READY');
    expect(result.current.sessionState).toBe('unknown');
    act(() => socket.emit({ type: 'error', code: 'model_unavailable', message: 'model unavailable' }));
    expect(result.current.sessionState).toBe('rejected');
    unmount();

    FakeWebSocket.instances = [];
    const second = renderHook(() => useAmadeusWS({ ...params, conversationId: null }));
    const socket2 = FakeWebSocket.instances[0];
    act(() => socket2.onopen?.());
    act(() => socket2.emit({ type: 'status', notice: null }));
    expect(second.result.current.sessionState).toBe('unknown');
    act(() => socket2.emit({ type: 'session.ready', conversation_mode: 'draft', conversation_id: null, worldline: 'steins_gate', generation: 1 }));
    expect(second.result.current.sessionState).toBe('ready');
    act(() => socket2.emit({ type: 'error', message: 'later turn failure' }));
    expect(second.result.current.sessionState).toBe('ready');
    second.unmount();
  });

  it('forwards backend-catalog control values without a two-value frontend enum', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      providerId: 'openai',
      model: 'gpt-5.6-luna',
      reasoningEffort: 'max',
      conversationId: null,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());
    expect(JSON.parse(socket.sent[0])).toMatchObject({
      provider_id: 'openai',
      model: 'gpt-5.6-luna',
      reasoning_effort: 'max',
    });

    act(() => result.current.updateConfig({ reasoningEffort: 'none' }));
    expect(JSON.parse(socket.sent[socket.sent.length - 1])).toMatchObject({
      type: 'config_update',
      reasoning_effort: 'none',
    });
    unmount();
  });

  it('reads per-model stored reasoning_effort on auth when manifest has not resolved yet', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
    const { unmount } = renderHook(() => useAmadeusWS({
      ...params,
      providerId: 'deepseek',
      model: 'deepseek-flash',
      reasoningEffort: null,
      conversationId: null,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());
    expect(JSON.parse(socket.sent[0])).toMatchObject({
      type: 'auth',
      provider_id: 'deepseek',
      model: 'deepseek-flash',
      reasoning_effort: 'low',
    });
    unmount();
  });

  it('uses the pendingConversation model stored reasoning_effort on auth instead of the previous model tier', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    localStorage.setItem('amadeus_pc_reasoning_effort_deepseek_deepseek-flash', 'low');
    const { unmount } = renderHook(() => useAmadeusWS({
      ...params,
      providerId: 'deepseek',
      model: 'deepseek-v4-pro',
      reasoningEffort: 'high',
      pendingConversation: {
        conversationId: 'conv-flash',
        worldline: 'steins_gate',
        requestEpoch: 2,
        history: [],
        providerId: 'deepseek',
        model: 'deepseek-flash',
      },
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());
    expect(JSON.parse(socket.sent[0])).toMatchObject({
      type: 'auth',
      provider_id: 'deepseek',
      model: 'deepseek-flash',
      reasoning_effort: 'low',
    });
    unmount();
  });

  it('forwards config_applied reasoning_effort to onConfigApplied', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onConfigApplied = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onConfigApplied,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.updateConfig({ reasoningEffort: 'xhigh' });
      socket.emit({
        type: 'config_applied',
        reasoning_effort: 'max',
      });
    });

    expect(onConfigApplied).toHaveBeenCalledWith({ reasoningEffort: 'max' });
    unmount();
  });

  it('discards late config_applied after provider context changes', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onConfigApplied = vi.fn();
    const { result, rerender, unmount } = renderHook(
      (hookParams: UseAmadeusWSParams) => useAmadeusWS(hookParams),
      { initialProps: { ...params, onConfigApplied } },
    );
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.updateConfig({ reasoningEffort: 'max' });
    });

    rerender({
      ...params,
      onConfigApplied,
      providerId: 'openai',
      model: 'gpt-5.6-luna',
    });

    act(() => {
      socket.emit({
        type: 'config_applied',
        reasoning_effort: 'max',
      });
    });

    expect(onConfigApplied).not.toHaveBeenCalled();
    unmount();
  });

  it('rejects stale config_applied after switching away and back to the original context', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onConfigApplied = vi.fn();
    const { result, rerender, unmount } = renderHook(
      (hookParams: UseAmadeusWSParams) => useAmadeusWS(hookParams),
      { initialProps: { ...params, onConfigApplied } },
    );
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.updateConfig({ reasoningEffort: 'max' });
    });

    // Switch away — invalidates pending epoch even if we later restore context.
    rerender({
      ...params,
      onConfigApplied,
      providerId: 'openai',
      model: 'gpt-5.6-luna',
    });
    // Switch back to the original provider/model/conversation.
    rerender({ ...params, onConfigApplied });

    act(() => {
      socket.emit({
        type: 'config_applied',
        reasoning_effort: 'max',
      });
    });

    expect(onConfigApplied).not.toHaveBeenCalled();
    unmount();
  });

  it('consumes config_applied only once for duplicate frames', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onConfigApplied = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onConfigApplied,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.updateConfig({ reasoningEffort: 'xhigh' });
      socket.emit({ type: 'config_applied', reasoning_effort: 'max' });
      socket.emit({ type: 'config_applied', reasoning_effort: 'max' });
    });

    expect(onConfigApplied).toHaveBeenCalledTimes(1);
    expect(onConfigApplied).toHaveBeenCalledWith({ reasoningEffort: 'max' });
    unmount();
  });

  it('applies conversation history only after the matching switch ACK', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, conversationId: null }));
    const socket = FakeWebSocket.instances[0];
    const history = [{ id: 'history-1', role: 'assistant' as const, content: '历史消息', translation: 'history' }];

    act(() => {
      socket.onopen?.();
      result.current.switchConversation('conversation-two', history);
    });

    const request = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(request).toMatchObject({
      type: 'conversation.switch',
      conversation_id: 'conversation-two',
    });
    expect(request.request_id).toEqual(expect.any(String));
    expect(result.current.messages).toEqual([]);

    act(() => {
      socket.emit({
        type: 'conversation.switched',
        request_id: request.request_id,
        conversation_id: 'conversation-two',
        worldline: 'steins_gate',
        generation: 8,
      });
    });

    expect(result.current.messages).toEqual(history);
    unmount();
  });

  it('keeps the current transcript and reports a correlated conversation switch failure', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onConversationSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onConversationSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'conversation-one', worldline: 'steins_gate' });
      result.current.sendChat('仍在当前会话');
      result.current.switchConversation('missing-conversation', []);
    });
    const request = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(result.current.messages).toHaveLength(1);

    act(() => socket.emit({
      type: 'conversation.switch_error',
      request_id: request.request_id,
      code: 'conversation_not_found',
      message: 'not found',
    }));

    expect(result.current.messages[0].content).toBe('仍在当前会话');
    expect(onConversationSwitchError).toHaveBeenCalledWith({
      conversationId: 'missing-conversation',
      code: 'conversation_not_found',
      message: 'not found',
    });
    unmount();
  });

  it('fails a switch immediately when the socket is not ready', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];
    socket.readyState = 3;

    let started = true;
    act(() => { started = result.current.switchWorldline('beta'); });

    expect(started).toBe(false);
    expect(onWorldlineSwitchError).toHaveBeenCalledWith({
      worldline: 'beta',
      code: 'socket_not_ready',
    });
    unmount();
  });

  it('commits a switch locally when auth was rejected, since the server has no session to switch', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitched = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, onWorldlineSwitched }));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'error', message: '缺失 deepseek API Key。' });
    });
    const sentBefore = socket.sent.length;

    let started = false;
    act(() => { started = result.current.switchWorldline('beta'); });

    expect(started).toBe(true);
    expect(socket.sent.length).toBe(sentBefore);
    expect(onWorldlineSwitched).toHaveBeenCalledWith({ worldline: 'beta' });
    expect(result.current.messages).toEqual([]);
    unmount();
  });

  it('switches worldline in place, invalidates old output, and waits for ACK', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('hello');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 4 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 4,
        segment_id: 0, ja: '旧世界线', emotion: 'neutral',
      });
      result.current.switchWorldline('beta');
    });

    const request = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(request).toMatchObject({
      type: 'worldline.switch',
      request_id: expect.any(String),
      target_worldline: 'beta',
      conversation_mode: 'draft',
    });
    expect(result.current.messages).toEqual([]);

    act(() => {
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 4,
        segment_id: 1, ja: '迟到', emotion: 'neutral',
      });
    });
    expect(result.current.messages).toEqual([]);
    unmount();
  });

  it('restores the pre-switch transcript after a correlated worldline switch error', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('保留这句');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 2 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 2,
        segment_id: 0, ja: '旧世界线。', emotion: 'neutral',
      });
    });
    const beforeSwitch = result.current.messages.map((message) => ({
      id: message.id,
      role: message.role,
      content: message.content,
    }));
    expect(beforeSwitch.length).toBeGreaterThan(0);

    act(() => {
      result.current.switchWorldline('beta');
    });
    const request = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(result.current.messages).toEqual([]);

    act(() => {
      socket.emit({
        type: 'worldline.switch_error',
        request_id: request.request_id,
        code: 'switch_failed',
        message: 'target unavailable',
      });
    });

    expect(result.current.messages.map((message) => ({
      id: message.id,
      role: message.role,
      content: message.content,
    }))).toEqual(beforeSwitch);
    expect(onWorldlineSwitchError).toHaveBeenCalledWith({
      worldline: 'beta',
      requestId: request.request_id,
      code: 'switch_failed',
      message: 'target unavailable',
    });
    unmount();
  });

  it('keeps an empty draft after a successful worldline ACK without restoring the snapshot', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitched = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitched,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('不应恢复');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 1,
        segment_id: 0, ja: 'SG。', emotion: 'neutral',
      });
      result.current.switchWorldline('beta');
    });
    const request = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(result.current.messages).toEqual([]);

    act(() => {
      socket.emit({
        type: 'worldline.switched',
        request_id: request.request_id,
        worldline: 'beta',
        generation: 9,
      });
    });

    expect(result.current.messages).toEqual([]);
    expect(onWorldlineSwitched).toHaveBeenCalledWith({
      worldline: 'beta',
      requestId: request.request_id,
      generation: 9,
    });
    unmount();
  });

  it('uses host correlation and ignores duplicate, wrong-target and stale ACKs on the existing socket', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitched = vi.fn();
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, onWorldlineSwitched, onWorldlineSwitchError }));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', worldline: 'steins_gate' });
      result.current.switchWorldline('beta', 'host-run');
      socket.emit({ type: 'worldline.switched', request_id: 'old', worldline: 'beta' });
      socket.emit({ type: 'worldline.switched', request_id: 'host-run', worldline: 'steins_gate' });
    });
    expect(onWorldlineSwitched).not.toHaveBeenCalled();
    act(() => {
      socket.emit({ type: 'worldline.switched', request_id: 'host-run', worldline: 'beta', generation: 2 });
      socket.emit({ type: 'worldline.switched', request_id: 'host-run', worldline: 'beta', generation: 2 });
      socket.emit({ type: 'worldline.switch_error', request_id: 'host-run', code: 'late' });
    });
    expect(onWorldlineSwitched).toHaveBeenCalledExactlyOnceWith({ worldline: 'beta', requestId: 'host-run', generation: 2 });
    expect(onWorldlineSwitchError).not.toHaveBeenCalled();
    expect(socket.sent.map(s => JSON.parse(s)).filter(s => s.type === 'worldline.switch')).toHaveLength(1);
    expect(FakeWebSocket.instances).toHaveLength(1);
    unmount();
  });

  it('does not manufacture a host success when auth was rejected', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitched = vi.fn();
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, onWorldlineSwitched, onWorldlineSwitchError }));
    const socket = FakeWebSocket.instances[0];
    act(() => { socket.onopen?.(); socket.emit({ type: 'error', code: 'unauthorized' }); });
    act(() => { expect(result.current.switchWorldline('beta', 'host-run')).toBe(false); });
    expect(onWorldlineSwitched).not.toHaveBeenCalled();
    expect(onWorldlineSwitchError).toHaveBeenCalledExactlyOnceWith({ worldline: 'beta', requestId: 'host-run', code: 'session_rejected' });
    unmount();
  });

  it('correlates worldline switch error with requestId and restores snapshot on ws.onclose', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', worldline: 'steins_gate', conversation_mode: 'history', conversation_id: 'c1', emotion: 'happy' });
      result.current.sendChat('断线前的话');
      socket.emit({ type: 'turn.started', conversation_id: 'c1', turn_id: 't1', generation: 2 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c1', turn_id: 't1', generation: 2,
        segment_id: 0, ja: '元の世界線。', emotion: 'happy',
      });
    });
    const beforeSwitch = result.current.messages.map((m) => ({ id: m.id, role: m.role, content: m.content }));
    expect(result.current.emotion).toBe('happy');

    act(() => {
      result.current.switchWorldline('beta', 'shift-close-1');
    });
    expect(result.current.messages).toEqual([]);
    expect(result.current.emotion).toBe('neutral');

    act(() => {
      socket.onclose?.({ code: 1012 });
    });

    expect(onWorldlineSwitchError).toHaveBeenCalledExactlyOnceWith({
      worldline: 'beta',
      requestId: 'shift-close-1',
      code: 'connection_closed',
    });
    expect(result.current.messages.map((m) => ({ id: m.id, role: m.role, content: m.content }))).toEqual(beforeSwitch);
    expect(result.current.emotion).toBe('happy');
    unmount();
  });

  it('correlates worldline switch error with requestId and restores snapshot on manual disconnect', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', worldline: 'steins_gate', conversation_mode: 'history', conversation_id: 'c1', emotion: 'tsundere' });
      result.current.sendChat('重连前的话');
      socket.emit({ type: 'turn.started', conversation_id: 'c1', turn_id: 't1', generation: 2 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c1', turn_id: 't1', generation: 2,
        segment_id: 0, ja: '元の会話。', emotion: 'tsundere',
      });
    });
    const beforeSwitch = result.current.messages.map((m) => ({ id: m.id, role: m.role, content: m.content }));
    expect(result.current.emotion).toBe('tsundere');

    act(() => {
      result.current.switchWorldline('beta', 'shift-disconnect-1');
    });
    expect(result.current.messages).toEqual([]);

    act(() => {
      result.current.reconnect();
    });

    expect(onWorldlineSwitchError).toHaveBeenCalledExactlyOnceWith({
      worldline: 'beta',
      requestId: 'shift-disconnect-1',
      code: 'connection_closed',
    });
    expect(result.current.messages.map((m) => ({ id: m.id, role: m.role, content: m.content }))).toEqual(beforeSwitch);
    expect(result.current.emotion).toBe('tsundere');
    unmount();
  });

  it('ignores a late worldline switch_error from an older request id', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onWorldlineSwitchError = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onWorldlineSwitchError,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('第一批');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't1', generation: 1 });
      socket.emit({
        type: 'segment.ready', conversation_id: 'c', turn_id: 't1', generation: 1,
        segment_id: 0, ja: '第一批。', emotion: 'neutral',
      });
      result.current.switchWorldline('beta');
    });
    const firstRequest = JSON.parse(socket.sent[socket.sent.length - 1]);

    act(() => {
      result.current.switchWorldline('steins_gate');
    });
    const secondRequest = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(secondRequest.request_id).not.toBe(firstRequest.request_id);
    expect(result.current.messages).toEqual([]);

    act(() => {
      socket.emit({
        type: 'worldline.switch_error',
        request_id: firstRequest.request_id,
        code: 'stale_switch',
        message: 'late old error',
      });
    });

    expect(result.current.messages).toEqual([]);
    expect(onWorldlineSwitchError).not.toHaveBeenCalled();

    act(() => {
      socket.emit({
        type: 'worldline.switched',
        request_id: secondRequest.request_id,
        worldline: 'steins_gate',
        generation: 3,
      });
    });
    expect(result.current.messages).toEqual([]);
    unmount();
  });

  it('reports the materialized conversation from turn.started', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onTurnStarted = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      conversationId: null,
      onTurnStarted,
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('第一次对话');
      socket.emit({ type: 'turn.started', conversation_id: 'materialized-conversation', turn_id: 't', generation: 1 });
    });

    expect(onTurnStarted).toHaveBeenCalledWith('materialized-conversation');
    unmount();
  });

  it('carries self_name on auth and maps it in config_update (Slice B)', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      selfName: '阿伟',
    }));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());
    const auth = JSON.parse(socket.sent[0]);
    expect(auth.self_name).toBe('阿伟');

    act(() => result.current.updateConfig({ selfName: '新名字' }));
    const frame = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(frame).toMatchObject({ type: 'config_update', self_name: '新名字' });

    act(() => result.current.updateConfig({ selfName: '' }));
    expect(JSON.parse(socket.sent[socket.sent.length - 1]).self_name).toBe('');
    unmount();
  });

  it('authenticates, sends chat.send, and ignores late generations', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => socket.onopen?.());
    const auth = JSON.parse(socket.sent[0]);
    expect(auth).toMatchObject({
      type: 'auth',
      conversation_id: 'conversation-one',
    });
    expect(auth).not.toHaveProperty('api_key');
    expect(auth).not.toHaveProperty('temperature');

    act(() => result.current.updateConfig({ systemPrompt: 'next prompt' }));
    const updatedFrame = JSON.parse(socket.sent[socket.sent.length - 1]);
    expect(updatedFrame).not.toHaveProperty('api_key');
    expect(updatedFrame).not.toHaveProperty('temperature');

    act(() => socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'conversation-one', worldline: 'steins_gate' }));
    act(() => result.current.sendChat('hello'));
    expect(JSON.parse(socket.sent[socket.sent.length - 1])).toEqual({ type: 'chat.send', content: 'hello', conversation_id: 'conversation-one', send_id: expect.any(String) });

    act(() => {
      socket.emit({ type: 'turn.accepted', task_id: 't', queued: false, conversation_id: 'c', worldline: 'steins_gate' });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 4 });
      socket.emit({ type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 4, segment_id: 1, ja: '二。', emotion: 'neutral' });
      socket.emit({ type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 4, segment_id: 0, ja: '一。', emotion: 'neutral' });
      socket.emit({ type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 3, segment_id: 2, ja: '迟到', emotion: 'neutral' });
      socket.emit({ type: 'segment.translated', conversation_id: 'c', turn_id: 't', generation: 4, segment_id: 1, zh: '二。' });
      socket.emit({ type: 'segment.translated', conversation_id: 'c', turn_id: 't', generation: 4, segment_id: 0, zh: '一。' });
    });

    const assistant = result.current.messages.find((message) => message.role === 'assistant' && message.turnId === 't');
    expect(assistant?.content).toBe('一。二。');
    expect(assistant?.translation).toBe('一。二。');
    unmount();
  });

  it('sends distinct voice.stop and turn.cancel frames', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());

    act(() => {
      result.current.stopVoice();
      result.current.cancelTurn();
    });

    expect(socket.sent.slice(-2).map((payload) => JSON.parse(payload).type)).toEqual([
      'voice.stop',
      'turn.cancel',
    ]);
    unmount();
  });

  it('drops late segment.audio for the same turn after stopVoice', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onAudioChunk = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, onAudioChunk }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 4 });
      socket.emit({
        type: 'segment.audio',
        conversation_id: 'c',
        turn_id: 't',
        generation: 4,
        segment_id: 0,
        data: 'YXVkaW8tYmVmb3Jl',
      });
      result.current.stopVoice();
      socket.emit({
        type: 'segment.audio',
        conversation_id: 'c',
        turn_id: 't',
        generation: 4,
        segment_id: 1,
        data: 'YXVkaW8tbGF0ZQ==',
      });
    });

    expect(onAudioChunk).toHaveBeenCalledTimes(1);
    expect(onAudioChunk).toHaveBeenCalledWith(0, 'YXVkaW8tYmVmb3Jl', expect.objectContaining({ turnId: 't' }));
    expect(onAudioChunk).not.toHaveBeenCalledWith(1, 'YXVkaW8tbGF0ZQ==');
    unmount();
  });

  it('accepts segment.audio again after a new turn starts following stopVoice', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const onAudioChunk = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, onAudioChunk }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't1', generation: 1 });
      result.current.stopVoice();
      socket.emit({
        type: 'segment.audio',
        conversation_id: 'c',
        turn_id: 't1',
        generation: 1,
        segment_id: 0,
        data: 'bGF0ZS1vbGQ=',
      });
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't2', generation: 2 });
      socket.emit({
        type: 'segment.audio',
        conversation_id: 'c',
        turn_id: 't2',
        generation: 2,
        segment_id: 0,
        data: 'bmV3LXR1cm4=',
      });
    });

    expect(onAudioChunk).toHaveBeenCalledTimes(1);
    expect(onAudioChunk).toHaveBeenCalledWith(0, 'bmV3LXR1cm4=', expect.anything());
    expect(onAudioChunk).not.toHaveBeenCalledWith(0, 'bGF0ZS1vbGQ=');
    unmount();
  });

  it('applies a whole-turn translation repair only to the active generation', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 4 });
      socket.emit({
        type: 'segment.ready',
        conversation_id: 'c',
        turn_id: 't',
        generation: 4,
        segment_id: 0,
        ja: '全文。',
        translation_error: 'translation_timeout',
      });
      socket.emit({
        type: 'turn.translation_repaired',
        conversation_id: 'c',
        turn_id: 't',
        generation: 3,
        content: '迟到译文。',
      });
      socket.emit({
        type: 'turn.translation_repaired',
        conversation_id: 'c',
        turn_id: 't',
        generation: 4,
        content: '完整译文。',
      });
    });

    const assistant = result.current.messages.find((message) => message.role === 'assistant' && message.turnId === 't');
    expect(assistant?.translation).toBe('完整译文。');
    expect(assistant).toMatchObject({ translationScope: 'turn' });
    expect(assistant?.segments?.[0].zh).toBe('');
    expect(assistant?.segments?.[0].translationError).toBeUndefined();
    unmount();
  });

  it('does not show synthesis state when TTS is disabled', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, enableTts: false }));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('hello');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 });
      socket.emit({
        type: 'segment.ready',
        conversation_id: 'c',
        turn_id: 't',
        generation: 1,
        segment_id: 0,
        ja: '日本語',
      });
    });

    expect(result.current.isThinking).toBe(false);
    expect(result.current.isSynthesizing).toBe(false);
    unmount();
  });

  it('keeps the turn active through streamed sentences with TTS off, until the turn ends', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, enableTts: false }));
    const socket = FakeWebSocket.instances[0];
    const segment = (id: number) => ({
      type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 1, segment_id: id, ja: `文${id}`, zh: '',
    });
    act(() => {
      socket.onopen?.();
      result.current.sendChat('hello');
    });
    expect(result.current.isTurnActive).toBe(false);
    act(() => socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 }));
    expect(result.current.isTurnActive).toBe(true);
    act(() => socket.emit(segment(0)));
    expect(result.current.isThinking).toBe(false);
    expect(result.current.isTurnActive).toBe(true);
    act(() => socket.emit(segment(1)));
    expect(result.current.isTurnActive).toBe(true);
    act(() => socket.emit({ type: 'turn.completed', conversation_id: 'c', turn_id: 't', generation: 1 }));
    expect(result.current.isTurnActive).toBe(false);
    unmount();
  });

  it.each([
    ['turn.cancelled', (s: FakeWebSocket) => s.emit({ type: 'turn.cancelled', turn_id: 't' })],
    ['recoverable error', (s: FakeWebSocket) => s.emit({ type: 'error', code: 'turn_failed', recoverable: true, message: 'x' })],
    ['socket close', (s: FakeWebSocket) => s.onclose?.()],
  ] as const)('ends the active turn on %s', (_name, end) => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, enableTts: false }));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
      result.current.sendChat('hello');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 });
      socket.emit({ type: 'segment.ready', conversation_id: 'c', turn_id: 't', generation: 1, segment_id: 0, ja: '文' });
    });
    expect(result.current.isTurnActive).toBe(true);
    act(() => end(socket));
    expect(result.current.isTurnActive).toBe(false);
    unmount();
  });

  it.each(['cancel', 'conversation', 'worldline'])('ends the active turn on a local %s', (action) => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS({ ...params, enableTts: false }));
    const socket = FakeWebSocket.instances[0];
    const start = { type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 };
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
      socket.emit(start);
    });
    expect(result.current.isTurnActive).toBe(true);
    act(() => {
      if (action === 'cancel') result.current.cancelTurn();
      else if (action === 'conversation') result.current.switchConversation('other', []);
      else result.current.switchWorldline('beta');
      socket.emit(start);
    });
    expect(result.current.isTurnActive).toBe(false);
    unmount();
  });

  it('keeps the socket ready after a recoverable turn error', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'conversation-one', worldline: 'steins_gate' });
      result.current.sendChat('search the web');
      socket.emit({ type: 'turn.accepted', task_id: 'web', queued: false, conversation_id: 'conversation-one', worldline: 'steins_gate' });
      socket.emit({
        type: 'error',
        code: 'turn_failed',
        recoverable: true,
        message: 'DeepSeek request was rejected',
      });
    });

    expect(result.current.status).toBe('READY');
    expect(result.current.messages[result.current.messages.length - 1]?.content).toContain('DeepSeek request was rejected');

    act(() => result.current.sendChat('try another turn'));
    expect(JSON.parse(socket.sent[socket.sent.length - 1] || '{}')).toMatchObject({
      type: 'chat.send',
      content: 'try another turn',
    });
    unmount();
  });

  it.each([
    { type: 'error', code: 'send_failed', message: 'Server error', recoverable: true },
    { type: 'error', code: 'send_conversation_not_found', message: '请求的会话不存在或不属于当前世界线。', recoverable: true },
  ])('can send again after a rejected send answered by $message', (frame) => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => socket.onopen?.());
    act(() => socket.emit({ type: 'session.ready', conversation_id: 'b', worldline: 'steins_gate', generation: 1 }));
    act(() => { result.current.sendChat('failed send'); });
    act(() => socket.emit(frame));

    expect(result.current.status).toBe('READY');
    expect(result.current.canSendChat('next send')).toBe(true);
    act(() => { result.current.sendChat('next send'); });
    expect(JSON.parse(socket.sent[socket.sent.length - 1] || '{}')).toMatchObject({
      type: 'chat.send',
      content: 'next send',
    });
    unmount();
  });

  it('keeps synthesis stopped when later segments arrive after voice.stop', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('hello');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 });
      socket.emit({
        type: 'segment.ready',
        conversation_id: 'c',
        turn_id: 't',
        generation: 1,
        segment_id: 0,
        ja: '第一句',
      });
      result.current.stopVoice();
      socket.emit({
        type: 'segment.ready',
        conversation_id: 'c',
        turn_id: 't',
        generation: 1,
        segment_id: 1,
        ja: '第二句',
      });
    });

    expect(result.current.isSynthesizing).toBe(false);
    unmount();
  });

  it('clears an active stream when the socket closes', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onopen?.();
      result.current.sendChat('hello');
      socket.emit({ type: 'turn.started', conversation_id: 'c', turn_id: 't', generation: 1 });
      socket.onclose?.();
    });

    expect(result.current.isThinking).toBe(false);
    expect(result.current.isSynthesizing).toBe(false);
    expect(result.current.messages.find((message) => message.role === 'assistant' && message.turnId === 't')?.streaming).toBe(false);
    unmount();
  });

  it('sends session.set_runtime and resolves immediate and next_turn acknowledgements', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });

    const p1 = result.current.setRuntime({ model: 'deepseek-v4-pro', reasoningEffort: 'high' });
    const req1 = JSON.parse(socket.sent.at(-1) || '{}');
    expect(req1).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-v4-pro',
      reasoning_effort: 'high',
    });
    expect(req1).not.toHaveProperty('provider_id');
    expect(typeof req1.request_id).toBe('string');

    act(() => {
      socket.emit({
        type: 'session.runtime_updated',
        request_id: req1.request_id,
        provider_id: 'deepseek',
        model: 'deepseek-v4-pro',
        reasoning_effort: 'high',
        effective: 'immediate',
      });
    });
    await expect(p1).resolves.toEqual({
      ok: true,
      requestId: req1.request_id,
      providerId: 'deepseek',
      model: 'deepseek-v4-pro',
      reasoningEffort: 'high',
      effective: 'immediate',
    });

    const p2 = result.current.setRuntime({ reasoningEffort: 'low' });
    const req2 = JSON.parse(socket.sent.at(-1) || '{}');
    act(() => {
      socket.emit({
        type: 'session.runtime_updated',
        request_id: req2.request_id,
        provider_id: 'deepseek',
        model: 'deepseek-v4-pro',
        reasoning_effort: 'low',
        effective: 'next_turn',
      });
    });
    await expect(p2).resolves.toEqual({
      ok: true,
      requestId: req2.request_id,
      providerId: 'deepseek',
      model: 'deepseek-v4-pro',
      reasoningEffort: 'low',
      effective: 'next_turn',
    });
    unmount();
  });

  it('resolves session.runtime_error without dropping the ready socket', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });

    const pending = result.current.setRuntime({ providerId: 'openai' });
    const req = JSON.parse(socket.sent.at(-1) || '{}');
    act(() => {
      socket.emit({
        type: 'session.runtime_error',
        request_id: req.request_id,
        code: 'provider_busy',
        message: '回复进行中暂时不能切换服务商。',
      });
    });
    await expect(pending).resolves.toEqual({
      ok: false,
      requestId: req.request_id,
      code: 'provider_busy',
      message: '回复进行中暂时不能切换服务商。',
    });
    expect(result.current.status).toBe('READY');
    expect(result.current.sessionState).toBe('ready');
    unmount();
  });

  it('rejects pending session.set_runtime requests as connection_closed on close (4409) or socket replacement', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });

    const replaced = result.current.setRuntime({ model: 'deepseek-v4-pro' });
    act(() => {
      socket.readyState = 3;
      socket.onclose?.({ code: 4409 });
    });
    await expect(replaced).resolves.toMatchObject({ ok: false, code: 'connection_closed' });

    const waiting = result.current.setRuntime!({ model: 'deepseek-v4-pro' });

    // Reconnect replaces socket while another setRuntime is in flight.
    act(() => { result.current.reconnect(); });
    const second = FakeWebSocket.instances[1];
    act(() => {
      second.onopen?.();
      second.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });
    expect(second.sent.map(raw => JSON.parse(raw)).filter(frame => frame.type === 'session.set_runtime'))
      .toEqual([expect.objectContaining({ model: 'deepseek-v4-pro' })]);
    const interrupted = result.current.setRuntime({ providerId: 'openai' });
    act(() => { result.current.reconnect(); });
    await expect(waiting).resolves.toMatchObject({ ok: false, code: 'connection_closed' });
    await expect(interrupted).resolves.toMatchObject({ ok: false, code: 'connection_closed' });
    unmount();
  });

  it('queues setRuntime while auth is in flight, sends on session.ready, and still sends when ready socket has ERROR status', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
    });
    expect(result.current.sessionState).toBe('unknown');

    // Called while auth is in flight -> queued, not sent before session.ready.
    const pendingInFlight = result.current.setRuntime({ model: 'deepseek-v4-pro', reasoningEffort: null });
    expect(socket.sent.filter((raw) => JSON.parse(raw).type === 'session.set_runtime')).toHaveLength(0);

    // session.ready flushes the queued runtime update onto the live socket.
    act(() => {
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });
    const flushedReq = JSON.parse(socket.sent.at(-1) || '{}');
    expect(flushedReq).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-v4-pro',
      reasoning_effort: null,
    });
    act(() => {
      socket.emit({
        type: 'session.runtime_updated',
        request_id: flushedReq.request_id,
        provider_id: 'deepseek',
        model: 'deepseek-v4-pro',
        reasoning_effort: null,
        effective: 'immediate',
      });
    });
    await expect(pendingInFlight).resolves.toMatchObject({ ok: true, model: 'deepseek-v4-pro' });

    // Non-recoverable post-auth error moves status to ERROR while socket stays OPEN and sessionState stays ready.
    act(() => {
      socket.emit({ type: 'error', message: 'Server error' });
    });
    expect(result.current.status).toBe('ERROR');
    expect(result.current.sessionState).toBe('ready');

    const afterError = result.current.setRuntime({ model: 'deepseek-flash', reasoningEffort: 'high' });
    const reqAfterError = JSON.parse(socket.sent.at(-1) || '{}');
    expect(reqAfterError).toMatchObject({
      type: 'session.set_runtime',
      model: 'deepseek-flash',
      reasoning_effort: 'high',
    });
    act(() => {
      socket.emit({
        type: 'session.runtime_updated',
        request_id: reqAfterError.request_id,
        provider_id: 'deepseek',
        model: 'deepseek-flash',
        reasoning_effort: 'high',
        effective: 'immediate',
      });
    });
    await expect(afterError).resolves.toMatchObject({ ok: true, model: 'deepseek-flash' });

    // Auth rejection while queued resolves unauthenticated so caller can PATCH + reconnect.
    act(() => { result.current.reconnect(); });
    const second = FakeWebSocket.instances[1];
    act(() => { second.onopen?.(); });
    const queuedBeforeReject = result.current.setRuntime({ model: 'deepseek-v4-pro', reasoningEffort: null });
    act(() => {
      second.emit({ type: 'error', message: '模型不可用', recoverable: false });
    });
    await expect(queuedBeforeReject).resolves.toMatchObject({ ok: false, code: 'unauthenticated' });
    unmount();
  });

  it('tries the connection picked meanwhile when the session is turned down for the one used before, also over a new socket', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    const { result, unmount } = renderHook(() => useAmadeusWS(params));
    const tried = (socket: FakeWebSocket) => socket.sent.map((raw) => JSON.parse(raw)).filter((frame) => frame.type === 'auth' && frame.runtime_update);
    const turnDown = (socket: FakeWebSocket) => socket.emit({ type: 'error', message: '缺失 deepseek API Key。', recoverable: false });
    const first = FakeWebSocket.instances[0];
    act(() => { first.onopen?.(); });
    const picked = result.current.setRuntime({ providerId: 'custom', model: 'local-model', reasoningEffort: null });
    act(() => { turnDown(first); });
    expect(tried(first).map((frame) => frame.runtime_update.provider_id)).toEqual(['custom']);

    // The page reconnects before that is answered: the choice goes along.
    act(() => { result.current.reconnect(); });
    const second = FakeWebSocket.instances[1];
    act(() => { second.onopen?.(); turnDown(second); });
    expect(tried(second).map((frame) => frame.runtime_update.provider_id)).toEqual(['custom']);
    act(() => {
      second.emit({ type: 'session.ready', conversation_mode: 'draft', worldline: 'steins_gate', provider_id: 'custom', model: 'local-model', reasoning_effort: null });
    });
    await expect(picked).resolves.toMatchObject({ ok: true, providerId: 'custom', model: 'local-model' });
    unmount();
  });

  it('sends caller-supplied reasoning_effort on conversation.switch and worldline.switch and forwards ACK runtime fields', () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    localStorage.setItem(`amadeus_pc_reasoning_effort_${params.providerId}_${params.model}`, 'low');
    const onConversationSwitched = vi.fn();
    const onWorldlineSwitched = vi.fn();
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      onConversationSwitched,
      onWorldlineSwitched,
    }));
    const socket = FakeWebSocket.instances[0];
    act(() => {
      socket.onopen?.();
      socket.emit({ type: 'session.ready', conversation_id: 'c', worldline: 'steins_gate', generation: 1 });
    });

    act(() => {
      result.current.switchConversation('conv-2', [], 1, 'max');
    });
    const convFrame = JSON.parse(socket.sent.at(-1) || '{}');
    expect(convFrame).toMatchObject({
      type: 'conversation.switch',
      conversation_id: 'conv-2',
      reasoning_effort: 'max',
    });
    act(() => {
      socket.emit({
        type: 'conversation.switched',
        request_id: convFrame.request_id,
        conversation_id: 'conv-2',
        worldline: 'steins_gate',
        generation: 2,
        reasoning_effort: 'high',
      });
    });
    expect(onConversationSwitched).toHaveBeenCalledWith(expect.objectContaining({
      conversationId: 'conv-2',
      reasoningEffort: 'high',
    }));

    // Omitting reasoningEffort does NOT read localStorage inside the hook (defaults to null).
    act(() => {
      result.current.switchWorldline('beta', 'wl-req-1');
    });
    const wlFrameOmitted = JSON.parse(socket.sent.at(-1) || '{}');
    expect(wlFrameOmitted).toMatchObject({
      type: 'worldline.switch',
      target_worldline: 'beta',
      reasoning_effort: null,
    });

    act(() => {
      result.current.switchWorldline('beta', 'wl-req-2', null);
    });
    const wlFrame = JSON.parse(socket.sent.at(-1) || '{}');
    expect(wlFrame).toMatchObject({
      type: 'worldline.switch',
      target_worldline: 'beta',
      reasoning_effort: null,
    });
    act(() => {
      socket.emit({
        type: 'worldline.switched',
        request_id: 'wl-req-2',
        worldline: 'beta',
        generation: 3,
        provider_id: 'local',
        model: 'local-default',
        reasoning_effort: 'medium',
      });
    });
    expect(onWorldlineSwitched).toHaveBeenCalledWith(expect.objectContaining({
      worldline: 'beta',
      requestId: 'wl-req-2',
      providerId: 'local',
      model: 'local-default',
      reasoningEffort: 'medium',
    }));
    unmount();
  });

  it('forwards optional scope fields on session.set_runtime, rejects mismatched queued requests on session.ready, and reads the latest runtime when the new socket opens', async () => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    let liveRuntime = { providerId: 'deepseek', model: 'deepseek-flash', reasoningEffort: 'high' as string | null };
    const { result, unmount } = renderHook(() => useAmadeusWS({
      ...params,
      conversationId: 'conv-a',
      getAuthRuntime: () => liveRuntime,
    }));

    expect(FakeWebSocket.instances).toHaveLength(1);
    const ws1 = FakeWebSocket.instances[0];
    act(() => { ws1.onopen?.(); });

    // Queued setRuntime carrying conv-a is rejected with runtime_scope_mismatch if session.ready lands on conv-b.
    const mismatched = result.current.setRuntime!({
      worldline: 'steins_gate',
      conversationId: 'conv-a',
      model: 'deepseek-v4-pro',
    });
    const matched = result.current.setRuntime!({
      worldline: 'steins_gate',
      conversationId: 'conv-b',
      model: 'deepseek-v4-pro',
      reasoningEffort: null,
    });
    act(() => {
      ws1.emit({ type: 'session.ready', conversation_mode: 'history', conversation_id: 'conv-b', worldline: 'steins_gate', generation: 1 });
    });
    await expect(mismatched).resolves.toMatchObject({ ok: false, code: 'runtime_scope_mismatch' });
    const sentRuntime = ws1.sent.map((raw) => JSON.parse(raw)).filter((f) => f.type === 'session.set_runtime');
    expect(sentRuntime).toHaveLength(1);
    expect(sentRuntime[0]).toMatchObject({
      type: 'session.set_runtime',
      worldline: 'steins_gate',
      conversation_id: 'conv-b',
      model: 'deepseek-v4-pro',
      reasoning_effort: null,
    });
    act(() => {
      ws1.emit({
        type: 'session.runtime_updated',
        request_id: sentRuntime[0].request_id,
        provider_id: 'deepseek',
        model: 'deepseek-v4-pro',
        reasoning_effort: null,
        effective: 'immediate',
      });
    });
    await expect(matched).resolves.toMatchObject({ ok: true, model: 'deepseek-v4-pro' });

    act(() => { result.current.reconnect(); });
    liveRuntime = { providerId: 'local', model: 'local-default', reasoningEffort: 'low' };
    expect(FakeWebSocket.instances).toHaveLength(2);
    const ws2 = FakeWebSocket.instances[1];
    act(() => { ws2.onopen?.(); });
    expect(JSON.parse(ws2.sent[0])).toMatchObject({
      type: 'auth',
      provider_id: 'local',
      model: 'local-default',
      reasoning_effort: 'low',
    });

    unmount();
  });
});
