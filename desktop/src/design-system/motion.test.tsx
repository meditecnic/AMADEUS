import fs from 'node:fs';
import path from 'node:path';
import { useState } from 'react';
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react';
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
import { ForgetConversationModal } from '../components/ForgetConversationModal';
import { TruncateConfirmDialog } from '../workstation/MessageMenu';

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

  it('P1: reopening PresenceModal during exit remounts fresh ForgetConversationModal state and restores focus handoff', () => {
    stubReducedMotion(false);
    const onConfirm = vi.fn();
    function Harness() {
      const [target, setTarget] = useState<{ id: string; title: string } | null>(null);
      return (
        <div>
          <button type="button" onClick={() => setTarget({ id: 'c1', title: '会话一' })}>open-a</button>
          <button type="button" onClick={() => setTarget({ id: 'c2', title: '会话二' })}>open-b</button>
          <PresenceModal value={target} resetKey={target?.id}>
            {(item, { leaving, done }) => (
              <ForgetConversationModal
                title={item.title}
                busy={false}
                leaving={leaving}
                onExited={done}
                onClose={() => setTarget(null)}
                onConfirm={(forgetLongTerm) => {
                  onConfirm(item.id, forgetLongTerm);
                  setTarget(null);
                }}
              />
            )}
          </PresenceModal>
        </div>
      );
    }

    const { container } = render(<Harness />);
    const openA = screen.getByRole('button', { name: 'open-a' });
    const openB = screen.getByRole('button', { name: 'open-b' });

    // Open A, check the destructive long-term memory checkbox, then cancel.
    openA.focus();
    fireEvent.click(openA);
    const firstDialog = screen.getByRole('alertdialog', { name: '清空聊天记录？' });
    expect(document.activeElement).toBe(within(firstDialog).getByRole('button', { name: '取消' }));
    const firstBox = within(firstDialog).getByRole('checkbox');
    fireEvent.click(firstBox);
    expect(firstBox).toBeChecked();
    fireEvent.click(within(firstDialog).getByRole('button', { name: '取消' }));

    // Leaving ghost is active and focus returned to open-a.
    expect(container.querySelectorAll('.ws2-dialog-scrim.leaving')).toHaveLength(1);
    expect(document.activeElement).toBe(openA);

    // Reopen B BEFORE the exit animation finishes.
    openB.focus();
    fireEvent.click(openB);

    // Exactly one scrim, fresh unchecked checkbox, and focus moved into the reopened dialog.
    expect(container.querySelectorAll('.ws2-dialog-scrim')).toHaveLength(1);
    const secondDialog = screen.getByRole('alertdialog', { name: '清空聊天记录？' });
    expect(secondDialog).toHaveTextContent('会话二');
    const secondCancel = within(secondDialog).getByRole('button', { name: '取消' });
    expect(document.activeElement).toBe(secondCancel);
    expect(within(secondDialog).getByRole('checkbox')).not.toBeChecked();

    // Closing the reopened dialog must still hand focus back to open-b.
    fireEvent.click(secondCancel);
    expect(document.activeElement).toBe(openB);

    // Reopen B once more during exit and confirm directly -> forgetLongTerm MUST be false.
    openB.focus();
    fireEvent.click(openB);
    const thirdDialog = screen.getByRole('alertdialog', { name: '清空聊天记录？' });
    expect(within(thirdDialog).getByRole('checkbox')).not.toBeChecked();
    fireEvent.click(within(thirdDialog).getByRole('button', { name: '清空会话内容' }));
    expect(onConfirm).toHaveBeenCalledWith('c2', false);
  });

  it('P1: reopening TruncateConfirmDialog for the same message during exit discards cancelled draft and focuses textarea', () => {
    stubReducedMotion(false);
    const sampleTarget = {
      mode: 'edit' as const,
      message: { id: 'm1', role: 'user' as const, content: '原句内容' },
      deletedTurns: 1,
    };
    function Harness() {
      const [target, setTarget] = useState<typeof sampleTarget | null>(null);
      return (
        <div>
          <button type="button" onClick={() => setTarget(sampleTarget)}>edit-m1</button>
          <PresenceModal value={target} resetKey={target ? `${target.mode}:${target.message.id}` : undefined}>
            {(item, { leaving, done }) => (
              <TruncateConfirmDialog
                target={item}
                busy={false}
                error={null}
                leaving={leaving}
                onExited={done}
                onConfirm={() => setTarget(null)}
                onCancel={() => setTarget(null)}
              />
            )}
          </PresenceModal>
        </div>
      );
    }

    const { container } = render(<Harness />);
    const editBtn = screen.getByRole('button', { name: 'edit-m1' });
    editBtn.focus();
    fireEvent.click(editBtn);

    const firstTextarea = screen.getByTestId('truncate-edit-textarea') as HTMLTextAreaElement;
    expect(document.activeElement).toBe(firstTextarea);
    fireEvent.change(firstTextarea, { target: { value: '放弃的旧草稿' } });
    expect(firstTextarea.value).toBe('放弃的旧草稿');

    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(container.querySelector('.ws2-dialog-scrim.leaving')).not.toBeNull();
    expect(document.activeElement).toBe(editBtn);

    // Reopen the exact same message before exit completes.
    fireEvent.click(editBtn);
    const reopenedTextarea = screen.getByTestId('truncate-edit-textarea') as HTMLTextAreaElement;
    expect(reopenedTextarea.value).toBe('原句内容');
    expect(document.activeElement).toBe(reopenedTextarea);
  });

  it('rework 2 CSS contracts: pinned toast close slot and unified non-shifting opacity-only waiting indicators', () => {
    const motionCss = fs.readFileSync(path.resolve(__dirname, 'motion.css'), 'utf8');
    const workstationCss = fs.readFileSync(path.resolve(__dirname, '../workstation/workstation.css'), 'utf8');
    const appCss = fs.readFileSync(path.resolve(__dirname, '../App.css'), 'utf8');
    const gateCss = fs.readFileSync(path.resolve(__dirname, '../LocalBackendGate.css'), 'utf8');

    // P1 & P2 [404]: Toast outer row never wraps and caps at 100%, close slot stays right, and long error codes wrap inside body.
    expect(workstationCss).toMatch(/\.ws2 \.ws2-toasts \.audio-error-toast\s*\{[^}]*flex-wrap:\s*nowrap[^}]*max-width:\s*min\(520px,\s*100%\)/);
    expect(workstationCss).toMatch(/\.ws2 \.ws2-toasts \.ws2-toast-body\s*\{[^}]*flex-wrap:\s*wrap/);
    expect(workstationCss).toMatch(/\.ws2 \.ws2-toasts \.audio-error-toast button\.ws2-toast-close\s*\{[^}]*flex:\s*none[^}]*margin-left:\s*auto/);
    const codeRule = workstationCss.match(/\.ws2-toast-code\s*\{[^}]*\}/)?.[0] ?? '';
    expect(codeRule).not.toContain('nowrap');
    expect(codeRule).toMatch(/white-space:\s*normal/);
    expect(codeRule).toMatch(/overflow-wrap:\s*anywhere/);

    // P2 T01/T02: Shared pure-opacity breathing keyframe without scale or bare ease-in-out.
    const breatheBlock = motionCss.match(/@keyframes amadeus-wait-breathe\s*\{[\s\S]*?\n\}/)?.[0] ?? '';
    expect(breatheBlock).toContain('opacity:');
    expect(breatheBlock).not.toMatch(/scale|transform/);

    expect(appCss).toMatch(/\.app-probe-dot\s*\{[^}]*animation:\s*amadeus-wait-breathe\s+[\d.]+s\s+var\(--ease-move\)\s+infinite/);
    expect(appCss).toMatch(/\.app-probe-copy\s*\{[^}]*position:\s*absolute[^}]*animation:\s*amadeus-fade-in/);
    expect(appCss).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.app-probe-dot\s*\{[^}]*animation:\s*none/);

    // The gate waits with the product's own mark (StartupWheels / ThinkingMark), still under reduced motion.
    expect(gateCss).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.ws2-gate-wheels \*\s*\{[^}]*animation:\s*none/);
    expect(gateCss).toMatch(/\.ws2-gate-copy\s*\{[^}]*position:\s*absolute[^}]*animation:\s*amadeus-fade-in/);
    expect(gateCss).not.toContain('ws2-gate-pulse');
    expect(gateCss).not.toContain('ease-in-out');
    expect(gateCss).not.toMatch(/scale\(/);
  });
});
