import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createRef, type RefObject } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { KeptVoice } from '../workstation/keptVoices';
import { forgetPlaces, MemorySpace, type MemoryLink, type MemorySpaceControl, type MemorySpaceProps } from './MemorySpace';
import { slot } from './slots';
import { DIARY, serve, TALKS } from './testShelf';

vi.mock('../design-system/useReducedMotion', () => ({ useReducedMotion: () => true }));

function mount(props: Partial<MemorySpaceProps> = {}) {
  const onClose = vi.fn();
  const view = render(<MemorySpace sessionId="s" chatWorldline="steins_gate" chatIdentityMode="okabe" onClose={onClose} {...props} />);
  return { ...view, onClose };
}
const page = () => screen.getByRole('main');
/** One of these lines is on the page. */
const onPage = (...words: string[]) => waitFor(() => expect(words.some((text) => within(page()).queryByText(text))).toBe(true));
const reading = () => page().querySelector('[aria-current]');
const day = () => screen.getByTestId('memory-date').textContent;
/** The day a talk was begun, by the clock of the computer reading it. */
const on = (id: string) => { const at = new Date(TALKS.find((talk) => talk.id === id)!.at); return [at.getMonth() + 1, at.getDate()].map((n) => String(n).padStart(2, '0')).join('/'); };
const key = (name: string, init = {}) => fireEvent.keyDown(document.activeElement ?? window, { key: name, bubbles: true, ...init });
const look = (words: string) => fireEvent.change(screen.getByTestId('memory-query'), { target: { value: words } });
const found = () => within(page()).getByRole('listbox');

beforeEach(() => { localStorage.clear(); sessionStorage.clear(); forgetPlaces(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('opening the memory space', () => {
  it('opens on the last talk before the one just left, with both languages and its day', async () => {
    serve();
    const { onClose } = mount();
    await onPage('从假设开始确认吧。');
    expect(reading()).toHaveTextContent('从假设开始确认吧。');
    expect(within(page()).getByText('仮説から確認しましょう。')).toHaveAttribute('lang', 'ja');
    expect(within(page()).getByText('小黑最近掉毛掉得厉害。')).toBeInTheDocument();
    expect(day()).toContain(on('cat'));
    expect(screen.getByTestId('memory-back')).toHaveAccessibleName('回到对话');
    key('Escape');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('opens on her diary when there is a recent one, with the words it was written over', async () => {
    serve({ diary: { talk: 'latte', at: '2026-10-20T09:10:00+08:00', first: 0, last: 1 } });
    mount();
    await onPage(DIARY.ja);
    expect(reading()).toHaveTextContent(DIARY.zh);
    expect(within(page()).getByText('我最近不喝美式了，改喝拿铁。')).toBeInTheDocument();
  });

  it('puts a diary that only names its talk after the talk, not beside a line of it', async () => {
    serve({ diary: { talk: 'latte', at: '2026-10-20T09:10:00+08:00' } });
    mount();
    await onPage(DIARY.ja);
    expect([...page().querySelectorAll('[data-who]')].map((row) => row.getAttribute('data-who'))).toEqual(['you', 'her', 'diary']);
  });

  it('comes back to where it was left, and keeps none of it in the browser', async () => {
    serve();
    const first = mount();
    await onPage('从假设开始确认吧。');
    key('ArrowLeft');
    await onPage('我最近不喝美式了，改喝拿铁。');
    first.unmount();
    mount();
    await onPage('我最近不喝美式了，改喝拿铁。');
    expect(localStorage).toHaveLength(0);
    expect(sessionStorage).toHaveLength(0);
  });

  it('a talk whose lines have no time is on the day it was begun, and names no hour', async () => {
    serve({ talks: TALKS.map((talk) => (talk.id === 'cat' ? { ...talk, undated: true } : talk)) });
    mount();
    await onPage('从假设开始确认吧。');
    expect(day()).toContain(on('cat'));
    expect(within(page()).queryByText(/^\d{2}:\d{2}$/)).toBeNull();
    expect(screen.queryByText(/1970|1969/)).toBeNull();
    key('ArrowLeft');
    await onPage('我最近不喝美式了，改喝拿铁。');
    expect(within(page()).getAllByText(/^\d{2}:\d{2}$/)).toHaveLength(2);
  });

  it('a line belongs to the day it was said on by this computer, also when the talk went past midnight', async () => {
    serve({ talks: [{ id: 'late', at: new Date(2026, 9, 5, 23, 59, 50).toISOString(), said: [{ you: '还没睡。' }, { her: '記録は順調よ。', zh: '记录很顺利。' }] }], records: false });
    mount();
    await onPage('记录很顺利。');
    expect(day()).toContain('10/06');
    fireEvent.click(within(page()).getByText('还没睡。'));
    await waitFor(() => expect(day()).toContain('10/05'));
    expect(within(page()).getByText('记录很顺利。')).toBeInTheDocument();
  });

  it('a library with one line, never answered, still has a page', async () => {
    serve({ talks: [{ id: 'only', at: '2026-10-05T21:00:00+08:00', said: [{ you: '今天的实验进展如何？' }] }], records: false });
    mount();
    await onPage('今天的实验进展如何？');
    expect(screen.queryByTestId('memory-older')).toBeNull();
    expect(screen.queryByTestId('memory-newer')).toBeNull();
  });

  it('with no talk left it shows what was noted down, as a note', async () => {
    serve({ talks: [] });
    mount();
    await waitFor(() => expect(within(page()).getByRole('button', { name: '在档案中打开 ↗' })).toBeInTheDocument());
    expect(within(page()).queryByText('KURISU')).toBeNull();
  });

  it('says plainly that there is nothing yet, and can be left', async () => {
    serve({ talks: [], records: false });
    const { onClose } = mount();
    expect(await screen.findByTestId('memory-empty')).toHaveTextContent('还没有长期记忆，聊过之后会记在这里。');
    key('Escape');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('a talk opened and never used is not a page', async () => {
    serve({ talks: [{ id: 'new', title: '新的', at: '2026-10-05T21:00:00+08:00', said: [] }], records: false });
    mount();
    expect(await screen.findByTestId('memory-empty')).toBeInTheDocument();
  });

  it.each([[503, '记忆存储暂时不可用'], [500, '无法读取记忆。']])('a list that cannot be read (%i) says so and can be asked again', async (status, words) => {
    let broken = true;
    serve({ override: (url) => (broken && url.pathname === '/api/conversations' ? new Response('{}', { status }) : null) });
    mount();
    expect(await screen.findByRole('alert')).toHaveTextContent(words);
    broken = false;
    fireEvent.click(screen.getByTestId('memory-retry'));
    await onPage('从假设开始确认吧。');
  });
});

describe('turning pages', () => {
  it('arrows and the two edges go to the days on either side', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    key('ArrowLeft');
    await onPage('先把观测到的事情逐一记下来吧。');
    expect(day()).toContain(on('latte'));
    fireEvent.click(screen.getByTestId('memory-older'));
    await onPage('记录很顺利。');
    expect(day()).toContain(on('lab'));
    key('ArrowRight');
    await onPage('先把观测到的事情逐一记下来吧。');
  });

  it('a long silence starts another page of the same talk', async () => {
    serve({ talks: [{ ...TALKS[1], gapHours: 30 }], records: false });
    mount();
    await onPage('记录很顺利。');
    expect(within(page()).queryByText('今天的实验进展如何？')).toBeNull();
    key('ArrowLeft');
    await onPage('今天的实验进展如何？');
    expect(within(page()).queryByText('记录很顺利。')).toBeNull();
  });

  it('pointing at a day only looks; Enter turns to it', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    const rail = screen.getByRole('slider');
    fireEvent.keyDown(rail, { key: 'ArrowDown' });
    await waitFor(() => expect(rail).toHaveAttribute('aria-valuetext', expect.stringContaining(`2026/${on('latte')}`)));
    expect(day()).toContain(on('cat'));
    fireEvent.keyDown(rail, { key: 'Escape' });
    expect(rail).toHaveAttribute('aria-valuetext', expect.stringContaining(`2026/${on('cat')}`));
    fireEvent.keyDown(rail, { key: 'End' });
    fireEvent.keyDown(rail, { key: 'Enter' });
    await onPage('连接很稳定。');
    expect(day()).toContain(on('coffee'));
  });

  it('up and down move along the lines and on past the edge of the page', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    key('ArrowDown');
    expect(reading()).toHaveFocus();
    fireEvent.keyDown(reading()!, { key: 'ArrowUp' });
    expect(reading()).toHaveTextContent('小黑最近掉毛掉得厉害。');
    fireEvent.keyDown(reading()!, { key: 'ArrowUp' });
    await onPage('先把观测到的事情逐一记下来吧。');
    expect(reading()).toHaveTextContent('先把观测到的事情逐一记下来吧。');
  });

  it('a kept line stays while other days go by, and leads back to its own', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    fireEvent.click(reading()!.querySelector('button[aria-pressed]')!);
    expect(screen.queryByTestId('memory-held')).toBeNull();
    key('ArrowLeft');
    await onPage('先把观测到的事情逐一记下来吧。');
    const kept = screen.getByTestId('memory-held');
    expect(kept).toHaveTextContent('从假设开始确认吧。');
    expect(kept).toHaveTextContent(on('cat'));
    fireEvent.click(within(kept).getByText('从假设开始确认吧。'));
    await waitFor(() => expect(day()).toContain(on('cat')));
    expect(screen.queryByTestId('memory-held')).toBeNull();
    key('Escape');
    await waitFor(() => expect(day()).toContain(on('latte')));
  });

  it('a page that cannot be read leaves the way open to the others', async () => {
    let broken = true;
    serve({ override: (url) => (broken && url.pathname.includes('/latte/') ? new Response('{}', { status: 500 }) : null) });
    mount();
    await onPage('从假设开始确认吧。');
    key('ArrowLeft');
    const alert = await within(page()).findByRole('alert');
    broken = false;
    fireEvent.click(within(alert).getByRole('button', { name: '重试' }));
    await onPage('先把观测到的事情逐一记下来吧。');
  });

  it('goes to the talk itself with the line, when the workstation can take it there', async () => {
    const shelf = serve();
    const onGoTo = vi.fn();
    const { onClose } = mount({ onGoTo });
    await onPage('从假设开始确认吧。');
    fireEvent.click(screen.getByRole('button', { name: slot('goThere') }));
    expect(onGoTo).toHaveBeenCalledWith('cat', shelf.lineId('cat', 1));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('looking for a line', () => {
  it('finds a translated line once, opens it, and backs out through the results to where it began', async () => {
    serve();
    const { onClose } = mount();
    await onPage('从假设开始确认吧。');
    await waitFor(() => expect(screen.getByTestId('memory-query')).toHaveFocus());
    look('顺利');
    await waitFor(() => expect(within(found()).getAllByRole('option')).toHaveLength(1));
    expect(within(found()).getByRole('option')).toHaveTextContent('記録は順調よ。');
    key('Enter');
    await onPage('今天的实验进展如何？');
    expect(reading()).toHaveTextContent('记录很顺利。');
    expect(reading()!.querySelector('mark')).toHaveTextContent('顺利');
    key('Escape');
    await waitFor(() => expect(within(found()).getByRole('option')).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByTestId('memory-query')).toHaveValue('顺利');
    key('Escape');
    await onPage('从假设开始确认吧。');
    expect(screen.getByTestId('memory-query')).toHaveValue('');
    expect(onClose).not.toHaveBeenCalled();
    key('Escape');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('finds her Japanese, your words, the diary and what was noted down', async () => {
    serve({ diary: { talk: 'lab', at: '2026-10-05T21:40:00+08:00', first: 0, last: 1 } });
    mount();
    await onPage('从假设开始确认吧。');
    look('順調');
    await waitFor(() => expect(within(found()).getAllByRole('option')).toHaveLength(2));
    look('美式');
    await waitFor(() => expect(within(found()).getAllByRole('option').map((row) => row.textContent)).toEqual([
      expect.stringContaining('我最近不喝美式了，改喝拿铁。'), expect.stringContaining('早上一杯美式是固定的。'),
    ]));
    look('左撇子');
    await waitFor(() => expect(within(found()).getByRole('option')).toHaveTextContent('你是左撇子。'));
    look('没有这几个字');
    await waitFor(() => expect(within(page()).getByText('没有符合条件的记忆')).toBeInTheDocument());
  });

  it('waits for the input method to settle on a word', async () => {
    const { calls } = serve();
    mount();
    await onPage('从假设开始确认吧。');
    const field = screen.getByTestId('memory-query');
    fireEvent.compositionStart(field);
    look('shunli');
    key('Enter', { isComposing: true, keyCode: 229 });
    await new Promise((done) => { setTimeout(done, 200); });
    expect(calls.some((call) => call.includes('query=shunli'))).toBe(false);
    fireEvent.change(field, { target: { value: '顺利' } });
    fireEvent.compositionEnd(field);
    await waitFor(() => expect(within(found()).getByRole('option')).toBeInTheDocument());
  });

  it('an answer to older words never takes the place of a newer one', async () => {
    let late: (() => void) | null = null;
    serve({
      override: (url) => (url.searchParams.get('query') === '美式' && url.pathname === '/api/conversations'
        ? new Promise((done) => { late = () => done(new Response(JSON.stringify([]), { status: 200 })); }) : null),
    });
    mount();
    await onPage('从假设开始确认吧。');
    look('美式');
    await waitFor(() => expect(late).not.toBeNull());
    look('顺利');
    await waitFor(() => expect(within(found()).getByRole('option')).toHaveTextContent('记录很顺利。'));
    await act(async () => { late!(); await Promise.resolve(); });
    expect(within(found()).getByRole('option')).toHaveTextContent('记录很顺利。');
  });

  it('a talk that cannot be opened does not hide what the others hold', async () => {
    serve({ override: (url) => (url.pathname.includes('/coffee/') ? new Response('{}', { status: 500 }) : null) });
    mount();
    await onPage('从假设开始确认吧。');
    look('美式');
    await waitFor(() => expect(within(found()).getByRole('option')).toHaveTextContent('改喝拿铁'));
    expect(within(page()).getByRole('button', { name: '重试' })).toBeInTheDocument();
  });
});

describe('where things came from', () => {
  it('a line that was changed later leads to the one that changed it, and back', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    look('固定的');
    await waitFor(() => expect(within(found()).getByRole('option')).toBeInTheDocument());
    key('Enter');
    const later = await within(page()).findByRole('button', { name: new RegExp(on('latte')) });
    fireEvent.click(later);
    await waitFor(() => expect(reading()).toHaveTextContent('我最近不喝美式了，改喝拿铁。'));
    expect(await within(page()).findByRole('button', { name: new RegExp(on('coffee')) })).toBeInTheDocument();
    key('Escape');
    await waitFor(() => expect(reading()).toHaveTextContent('早上一杯美式是固定的。'));
  });

  const link = (select: string[], mark: string[] = []): MemoryLink => ({ select, mark, hintAt: null });

  it('a chat mark opens on the line its record was taken from', async () => {
    serve();
    mount({ link: link(['f07']) });
    await onPage('我最近不喝美式了，改喝拿铁。');
    expect(reading()).toHaveTextContent('我最近不喝美式了，改喝拿铁。');
  });

  it('reaches a talk the list no longer holds by searching', async () => {
    serve({ talks: TALKS.map((talk) => (talk.id === 'coffee' ? { ...talk, beyondList: true } : talk)) });
    mount();
    await onPage('从假设开始确认吧。');
    look('固定的');
    await waitFor(() => expect(within(found()).getByRole('option')).toBeInTheDocument());
    key('Enter');
    await waitFor(() => expect(reading()).toHaveTextContent('早上一杯美式是固定的。'));
    expect(day()).toContain(on('coffee'));
  });

  it('follows a chain into a talk the list no longer holds', async () => {
    serve({ talks: TALKS.map((talk) => (talk.id === 'coffee' ? { ...talk, beyondList: true } : talk)) });
    mount({ link: link(['f07']) });
    fireEvent.click(await within(page()).findByRole('button', { name: new RegExp(on('coffee')) }));
    await waitFor(() => expect(reading()).toHaveTextContent('早上一杯美式是固定的。'));
  });

  it('a mark whose talk is gone shows the record itself, never its neighbour', async () => {
    const shelf = serve();
    shelf.forget('latte');
    mount({ link: link(['f07']) });
    await waitFor(() => expect(within(page()).getByText('你最近改喝拿铁了。')).toBeInTheDocument());
    expect(within(page()).queryByText('KURISU')).toBeNull();
  });

  it('a mark whose record is gone opens on something recent', async () => {
    serve();
    mount({ link: link(['deleted-since']) });
    await onPage('从假设开始确认吧。');
  });

  it('a mark over several records lays them out to choose from', async () => {
    serve();
    mount({ link: link([], ['f07', 'f14']) });
    await waitFor(() => expect(within(found()).getAllByRole('option')).toHaveLength(2));
    fireEvent.click(within(found()).getByText('小黑最近在换毛。'));
    await onPage('小黑最近掉毛掉得厉害。');
  });

  it('plays a voice that was kept, in place, and offers none where there is not one', async () => {
    const shelf = serve();
    const voice: KeptVoice = {
      id: 'v1', conversation_id: 'cat', conversation_title: '小黑', message_id: shelf.lineId('cat', 1), worldline: 'steins_gate', identity_mode: 'okabe',
      ja: '仮説から確認しましょう。', zh: '从假设开始确认吧。', spoken_at: '2026-10-25T14:12:20Z', saved_at: '2026-10-25T14:12:30Z', source: 'original',
    };
    serve({ voices: [voice] });
    const player = { keptId: null, heard: false, play: vi.fn(), stop: vi.fn() };
    mount({ voice: player });
    fireEvent.click(await within(page()).findByRole('button', { name: '听「仮説から確認しましょう。」' }));
    expect(player.play).toHaveBeenCalledWith(voice, expect.any(Function));
    act(() => { (player.play.mock.calls[0][1] as (text: string) => void)('存下的语音没读出来。'); });
    expect(within(page()).getByRole('alert')).toHaveTextContent('存下的语音没读出来。');
    key('ArrowLeft');
    await onPage('先把观测到的事情逐一记下来吧。');
    expect(within(page()).queryByRole('button', { name: /^听/ })).toBeNull();
  });

  it('the voices keep the days beside them; one that is deleted there is gone from its page too', async () => {
    const shelf = serve();
    const voice: KeptVoice = {
      id: 'v1', conversation_id: 'cat', conversation_title: '小黑', message_id: shelf.lineId('cat', 1), worldline: 'steins_gate', identity_mode: 'okabe',
      ja: '仮説から確認しましょう。', zh: '从假设开始确认吧。', spoken_at: '2026-10-25T14:12:20Z', saved_at: '2026-10-25T14:12:30Z', source: 'original',
    };
    serve({ voices: [voice], override: (_url, method) => (method === 'DELETE' ? new Response('{"ok":true}', { headers: { 'Content-Type': 'application/json' } }) : null) });
    mount();
    await within(page()).findByRole('button', { name: /^听/ });
    fireEvent.click(screen.getByTestId('memory-tab-voices'));
    const row = (await screen.findByRole('list', { name: '存下的语音' })).querySelector('li')!;
    expect(screen.getByRole('slider')).toBeInTheDocument();
    fireEvent.click(within(row).getByRole('button', { name: '删掉这句语音' }));
    fireEvent.click(within(row).getByRole('button', { name: '删掉' }));
    await waitFor(() => expect(screen.queryByRole('list', { name: '存下的语音' })).toBeNull());
    key('Escape');
    await onPage('从假设开始确认吧。');
    expect(within(page()).queryByRole('button', { name: /^听/ })).toBeNull();
  });
});

describe('other scopes and other distances', () => {
  const pick = (name: RegExp) => { fireEvent.click(screen.getByTestId('memory-scope')); fireEvent.click(screen.getByRole('option', { name })); };

  it('another scope takes the old words off the sheet at once, and a late answer does not bring them back', async () => {
    let late: (() => void) | null = null;
    serve({
      talks: [...TALKS, { id: 'other', at: '2026-10-01T20:00:00+08:00', world: 'beta', said: [{ you: '我换了条路，多绕了一座桥。' }] }],
      override: (url) => (url.pathname.includes('/latte/') ? new Promise((done) => {
        late = () => done(new Response(JSON.stringify([{ id: 1, role: 'user', content: '我最近不喝美式了，改喝拿铁。', created_at: '2026-10-20T00:30:00Z' }]), { status: 200 }));
      }) : null),
    });
    mount();
    await onPage('从假设开始确认吧。');
    key('ArrowLeft');
    await waitFor(() => expect(late).not.toBeNull());
    pick(/OKABE.*β/);
    expect(screen.queryByText('从假设开始确认吧。')).toBeNull();
    await onPage('我换了条路，多绕了一座桥。');
    await act(async () => { late!(); await Promise.resolve(); });
    expect(screen.queryByText('我最近不喝美式了，改喝拿铁。')).toBeNull();
    pick(/OKABE.*SG/);
    await onPage('从假设开始确认吧。');
  });

  it('a talk of the other worldline is only read: there is no going to it from here', async () => {
    serve({ talks: [...TALKS, { id: 'other', at: '2026-10-01T20:00:00+08:00', world: 'beta', said: [{ you: '我换了条路，多绕了一座桥。' }, { her: '記録は順調よ。', zh: '记录很顺利。' }] }], records: false });
    mount({ onGoTo: vi.fn() });
    await onPage('从假设开始确认吧。');
    expect(screen.getByRole('button', { name: slot('goThere') })).toBeInTheDocument();
    pick(/OKABE.*β/);
    await onPage('我换了条路，多绕了一座桥。');
    expect(screen.queryByRole('button', { name: slot('goThere') })).toBeNull();
  });

  it('a mark still opens on something to read when the records cannot be read', async () => {
    serve({ override: (url) => (url.pathname === '/api/memory/chart' ? new Response('{}', { status: 503 }) : null) });
    mount({ link: { select: ['f01'], mark: [], hintAt: null } });
    await onPage('从假设开始确认吧。');
  });

  it('SELF does not see what OKABE said', async () => {
    serve({ records: false });
    mount();
    await onPage('从假设开始确认吧。');
    pick(/SELF.*SG/);
    expect(await screen.findByTestId('memory-empty')).toBeInTheDocument();
  });

  it('steps back to the whole figure and in again, on the same day', async () => {
    serve();
    const { onClose } = mount();
    await onPage('从假设开始确认吧。');
    fireEvent.click(screen.getByTestId('memory-tab-chart'));
    expect(screen.getByTestId('memory-caption')).toHaveTextContent('从假设开始确认吧。');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    await waitFor(() => expect(screen.getByTestId('memory-caption')).toHaveTextContent('先把观测到的事情逐一记下来吧。'));
    fireEvent.keyDown(window, { key: 'Enter' });
    await waitFor(() => expect(reading()).toHaveFocus());
    expect(reading()).toHaveTextContent('先把观测到的事情逐一记下来吧。');
    fireEvent.click(screen.getByTestId('memory-tab-chart'));
    fireEvent.contextMenu(screen.getByTestId('memory-caption'));
    expect(screen.queryByTestId('memory-caption')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('a subject on the figure lays out what was noted under it, and each opens and comes back', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    fireEvent.click(screen.getByTestId('memory-tab-chart'));
    const [subject] = await waitFor(() => {
      const names = within(screen.getByTestId('memory-plate')).getAllByRole('button', { name: /条$/ });
      expect(names.length).toBeGreaterThan(1);
      return names;
    });
    const count = Number(/(\d+) 条$/.exec(subject.getAttribute('aria-label') ?? '')?.[1]);
    fireEvent.keyDown(subject, { key: 'Enter' });
    const rows = await waitFor(() => within(found()).getAllByRole('option'));
    expect(rows).toHaveLength(count);
    const first = rows[0].textContent ?? '';
    await waitFor(() => expect(screen.getByTestId('memory-query')).toHaveFocus());
    key('Enter');
    await waitFor(() => expect(within(page()).queryByRole('listbox')).toBeNull());
    // The line it came from, or the note alone when that line is gone.
    await waitFor(() => expect(reading() ?? [...page().querySelectorAll('p, span')].find((el) => el.textContent && first.includes(el.textContent))).toBeTruthy());
    key('Escape');
    await waitFor(() => expect(within(found()).getAllByRole('option')).toHaveLength(count));
    key('Escape');
    expect(within(page()).queryByRole('listbox')).toBeNull();
    expect(screen.getByTestId('memory-tab-chart')).toHaveAttribute('aria-pressed', 'true');
  });

  it('reading, looking and listening never write anything', async () => {
    const { calls } = serve({ diary: { talk: 'lab', at: '2026-10-05T21:40:00+08:00', first: 0, last: 1 } });
    mount();
    await onPage('从假设开始确认吧。');
    key('ArrowLeft');
    look('美式');
    await waitFor(() => expect(within(found()).getAllByRole('option')).toHaveLength(2));
    key('Enter');
    await waitFor(() => expect(reading()).toHaveTextContent('我最近不喝美式了，改喝拿铁。'));
    for (const tab of ['chart', 'archive', 'voices']) fireEvent.click(screen.getByTestId(`memory-tab-${tab}`));
    await waitFor(() => expect(calls.some((call) => call.includes('/api/memory/facts'))).toBe(true));
    expect(calls.filter((call) => !call.startsWith('GET '))).toEqual([]);
  });
});

describe('the archive behind the page', () => {
  const openRecord = async (text: string) => {
    fireEvent.click(screen.getByTestId('memory-tab-archive'));
    fireEvent.click((await within(await screen.findByTestId('archive-view')).findAllByText(text))[0]);
  };
  const draft = async () => {
    await openRecord('小黑三岁了。');
    fireEvent.click(await screen.findByTestId('archive-edit-fact'));
    fireEvent.change(await screen.findByTestId('archive-editor-input'), { target: { value: '未保存的草稿文本' } });
  };

  it('a note on the page opens its record, whose source leads to the page again', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    fireEvent.click(await within(page()).findByRole('button', { name: '记下了 1 条' }));
    fireEvent.click(within(page()).getByRole('button', { name: '小黑最近在换毛。' }));
    expect(await screen.findByTestId('archive-detail-title')).toHaveTextContent('小黑最近在换毛。');
    fireEvent.click(screen.getByTestId('archive-source-go'));
    await waitFor(() => expect(reading()).toHaveTextContent('小黑最近掉毛掉得厉害。'));
    key('Escape');
    await waitFor(() => expect(screen.getByTestId('memory-tab-archive')).toHaveAttribute('aria-pressed', 'true'));
  });

  it('leaving the archive with an unsaved correction asks first', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    await draft();
    fireEvent.click(screen.getByTestId('memory-tab-chart'));
    expect(await screen.findByTestId('archive-discard-confirm')).toBeInTheDocument();
    expect(screen.getByTestId('memory-tab-archive')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByTestId('archive-discard-confirm-button'));
    await waitFor(() => expect(screen.getByTestId('memory-tab-chart')).toHaveAttribute('aria-pressed', 'true'));
  });

  it('the header key leaves through the same guard: asks, keeps the draft on cancel, closes only after discard', async () => {
    serve();
    const control = createRef<MemorySpaceControl>() as RefObject<MemorySpaceControl | null>;
    const { onClose } = mount({ controlRef: control });
    await onPage('从假设开始确认吧。');
    await draft();
    act(() => control.current!.requestClose());
    expect(await screen.findByTestId('archive-discard-confirm')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('archive-discard-continue'));
    expect(screen.getByTestId('archive-editor-input')).toHaveValue('未保存的草稿文本');
    act(() => control.current!.requestClose());
    fireEvent.click(await screen.findByTestId('archive-discard-confirm-button'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('a record deleted there is gone from the page it was noted on', async () => {
    serve();
    mount();
    await onPage('从假设开始确认吧。');
    await within(page()).findByRole('button', { name: '记下了 1 条' });
    await openRecord('小黑最近在换毛。');
    fireEvent.click(await screen.findByTestId('archive-delete-record'));
    fireEvent.click(screen.getByTestId('archive-delete-confirm-button'));
    await waitFor(() => expect(screen.queryByTestId('archive-delete-confirm')).toBeNull());
    fireEvent.click(screen.getByTestId('memory-back'));
    await onPage('小黑最近掉毛掉得厉害。');
    await waitFor(() => expect(within(page()).queryByRole('button', { name: '记下了 1 条' })).toBeNull());
    look('换毛');
    await waitFor(() => expect(within(page()).getByText('没有符合条件的记忆')).toBeInTheDocument());
  });

  it('ignores CJK IME composing Enter and Escape across all Memory Space inputs without submitting, cancelling, or exiting', async () => {
    const { calls } = serve();
    const { onClose } = mount();
    await onPage('继续上次的讨论吧。', '记录很顺利。', '从假设开始确认吧。');

    fireEvent.click(screen.getByTestId('memory-tab-archive'));
    await screen.findByTestId('archive-view');

    // 1. Search input: composing Escape must not exit Memory Space.
    const searchInput = screen.getByRole('textbox', { name: '搜索档案' });
    fireEvent.change(searchInput, { target: { value: 'shi' } });
    fireEvent.keyDown(searchInput, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(searchInput, { key: 'Escape', keyCode: 229 });
    expect(onClose).not.toHaveBeenCalled();

    // 2. Create-topic input: composing Enter must not submit; composing Escape must not cancel or exit.
    fireEvent.click(screen.getByRole('button', { name: '+ 新建主题' }));
    const createInput = screen.getByRole('textbox', { name: '新主题名称' });
    fireEvent.change(createInput, { target: { value: 'shiyan' } });
    fireEvent.keyDown(createInput, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(createInput, { key: 'Enter', keyCode: 229 });
    expect(calls.some((call) => call.startsWith('POST /api/memory/topics'))).toBe(false);
    expect(screen.getByRole('textbox', { name: '新主题名称' })).toHaveValue('shiyan');

    fireEvent.keyDown(createInput, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(createInput, { key: 'Escape', keyCode: 229 });
    expect(screen.getByRole('textbox', { name: '新主题名称' })).toHaveValue('shiyan');
    expect(onClose).not.toHaveBeenCalled();

    // Non-composing Escape cancels create-topic without closing Memory Space.
    fireEvent.keyDown(createInput, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('textbox', { name: '新主题名称' })).toBeNull());
    expect(onClose).not.toHaveBeenCalled();

    // 3. Rename-topic input: open via topic filter, then test composing Enter/Escape and non-composing Escape.
    fireEvent.click(screen.getByRole('button', { name: '主题筛选' }));
    const topicOptions = screen.getAllByRole('option');
    fireEvent.click(topicOptions[1]);
    fireEvent.click(await screen.findByRole('button', { name: '重命名该主题' }));
    const renameInput = screen.getByRole('textbox', { name: '主题新名称' });
    fireEvent.change(renameInput, { target: { value: 'xinming' } });
    fireEvent.keyDown(renameInput, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(renameInput, { key: 'Enter', keyCode: 229 });
    expect(calls.some((call) => call.startsWith('PATCH /api/memory/topics/'))).toBe(false);
    expect(screen.getByRole('textbox', { name: '主题新名称' })).toHaveValue('xinming');

    fireEvent.keyDown(renameInput, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(renameInput, { key: 'Escape', keyCode: 229 });
    expect(screen.getByRole('textbox', { name: '主题新名称' })).toHaveValue('xinming');
    expect(onClose).not.toHaveBeenCalled();

    // Non-composing Escape cancels rename without closing Memory Space.
    fireEvent.keyDown(renameInput, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('textbox', { name: '主题新名称' })).toBeNull());
    expect(onClose).not.toHaveBeenCalled();

    // 4. Record editor textarea: composing Escape must not close editor or Memory Space.
    fireEvent.change(searchInput, { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: '主题筛选' }));
    fireEvent.click(screen.getAllByRole('option')[0]);
    fireEvent.click((await screen.findAllByText('小黑三岁了。'))[0]);
    fireEvent.click(await screen.findByTestId('archive-edit-fact'));
    const editor = await screen.findByRole('textbox', { name: '纠正后的文本' });
    fireEvent.change(editor, { target: { value: 'caogao' } });
    fireEvent.keyDown(editor, { key: 'Escape', isComposing: true });
    fireEvent.keyDown(editor, { key: 'Escape', keyCode: 229 });
    expect(screen.getByRole('textbox', { name: '纠正后的文本' })).toHaveValue('caogao');
    expect(onClose).not.toHaveBeenCalled();
  });
});
