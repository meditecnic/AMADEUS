import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { TurnExtras } from '../stage2/types';
import * as attachmentApi from './attachmentApi';
import { SentExtras, onlyAttachments } from './SentExtras';
import { keepPreviews } from './sentPreviews';

const extras = (attachments: TurnExtras['attachments']): TurnExtras => ({ attachments, web: false, sheets: [] });

function Line({ turn, scope }: { turn: TurnExtras; scope?: { conversationId: string; sessionId: string; worldline: string } }) {
  return <div className="ws2"><article><SentExtras extras={turn} thumbnailScope={scope} /></article></div>;
}

describe('what went with your line', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('shows a picture sent from this window as the picture, and opens it whole until Esc', () => {
    keepPreviews([{ name: 'bench.png', size: 68, preview: 'blob:bench' }]);
    render(<Line turn={extras([{ kind: 'image', name: 'bench.png', size: 68 }])} />);
    const sent = screen.getByRole('list', { name: '随这句发出' });
    expect(within(sent).getByRole('img', { name: 'bench.png' })).toBeTruthy();
    expect(within(sent).queryByText('bench.png')).toBeNull();

    const look = screen.getByRole('button', { name: '查看 bench.png' });
    fireEvent.click(look);
    const table = screen.getByRole('dialog', { name: 'bench.png' });
    expect(within(table).getByRole('img', { name: 'bench.png' })).toBeTruthy();
    expect(document.activeElement).toBe(within(table).getByRole('button', { name: '关闭' }));
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(look);
  });

  it('traps Tab and Shift+Tab on the LightTable close button', () => {
    keepPreviews([{ name: 'bench.png', size: 68, preview: 'blob:bench' }]);
    render(
      <div className="ws2">
        <button type="button">后台按钮</button>
        <article><SentExtras extras={extras([{ kind: 'image', name: 'bench.png', size: 68 }])} /></article>
      </div>,
    );
    fireEvent.click(screen.getByRole('button', { name: '查看 bench.png' }));
    const table = screen.getByRole('dialog', { name: 'bench.png' });
    const closeBtn = within(table).getByRole('button', { name: '关闭' });
    expect(document.activeElement).toBe(closeBtn);

    const forwardTab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    closeBtn.dispatchEvent(forwardTab);
    expect(forwardTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(closeBtn);

    const backwardTab = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true });
    closeBtn.dispatchEvent(backwardTab);
    expect(backwardTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(closeBtn);
  });

  it('warns about a picture without confirmation, and keeps pre-upgrade ones out of the warning', () => {
    keepPreviews([
      { name: 'failed.png', size: 52, preview: 'blob:failed' },
      { name: 'old.png', size: 65, preview: 'blob:old' },
    ]);
    render(<Line turn={extras([
      { kind: 'image', name: 'failed.png', size: 52, delivered: false },
      { kind: 'image', name: 'old.png', size: 65, delivered: null },
      { kind: 'image', name: 'ok.png', size: 71, delivered: true },
    ])} />);
    const items = within(screen.getByRole('list', { name: '这句的附件' })).getAllByRole('listitem');
    expect(within(items[0]).getByText('图片未确认送达')).toBeTruthy();
    expect(within(items[1]).queryByText(/送达/)).toBeNull();
    expect(items[1].textContent).toBe('');
    expect(items[2].textContent).toBe('ok.png');
  });

  it('says in the open picture that it was sent before the upgrade', () => {
    keepPreviews([{ name: 'old.png', size: 65, preview: 'blob:old' }]);
    render(<Line turn={extras([{ kind: 'image', name: 'old.png', size: 65, delivered: null }])} />);
    expect(screen.getByRole('list', { name: '随这句发出' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看 old.png' }));
    expect(within(screen.getByRole('dialog', { name: 'old.png' })).getByText('升级前发送')).toBeTruthy();
  });

  it('ties the unconfirmed warning to its picture for assistive tech', () => {
    keepPreviews([{ name: 'failed.png', size: 52, preview: 'blob:failed' }]);
    render(<Line turn={extras([{ kind: 'image', name: 'failed.png', size: 52, delivered: false }])} />);
    expect(screen.getByRole('button', { name: '查看 failed.png' })).toHaveAccessibleDescription('图片未确认送达');
  });

  it('ties the warning to a picture that has nothing to open as well', () => {
    render(<Line turn={extras([{ kind: 'image', name: 'elsewhere.png', size: 1200, delivered: false }])} />);
    expect(screen.getByRole('img', { name: 'elsewhere.png' })).toHaveAccessibleDescription('图片未确认送达');
  });

  it('loads a persisted thumbnail from the backend after reopening a conversation', async () => {
    const fetchThumb = vi.spyOn(attachmentApi, 'fetchAttachmentThumbnail').mockResolvedValue('blob:reopened-thumb');
    render(
      <Line
        turn={extras([{ id: 'att-42', kind: 'image', name: 'reopened.png', size: 2048, thumbnail: true, available: true }])}
        scope={{ conversationId: 'conv-1', sessionId: 'sess-1', worldline: 'steins_gate' }}
      />,
    );
    const look = await screen.findByRole('button', { name: '查看 reopened.png' });
    expect(fetchThumb).toHaveBeenCalledWith(expect.objectContaining({
      conversationId: 'conv-1',
      attachmentId: 'att-42',
      sessionId: 'sess-1',
      worldline: 'steins_gate',
    }));
    fireEvent.click(look);
    await waitFor(() => expect(screen.getByRole('dialog', { name: 'reopened.png' })).toBeTruthy());
  });

  it('keeps the name of a picture whose bytes stayed in another window, with nothing to open', () => {
    render(<Line turn={extras([{ kind: 'image', name: 'elsewhere.png', size: 1200 }])} />);
    expect(screen.getByRole('img', { name: 'elsewhere.png' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^查看/ })).toBeNull();
  });

  it('names a file and a long paste on slips', () => {
    render(<Line turn={extras([{ kind: 'file', name: 'readings.csv', size: 18_000 }, { kind: 'paste', name: '粘贴文本', size: 4000, chars: 2400 }])} />);
    const sent = screen.getByRole('list', { name: '随这句发出' });
    expect(sent.textContent).toContain('readings.csv · 18 KB');
    expect(sent.textContent).toContain('粘贴文本 · 2.4k 字');
  });

  it('treats empty text or stand-in words of an attachments-only line as not yours', () => {
    const turn = extras([{ kind: 'image', name: 'bench.png', size: 68 }, { kind: 'paste', name: '粘贴文本', size: 10, chars: 10 }]);
    expect(onlyAttachments('', turn)).toBe(true);
    expect(onlyAttachments('「bench.png」（一段粘贴的文字）', turn)).toBe(true);
    expect(onlyAttachments('看看这块板子', turn)).toBe(false);
    expect(onlyAttachments('「bench.png」', undefined)).toBe(false);
  });
});
