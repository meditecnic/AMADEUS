import fs from 'node:fs';
import path from 'node:path';
import { act, cleanup, render, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  EXIT_FALLBACK_MS,
  REDUCED_EXIT_FALLBACK_MS,
  useExitPresence,
} from './useExitPresence';
import {
  LOADING_COPY_DELAY_MS,
  LOADING_INDICATOR_DELAY_MS,
  useDelayedLoading,
} from './useDelayedLoading';
import { PresenceModal } from './PresenceModal';
import { PresencePopover } from './PresencePopover';
import { PresenceToast } from './PresenceToast';

function stubReducedMotion(matches: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((query: string) => ({
      matches: query.includes('prefers-reduced-motion') ? matches : false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  );
}

function dispatchAnimationEnd(el: Element, animationName: string) {
  act(() => {
    for (const type of ['animationend', 'webkitAnimationEnd']) {
      el.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName }));
    }
  });
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('motion.css constitution (§2.2–§2.3)', () => {
  const motionCss = fs.readFileSync(path.resolve(__dirname, './motion.css'), 'utf8');
  const appCss = fs.readFileSync(path.resolve(__dirname, '../App.css'), 'utf8');
  const workstationCss = fs.readFileSync(path.resolve(__dirname, '../workstation/workstation.css'), 'utf8');

  it('declares the five SG duration tiers and β × 1.3 scaling', () => {
    expect(motionCss).toMatch(/--dur-sg-instant:\s*60ms;/);
    expect(motionCss).toMatch(/--dur-sg-quick:\s*120ms;/);
    expect(motionCss).toMatch(/--dur-sg-base:\s*200ms;/);
    expect(motionCss).toMatch(/--dur-sg-panel:\s*320ms;/);
    expect(motionCss).toMatch(/--dur-sg-page:\s*480ms;/);

    const betaBlock = motionCss.match(/\[data-wl='beta'\],\s*\[data-worldline='beta'\]\s*\{([^}]+)\}/)?.[1] ?? '';
    expect(betaBlock).toMatch(/--dur-instant:\s*calc\(var\(--dur-sg-instant\)\s*\*\s*1\.3\);/);
    expect(betaBlock).toMatch(/--dur-quick:\s*calc\(var\(--dur-sg-quick\)\s*\*\s*1\.3\);/);
    expect(betaBlock).toMatch(/--dur-base:\s*calc\(var\(--dur-sg-base\)\s*\*\s*1\.3\);/);
    expect(betaBlock).toMatch(/--dur-panel:\s*calc\(var\(--dur-sg-panel\)\s*\*\s*1\.3\);/);
    expect(betaBlock).toMatch(/--dur-page:\s*calc\(var\(--dur-sg-page\)\s*\*\s*1\.3\);/);
  });

  it('declares all five semantic role easings for SG and β and preserves legacy aliases', () => {
    expect(motionCss).toMatch(/--ease-sg-enter:\s*cubic-bezier\(\.16,\s*1,\s*\.3,\s*1\);/);
    expect(motionCss).toMatch(/--ease-sg-exit:\s*cubic-bezier\(\.4,\s*0,\s*1,\s*1\);/);
    expect(motionCss).toMatch(/--ease-sg-move:\s*cubic-bezier\(\.2,\s*0,\s*0,\s*1\);/);
    expect(motionCss).toMatch(/--ease-sg-press:\s*cubic-bezier\(\.2,\s*0,\s*0,\s*1\);/);

    expect(motionCss).toMatch(/--ease-beta-enter:\s*cubic-bezier\(\.22,\s*1,\s*\.36,\s*1\.06\);/);
    expect(motionCss).toMatch(/--ease-beta-exit:\s*cubic-bezier\(\.45,\s*0,\s*1,\s*1\);/);
    expect(motionCss).toMatch(/--ease-beta-move:\s*cubic-bezier\(\.38,\s*0,\s*\.18,\s*1\.08\);/);
    expect(motionCss).toMatch(/--ease-beta-press:\s*cubic-bezier\(\.3,\s*0,\s*\.2,\s*1\);/);
    expect(motionCss).toMatch(/--ease-instrument:\s*steps\(1\);/);

    // Legacy aliases remain intact so untouched surfaces do not shift.
    expect(motionCss).toMatch(/--ease-main:\s*var\(--ease-sg\);/);
    expect(motionCss).toMatch(/--ease-main:\s*var\(--ease-beta\);/);
    expect(motionCss).toMatch(/--ws-ease:\s*var\(--ease-main\);/);
  });

  it('zeros spatial motion under prefers-reduced-motion while allowing 120ms opacity-only [data-reduced-fade]', () => {
    expect(motionCss).toMatch(/--dur-reduced-fade:\s*120ms;/);
    expect(motionCss).toMatch(/\[data-reduced-fade='in'\]/);
    expect(motionCss).toMatch(/\[data-reduced-fade='out'\]/);
    expect(motionCss).toMatch(/transform:\s*none\s*!important;/);
    expect(motionCss).toMatch(/animation-name:\s*amadeus-fade-in\s*!important;/);
    expect(motionCss).toMatch(/animation-name:\s*amadeus-fade-out\s*!important;/);
    expect(motionCss).toMatch(/animation-duration:\s*var\(--dur-reduced-fade\)\s*!important;/);
    expect(motionCss).toMatch(/\*:not\(\[data-reduced-fade\]\)/);
    expect(appCss).toMatch(/\*:not\(\[data-reduced-fade\]\)/);
    expect(workstationCss).toMatch(/\.ws2 \*:not\(\[data-reduced-fade\]\)/);
  });
});

describe('useDelayedLoading (§2.3 300ms / 500ms threshold)', () => {
  it('stays silent < 300ms, shows quiet indicator at 300–499ms, and shows copy at >= 500ms', () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(({ loading }) => useDelayedLoading(loading), {
      initialProps: { loading: true },
    });

    expect(result.current).toEqual({ stage: 'silent', showIndicator: false, showCopy: false });

    act(() => { vi.advanceTimersByTime(LOADING_INDICATOR_DELAY_MS - 1); });
    expect(result.current).toEqual({ stage: 'silent', showIndicator: false, showCopy: false });

    act(() => { vi.advanceTimersByTime(1); });
    expect(result.current).toEqual({ stage: 'indicator', showIndicator: true, showCopy: false });

    act(() => { vi.advanceTimersByTime(LOADING_COPY_DELAY_MS - LOADING_INDICATOR_DELAY_MS - 1); });
    expect(result.current).toEqual({ stage: 'indicator', showIndicator: true, showCopy: false });

    act(() => { vi.advanceTimersByTime(1); });
    expect(result.current).toEqual({ stage: 'copy', showIndicator: true, showCopy: true });

    rerender({ loading: false });
    expect(result.current).toEqual({ stage: 'idle', showIndicator: false, showCopy: false });

    // Re-entering resets cleanly to silent.
    rerender({ loading: true });
    expect(result.current).toEqual({ stage: 'silent', showIndicator: false, showCopy: false });
  });

  it('never shows indicator or copy when loading settles before 300ms', () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(({ loading }) => useDelayedLoading(loading), {
      initialProps: { loading: true },
    });

    act(() => { vi.advanceTimersByTime(200); });
    expect(result.current.showIndicator).toBe(false);
    rerender({ loading: false });
    act(() => { vi.advanceTimersByTime(600); });
    expect(result.current).toEqual({ stage: 'idle', showIndicator: false, showCopy: false });
  });
});

describe('PresenceModal / PresencePopover / PresenceToast', () => {
  it('useExitPresence keeps ghost under reduced motion when keepOnReduced is set and falls back at REDUCED_EXIT_FALLBACK_MS', () => {
    vi.useFakeTimers();
    const { result, rerender } = renderHook(
      ({ value }) => useExitPresence(value, true, { keepOnReduced: true }),
      { initialProps: { value: 'item' as string | null } },
    );

    rerender({ value: null });
    expect(result.current).toMatchObject({ shown: 'item', leaving: true });

    act(() => { vi.advanceTimersByTime(REDUCED_EXIT_FALLBACK_MS - 1); });
    expect(result.current.shown).toBe('item');

    act(() => { vi.advanceTimersByTime(1); });
    expect(result.current).toMatchObject({ shown: null, leaving: false });
  });

  it('PresenceModal preserves last payload during exit and clears on done()', () => {
    stubReducedMotion(false);
    const { container, rerender } = render(
      <PresenceModal value={{ label: '确认删除' }}>
        {(item, { leaving, done }) => (
          <div
            className={`modal${leaving ? ' leaving' : ''}`}
            data-presence={leaving ? 'leaving' : 'open'}
            onClick={done}
          >
            {item.label}
          </div>
        )}
      </PresenceModal>,
    );

    expect(container.querySelector('[data-presence="open"]')).toHaveTextContent('确认删除');

    rerender(
      <PresenceModal value={null as { label: string } | null}>
        {(item, { leaving, done }) => (
          <div
            className={`modal${leaving ? ' leaving' : ''}`}
            data-presence={leaving ? 'leaving' : 'open'}
            onClick={done}
          >
            {item.label}
          </div>
        )}
      </PresenceModal>,
    );

    const ghost = container.querySelector('[data-presence="leaving"]');
    expect(ghost).not.toBeNull();
    expect(ghost).toHaveTextContent('确认删除');
    act(() => { (ghost as HTMLElement).click(); });
    expect(container.querySelector('.modal')).toBeNull();
  });

  it('PresencePopover keeps inert leaving menu until pop-out animationend (and amadeus-fade-out under reduced motion)', () => {
    stubReducedMotion(false);
    const { container, rerender } = render(
      <PresencePopover open={true} side="bottom">
        {({ presenceProps }) => <div {...presenceProps}>menu</div>}
      </PresencePopover>,
    );

    const openEl = container.querySelector('.am-popover')!;
    expect(openEl).toHaveAttribute('data-presence', 'open');
    expect(openEl).toHaveAttribute('data-popover-side', 'bottom');
    expect(openEl).toHaveAttribute('data-reduced-fade', 'in');

    rerender(
      <PresencePopover open={false} side="bottom">
        {({ presenceProps }) => <div {...presenceProps}>menu</div>}
      </PresencePopover>,
    );

    const ghost = container.querySelector('.am-popover.leaving')!;
    expect(ghost).not.toBeNull();
    expect(ghost).toHaveAttribute('data-presence', 'leaving');
    expect(ghost).toHaveAttribute('data-reduced-fade', 'out');
    expect(ghost).toHaveAttribute('inert');
    expect(ghost).toHaveAttribute('aria-hidden', 'true');

    dispatchAnimationEnd(ghost, 'amadeus-pop-out-down');
    expect(container.querySelector('.am-popover')).toBeNull();

    // Reduced motion still plays 120ms opacity exit and finishes on amadeus-fade-out.
    cleanup();
    stubReducedMotion(true);
    const reduced = render(
      <PresencePopover open={true} side="top">
        {({ presenceProps }) => <div {...presenceProps}>menu-up</div>}
      </PresencePopover>,
    );
    reduced.rerender(
      <PresencePopover open={false} side="top">
        {({ presenceProps }) => <div {...presenceProps}>menu-up</div>}
      </PresencePopover>,
    );
    const reducedGhost = reduced.container.querySelector('.am-popover.leaving')!;
    expect(reducedGhost).toHaveAttribute('data-popover-side', 'top');
    expect(reducedGhost).toHaveAttribute('data-reduced-fade', 'out');
    dispatchAnimationEnd(reducedGhost, 'amadeus-fade-out');
    expect(reduced.container.querySelector('.am-popover')).toBeNull();
  });

  it('PresenceToast drops testid/role immediately on dismiss while keeping inert leaving ghost until animationend or fallback', () => {
    vi.useFakeTimers();
    stubReducedMotion(false);
    const { container, rerender, queryByTestId } = render(
      <PresenceToast value="保存成功" className="audio-error-toast info" testId="demo-toast" role="status">
        {(text) => <span>{text}</span>}
      </PresenceToast>,
    );

    expect(queryByTestId('demo-toast')).toHaveTextContent('保存成功');

    rerender(
      <PresenceToast value={null as string | null} className="audio-error-toast info" testId="demo-toast" role="status">
        {(text) => <span>{text}</span>}
      </PresenceToast>,
    );

    expect(queryByTestId('demo-toast')).toBeNull();
    const ghost = container.querySelector('.am-toast.leaving')!;
    expect(ghost).not.toBeNull();
    expect(ghost).toHaveTextContent('保存成功');
    expect(ghost).toHaveAttribute('inert');
    expect(ghost).toHaveAttribute('aria-hidden', 'true');

    act(() => { vi.advanceTimersByTime(EXIT_FALLBACK_MS); });
    expect(container.querySelector('.am-toast')).toBeNull();
  });
});
