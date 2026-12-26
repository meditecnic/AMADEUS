import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createMemoryStore, handleMemory } from '../dev-mock/memory';
import type { ConeCallbacks, ConeHandle } from './cone/coneRenderer';
import { MemorySpace, type MemoryLink, type MemorySpaceControl } from './MemorySpace';
import { forgetPlaces } from './said/place';
import type { IdentityMode, Worldline } from './types';

const h = vi.hoisted(() => ({
  reduced: true,
  probe: { webgl2: true, renderer: 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU Direct3D11 vs_5_0 ps_5_0, D3D11)' } as { webgl2: boolean; renderer: string | null },
  cones: 0,
}));
vi.mock('../design-system/useReducedMotion', () => ({ useReducedMotion: () => h.reduced }));
vi.mock('./webglProbe', () => ({ probeWebGL: () => h.probe, resetProbe: () => undefined }));
vi.mock('./cone/coneRenderer', () => ({
  createConeRenderer: (host: HTMLElement, _cb: ConeCallbacks) => {
    h.cones += 1;
    const wrap = document.createElement('div');
    wrap.className = 'c3-wrap';
    host.appendChild(wrap);
    const handle = {
      element: wrap, mode: '3d',
      setModel: vi.fn(), setWorldline: vi.fn(), setView: vi.fn(), resize: vi.fn(), setTier: vi.fn(), entrance: vi.fn(), revisit: vi.fn(),
      holdPlate: vi.fn(), setSlow: vi.fn(), kick: vi.fn(), stats: vi.fn(), frames: vi.fn(),
      project: vi.fn(() => ({ x: 120, y: 240, z: 0 })),
      toPlate: vi.fn(), fromPlate: vi.fn(), dispose: vi.fn(() => wrap.remove()),
    };
    return { ok: true, handle: handle as unknown as ConeHandle };
  },
}));

// A fictional store: three conversations of yours in SG, one of OKABE's in SG with the same words, one of yours in β.
type Said = { id: number; role: 'user' | 'assistant'; content: string; translation?: string };
type Conversation = { id: string; title: string; identity: IdentityMode; worldline: Worldline; at: string; said: Said[] };
const STORE: Conversation[] = [
  { id: 'c-tea', title: '红茶', identity: 'self', worldline: 'steins_gate', at: '2026-11-02T21:10:00+08:00', said: [
    { id: 1, role: 'user', content: '今天泡的是阿萨姆。' },
    { id: 2, role: 'assistant', content: '[EMO:neutral] ミルクは先に入れない主義よ。', translation: '我主张不先放牛奶。' },
  ] },
  { id: 'c-photo', title: '两张相纸', identity: 'self', worldline: 'steins_gate', at: '2026-11-20T17:00:00+08:00', said: [
    { id: 11, role: 'user', content: '给我挑一张洗出来。甲，只有海。乙，伸进来半只手。' },
    { id: 12, role: 'assistant', content: '[EMO:neutral] 一枚だけなら甲。乙なら、左下は切るわね。', translation: '只洗一张就选甲。换成乙的话，我会把左下角裁掉。' },
    { id: 13, role: 'user', content: '那就甲。' },
    { id: 14, role: 'assistant', content: '[EMO:smile] 賢明ね。', translation: '明智。' },
  ] },
  { id: 'c-rain', title: '十二月的雨', identity: 'self', worldline: 'steins_gate', at: '2026-12-24T22:00:00+08:00', said: [
    { id: 21, role: 'user', content: '下雨了，伞忘在研究所。' },
    { id: 22, role: 'assistant', content: '[EMO:neutral] 走って帰るつもり？', translation: '你打算跑回去？' },
  ] },
  { id: 'c-lab', title: '未来道具', identity: 'okabe', worldline: 'steins_gate', at: '2026-12-25T10:00:00+08:00', said: [
    { id: 31, role: 'user', content: '左下角那个按钮别碰。' },
  ] },
  { id: 'b-sea', title: '海边的信', identity: 'self', worldline: 'beta', at: '2026-12-20T19:00:00+08:00', said: [
    { id: 41, role: 'user', content: '海风很大。' },
    { id: 42, role: 'assistant', content: '[EMO:neutral] 帽子、飛ばされないでね。', translation: '帽子别被吹跑了。' },
  ] },
];

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const holds = (c: Conversation, term: string) => c.title.includes(term)
  || c.said.some((s) => s.content.replace(/\[EMO:[^\]]*\]/g, '').includes(term) || (s.translation ?? '').includes(term));

let calls: string[] = [];
let gone = new Set<string>();
let hold: ((url: URL) => Promise<void> | null) | null = null;

function serve() {
  const memory = createMemoryStore({ facts: [], topics: [], preset: 'normal' });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://mock');
    const method = init?.method ?? 'GET';
    calls.push(`${method} ${url.pathname}${url.search}`);
    const held = hold?.(url);
    if (held) await held;
    const worldline = url.searchParams.get('worldline');
    if (url.pathname === '/api/conversations' && method === 'GET') {
      const term = url.searchParams.get('query');
      // As the store does: every identity of the session, newest first, title or words holding the term.
      return json(STORE.filter((c) => c.worldline === worldline && (!term || holds(c, term)))
        .sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
        .map((c) => ({ id: c.id, title: c.title, identity_mode: c.identity, created_at: c.at, last_active_at: c.at, is_pinned: false })));
    }
    const messages = url.pathname.match(/^\/api\/conversations\/([^/]+)\/messages$/);
    if (messages && method === 'GET') {
      const c = STORE.find((row) => row.id === decodeURIComponent(messages[1]) && row.worldline === worldline);
      if (!c || gone.has(c.id)) return json({ detail: { code: 'conversation_not_found' } }, 404);
      return json(c.said.map((s, i) => ({
        id: s.id, conversation_id: c.id, role: s.role, content: s.content, translation: s.translation ?? null,
        created_at: new Date(Date.parse(c.at) + i * 40_000).toISOString(), turn_id: `${c.id}-t${Math.ceil((i + 1) / 2)}`, attachments: [],
      })));
    }
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    const answer = handleMemory(url, method, body, memory);
    if (answer) return json(answer.body, answer.status);
    throw new Error(`unexpected fetch ${method} ${url.pathname}`);
  }));
}

function mount(props: { worldline?: Worldline; identity?: IdentityMode; link?: MemoryLink | null } = {}) {
  const onClose = vi.fn();
  const controlRef = createRef<MemorySpaceControl | null>();
  const view = render(
    <MemorySpace sessionId="s1" chatWorldline={props.worldline ?? 'steins_gate'} chatIdentityMode={props.identity ?? 'self'}
      onClose={onClose} controlRef={controlRef} link={props.link ?? null} />,
  );
  return { ...view, onClose, controlRef };
}

const page = () => screen.getByTestId('memory-leaf');
const pageOn = (talkId: string) => waitFor(() => expect(page()).toHaveAttribute('data-talk', talkId));
const linesOnPage = () => [...page().querySelectorAll('.m-lines > li')].map((li) => li.getAttribute('data-line'));
const litLine = () => page().querySelector('[data-lit]');
const frame = () => act(() => new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve())));
const find = async (term: string) => {
  fireEvent.change(screen.getByTestId('memory-find'), { target: { value: term } });
  await waitFor(() => expect(within(screen.getByTestId('memory-results')).queryByText(/还在读|正在翻/)).toBeNull());
};

beforeEach(() => {
  localStorage.clear();
  forgetPlaces();
  calls = [];
  gone = new Set();
  hold = null;
  h.reduced = true;
  h.cones = 0;
  serve();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('the memory page', () => {
  it('opens on the newest thing said in this scope, in her words and yours, and only this identity\'s days', async () => {
    mount();
    await pageOn('c-rain');
    await waitFor(() => expect(linesOnPage()).toEqual(['21', '22']));
    expect(page()).toHaveTextContent('下雨了，伞忘在研究所。');
    expect(page()).toHaveTextContent('你打算跑回去？');
    expect(page()).toHaveTextContent('走って帰るつもり？');
    expect(page()).not.toHaveTextContent('EMO');
    const days = screen.getByRole('navigation', { name: '说过话的日子' });
    expect(within(days).getAllByRole('button', { name: /红茶|两张相纸|十二月的雨/ })).toHaveLength(3);
    expect(days).not.toHaveTextContent('未来道具');
    expect(screen.getByTestId('memory-scope')).toHaveTextContent('自己 · SG');
    expect(screen.getByTestId('memory-tab-words')).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(screen.getByTestId('memory-space'));
  });

  it('finds a line by a few remembered words and lands on that very line, marked, in its own conversation', async () => {
    mount();
    await pageOn('c-rain');
    await find('左下角');
    const results = screen.getByTestId('memory-results');
    expect(results).toHaveTextContent('1 句');
    expect(results).toHaveTextContent('字幕');
    expect(results).toHaveTextContent('「两张相纸」');
    // OKABE said the same words in SG; this is your memory, so that line is not among them.
    expect(results).not.toHaveTextContent('按钮');
    fireEvent.keyDown(screen.getByTestId('memory-find'), { key: 'Enter' });
    await pageOn('c-photo');
    await waitFor(() => expect(litLine()).toHaveAttribute('data-line', '12'));
    expect(litLine()!.querySelector('mark')).toHaveTextContent('左下角');
  });

  it('finds a conversation by words of its title and opens it at its beginning', async () => {
    mount();
    await pageOn('c-rain');
    await find('相纸');
    const results = screen.getByTestId('memory-results');
    expect(results).toHaveTextContent('1 段标题');
    expect(results).not.toHaveTextContent('没有找到');
    fireEvent.keyDown(screen.getByTestId('memory-find'), { key: 'Enter' });
    await pageOn('c-photo');
    await waitFor(() => expect(linesOnPage()).toEqual(['11', '12', '13', '14']));
    expect(litLine()).toBeNull();
  });

  it('says plainly when nothing holds the words, without inventing a near match', async () => {
    mount();
    await pageOn('c-rain');
    await find('不存在的话');
    expect(screen.getByTestId('memory-results')).toHaveTextContent('没有找到这几个字');
    expect(within(screen.getByTestId('memory-results')).queryAllByRole('button', { name: /「/ })).toHaveLength(0);
  });

  it('opens a line where it was said, read-only, and comes back to the same page, the same words found and focus on that line', async () => {
    const { onClose } = mount();
    await pageOn('c-rain');
    await find('左下角');
    fireEvent.keyDown(screen.getByTestId('memory-find'), { key: 'Enter' });
    await waitFor(() => expect(litLine()).toHaveAttribute('data-line', '12'));
    const opener = within(litLine() as HTMLElement).getByRole('button', { name: /看原处/ });
    fireEvent.click(opener);
    const source = await screen.findByTestId('memory-source');
    expect(source).toHaveAttribute('data-talk', 'c-photo');
    await waitFor(() => expect(source.querySelectorAll('.m-lines > li')).toHaveLength(4));
    expect(source.querySelector('[data-lit]')).toHaveAttribute('data-line', '12');
    expect(source).toHaveTextContent('只读');
    expect(within(source).queryByRole('textbox')).toBeNull();
    expect(within(source).queryAllByRole('button').map((b) => b.textContent)).toEqual([expect.stringContaining('回到记忆')]);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('memory-source-back')));

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('memory-source')).toBeNull();
    await frame();
    expect(onClose).not.toHaveBeenCalled();
    expect(page()).toHaveAttribute('data-talk', 'c-photo');
    expect(litLine()).toHaveAttribute('data-line', '12');
    expect(screen.getByTestId('memory-find')).toHaveValue('左下角');
    expect(document.activeElement).toBe(within(litLine() as HTMLElement).getByRole('button', { name: /看原处/ }));
  });

  it('Esc steps back one layer at a time — the source, the far view — and only then leaves for the conversation', async () => {
    const { onClose } = mount();
    await pageOn('c-rain');
    await waitFor(() => expect(linesOnPage()).toHaveLength(2));
    fireEvent.click(within(page()).getAllByRole('button', { name: /看原处/ })[0]);
    await screen.findByTestId('memory-source');
    fireEvent.click(screen.getByTestId('memory-far'));
    expect(screen.getByTestId('memory-far')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('memory-source')).toBeNull();
    expect(screen.getByTestId('memory-far')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('memory-far')).toHaveAttribute('aria-pressed', 'false');
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('turns to the conversation before or after with the arrows, and not while words are being typed', async () => {
    mount();
    await pageOn('c-rain');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await pageOn('c-photo');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await pageOn('c-tea');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    expect(page()).toHaveAttribute('data-talk', 'c-tea');
    fireEvent.click(within(page()).getByRole('button', { name: /更晚的一段/ }));
    await pageOn('c-photo');
    fireEvent.keyDown(screen.getByTestId('memory-find'), { key: 'ArrowRight' });
    expect(page()).toHaveAttribute('data-talk', 'c-photo');
  });

  it('turning the page by its own control keeps the keys on the page, ready to turn again', async () => {
    mount();
    await pageOn('c-rain');
    const earlier = within(page()).getByRole('button', { name: /更早的一段/ });
    earlier.focus();
    fireEvent.click(earlier);
    await pageOn('c-photo');
    expect(document.activeElement).toBe(within(page()).getByRole('button', { name: /更早的一段/ }));
    fireEvent.click(document.activeElement!);
    await pageOn('c-tea');
    // The earliest page has nothing earlier: the keys rest on the way back.
    expect(document.activeElement).toBe(within(page()).getByRole('button', { name: /更晚的一段/ }));
  });

  it('"/" puts the cursor in the find field at once, so the next key typed is not lost', async () => {
    mount();
    await pageOn('c-rain');
    fireEvent.keyDown(window, { key: '/' });
    expect(document.activeElement).toBe(screen.getByTestId('memory-find'));
  });

  it('"/" in the archive goes to the archive\'s own search, and from the voices back to the words', async () => {
    mount();
    await pageOn('c-rain');
    fireEvent.click(screen.getByTestId('memory-tab-archive'));
    const query = await screen.findByTestId('archive-query');
    fireEvent.keyDown(window, { key: '/' });
    expect(document.activeElement).toBe(query);
    fireEvent.click(screen.getByTestId('memory-tab-voices'));
    fireEvent.keyDown(document.body, { key: '/' });
    await frame();
    expect(screen.getByTestId('memory-tab-words')).toHaveAttribute('aria-selected', 'true');
    expect(document.activeElement).toBe(screen.getByTestId('memory-find'));
  });

  it('switching to another scope shows only that scope, even when the old one answers late', async () => {
    let release: () => void = () => undefined;
    hold = (url) => (url.pathname.endsWith('/c-rain/messages') ? new Promise<void>((resolve) => { release = resolve; }) : null);
    mount();
    await pageOn('c-rain');
    fireEvent.click(screen.getByTestId('memory-scope'));
    fireEvent.click(within(screen.getByTestId('memory-scope-menu')).getByRole('option', { name: '自己 · β' }));
    await pageOn('b-sea');
    release();
    await waitFor(() => expect(linesOnPage()).toEqual(['41', '42']));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getByTestId('memory-space')).not.toHaveTextContent('伞忘在研究所');
    expect(screen.getByTestId('memory-space')).not.toHaveTextContent('十二月的雨');
    expect(screen.getByTestId('memory-space')).toHaveAttribute('data-worldline', 'beta');
    expect(calls.filter((call) => call.includes('worldline=beta')).every((call) => !call.includes('c-rain'))).toBe(true);
  });

  it('a conversation deleted elsewhere reads as gone, with nothing to retry', async () => {
    gone = new Set(['c-rain']);
    mount();
    await pageOn('c-rain');
    expect(await within(page()).findByRole('alert')).toHaveTextContent('这段对话已经删除，原话不在了。');
    expect(within(page()).queryByRole('button', { name: '重试' })).toBeNull();
  });

  it('comes back to the page it left when opened again in the same run', async () => {
    const first = mount();
    await pageOn('c-rain');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await pageOn('c-photo');
    first.unmount();
    mount();
    await pageOn('c-photo');
    expect(localStorage.length).toBe(0);
  });

  it('a chat mark opens the archive on the records it names', async () => {
    mount({ link: { select: ['f12', 'f01'], mark: ['f01'], hintAt: null } });
    expect(screen.getByTestId('memory-tab-archive')).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByTestId('archive-within')).toHaveTextContent('只看：这句话记下的 · 2 条');
    expect(screen.getByTestId('memory-pane-words')).toHaveAttribute('inert');
  });

  it('leaves through the same guard from the header key as from Esc', async () => {
    const { onClose, controlRef } = mount();
    await pageOn('c-rain');
    act(() => controlRef.current?.requestClose());
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('the shape of time', () => {
  it('draws the conversations in the light cone when the machine can, and on the plate with the reason when it cannot', async () => {
    h.reduced = false;
    mount();
    await pageOn('c-rain');
    await waitFor(() => expect(screen.getByTestId('memory-shape')).toHaveAttribute('data-surface-kind', '3d'));
    expect(h.cones).toBe(1);
    expect(screen.queryByTestId('memory-fallback')).toBeNull();
    cleanup();

    h.probe = { webgl2: true, renderer: 'ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)' };
    mount();
    await pageOn('c-rain');
    expect(screen.getByTestId('memory-shape')).toHaveAttribute('data-surface-kind', 'plate');
    expect(screen.getByTestId('memory-fallback')).toHaveTextContent('这台电脑现在没有显卡加速，先用图版。');
    fireEvent.click(within(screen.getByTestId('memory-fallback')).getByRole('button', { name: '仍然用立体' }));
    expect(screen.getByTestId('memory-shape')).toHaveAttribute('data-surface-kind', '3d');
  });

  it('picking a point on the plate turns to that conversation', async () => {
    mount();
    await pageOn('c-rain');
    await waitFor(() => expect(document.querySelector('[data-id="talk:c-tea"]')).not.toBeNull());
    fireEvent.click(document.querySelector('[data-id="talk:c-tea"]')!);
    await pageOn('c-tea');
  });
});
