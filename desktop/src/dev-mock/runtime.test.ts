// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createServer } from 'node:http';
import { createMockRuntime } from './runtime';
import { scenarios, selectScenario } from './scenarios';
import { devMockPlugin } from './vite-plugin-mock';

const url = (path: string) => new URL(path, 'http://localhost:1420');
const scope = '?session_id=test-session&worldline=steins_gate';

afterEach(() => vi.useRealTimers());

describe('dev mock REST contracts', () => {
  it('provides bounded long histories and distinct sessions/models without changing the default catalog', () => {
    const mock = createMockRuntime();
    const list = mock.rest(url(`/api/conversations${scope}&scenario=workstation-long`), 'GET').body as Array<{ id: string; model_id: string }>;
    expect(list).toHaveLength(16);
    expect(new Set(list.map(row => row.model_id)).size).toBe(12);
    const history = (id: string) => mock.rest(url(`/api/conversations/${id}/messages${scope}&scenario=workstation-long`), 'GET').body as unknown[];
    expect(history(list[0].id)).toHaveLength(48);
    expect(history(list[0].id)).not.toEqual(history(list[1].id));
    const catalog = mock.rest(url('/api/providers/deepseek/models?scenario=workstation-long'), 'GET').body as { catalog: Array<{ id: string }> };
    expect(catalog.catalog).toHaveLength(12);
    expect(catalog.catalog.some(row => row.id.length > 60)).toBe(true);
    expect(mock.rest(url('/api/providers/deepseek/models'), 'GET').body).toMatchObject({ catalog: [expect.any(Object)] });
  });

  it('matches the actual login route, passphrase and catalog-defined HTTP failures', () => {
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/auth/login'), 'POST', {})).toEqual({ status: 200, body: { status: 'success', easter_egg: false } });
    expect(mock.rest(url('/api/auth/login?scenario=login-passcode'), 'POST', { passcode: 'Gott würfelt nicht' })).toEqual({
      status: 200, body: { status: 'success', easter_egg: true },
    });
    expect(mock.rest(url('/api/auth/login?scenario=login-passcode'), 'POST', { passcode: 'wrong' })).toEqual({
      status: 401, body: { detail: { code: 'invalid_passcode' } },
    });
    expect(mock.rest(url('/api/auth/login?scenario=login-failure'), 'POST', { passcode: 'Gott würfelt nicht' }).status).toBe(401);
    expect(mock.rest(url('/api/auth/salieri'), 'POST', { password: 'Gott würfelt nicht' }).status).toBe(404);
  });

  it('serves usable provider/model shapes and safe absent-asset response', () => {
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/providers'), 'GET').body).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: 'deepseek', configured: true, default_model: 'deepseek-chat' }),
    ]));
    expect(mock.rest(url('/api/providers/deepseek/models'), 'GET').body).toMatchObject({
      catalog: [expect.objectContaining({ id: 'deepseek-chat', callable: true })], id_only: false,
    });
    expect(mock.rest(url('/api/asset-pack/manifest.json'), 'GET')).toEqual({ status: 200, body: { installed: false } });
    expect(mock.rest(url('/api/asset-pack/assets/images/kurisu_normal1.png'), 'GET').status).toBe(404);
    expect(mock.rest(url('/api/unimplemented'), 'GET').status).toBe(404);
  });

  it.each([
    ['glm', ['glm-5.3']],
    ['openai', ['gpt-6-luna']],
    ['gemini', ['gemini-4-hydrogen', 'gemini-4-neon']],
  ] as const)('uses the built-in %s default and models from the backend catalog', (provider, models) => {
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/providers'), 'GET').body).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: provider, default_model: models[0] }),
    ]));
    const connected = mock.rest(url('/api/providers/connect'), 'POST', {
      provider_id: provider, api_key: 'mock-key',
    });
    expect(connected.status).toBe(200);
    expect(connected.body).toMatchObject({ model_id: models[0], models });
    expect(mock.rest(url(`/api/providers/${provider}/models`), 'GET').body).toMatchObject({ models });
  });

  it('keeps conversation mutations isolated by client, session, worldline and scenario', () => {
    const mock = createMockRuntime();
    const created = mock.rest(url('/api/conversations'), 'POST', {
      session_id: 'test-session', worldline: 'steins_gate', identity_mode: 'self',
      provider_id: 'deepseek', model_id: 'deepseek-chat',
    }, 'browser-a').body as { id: string };
    expect(mock.rest(url(`/api/conversations/${created.id}${scope}`), 'PATCH', { title: 'Renamed' }, 'browser-a').body)
      .toMatchObject({ title: 'Renamed', identity_mode: 'self' });
    const list = (query: string, client = 'browser-a') => mock.rest(url(`/api/conversations${query}`), 'GET', {}, client).body;
    expect(list(scope)).toEqual(expect.arrayContaining([expect.objectContaining({ id: created.id, title: 'Renamed' })]));
    expect(list(scope, 'browser-b')).not.toEqual(expect.arrayContaining([expect.objectContaining({ id: created.id })]));
    expect(list(scope.replace('test-session', 'another'))).not.toEqual(expect.arrayContaining([expect.objectContaining({ id: created.id })]));
    expect(list(scope.replace('steins_gate', 'beta'))).not.toEqual(expect.arrayContaining([expect.objectContaining({ id: created.id })]));
    expect(list(`${scope}&scenario=empty`)).toEqual([]);
    expect(mock.rest(url(`/api/conversations/${created.id}${scope}`), 'DELETE', {}, 'browser-a').status).toBe(204);
  });

  it('deletes a conversation with or without forget_long_term', () => {
    const mock = createMockRuntime();
    const create = () => (mock.rest(url('/api/conversations'), 'POST', { session_id: 'test-session', worldline: 'steins_gate' }).body as { id: string }).id;
    const plain = create();
    const forgetting = create();
    expect(mock.rest(url(`/api/conversations/${plain}${scope}`), 'DELETE')).toEqual({ status: 204, body: null });
    expect(mock.rest(url(`/api/conversations/${forgetting}${scope}&forget_long_term=true`), 'DELETE')).toEqual({ status: 204, body: null });
    const ids = (mock.rest(url(`/api/conversations${scope}`), 'GET').body as Array<{ id: string }>).map(row => row.id);
    expect(ids).not.toContain(plain);
    expect(ids).not.toContain(forgetting);
  });

  it('switches scenarios from query/cookies and defines empty/error/shift hooks', () => {
    expect(selectScenario(url('/?scenario=empty'), 'amadeus_mock_scenario=error')).toBe('empty');
    expect(selectScenario(url('/'), 'amadeus_mock_scenario=error')).toBe('error');
    expect(selectScenario(url('/?scenario=unknown'), '')).toBe('streaming');
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/conversations?scenario=error'), 'GET').status).toBe(503);
    expect(scenarios['shift-failure'].shift.fail).toBe(true);
    expect(scenarios['shift-slow'].shift.delayMs).toBeGreaterThan(1000);
    expect(devMockPlugin().apply).toBe('serve');
  });

  it('removes its upgrade listener when Vite closes the plugin container', () => {
    const server = createServer(); // No listening port is opened.
    const plugin = devMockPlugin();
    const configure = plugin.configureServer as (server: unknown) => void;
    configure({ httpServer: server, middlewares: { use: vi.fn() } });
    expect(server.listenerCount('upgrade')).toBe(1);
    const close = plugin.closeBundle as () => void;
    expect(close).toBeTypeOf('function');
    close();
    expect(server.listenerCount('upgrade')).toBe(0);
    close(); // Cleanup is safe on both closeBundle and HTTP close.
  });
});

describe('dev mock protocol', () => {
  it('keeps a conversation whose erasure never finished sealed, like the backend', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const stuck = `${scope}&scenario=erasure-stuck`;
    const a = (mock.rest(url(`/api/conversations${stuck}`), 'POST', {}).body as { id: string }).id;
    const frames: Array<Record<string, unknown>> = [];
    const chat = mock.connect(url('/ws/chat?session_id=test-session&scenario=erasure-stuck'), frame => frames.push(frame));
    chat.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'history', conversation_id: a });
    vi.advanceTimersByTime(0);
    chat.receive({ type: 'chat.send', content: '消える前に', conversation_id: a });
    const task = frames.find(frame => frame.type === 'turn.accepted')?.task_id;
    const code = (reply: { body: unknown }) => (reply.body as { detail: { code: string } }).detail.code;
    const removed = mock.rest(url(`/api/conversations/${a}${stuck}`), 'DELETE');
    expect([removed.status, code(removed)]).toEqual([409, 'conversation_erasure_pending']);
    expect(frames.filter(frame => frame.type === 'turn.cancelled')).toEqual([expect.objectContaining({ turn_id: task, reason: 'stopped' })]);
    chat.receive({ type: 'chat.send', content: 'まだ書く', conversation_id: a });
    expect(frames.at(-1)).toMatchObject({ type: 'error', code: 'send_erasure_pending' });
    for (const [path, method] of [[`/api/conversations/${a}`, 'DELETE'], [`/api/conversations/${a}/forget`, 'POST'], [`/api/conversations/${a}/truncate`, 'POST']]) {
      const again = mock.rest(url(`${path}${stuck}`), method, { from_message_id: 1, expected_last_message_id: 1 });
      expect([again.status, code(again)]).toEqual([409, 'conversation_erasure_pending']);
    }
    chat.receive({ type: 'conversation.switch', request_id: 'back', conversation_id: a });
    expect(frames.at(-1)).toMatchObject({ type: 'conversation.switch_error', request_id: 'back', code: 'conversation_not_found' });
    const b = (mock.rest(url(`/api/conversations${stuck}`), 'POST', {}).body as { id: string }).id;
    expect(code(mock.rest(url(`/api/conversations/${b}/forget${stuck}`), 'POST', {}))).toBe('conversation_erasure_pending');
    const listed = (mock.rest(url(`/api/conversations${stuck}`), 'GET').body as Array<{ id: string }>).map(row => row.id);
    expect(listed).toContain(b);
    expect(listed).not.toContain(a);
    chat.close();
  });

  it('delays ready and releases the lifecycle timer when closed before readiness', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const send = vi.fn();
    const socket = mock.connect(url('/ws/chat?scenario=ready-delay'), send);
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    vi.advanceTimersByTime(2499);
    expect(send).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(send).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'session.ready' }));
    socket.close();
    const early = mock.connect(url('/ws/chat?scenario=ready-delay'), send);
    early.receive({ type: 'auth', worldline: 'steins_gate' });
    early.close();
    vi.runAllTimers();
    expect(send).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('really requests transport closure, independent of turn cancellation, and drops late output', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const send = vi.fn();
    const closeTransport = vi.fn();
    const socket = mock.connect(url('/ws/chat?scenario=transport-close'), send, 'client', '', closeTransport);
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    vi.advanceTimersByTime(400);
    socket.receive({ type: 'chat.send', content: 'test' });
    socket.receive({ type: 'turn.cancel' });
    vi.advanceTimersByTime(3499);
    expect(closeTransport).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(closeTransport).toHaveBeenCalledTimes(1);
    const count = send.mock.calls.length;
    socket.receive({ type: 'ping' });
    vi.runAllTimers();
    expect(send).toHaveBeenCalledTimes(count);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('streams the long fixture as sentence pairs and keeps draft model selection in its history', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const send = vi.fn();
    const socket = mock.connect(url('/ws/chat?scenario=workstation-long&session_id=test-session'), send);
    socket.receive({ type: 'auth', worldline: 'steins_gate', model: 'mock-research-03' });
    socket.receive({ type: 'chat.send', content: 'long test' });
    vi.runAllTimers();
    const frames = send.mock.calls.map(([frame]) => frame);
    expect(frames.filter(frame => frame.type === 'segment.ready')).toHaveLength(30);
    expect(frames.filter(frame => frame.type === 'segment.translated')).toHaveLength(30);
    expect(frames.filter(frame => frame.type === 'turn.completed')).toHaveLength(1);
    expect(frames.some(frame => frame.type.includes('audio'))).toBe(false);
    const list = mock.rest(url(`/api/conversations${scope}&scenario=workstation-long`), 'GET').body;
    expect(list).toEqual(expect.arrayContaining([expect.objectContaining({ id: frames[1].conversation_id, model_id: 'mock-research-03' })]));
    socket.close();
  });

  it('refuses a line sent for a conversation that is gone, as the backend does, and keeps the current one going', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const send = vi.fn();
    const socket = mock.connect(url('/ws/chat?session_id=test-session'), send);
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    socket.receive({ type: 'chat.send', content: 'first line' });
    vi.runAllTimers();
    const frames = () => send.mock.calls.map(([frame]) => frame);
    const current = frames().find(frame => frame.type === 'turn.started').conversation_id;

    send.mockClear();
    socket.receive({ type: 'chat.send', content: 'sent after a switch', conversation_id: 'mock-conv-elsewhere' });
    vi.runAllTimers();
    expect(frames()).toEqual([expect.objectContaining({ type: 'error', code: 'send_conversation_not_found', recoverable: true })]);

    send.mockClear();
    socket.receive({ type: 'chat.send', content: 'same conversation', conversation_id: current });
    vi.runAllTimers();
    expect(frames()).toContainEqual(expect.objectContaining({ type: 'turn.completed', conversation_id: current }));
    socket.close();
  });

  it('sends no subtitle once a reply is stopped, and still keeps it with the stored one', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    socket.receive({ type: 'chat.send', content: 'stop me' });
    const [first] = scenarios.streaming.dialogue.sentences;
    vi.advanceTimersByTime(first.delayMs);
    expect(frames.at(-1)?.type).toBe('segment.ready');
    socket.receive({ type: 'turn.cancel' });
    vi.runAllTimers();
    expect(frames.some(frame => frame.type === 'segment.translated')).toBe(false);
    const conversation = frames.find(frame => frame.type === 'turn.started')!.conversation_id;
    expect((mock.rest(url(`/api/conversations/${conversation}/messages${scope}`), 'GET').body as unknown[]).at(-1))
      .toMatchObject({ content: first.ja, translation: first.zh, ending: { reason: 'stopped' } });
    socket.close();
  });

  it('accepts an uploaded picture-only send, binds it to history, and rejects unknown ids', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const created = mock.rest(
      url('/api/conversations'),
      'POST',
      { session_id: 'test-session', worldline: 'steins_gate', identity_mode: 'okabe' },
    );
    const convId = (created.body as { id: string }).id;
    const uploaded = mock.rest(
      url(`/api/conversations/${convId}/attachments?session_id=test-session&worldline=steins_gate&name=shot.png`),
      'POST',
      {},
      'default',
      '',
      { contentType: 'image/png', rawBody: new Uint8Array([0x89, 0x50, 0x4e, 0x47]) },
    );
    expect(uploaded.status).toBe(201);
    const attId = (uploaded.body as { id: string }).id;

    const send = vi.fn();
    const socket = mock.connect(url('/ws/chat?session_id=test-session'), send);
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_id: convId });
    send.mockClear();
    socket.receive({ type: 'chat.send', content: '', attachment_ids: ['att-missing'] });
    expect(send.mock.calls.map(([frame]) => frame)).toEqual([
      expect.objectContaining({ type: 'error', code: 'send_invalid', recoverable: true }),
    ]);

    send.mockClear();
    socket.receive({ type: 'chat.send', content: '', conversation_id: convId, attachment_ids: [attId] });
    vi.runAllTimers();
    expect(send.mock.calls.map(([frame]) => (frame as { type: string }).type)).toContain('turn.completed');

    const msgs = mock.rest(
      url(`/api/conversations/${convId}/messages?session_id=test-session&worldline=steins_gate`),
      'GET',
    ).body as Array<{ role: string; content: string; attachments?: Array<{ id: string }> }>;
    expect(msgs[0]).toMatchObject({ role: 'user', content: '', attachments: [expect.objectContaining({ id: attId })] });
    socket.close();
  });

  it('authenticates a draft, materializes on send, streams paired sentences in order and persists history', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
    expect(frames[0]).toMatchObject({ type: 'session.ready', conversation_mode: 'draft', conversation_id: null });
    socket.receive({ type: 'chat.send', content: 'こんにちは' });
    expect(frames.map(frame => frame.type)).toEqual(['session.ready', 'turn.accepted', 'turn.started']);
    expect(frames[1]).toMatchObject({ queued: false, conversation_id: frames[2].conversation_id, task_id: frames[2].turn_id });
    const firstDelay = scenarios.streaming.dialogue.sentences[0].delayMs;
    vi.advanceTimersByTime(firstDelay - 1);
    expect(frames).toHaveLength(3);
    vi.advanceTimersByTime(1);
    expect(frames[3]).toMatchObject({ type: 'segment.ready', segment_id: 0, ja: expect.any(String) });
    vi.runAllTimers();
    expect(frames.map(frame => frame.type)).toEqual([
      'session.ready', 'turn.accepted', 'turn.started', 'segment.ready', 'segment.translated', 'segment.ready', 'segment.translated',
      'segment.ready', 'turn.completed', 'segment.translated',
    ]);
    const turn = frames[2];
    expect(frames.slice(3).every(frame => frame.turn_id === turn.turn_id && frame.generation === turn.generation)).toBe(true);
    const history = mock.rest(url(`/api/conversations/${turn.conversation_id}/messages${scope}`), 'GET').body;
    expect(history).toEqual([
      expect.objectContaining({ id: expect.any(Number), role: 'user', content: 'こんにちは' }),
      expect.objectContaining({ id: expect.any(Number), role: 'assistant', content: scenarios.streaming.dialogue.sentences.map(s => s.ja).join('') }),
    ]);
    socket.close();
  });

  describe('memory marks', () => {
    const run = (content: string, session = 'marks') => {
      vi.useFakeTimers();
      const mock = createMockRuntime();
      const frames: Record<string, unknown>[] = [];
      const socket = mock.connect(url(`/ws/chat?session_id=${session}`), frame => frames.push(frame));
      socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
      socket.receive({ type: 'chat.send', content });
      vi.runAllTimers();
      return { frames, socket, types: frames.map(frame => frame.type) };
    };

    it('sends memory.referenced right before turn.completed and memory.recorded 1.5 s after it', () => {
      vi.useFakeTimers();
      const mock = createMockRuntime();
      const frames: Record<string, unknown>[] = [];
      const socket = mock.connect(url('/ws/chat?session_id=marks'), frame => frames.push(frame));
      socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
      socket.receive({ type: 'chat.send', content: '记住我最近在写分享，其实我改喝拿铁了' });
      const turn = frames[2];
      const sentences = scenarios.streaming.dialogue.sentences;
      const done = sentences.reduce((sum, sentence) => sum + sentence.delayMs, 0) + scenarios.streaming.dialogue.completionDelayMs;
      vi.advanceTimersByTime(done);
      expect(frames.slice(-2).map(frame => frame.type)).toEqual(['memory.referenced', 'turn.completed']);
      expect(frames.at(-2)).toMatchObject({ conversation_id: turn.conversation_id, turn_id: turn.turn_id, generation: turn.generation });
      vi.advanceTimersByTime(1499);
      expect(frames.at(-1)?.type).toBe('segment.translated');
      vi.advanceTimersByTime(1);
      expect(frames.at(-1)).toMatchObject({ type: 'memory.recorded', conversation_id: turn.conversation_id, turn_id: turn.turn_id });
      socket.close();
    });

    it('referenced items use chart ids plus one id the chart does not have', () => {
      const { frames, socket } = run('小黑今天很乖');
      const referenced = frames.find(frame => frame.type === 'memory.referenced') as { items: Array<{ id: string; via: string }> };
      expect(referenced.items.map(item => item.id)).toEqual(['f12', 'e1', 'f07', 'mock-gone-1']);
      expect(new Set(referenced.items.map(item => item.via))).toEqual(new Set(['supplement', 'episodic', 'recall']));
      socket.close();
    });

    it('记住 records creates, 其实 records a supersede, both words record both', () => {
      const changes = (content: string) => {
        const { frames, socket } = run(content);
        socket.close();
        return (frames.find(frame => frame.type === 'memory.recorded') as { changes: Array<{ id: string; change: string }> } | undefined)
          ?.changes.map(change => `${change.id}:${change.change}`);
      };
      expect(changes('记住我在写分享')).toEqual(['f17:create', 'e3:create']);
      expect(changes('其实我改喝茶了')).toEqual(['f07:supersede']);
      expect(changes('记住这个，其实是拿铁')).toEqual(['f17:create', 'e3:create', 'f07:supersede']);
    });

    it('uses the ids of the worldline the socket authenticated into', () => {
      vi.useFakeTimers();
      const mock = createMockRuntime();
      const frames: Record<string, unknown>[] = [];
      const socket = mock.connect(url('/ws/chat?session_id=marks'), frame => frames.push(frame));
      socket.receive({ type: 'auth', worldline: 'beta', conversation_mode: 'draft' });
      socket.receive({ type: 'chat.send', content: '记住这个，其实不是' });
      vi.runAllTimers();
      const ids = (type: string, key: string) => (frames.find(frame => frame.type === type) as Record<string, Array<{ id: string }>>)[key].map(row => row.id);
      expect(ids('memory.referenced', 'items')).toEqual(['g01', 'x3', 'g09', 'mock-gone-1']);
      expect(ids('memory.recorded', 'changes')).toEqual(['g18', 'x4', 'g09']);
      socket.close();
    });

    it('only references for a plain mention, and sends neither for other turns', () => {
      const mention = run('小黑睡着了');
      expect(mention.types).toContain('memory.referenced');
      expect(mention.types).not.toContain('memory.recorded');
      mention.socket.close();
      const plain = run('今天天气不错');
      expect(plain.types.filter(type => String(type).startsWith('memory.'))).toEqual([]);
      plain.socket.close();
    });

    it('drops the pending memory.recorded when the turn is cancelled before it fires', () => {
      vi.useFakeTimers();
      const mock = createMockRuntime();
      const frames: Record<string, unknown>[] = [];
      const socket = mock.connect(url('/ws/chat?session_id=marks'), frame => frames.push(frame));
      socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
      socket.receive({ type: 'chat.send', content: '记住这件事' });
      socket.receive({ type: 'turn.cancel' });
      vi.runAllTimers();
      expect(frames.map(frame => frame.type)).not.toContain('memory.recorded');
      expect(vi.getTimerCount()).toBe(0);
      socket.close();
    });
  });

  it('correlates delayed/failed shifts and cancels pending stream timers without reconnecting', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const failed = mock.connect(url('/ws/chat?scenario=shift-failure'), frame => frames.push(frame));
    failed.receive({ type: 'auth', worldline: 'steins_gate' });
    failed.receive({ type: 'worldline.switch', request_id: 'fail-1', target_worldline: 'beta' });
    vi.runAllTimers();
    expect(frames.at(-1)).toMatchObject({ type: 'worldline.switch_error', request_id: 'fail-1', code: 'worldline_switch_failed' });
    failed.close();
    const slow = mock.connect(url('/ws?scenario=shift-slow'), frame => frames.push(frame));
    slow.receive({ type: 'auth', worldline: 'steins_gate' });
    slow.receive({ type: 'worldline.switch', request_id: 'slow-1', target_worldline: 'beta' });
    vi.advanceTimersByTime(scenarios['shift-slow'].shift.delayMs - 1);
    expect(frames.at(-1)?.type).toBe('session.ready');
    vi.advanceTimersByTime(1);
    expect(frames.at(-1)).toMatchObject({ type: 'worldline.switched', request_id: 'slow-1', worldline: 'beta' });
    slow.receive({ type: 'chat.send', content: 'test' });
    slow.receive({ type: 'turn.cancel' });
    const length = frames.length;
    vi.runAllTimers();
    expect(frames).toHaveLength(length);
    expect(frames.filter((frame) => ['turn.completed', 'turn.history_saved', 'turn.cancelled'].includes(String(frame.type)))
      .map((frame) => frame.type)).toEqual(['turn.history_saved']);
    const countBeforePing = frames.length;
    slow.receive({ type: 'ping' });
    expect(frames).toHaveLength(countBeforePing);
    slow.close();
  });

  it('cleans up closed sockets and rejects cross-worldline history switches', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    socket.receive({ type: 'conversation.switch', request_id: 'switch-1', conversation_id: 'missing' });
    expect(frames.at(-1)).toMatchObject({ type: 'conversation.switch_error', request_id: 'switch-1' });
    socket.receive({ type: 'chat.send', content: 'test' });
    socket.close();
    const length = frames.length;
    vi.runAllTimers();
    expect(frames).toHaveLength(length);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('keeps optional asset pack uninstalled by default and supports inspect/install/uninstall lifecycle', () => {
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/asset-pack/manifest.json'), 'GET')).toEqual({ status: 200, body: { installed: false } });
    expect(mock.rest(url('/api/asset-pack/assets/images/kurisu_normal1.png'), 'GET').status).toBe(404);
    expect(mock.rest(url('/api/data/asset-pack'), 'GET').body).toMatchObject({
      installed: false,
      complete: false,
      movable: true,
      required_count: 34,
      present_count: 0,
    });

    const inspectDir = mock.rest(url('/api/data/asset-pack/inspect'), 'POST', { source_path: '/tmp/amadeus-pack' });
    expect(inspectDir.status).toBe(200);
    expect(inspectDir.body).toMatchObject({
      valid: true,
      source_type: 'directory',
      found_count: 34,
      required_count: 34,
    });
    expect((inspectDir.body as { previews: unknown[] }).previews).toHaveLength(9);

    const zipMagic = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x00]);
    const installZip = mock.rest(
      url('/api/data/asset-pack/install'),
      'POST',
      {},
      'default',
      '',
      { rawBody: zipMagic, contentType: 'application/zip' },
    );
    expect(installZip.status).toBe(200);
    expect(installZip.body).toMatchObject({ installed: true, complete: true, present_count: 34 });

    expect(mock.rest(url('/api/asset-pack/manifest.json'), 'GET').status).toBe(200);
    const pngReply = mock.rest(url('/api/asset-pack/assets/images/kurisu_normal1.png'), 'GET');
    expect(pngReply.status).toBe(200);
    expect(pngReply.headers?.['Content-Type']).toBe('image/png');

    const oggReply = mock.rest(url('/api/asset-pack/audio/bgm/Amadeus.ogg'), 'GET');
    expect(oggReply.status).toBe(200);
    expect(oggReply.headers?.['Content-Type']).toBe('audio/ogg');
    expect(oggReply.raw?.byteLength).toBe(197);
    const oggAscii = Buffer.from(oggReply.raw!).toString('ascii');
    expect(oggAscii.startsWith('OggS')).toBe(true);
    expect(oggAscii).toContain('OpusHead');
    expect(oggAscii).toContain('OpusTags');

    // Client-isolated: another client remains uninstalled.
    expect(mock.rest(url('/api/asset-pack/manifest.json'), 'GET', {}, 'other-client')).toEqual({
      status: 200,
      body: { installed: false },
    });
    expect(mock.rest(url('/api/asset-pack/assets/images/kurisu_normal1.png'), 'GET', {}, 'other-client').status).toBe(404);

    // Reject DELETE with query/body, then succeed cleanly when bare DELETE is sent.
    expect(mock.rest(url('/api/data/asset-pack?force=1'), 'DELETE').status).toBe(422);
    const del = mock.rest(url('/api/data/asset-pack'), 'DELETE');
    expect(del.status).toBe(200);
    expect(del.body).toMatchObject({ installed: false, present_count: 0 });
    expect(mock.rest(url('/api/asset-pack/manifest.json'), 'GET')).toEqual({ status: 200, body: { installed: false } });
    expect(mock.rest(url('/api/asset-pack/assets/images/kurisu_normal1.png'), 'GET').status).toBe(404);

    const lockedMock = createMockRuntime({ assetPackMovable: false });
    expect(lockedMock.rest(url('/api/data/asset-pack/install'), 'POST', { source_path: '/tmp/amadeus-pack' }).status).toBe(409);
  });

  it('serves /api/worldlines/summary, restore cancellation/ack, and observation confirm in dev-mock', () => {
    const mock = createMockRuntime();
    expect(mock.rest(url('/api/worldlines/summary'), 'GET').status).toBe(422);
    const summary = mock.rest(url('/api/worldlines/summary?session_id=test-session'), 'GET');
    expect(summary.status).toBe(200);
    expect(summary.body).toMatchObject({
      steins_gate: { conversations: expect.any(Number), memories: expect.any(Number) },
      beta: { conversations: expect.any(Number), memories: expect.any(Number) },
    });

    expect(mock.rest(url('/api/data/restore'), 'DELETE')).toEqual({
      status: 409,
      body: { detail: { code: 'restore_not_pending' } },
    });
    expect(mock.rest(url('/api/data/status'), 'GET').body).toMatchObject({ restore_pending: null });
    const createdBackup = mock.rest(url('/api/data/backups'), 'POST').body as { id: string };
    expect(mock.rest(url(`/api/data/backups/${createdBackup.id}/restore`), 'POST').status).toBe(200);
    expect(mock.rest(url('/api/data/status'), 'GET').body).toMatchObject({ restore_pending: createdBackup.id });
    expect(mock.rest(url('/api/data/restore'), 'DELETE')).toEqual({ status: 200, body: { cancelled: true } });
    expect(mock.rest(url('/api/data/status'), 'GET').body).toMatchObject({ restore_pending: null });
    expect(mock.rest(url('/api/data/restore-result/ack'), 'POST')).toEqual({ status: 200, body: { acknowledged: true } });

    expect(
      mock.rest(url('/api/memory/observations/obs-1/confirm?session_id=test-session&worldline=steins_gate&identity_mode=self'), 'POST'),
    ).toMatchObject({
      status: 200,
      body: {
        fact_id: 'fact-obs-1',
        display_text: expect.any(String),
        resident: true,
        scope: { session_id: 'test-session', worldline: 'steins_gate', identity_mode: 'self' },
      },
    });
    expect(
      mock.rest(url('/api/memory/observations?session_id=test-session&worldline=steins_gate&identity_mode=self'), 'GET').body,
    ).toMatchObject({
      observations: [
        { observation_id: 'obs-1', status: 'attached' },
        { observation_id: 'obs-2', status: 'candidate' },
      ],
    });
    expect(
      mock.rest(url('/api/memory/observations/obs-1/confirm?session_id=test-session&worldline=steins_gate&identity_mode=self'), 'POST'),
    ).toEqual({ status: 409, body: { detail: { code: 'observation_not_confirmable' } } });
    expect(
      mock.rest(url('/api/memory/observations/obs-1/ignore?session_id=test-session&worldline=steins_gate&identity_mode=self'), 'POST'),
    ).toEqual({ status: 409, body: { detail: { code: 'observation_state_conflict' } } });
    expect(
      mock.rest(url('/api/memory/observations/obs-2/ignore?session_id=test-session&worldline=steins_gate&identity_mode=self'), 'POST').status,
    ).toBe(200);
    for (const action of ['confirm', 'ignore']) {
      expect(
        mock.rest(url(`/api/memory/observations/obs-missing/${action}?session_id=test-session&worldline=steins_gate&identity_mode=self`), 'POST'),
      ).toEqual({ status: 404, body: { detail: { code: 'observation_not_found' } } });
    }

    expect(
      mock.rest(url('/api/memory/observations?session_id=test-session&worldline=steins_gate&identity_mode=self&scenario=empty'), 'GET').body,
    ).toMatchObject({ observations: [] });
  });

  it('supports rollback scenario busy-409, targeted chatErrorTrigger, and sustained silent replay', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const q = `${scope}&scenario=rollback`;
    const list = mock.rest(url(`/api/conversations${q}`), 'GET').body as Array<{ id: string }>;
    expect(list.map(row => row.id)).toEqual(['rollback-main', 'rollback-busy']);
    const msgs = mock.rest(url(`/api/conversations/rollback-main/messages${q}`), 'GET').body as Array<{ id: number; role: string }>;
    expect(msgs).toHaveLength(6);
    const replay = mock.rest(url(`/api/conversations/rollback-main/messages/${msgs[1].id}/replay${q}`), 'POST');
    expect(replay.status).toBe(200);
    const wavBytes = Buffer.from((replay.body as { segments: string[] }).segments[0], 'base64');
    expect(wavBytes.subarray(0, 4).toString('ascii')).toBe('RIFF');
    expect(wavBytes.byteLength).toBeGreaterThan(80_000);

    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=rollback'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_id: 'rollback-main' });
    socket.receive({ type: 'chat.send', content: 'fails [MOCK_SEND_FAIL]' });
    expect(frames.at(-1)).toMatchObject({ type: 'error', recoverable: true });
    socket.receive({ type: 'chat.send', content: 'normal turn' });
    expect(mock.rest(url(`/api/conversations/rollback-main/truncate${q}`), 'POST', {
      from_message_id: msgs[2].id, expected_last_message_id: msgs[5].id,
    })).toEqual({ status: 409, body: { detail: { code: 'conversation_busy' } } });
    socket.close();
  });

  it('holds a reply back by slowReplyMs when the line carries the slow trigger', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=streaming'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_id: 'lab-notes' });
    socket.receive({ type: 'chat.send', content: 'wait for it [MOCK_SLOW]' });
    vi.advanceTimersByTime(10_000 + 600);
    expect(frames.filter(frame => frame.type === 'segment.ready')).toHaveLength(0);
    vi.advanceTimersByTime(100);
    expect(frames.filter(frame => frame.type === 'segment.ready')).toHaveLength(1);
    socket.receive({ type: 'chat.send', content: 'no trigger' });
    socket.close();
  });

  it('holds a reply after its first sentence by pauseAfterFirstMs when the line carries the pause trigger', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=streaming'), frame => frames.push(frame));
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_id: 'lab-notes' });
    socket.receive({ type: 'chat.send', content: 'half way [MOCK_PAUSE]' });
    const segments = () => frames.filter(frame => frame.type === 'segment.ready').length;
    vi.advanceTimersByTime(700);
    expect(segments()).toBe(1);
    vi.advanceTimersByTime(10_000 + 1100);
    expect(segments()).toBe(1);
    vi.advanceTimersByTime(200);
    expect(segments()).toBe(2);
    socket.close();
  });

  it('supports C1 session.set_runtime success, failure, and mid-reply semantics plus switch reasoning_effort', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const q = `${scope}&scenario=workstation-long`;
    const createdCustom = mock.rest(url(`/api/providers/custom-profiles${q}`), 'POST', {
      display_name: 'Local Mock',
      base_url: 'http://127.0.0.1:11434/v1',
      default_model: 'qwen3:8b',
    });
    expect(createdCustom.status).toBe(200);
    const customId = (createdCustom.body as { provider_id: string }).provider_id;

    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=workstation-long'), frame => frames.push(frame));

    // Before auth: unauthenticated error, socket stays open for subsequent auth.
    socket.receive({ type: 'session.set_runtime', request_id: 'r0', model: 'mock-research-01' });
    expect(frames.at(-1)).toMatchObject({
      type: 'session.runtime_error',
      request_id: 'r0',
      code: 'unauthenticated',
    });

    socket.receive({ type: 'auth', worldline: 'steins_gate', provider_id: 'deepseek', model: 'deepseek-chat' });
    expect(frames.at(-1)?.type).toBe('session.ready');

    // Immediate model update on draft (with matching optional scope fields).
    socket.receive({
      type: 'session.set_runtime',
      request_id: 'r1',
      worldline: 'steins_gate',
      conversation_id: null,
      model: 'mock-research-01',
      reasoning_effort: null,
    });
    expect(frames.at(-1)).toMatchObject({
      type: 'session.runtime_updated',
      request_id: 'r1',
      provider_id: 'deepseek',
      model: 'mock-research-01',
      reasoning_effort: null,
      effective: 'immediate',
    });

    // Optional scope mismatch or invalid scope fields are rejected without mutating runtime.
    socket.receive({
      type: 'session.set_runtime',
      request_id: 'r-wl-mismatch',
      worldline: 'beta',
      conversation_id: null,
      model: 'deepseek-chat',
    });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-wl-mismatch', code: 'runtime_scope_mismatch' });
    socket.receive({
      type: 'session.set_runtime',
      request_id: 'r-conv-mismatch',
      worldline: 'steins_gate',
      conversation_id: 'other-conv',
      model: 'deepseek-chat',
    });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-conv-mismatch', code: 'runtime_scope_mismatch' });
    socket.receive({
      type: 'session.set_runtime',
      request_id: 'r-bad-wl',
      worldline: 'alpha',
      model: 'deepseek-chat',
    });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-bad-wl', code: 'invalid_request' });

    // Failure cases leave runtime intact.
    socket.receive({ type: 'session.set_runtime', request_id: '', model: 'mock-research-01' });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', code: 'invalid_request' });
    socket.receive({ type: 'session.set_runtime', request_id: 'r-bad-prov', provider_id: 'nonexistent' });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-bad-prov', code: 'unknown_provider' });
    socket.receive({ type: 'session.set_runtime', request_id: 'r-key', provider_id: 'openai' });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-key', code: 'missing_credential' });
    socket.receive({ type: 'session.set_runtime', request_id: 'r-bad-model', model: 'does-not-exist' });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r-bad-model', code: 'model_unavailable' });

    // Provider switch omitting model adopts new provider default.
    socket.receive({ type: 'session.set_runtime', request_id: 'r2', provider_id: customId });
    expect(frames.at(-1)).toMatchObject({
      type: 'session.runtime_updated',
      request_id: 'r2',
      provider_id: customId,
      model: 'qwen3:8b',
      reasoning_effort: null,
      effective: 'immediate',
    });

    // Switch back to deepseek, then start a turn to exercise mid-reply behavior.
    socket.receive({ type: 'session.set_runtime', request_id: 'r3', provider_id: 'deepseek', model: 'deepseek-chat' });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_updated', request_id: 'r3', effective: 'immediate' });

    socket.receive({ type: 'chat.send', content: 'start active reply' });
    // Provider change mid-reply is rejected with provider_busy for the active conversation...
    socket.receive({ type: 'session.set_runtime', request_id: 'r4', provider_id: customId });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r4', code: 'provider_busy' });

    // ...but switching to a second conversation on the same socket allows immediate provider switching there.
    const listDuringTurn = mock.rest(url(`/api/conversations${q}`), 'GET').body as Array<{ id: string }>;
    const runningConvId = listDuringTurn[0].id;
    const otherConvId = listDuringTurn[1].id;
    socket.receive({ type: 'conversation.switch', request_id: 'cs-other', conversation_id: otherConvId, reasoning_effort: null });
    expect(frames.at(-1)).toMatchObject({ type: 'conversation.switched', request_id: 'cs-other', conversation_id: otherConvId });
    socket.receive({ type: 'session.set_runtime', request_id: 'r4-other', provider_id: customId });
    expect(frames.at(-1)).toMatchObject({
      type: 'session.runtime_updated',
      request_id: 'r4-other',
      provider_id: customId,
      model: 'qwen3:8b',
      effective: 'immediate',
    });
    // Returning to the running conversation restores the per-conversation provider lock.
    socket.receive({ type: 'conversation.switch', request_id: 'cs-back', conversation_id: runningConvId, reasoning_effort: null });
    expect(frames.at(-1)).toMatchObject({ type: 'conversation.switched', request_id: 'cs-back', conversation_id: runningConvId });
    socket.receive({ type: 'session.set_runtime', request_id: 'r4-back', provider_id: customId });
    expect(frames.at(-1)).toMatchObject({ type: 'session.runtime_error', request_id: 'r4-back', code: 'provider_busy' });

    // Model and thinking changes mid-reply succeed with effective: 'next_turn'.
    socket.receive({ type: 'session.set_runtime', request_id: 'r5', model: 'mock-research-01', reasoning_effort: null });
    expect(frames.at(-1)).toMatchObject({
      type: 'session.runtime_updated',
      request_id: 'r5',
      provider_id: 'deepseek',
      model: 'mock-research-01',
      reasoning_effort: null,
      effective: 'next_turn',
    });

    vi.runAllTimers();
    const list = mock.rest(url(`/api/conversations${q}`), 'GET').body as Array<{ id: string; provider_id: string; model_id: string }>;
    expect(list[0]).toMatchObject({ provider_id: 'deepseek', model_id: 'mock-research-01' });

    // Prepare a beta conversation on customId, select it, switch back to SG, then shift to beta:
    // worldline.switched must report beta's selected runtime (customId / qwen3:8b), not SG's.
    const betaCreated = mock.rest(url('/api/conversations?scenario=workstation-long'), 'POST', {
      session_id: 'test-session',
      worldline: 'beta',
      provider_id: customId,
      model_id: 'qwen3:8b',
    });
    const betaConvId = (betaCreated.body as { id: string }).id;
    socket.receive({ type: 'worldline.switch', request_id: 'ws-setup-beta', target_worldline: 'beta', reasoning_effort: null });
    vi.runAllTimers();
    socket.receive({ type: 'conversation.switch', request_id: 'cs-beta', conversation_id: betaConvId, reasoning_effort: null });
    socket.receive({ type: 'worldline.switch', request_id: 'ws-setup-sg', target_worldline: 'steins_gate', reasoning_effort: null });
    vi.runAllTimers();
    socket.receive({ type: 'conversation.switch', request_id: 'cs1', conversation_id: list[0].id, reasoning_effort: null });
    expect(frames.at(-1)).toMatchObject({
      type: 'conversation.switched',
      request_id: 'cs1',
      reasoning_effort: null,
    });
    socket.receive({ type: 'worldline.switch', request_id: 'ws1', target_worldline: 'beta', reasoning_effort: null });
    vi.runAllTimers();
    expect(frames.at(-1)).toMatchObject({
      type: 'worldline.switched',
      request_id: 'ws1',
      worldline: 'beta',
      provider_id: customId,
      model: 'qwen3:8b',
      reasoning_effort: null,
    });
    socket.close();
  });
});

describe('599 send settlement and task endings in the mock', () => {
  it('settles every chat.send once and ends every accepted task once', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat'), (frame) => frames.push(frame as Record<string, unknown>));
    socket.receive({ type: 'chat.send', content: '認証前' });
    socket.receive({ type: 'auth', worldline: 'steins_gate' });
    socket.receive({ type: 'chat.send', content: '   ' });
    socket.receive({ type: 'chat.send', content: '一つ目' });
    socket.receive({ type: 'chat.send', content: '二つ目' });
    const queued = frames.filter((frame) => frame.type === 'turn.accepted').at(-1)!;
    expect(queued.queued).toBe(true);
    socket.receive({ type: 'turn.withdraw', task_id: queued.task_id });
    vi.runAllTimers();
    const settled = frames.filter((frame) => frame.type === 'turn.accepted'
      || (frame.type === 'error' && String(frame.code).startsWith('send_')));
    expect(settled.map((frame) => frame.code ?? frame.type)).toEqual(['send_not_ready', 'send_invalid', 'turn.accepted', 'turn.accepted']);
    const endings = (id: unknown) => frames.filter((frame) => frame.turn_id === id
      && ['turn.completed', 'turn.history_saved', 'turn.cancelled'].includes(String(frame.type))).map((frame) => frame.type);
    expect(endings(settled[2].task_id)).toEqual(['turn.completed']);
    expect(endings(queued.task_id)).toEqual(['turn.cancelled']);
    socket.close();
  });

  it('emits turn.cancelled (reason: stopped) + status and persists no history on pre-start turn.cancel', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=streaming'), (frame) => frames.push(frame as Record<string, unknown>));
    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
    socket.receive({ type: 'chat.send', content: 'cancel before start [MOCK_PRE_START]' });
    expect(frames.map((frame) => frame.type)).toEqual(['session.ready', 'turn.accepted']);
    const accepted = frames[1] as { task_id: string; conversation_id: string; queued: boolean };
    expect(accepted.queued).toBe(false);

    socket.receive({ type: 'turn.cancel' });
    expect(frames.slice(2)).toEqual([
      {
        type: 'turn.cancelled',
        conversation_id: accepted.conversation_id,
        turn_id: accepted.task_id,
        generation: 1,
        reason: 'stopped',
      },
      {
        type: 'status',
        dsk: 'idle',
        state: 'cancelled',
        tts: 'idle',
      },
    ]);
    vi.runAllTimers();
    expect(frames).toHaveLength(4);
    const history = mock.rest(url(`/api/conversations/${accepted.conversation_id}/messages${scope}`), 'GET').body as unknown[];
    expect(history).toEqual([]);
    socket.close();
  });

  it('never interrupts or truncates again when a cut-in send_id is resent with cut', () => {
    vi.useFakeTimers();
    const mock = createMockRuntime();
    const frames: Record<string, unknown>[] = [];
    const socket = mock.connect(url('/ws/chat?session_id=test-session&scenario=streaming'), (frame) => frames.push(frame));
    const sentences = scenarios.streaming.dialogue.sentences;
    const fullText = sentences.map((sentence) => sentence.ja).join('');

    socket.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
    socket.receive({ type: 'chat.send', content: 'first line' });
    const firstTurnId = String(frames.find((frame) => frame.type === 'turn.accepted')!.task_id);
    const cid = String(frames.find((frame) => frame.type === 'turn.accepted')!.conversation_id);
    vi.advanceTimersByTime(sentences[0].delayMs + sentences[1].delayMs);

    // Case A: Cut in with u-cut-1, then resend u-cut-1 while reply B is still running.
    socket.receive({
      type: 'chat.send', content: 'cut in once', conversation_id: cid, send_id: 'u-cut-1',
      cut: { turn_id: firstTurnId, said: 1 },
    });
    vi.advanceTimersByTime(sentences[0].delayMs);
    expect(frames.some((frame) => frame.type === 'segment.ready' && frame.turn_id === 'u-cut-1')).toBe(true);

    socket.receive({
      type: 'chat.send', content: 'cut in once', conversation_id: cid, send_id: 'u-cut-1',
      cut: { turn_id: firstTurnId, said: 1 },
    });
    expect(frames.at(-1)).toMatchObject({
      type: 'turn.accepted', task_id: 'u-cut-1', conversation_id: cid, queued: false, repeated: true,
    });

    socket.receive({
      type: 'chat.send', content: 'cut in once', conversation_id: cid, send_id: 'u-cut-1',
      cut: { turn_id: 'u-cut-1', said: 1 },
    });
    expect(frames.at(-1)).toMatchObject({
      type: 'turn.accepted', task_id: 'u-cut-1', conversation_id: cid, queued: false, repeated: true,
    });

    vi.runAllTimers();
    const replyBEnds = frames.filter((frame) => frame.turn_id === 'u-cut-1'
      && ['turn.completed', 'turn.history_saved', 'turn.cancelled'].includes(String(frame.type)));
    expect(replyBEnds.map((frame) => frame.type)).toEqual(['turn.completed']);

    const historyAfterA = mock.rest(url(`/api/conversations/${cid}/messages${scope}`), 'GET').body as Array<{
      role: string; content: string; ending?: { reason: string };
    }>;
    expect(historyAfterA.map((row) => [row.role, row.content, row.ending?.reason ?? null])).toEqual([
      ['user', 'first line', null],
      ['assistant', sentences[0].ja, 'cut_in'],
      ['user', 'cut in once', null],
      ['assistant', fullText, null],
    ]);

    // Case B: Resending u-cut-1 with cut targeting the already stored reply B must not truncate it.
    socket.receive({
      type: 'chat.send', content: 'cut in once', conversation_id: cid, send_id: 'u-cut-1',
      cut: { turn_id: 'u-cut-1', said: 1 },
    });
    expect(frames.at(-1)).toMatchObject({
      type: 'turn.accepted', task_id: 'u-cut-1', conversation_id: cid, queued: false, repeated: true,
    });
    vi.runAllTimers();
    const historyAfterB = mock.rest(url(`/api/conversations/${cid}/messages${scope}`), 'GET').body as Array<{
      role: string; content: string; ending?: { reason: string };
    }>;
    expect(historyAfterB.map((row) => [row.role, row.content, row.ending?.reason ?? null])).toEqual([
      ['user', 'first line', null],
      ['assistant', sentences[0].ja, 'cut_in'],
      ['user', 'cut in once', null],
      ['assistant', fullText, null],
    ]);
    socket.close();

    // Case C: Disconnect mid-cut-in, reconnect, and resend the cut-in send_id with cut.
    const frames1: Record<string, unknown>[] = [];
    const sock1 = mock.connect(url('/ws/chat?session_id=reconnect-cut&scenario=streaming'), (frame) => frames1.push(frame));
    sock1.receive({ type: 'auth', worldline: 'steins_gate', conversation_mode: 'draft' });
    sock1.receive({ type: 'chat.send', content: 'before drop' });
    const turnA = String(frames1.find((frame) => frame.type === 'turn.accepted')!.task_id);
    const cid2 = String(frames1.find((frame) => frame.type === 'turn.accepted')!.conversation_id);
    vi.advanceTimersByTime(sentences[0].delayMs + sentences[1].delayMs);
    sock1.receive({
      type: 'chat.send', content: 'cut before drop', conversation_id: cid2, send_id: 'u-cut-drop',
      cut: { turn_id: turnA, said: 1 },
    });
    vi.advanceTimersByTime(sentences[0].delayMs);
    sock1.close();

    const frames2: Record<string, unknown>[] = [];
    const sock2 = mock.connect(url('/ws/chat?session_id=reconnect-cut&scenario=streaming'), (frame) => frames2.push(frame));
    sock2.receive({ type: 'auth', worldline: 'steins_gate', conversation_id: cid2 });
    sock2.receive({
      type: 'chat.send', content: 'cut before drop', conversation_id: cid2, send_id: 'u-cut-drop',
      cut: { turn_id: turnA, said: 0 },
    });
    expect(frames2.at(-1)).toMatchObject({
      type: 'turn.accepted', task_id: 'u-cut-drop', conversation_id: cid2, queued: false, repeated: true,
    });
    const historyAfterC = mock.rest(
      url(`/api/conversations/${cid2}/messages?session_id=reconnect-cut&worldline=steins_gate`),
      'GET',
    ).body as Array<{ role: string; content: string; ending?: { reason: string } }>;
    expect(historyAfterC.map((row) => [row.role, row.content, row.ending?.reason ?? null])).toEqual([
      ['user', 'before drop', null],
      ['assistant', sentences[0].ja, 'cut_in'],
      ['user', 'cut before drop', null],
    ]);
    sock2.close();
  });
});
