import fs from 'node:fs';
import path from 'node:path';
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NoticeSlot, type SlotNotice } from './NoticeSlot';

const note = (key: string, text: string, role: 'status' | 'alert' = 'status'): SlotNotice => ({
  key, node: <div className="ws2-link-state" role={role}><span>{text}</span></div>,
});

const reduced = (matches: boolean) => vi.stubGlobal('matchMedia', (query: string) => ({
  matches: matches && query.includes('prefers-reduced-motion'), media: query,
  addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {},
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('NoticeSlot ([427] one notice line over the composer)', () => {
  it('shows only the highest present notice; the rest wait their turn', () => {
    reduced(false);
    const { container, rerender } = render(<NoticeSlot notices={[false, note('link', '连接中断'), note('restore', '恢复没有做完')]} />);
    expect(container.querySelectorAll('.ws2-notice-slot')).toHaveLength(1);
    expect(screen.getByRole('status')).toHaveTextContent('连接中断');
    expect(screen.queryByText('恢复没有做完')).toBeNull();

    // A higher one replaces it at once: it enters, the replaced one does not linger behind it.
    rerender(<NoticeSlot notices={[note('relocation', '需要重启'), note('link', '连接中断'), note('restore', '恢复没有做完')]} />);
    expect(container.querySelectorAll('.ws2-notice-slot')).toHaveLength(1);
    expect(container.querySelector('.ws2-notice-slot')).toHaveAttribute('data-notice', 'relocation');
    expect(container.querySelector('.ws2-notice-slot')).toHaveAttribute('data-reduced-fade', 'in');

    // When it goes, the next one in line is said.
    rerender(<NoticeSlot notices={[null, '', note('restore', '恢复没有做完')]} />);
    expect(screen.getByRole('status')).toHaveTextContent('恢复没有做完');
  });

  it('keeps the same notice in place while its words change (a retry count)', () => {
    reduced(false);
    const { container, rerender } = render(<NoticeSlot notices={[note('link', '正在自动重连（1/5）')]} />);
    const first = container.querySelector('.ws2-notice-slot');
    rerender(<NoticeSlot notices={[note('link', '正在自动重连（2/5）')]} />);
    expect(container.querySelector('.ws2-notice-slot')).toBe(first);
    expect(screen.getByRole('status')).toHaveTextContent('2/5');
  });

  it.each([false, true])('leaves inert and hidden from assistive tech, then is gone (reduced motion: %s)', (isReduced) => {
    vi.useFakeTimers();
    reduced(isReduced);
    const { container, rerender } = render(<NoticeSlot notices={[note('too-long', '消息太长了', 'alert')]} />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
    rerender(<NoticeSlot notices={[]} />);
    const ghost = container.querySelector('.ws2-notice-slot')!;
    expect(ghost).toHaveClass('leaving');
    expect(ghost).toHaveAttribute('aria-hidden', 'true');
    expect(ghost).toHaveAttribute('data-reduced-fade', 'out');
    expect(ghost.hasAttribute('inert')).toBe(true);
    expect(screen.queryByRole('alert')).toBeNull();
    act(() => { vi.advanceTimersByTime(isReduced ? 220 : 400); });
    expect(container.querySelector('.ws2-notice-slot')).toBeNull();
  });

  it('moves on the B-pack tiers: enter on --dur-base/--ease-enter, leave on --dur-quick/--ease-exit', () => {
    const css = fs.readFileSync(path.resolve(__dirname, './log.css'), 'utf8');
    expect(css).toMatch(/\.ws2 \.ws2-notice-slot \{[^}]*animation: ws2-notice-in var\(--dur-base\) var\(--ease-enter\) backwards;/);
    expect(css).toMatch(/\.ws2 \.ws2-notice-slot\.leaving \{[^}]*animation: ws2-notice-out var\(--dur-quick\) var\(--ease-exit\) forwards;/);
    // Spatial travel is transform-only, so reduced motion (motion.css, data-reduced-fade) keeps only the opacity fade.
    expect(css).toMatch(/@keyframes ws2-notice-in \{ from \{ opacity: 0; transform: translateY\(6px\); \} \}/);
  });
});
