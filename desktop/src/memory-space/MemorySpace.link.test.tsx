import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createMemoryStore, handleMemory } from '../dev-mock/memory';
import { buildChartModel } from './chartCoordinates';
import { hm } from './chartFormat';
import { MemorySpace, type MemoryLink } from './MemorySpace';
import type { MemoryChart } from './types';

vi.mock('../design-system/useReducedMotion', () => ({ useReducedMotion: () => true }));

function serve(preset = 'normal') {
  const store = createMemoryStore({ facts: [], topics: [], preset });
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://mock');
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : {};
    const result = handleMemory(url, method, body, store);
    if (!result) throw new Error(`unexpected fetch ${url.pathname}`);
    return new Response(JSON.stringify(result.body), { status: result.status, headers: { 'Content-Type': 'application/json' } });
  }));
}

function mount(link: MemoryLink | null, props: { chatWorldline?: 'steins_gate' | 'beta' } = {}) {
  const onClose = vi.fn();
  const view = render(<MemorySpace sessionId="s" chatWorldline={props.chatWorldline ?? 'steins_gate'} chatIdentityMode="okabe" onClose={onClose} link={link} />);
  return { ...view, onClose };
}
const plateReady = () => waitFor(() => expect(document.querySelectorAll('.p-star').length).toBeGreaterThan(0));
const refIds = () => [...document.querySelectorAll('[data-testid="plate-ref"]')].map((el) => el.getAttribute('data-ref-id'));

beforeEach(() => localStorage.clear());
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('MemorySpace opened from a chat mark', () => {
  it('without a link nothing is selected, marked or hinted', async () => {
    serve();
    mount(null);
    await plateReady();
    expect(screen.queryByTestId('plate-reticle')).toBeNull();
    expect(refIds()).toEqual([]);
    expect(screen.queryByTestId('memory-ref-hint')).toBeNull();
  });

  it('a "记下了" link selects the first record like a star click and marks the others', async () => {
    serve();
    mount({ select: ['f12', 'f01', 'e1'], mark: ['f01', 'e1'], hintAt: null });
    expect(await screen.findByTestId('reading-her')).toHaveTextContent('你养了一只叫小黑的猫。');
    expect(screen.getByTestId('plate-reticle')).toBeInTheDocument();
    expect(refIds()).toEqual(['f01', 'e1']);
    expect(screen.queryByTestId('memory-ref-hint')).toBeNull();
  });

  it('selects the first record that is on the plate when the first is gone', async () => {
    serve();
    mount({ select: ['gone', 'f12'], mark: [], hintAt: null });
    expect(await screen.findByTestId('reading-her')).toHaveTextContent('你养了一只叫小黑的猫。');
  });

  it('a "参照" link marks the found records, selects nothing, and counts only what it finds', async () => {
    serve();
    const hintAt = new Date(2026, 10, 3, 21, 40).getTime();
    mount({ select: [], mark: ['f12', 'f01', 'not-on-the-plate'], hintAt });
    await plateReady();
    await waitFor(() => expect(refIds()).toEqual(['f12', 'f01']));
    expect(screen.queryByTestId('plate-reticle')).toBeNull();
    expect(screen.queryByTestId('reading-her')).toBeNull();
    expect(screen.getByTestId('memory-ref-hint')).toHaveTextContent(`这一轮参照了 2 条 · ${hm(hintAt)}清除`);
    expect(document.querySelector('[data-testid="plate-ref"] text')).toHaveTextContent('本轮参照');
    // Each reference closes in on its record once, the way a "记下了" record's reticle does.
    expect(document.querySelectorAll('[data-testid="plate-ref"].is-linked')).toHaveLength(2);
  });

  it("the link's targets converge only until something else is chosen", async () => {
    serve();
    mount({ select: ['f12', 'f01'], mark: ['f01'], hintAt: null });
    await screen.findByTestId('reading-her');
    expect(screen.getByTestId('plate-reticle')).toHaveClass('is-linked');
    expect(screen.getByTestId('plate-ref')).toHaveClass('is-linked');
    fireEvent.click(document.querySelector('[data-id="f01"]')!);
    expect(screen.getByTestId('plate-reticle')).not.toHaveClass('is-linked');
    fireEvent.click(document.querySelector('[data-id="f12"]')!);
    expect(screen.getByTestId('plate-reticle')).not.toHaveClass('is-linked');
    expect(screen.getByTestId('plate-ref')).not.toHaveClass('is-linked');
  });

  it('once the convergence has played it is over for this visit, so a plate drawn again does not repeat it', async () => {
    serve();
    mount({ select: ['f12'], mark: [], hintAt: null });
    await screen.findByTestId('reading-her');
    const reticle = screen.getByTestId('plate-reticle');
    expect(reticle).toHaveClass('is-linked');
    fireEvent(reticle.querySelector('.r-in')!, Object.assign(new Event('webkitAnimationEnd', { bubbles: true }), { animationName: 'p-converge' }));
    expect(screen.getByTestId('plate-reticle')).not.toHaveClass('is-linked');
  });

  it('［清除］removes the reticles and the hint', async () => {
    serve();
    mount({ select: [], mark: ['f12'], hintAt: Date.now() });
    await waitFor(() => expect(refIds()).toEqual(['f12']));
    fireEvent.click(screen.getByTestId('memory-ref-clear'));
    expect(refIds()).toEqual([]);
    expect(screen.queryByTestId('memory-ref-hint')).toBeNull();
  });

  it('when none of the referenced records are on the plate the hint says so and still clears', async () => {
    serve();
    mount({ select: [], mark: ['gone-1', 'gone-2'], hintAt: Date.now() });
    await plateReady();
    expect(await screen.findByTestId('memory-ref-hint')).toHaveTextContent('这一轮参照的记忆已不在图谱里');
    expect(refIds()).toEqual([]);
    fireEvent.click(screen.getByTestId('memory-ref-clear'));
    expect(screen.queryByTestId('memory-ref-hint')).toBeNull();
  });

  it('Esc steps back record → topic → overview → out of the space', async () => {
    serve();
    const { onClose } = mount({ select: ['f12'], mark: [], hintAt: null });
    await screen.findByTestId('reading-her');
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('reading-dom')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('reading-dom')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('browsing another scope leaves the link behind', async () => {
    serve();
    mount({ select: [], mark: ['f12'], hintAt: Date.now() });
    await waitFor(() => expect(refIds()).toEqual(['f12']));
    fireEvent.click(screen.getByTestId('memory-scope'));
    fireEvent.click(screen.getByRole('option', { name: /OKABE · β/ }));
    await waitFor(() => expect(refIds()).toEqual([]));
    expect(screen.queryByTestId('memory-ref-hint')).toBeNull();
  });
});

describe('MemorySpace opened on a record that a collapsed plate draws as a tick', () => {
  const chartOf = () => handleMemory(new URL('http://mock/api/memory/chart?session_id=s&worldline=steins_gate&identity_mode=okabe'), 'GET', {},
    createMemoryStore({ facts: [], topics: [], preset: 'huge' }))!.body as MemoryChart;

  it('opens its group first, then selects it', async () => {
    serve('huge');
    const model = buildChartModel(chartOf(), { today: Date.now(), lastOpen: null });
    const target = model.stars.find((s) => !s.single && s.kind === 'fact' && s.topicId && model.byId.get(s.id)!.group === s.topicId)!;
    const group = model.groups.find((t) => t.id === target.group)!;
    expect(model.collapsed).toBe(true);
    mount({ select: [target.id], mark: [], hintAt: null });
    expect(await screen.findByTestId('reading-her')).toBeInTheDocument();
    expect(screen.getByTestId('plate-reticle')).toBeInTheDocument();
    const stars = [...document.querySelectorAll('.p-star')].map((el) => el.getAttribute('data-id'));
    expect(stars).toContain(target.id);
    for (const id of group.starIds) expect(stars).toContain(id);
    expect(document.querySelector(`.p-ribbon[data-group="${group.id}"]`)).toBeNull();
    expect(screen.getByTestId('memory-crumbs')).toHaveTextContent(new RegExp(`^总览/${group.label}/No\\.\\d{3}$`));
    expect(document.querySelector('.p-root')).toHaveClass('dim');
  });

  it('does the same for an ungrouped record, whose group is not a topic', async () => {
    serve('huge');
    const model = buildChartModel(chartOf(), { today: Date.now(), lastOpen: null });
    const target = model.stars.find((s) => !s.single && s.kind === 'loose')!;
    mount({ select: [target.id], mark: [], hintAt: null });
    expect(await screen.findByTestId('reading-her')).toBeInTheDocument();
    expect(document.querySelectorAll('.p-star.lit').length).toBe(model.groups.find((t) => t.id === '@loose')!.starIds.length);
    expect(screen.getByTestId('memory-crumbs')).toHaveTextContent(/^总览\/未归组\/No\.\d{3}$/);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('reading-dom')).toHaveTextContent('未归组');
    expect(screen.queryByTestId('open-topic-in-archive')).toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('reading-dom')).toBeNull();
    expect(document.querySelector('.p-root')).not.toHaveClass('dim');
    expect(document.querySelector('.p-ribbon[data-group="@loose"]')).not.toBeNull();
  });

  it('marks a referenced tick on the plate without opening anything', async () => {
    serve('huge');
    const model = buildChartModel(chartOf(), { today: Date.now(), lastOpen: null });
    const target = model.stars.find((s) => !s.single && s.topicId)!;
    mount({ select: [], mark: [target.id], hintAt: Date.now() });
    await waitFor(() => expect(refIds()).toEqual([target.id]));
    expect(document.querySelector(`.p-star[data-id="${target.id}"]`)).not.toBeNull();
    expect(document.querySelector('.p-root')).not.toHaveClass('dim');
  });
});
