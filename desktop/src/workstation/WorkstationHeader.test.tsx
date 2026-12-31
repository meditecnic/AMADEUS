import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createRef, type ComponentProps } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { WorkstationHeader } from './WorkstationHeader';

beforeEach(() => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false, media: query,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {},
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const header = (overrides: Partial<ComponentProps<typeof WorkstationHeader>> = {}) => {
  const props: ComponentProps<typeof WorkstationHeader> = {
    worldline: 'steins_gate',
    inked: false,
    dateLabel: '12/11',
    dayLabel: 'FRI',
    menuOpen: false,
    menuSection: 'worldline',
    onBack: vi.fn(),
    sideCollapsed: false,
    onToggleSide: vi.fn(),
    sideToggleRef: createRef<HTMLButtonElement>(),
    title: undefined,
    titleNo: undefined,
    sheets: [],
    canPinSheet: false,
    onJumpSheet: vi.fn(),
    onPinSheet: vi.fn(),
    memoryOpen: false,
    relocating: false,
    onMemory: vi.fn(),
    eggNote: false,
    meter: { text: '1.048596', locked: Array(8).fill(true), volt: Array(8).fill(1), run: 0, tuning: false },
    onMeter: vi.fn(),
    entering: false,
    link: 'up',
    linkStatus: 'READY',
    connectionWord: 'ONLINE',
    connectionLabel: '已连接',
    updateMark: false,
    updateVersion: undefined,
    onSystem: vi.fn(),
    systemButtonRef: createRef<HTMLButtonElement>(),
    onUnplug: vi.fn(),
    ...overrides,
  };
  const view = render(<WorkstationHeader {...props} />);
  return { ...props, change: (next: Partial<typeof props>) => view.rerender(<WorkstationHeader {...props} {...next} />) };
};

describe('WorkstationHeader', () => {
  it('toggles the session list from the conversation, and goes back from the menu', () => {
    const closed = header({ sideCollapsed: true });
    const toggle = screen.getByRole('button', { name: '展开会话列表' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(closed.onToggleSide).toHaveBeenCalledTimes(1);
    cleanup();
    const open = header({ menuOpen: true, menuSection: 'data' });
    expect(screen.queryByRole('button', { name: /会话列表/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '回到对话' }));
    expect(open.onBack).toHaveBeenCalledTimes(1);
  });

  it('names the conversation with its number, and leaves the system page to name its own section', () => {
    header({ title: '实验记录', titleNo: 'No.07' });
    expect(screen.getByText('实验记录')).toBeInTheDocument();
    expect(screen.getByText('No.07')).toBeInTheDocument();
    cleanup();
    header({ menuOpen: true, menuSection: 'worldline', title: '实验记录' });
    expect(screen.queryByText('实验记录')).toBeNull();
    expect(screen.queryByText('世界线')).toBeNull();
  });

  it('reports the memory, worldline and system controls through their own handlers', () => {
    const props = header({ updateMark: true, updateVersion: '0.1.4' });
    fireEvent.click(screen.getByRole('button', { name: 'MEMORY' }));
    fireEvent.click(screen.getByRole('button', { name: /^世界线 STEINS;GATE/ }));
    fireEvent.click(screen.getByRole('button', { name: '系统设置（有新版本）' }));
    fireEvent.click(screen.getByRole('button', { name: '断开连接' }));
    expect(props.onMemory).toHaveBeenCalledTimes(1);
    expect(props.onMeter).toHaveBeenCalledTimes(1);
    expect(props.onSystem).toHaveBeenCalledTimes(1);
    expect(props.onUnplug).toHaveBeenCalledTimes(1);
  });

  it('keeps memory shut while the data is moving, but lets an open memory close', () => {
    header({ relocating: true });
    expect(screen.getByRole('button', { name: 'MEMORY' })).toBeDisabled();
    cleanup();
    header({ relocating: true, memoryOpen: true });
    expect(screen.getByRole('button', { name: 'MEMORY' })).toBeEnabled();
  });

  /** The word under the tubes; the sentence beside it is for screen readers. */
  const written = () => screen.getByRole('status').querySelector('[aria-hidden="true"]')?.textContent;

  it('writes the link state as one word, and reads it out as a sentence with its status code', () => {
    header({ link: 'setup', linkStatus: 'SETUP', connectionWord: 'NO KEY', connectionLabel: '未连接 · 待配置' });
    const link = screen.getByRole('status');
    expect(written()).toBe('NO\u00a0KEY');
    expect(link).toHaveTextContent('未连接 · 待配置');
    expect(link).toHaveAttribute('data-status', 'SETUP');
  });

  describe('when the link goes', () => {
    beforeEach(() => { vi.useFakeTimers(); });
    afterEach(() => { vi.useRealTimers(); });
    const pass = (ms: number) => act(() => { vi.advanceTimersByTime(ms); });
    const lost = { link: 'connecting', linkStatus: 'CLOSED', connectionWord: 'RECONNECTING', connectionLabel: '重连中… 1/5' } as const;

    it('keeps ONLINE through a link that is renewed at once', () => {
      const { change } = header();
      change(lost);
      pass(300);
      expect(written()).toBe('ONLINE');
      change({});
      pass(3000);
      expect(written()).toBe('ONLINE');
    });

    it.each(['steins_gate', 'beta'] as const)('%s: says it is reconnecting, then ONLINE once it is back', (worldline) => {
      const { change } = header({ worldline });
      change({ worldline, ...lost });
      expect(screen.getByRole('status')).toHaveTextContent('重连中… 1/5');
      pass(500);
      pass(1000);
      expect(written()).toBe('RECONNECTING');
      pass(1000);
      change({ worldline });
      pass(50);
      pass(200);
      expect(written()).toBe('ONLINE');
    });
  });
});
