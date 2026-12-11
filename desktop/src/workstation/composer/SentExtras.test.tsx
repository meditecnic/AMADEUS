import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { TurnExtras } from '../stage2/types';
import { SentExtras, onlyAttachments } from './SentExtras';
import { keepPreviews } from './sentPreviews';

const extras = (attachments: TurnExtras['attachments']): TurnExtras => ({ attachments, web: false, sheets: [] });

function Line({ turn }: { turn: TurnExtras }) {
  return <div className="ws2"><article><SentExtras extras={turn} /></article></div>;
}

describe('what went with your line', () => {
  afterEach(cleanup);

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

  it('treats the stand-in words of an attachments-only line as not yours', () => {
    const turn = extras([{ kind: 'image', name: 'bench.png', size: 68 }, { kind: 'paste', name: '粘贴文本', size: 10, chars: 10 }]);
    expect(onlyAttachments('「bench.png」（一段粘贴的文字）', turn)).toBe(true);
    expect(onlyAttachments('看看这块板子', turn)).toBe(false);
    expect(onlyAttachments('「bench.png」', undefined)).toBe(false);
  });
});
