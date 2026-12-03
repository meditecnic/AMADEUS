import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SIDE_WIDTH_KEY, SideColumn, SideGrip, loadSideWidth } from './SideGrip';

/* The workstation root as the grip sees it: a stage whose width the list must never take. */
function makeRoot(stageWidth: number) {
  const root = document.createElement('div');
  const stage = document.createElement('section');
  stage.className = 'ws2-stage';
  stage.getBoundingClientRect = () => ({ width: stageWidth } as DOMRect);
  root.appendChild(stage);
  document.body.appendChild(root);
  return root;
}

function setup({ width = 256, collapsed = false, innerWidth = 1920, stage = 641 } = {}) {
  vi.stubGlobal('innerWidth', innerWidth);
  const root = makeRoot(stage);
  root.style.setProperty('--ws-side-w', `${width}px`);
  const onWidth = vi.fn();
  const onCollapsed = vi.fn();
  const onResizing = vi.fn();
  const view = (props: { collapsed?: boolean; inert?: boolean } = {}) => (
    <SideGrip root={root} width={width} collapsed={props.collapsed ?? collapsed} inert={props.inert}
      onWidth={onWidth} onCollapsed={onCollapsed} onResizing={onResizing} />
  );
  const { rerender } = render(view());
  const grip = screen.getByRole('separator', { name: '调整会话栏宽度' });
  const live = () => root.style.getPropertyValue('--ws-side-w');
  return { root, grip, live, onWidth, onCollapsed, onResizing, rerender: (p: { collapsed?: boolean; inert?: boolean }) => rerender(view(p)) };
}

const press = (grip: HTMLElement, x: number, pointerId = 1) => fireEvent.pointerDown(grip, { button: 0, pointerId, clientX: x });
const move = (grip: HTMLElement, x: number, pointerId = 1) => fireEvent.pointerMove(grip, { pointerId, clientX: x });
const lift = (grip: HTMLElement, x: number, pointerId = 1) => fireEvent.pointerUp(grip, { pointerId, clientX: x });

describe('SideGrip (audit #6)', () => {
  beforeEach(() => {
    localStorage.clear();
    HTMLElement.prototype.setPointerCapture = vi.fn();
  });
  afterEach(() => {
    cleanup();
    document.body.innerHTML = '';
    vi.unstubAllGlobals();
  });

  it('is a keyboard separator: arrows step 16px (Shift 48px), Home/End reach the bounds, Enter restores 256px', () => {
    const { grip, onWidth } = setup({ width: 300 });
    expect(grip).toHaveAttribute('aria-orientation', 'vertical');
    expect(grip).toHaveAttribute('tabindex', '0');
    expect(grip).toHaveAttribute('aria-valuemin', '200');
    expect(grip).toHaveAttribute('aria-valuemax', '420');
    expect(grip).toHaveAttribute('aria-valuenow', '300');
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    fireEvent.keyDown(grip, { key: 'ArrowLeft', shiftKey: true });
    fireEvent.keyDown(grip, { key: 'Home' });
    fireEvent.keyDown(grip, { key: 'End' });
    fireEvent.keyDown(grip, { key: 'Enter' });
    expect(onWidth.mock.calls).toEqual([[316, true], [252, true], [200, true], [420, true], [256, true]]);
  });

  it('opens the rail at 256px on Enter and ignores the arrows there', () => {
    const { grip, onWidth, onCollapsed } = setup({ width: 340, collapsed: true });
    expect(grip).toHaveAttribute('aria-valuetext', '已收起');
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    expect(onWidth).not.toHaveBeenCalled();
    fireEvent.keyDown(grip, { key: 'Enter' });
    expect(onWidth).toHaveBeenCalledWith(256, true);
    expect(onCollapsed).toHaveBeenCalledWith(false);
  });

  it('follows the pointer 1:1 while dragging and settles on release', () => {
    const { grip, live, onWidth, onResizing } = setup();
    press(grip, 256);
    expect(onResizing).toHaveBeenLastCalledWith(true);
    move(grip, 300);
    expect(live()).toBe('300px');
    move(grip, 357);
    expect(live()).toBe('357px');
    expect(onWidth).not.toHaveBeenCalled();
    lift(grip, 357);
    expect(onResizing).toHaveBeenLastCalledWith(false);
    // Already there: nothing left to ease.
    expect(onWidth).toHaveBeenCalledWith(357, false);
  });

  it('stops at 420px however far it is dragged', () => {
    const { grip, live, onWidth } = setup({ innerWidth: 2560 });
    press(grip, 256);
    move(grip, 900);
    expect(live()).toBe('420px');
    lift(grip, 900);
    expect(onWidth).toHaveBeenCalledWith(420, false);
  });

  it('keeps the stage and 480px of reading column when the window is narrow', () => {
    // 1500 - 641 (stage) - 480 = 379.
    const narrow = setup({ innerWidth: 1500 });
    expect(narrow.grip).toHaveAttribute('aria-valuemax', '379');
    press(narrow.grip, 256);
    move(narrow.grip, 500);
    expect(narrow.live()).toBe('379px');
    lift(narrow.grip, 500);
    expect(narrow.onWidth).toHaveBeenCalledWith(379, false);
    cleanup();
    // Where even the default does not leave 480px, the default stays as it was and cannot be widened.
    const tight = setup({ innerWidth: 1240, width: 400 });
    expect(tight.grip).toHaveAttribute('aria-valuemax', '256');
    expect(tight.grip).toHaveAttribute('aria-valuenow', '256');
    // Already at the bound: the remembered 400px stays for a wider window.
    fireEvent.keyDown(tight.grip, { key: 'ArrowRight' });
    fireEvent.keyDown(tight.grip, { key: 'End' });
    expect(tight.onWidth).not.toHaveBeenCalled();
    fireEvent.keyDown(tight.grip, { key: 'ArrowLeft' });
    expect(tight.onWidth).toHaveBeenCalledWith(240, true);
  });

  it('stops at 200px and folds only once the pointer is over the rail, keeping the remembered width (#467)', () => {
    const { grip, live, onWidth, onCollapsed, onResizing, rerender } = setup({ width: 300 });
    press(grip, 300);
    move(grip, 150);
    expect(live()).toBe('200px');
    // Pushed on toward the rail the edge holds still: no jump to the rail, no clipped list.
    move(grip, 60);
    expect(live()).toBe('200px');
    expect(onCollapsed).not.toHaveBeenCalled();
    move(grip, 59);
    expect(onCollapsed).toHaveBeenCalledWith(true);
    expect(onResizing).toHaveBeenLastCalledWith(false);
    // The list folds at the width it had, so nothing in it reflows on the way.
    expect(live()).toBe('200px');
    rerender({ collapsed: true });
    lift(grip, 40);
    expect(onWidth).not.toHaveBeenCalled();
    // Opened again from the header: the remembered width, not the one the drag left.
    rerender({ collapsed: false });
    expect(live()).toBe('300px');
  });

  it('settles at 200px when let go short of the fold line, with no spring', () => {
    const { grip, live, onWidth, onCollapsed } = setup();
    press(grip, 256);
    move(grip, 120);
    lift(grip, 120);
    expect(onCollapsed).not.toHaveBeenCalled();
    expect(onWidth).toHaveBeenCalledWith(200, false);
    expect(live()).toBe('200px');
  });

  it('pulls the list out of the rail at the first 4px and goes on sizing it in the same drag (#467)', () => {
    const { grip, live, onWidth, onCollapsed, onResizing, rerender } = setup({ width: 330, collapsed: true });
    press(grip, 60);
    move(grip, 64);
    expect(onCollapsed).not.toHaveBeenCalled();
    move(grip, 65);
    expect(onCollapsed).toHaveBeenCalledWith(false);
    expect(onResizing).toHaveBeenLastCalledWith(true);
    // Open at once at the minimum under the pointer, not at the remembered 330px.
    expect(live()).toBe('200px');
    rerender({ collapsed: false });
    move(grip, 250);
    expect(live()).toBe('250px');
    lift(grip, 250);
    expect(onResizing).toHaveBeenLastCalledWith(false);
    expect(onWidth).toHaveBeenCalledWith(250, false);
    expect(live()).toBe('250px');
  });

  it('catches the pointer over the opening time, then follows it 1:1', () => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] });
    try {
      const { root, grip, live, onWidth, rerender } = setup({ width: 330, collapsed: true });
      root.style.setProperty('--ws-side-in', '160ms');
      press(grip, 60);
      move(grip, 300);
      // Starts from the rail it was, not at the pointer.
      expect(live()).toBe('60px');
      rerender({ collapsed: false });
      act(() => { vi.advanceTimersByTime(48); });
      const mid = parseFloat(live());
      expect(mid).toBeGreaterThan(60);
      expect(mid).toBeLessThan(300);
      // Moves during the catch-up retarget it.
      move(grip, 320);
      act(() => { vi.advanceTimersByTime(160); });
      expect(live()).toBe('320px');
      move(grip, 280);
      expect(live()).toBe('280px');
      lift(grip, 280);
      expect(onWidth).toHaveBeenCalledWith(280, false);
      // Let go mid catch-up, the rest eases. (The parent here keeps width at 330px, so the edge is there.)
      onWidth.mockClear();
      press(grip, 330);
      move(grip, 59);
      rerender({ collapsed: true });
      move(grip, 300);
      rerender({ collapsed: false });
      lift(grip, 300);
      expect(onWidth).toHaveBeenCalledWith(300, true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('the same drag folds the list and pulls it back out', () => {
    const { grip, live, onWidth, onCollapsed, rerender } = setup({ width: 300 });
    press(grip, 300);
    move(grip, 40);
    expect(onCollapsed).toHaveBeenLastCalledWith(true);
    rerender({ collapsed: true });
    move(grip, 62);
    expect(onCollapsed).toHaveBeenCalledTimes(1);
    move(grip, 120);
    expect(onCollapsed).toHaveBeenLastCalledWith(false);
    rerender({ collapsed: false });
    move(grip, 280);
    expect(live()).toBe('280px');
    lift(grip, 280);
    expect(onWidth).toHaveBeenCalledWith(280, false);
  });

  it('a press that never moves leaves the remembered width alone', () => {
    const { grip, onWidth, onCollapsed } = setup({ width: 400, innerWidth: 1500 });
    press(grip, 379);
    lift(grip, 379);
    expect(onWidth).not.toHaveBeenCalled();
    expect(onCollapsed).not.toHaveBeenCalled();
  });

  it('double-click restores 256px, opening the rail too', () => {
    const open = setup({ width: 380 });
    fireEvent.doubleClick(open.grip);
    expect(open.onWidth).toHaveBeenCalledWith(256, true);
    expect(open.onCollapsed).not.toHaveBeenCalled();
    cleanup();
    const rail = setup({ width: 380, collapsed: true });
    fireEvent.doubleClick(rail.grip);
    expect(rail.onWidth).toHaveBeenCalledWith(256, true);
    expect(rail.onCollapsed).toHaveBeenCalledWith(false);
    cleanup();
    // At 256px already the width is written again but nothing moves, so nothing waits on a move to end.
    const same = setup();
    fireEvent.doubleClick(same.grip);
    fireEvent.keyDown(same.grip, { key: 'Enter' });
    expect(same.onWidth.mock.calls).toEqual([[256, false], [256, false]]);
  });

  it('reads the remembered width within its bounds', () => {
    expect(loadSideWidth()).toBe(256);
    localStorage.setItem(SIDE_WIDTH_KEY, '333');
    expect(loadSideWidth()).toBe(333);
    localStorage.setItem(SIDE_WIDTH_KEY, '9000');
    expect(loadSideWidth()).toBe(420);
    localStorage.setItem(SIDE_WIDTH_KEY, '12');
    expect(loadSideWidth()).toBe(200);
  });

  it('starts a drag and the keys from the width the narrowed window shows, and keeps the remembered width', () => {
    // Widened to 420px at 1920, then the window narrows to 1240 with no render in between: 256px shows.
    const { grip, live, onWidth } = setup({ width: 420 });
    vi.stubGlobal('innerWidth', 1240);
    press(grip, 256);
    move(grip, 240);
    expect(live()).toBe('240px');
    move(grip, 300);
    expect(live()).toBe('256px');
    lift(grip, 300);
    // Pushed against the bound and let go: nothing chosen, the column goes back to following the remembered 420px.
    expect(onWidth).not.toHaveBeenCalled();
    expect(live()).toBe('420px');
    press(grip, 256);
    move(grip, 230);
    lift(grip, 230);
    expect(onWidth).toHaveBeenCalledWith(230, false);
    onWidth.mockClear();
    fireEvent.keyDown(grip, { key: 'ArrowLeft' });
    expect(onWidth).toHaveBeenCalledWith(240, true);
  });

  it('a lost capture or cancelled pointer drops the preview without settling anything', () => {
    const { grip, live, onWidth, onCollapsed, onResizing } = setup();
    press(grip, 256);
    move(grip, 350);
    expect(live()).toBe('350px');
    fireEvent.lostPointerCapture(grip, { pointerId: 1 });
    expect(onResizing).toHaveBeenLastCalledWith(false);
    expect(live()).toBe('256px');
    move(grip, 400);
    lift(grip, 400);
    expect(live()).toBe('256px');
    press(grip, 256);
    move(grip, 100);
    expect(live()).toBe('200px');
    fireEvent.pointerCancel(grip, { pointerId: 1 });
    expect(live()).toBe('256px');
    expect(onWidth).not.toHaveBeenCalled();
    expect(onCollapsed).not.toHaveBeenCalled();
  });

  it('follows only the pointer that started the drag', () => {
    const { grip, live, onWidth, onResizing } = setup();
    press(grip, 256, 1);
    press(grip, 500, 2);
    expect(onResizing).toHaveBeenCalledTimes(1);
    move(grip, 300, 1);
    move(grip, 380, 2);
    expect(live()).toBe('300px');
    lift(grip, 380, 2);
    fireEvent.lostPointerCapture(grip, { pointerId: 2 });
    expect(onResizing).toHaveBeenLastCalledWith(true);
    lift(grip, 300, 1);
    expect(onWidth).toHaveBeenCalledWith(300, false);
  });

  it('ends a drag when the list folds from elsewhere or the page is covered', () => {
    const folded = setup();
    press(folded.grip, 256);
    move(folded.grip, 330);
    folded.rerender({ collapsed: true });
    expect(folded.onResizing).toHaveBeenLastCalledWith(false);
    expect(folded.live()).toBe('256px');
    lift(folded.grip, 330);
    expect(folded.onWidth).not.toHaveBeenCalled();
    cleanup();
    const covered = setup();
    press(covered.grip, 256);
    move(covered.grip, 120);
    covered.rerender({ inert: true });
    expect(covered.onResizing).toHaveBeenLastCalledWith(false);
    expect(covered.live()).toBe('256px');
    lift(covered.grip, 120);
    expect(covered.onCollapsed).not.toHaveBeenCalled();
  });

  it('ends a drag from the rail when the list opens from elsewhere', () => {
    const { grip, live, onWidth, onCollapsed, onResizing, rerender } = setup({ width: 330, collapsed: true });
    press(grip, 60);
    rerender({ collapsed: false });
    expect(onResizing).toHaveBeenLastCalledWith(false);
    expect(live()).toBe('330px');
    move(grip, 250);
    lift(grip, 250);
    expect(onCollapsed).not.toHaveBeenCalled();
    expect(onWidth).not.toHaveBeenCalled();
  });

  it('drops a drag from the rail once the window narrows past the breakpoint, without opening the drawer', () => {
    const { grip, live, onWidth, onCollapsed, onResizing } = setup({ width: 330, collapsed: true });
    press(grip, 60);
    vi.stubGlobal('innerWidth', 1180);
    move(grip, 270);
    expect(onResizing).toHaveBeenLastCalledWith(false);
    expect(live()).toBe('330px');
    move(grip, 300);
    lift(grip, 300);
    expect(onCollapsed).not.toHaveBeenCalled();
    expect(onWidth).not.toHaveBeenCalled();
  });

  it('ignores the keys and a double-click while a drag holds the column', () => {
    const { grip, onWidth, onCollapsed } = setup({ width: 200 });
    press(grip, 200);
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    fireEvent.keyDown(grip, { key: 'Enter' });
    fireEvent.doubleClick(grip);
    lift(grip, 200);
    expect(onWidth).not.toHaveBeenCalled();
    expect(onCollapsed).not.toHaveBeenCalled();
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    expect(onWidth).toHaveBeenCalledWith(216, true);
  });
});

// jsdom has no AnimationEvent, so React listens for the prefixed name there (browsers send 'animationend').
function animationEnd(el: Element, animationName: string) {
  const event = new Event('webkitAnimationEnd', { bubbles: true });
  Object.defineProperty(event, 'animationName', { value: animationName });
  fireEvent(el, event);
}

describe('SideColumn: folding and opening is one short move (#467)', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    delete (HTMLElement.prototype as { getAnimations?: unknown }).getAnimations;
  });

  function column({ collapsed = false, reduced = false, innerWidth = 1920 } = {}) {
    vi.stubGlobal('innerWidth', innerWidth);
    const view = (c: boolean) => (
      <SideColumn collapsed={c} reduced={reduced} list={(rail) => <p>{rail ? 'rail' : 'list'}</p>} />
    );
    const { rerender } = render(view(collapsed));
    const nav = screen.getByRole('navigation', { name: '会话' });
    const pane = nav.firstElementChild as HTMLElement;
    return { nav, pane, set: (c: boolean) => rerender(view(c)) };
  }

  it('keeps the open list in the closing column until its fade ends, then fades the rail in', () => {
    const { nav, pane, set } = column();
    expect(nav).not.toHaveAttribute('data-side-motion');
    set(true);
    expect(nav).toHaveAttribute('data-side-motion', 'fold');
    expect(screen.getByText('list')).toBeInTheDocument();
    expect(pane).toHaveAttribute('inert');
    expect(pane).toHaveAttribute('data-reduced-fade', 'out');
    expect(nav).toHaveAttribute('data-reduced-fade', 'out');
    // A fade that was cut short does not end the fold.
    animationEnd(pane, 'ws2-pane-in');
    expect(nav).toHaveAttribute('data-side-motion', 'fold');
    // Nor does a row's own animation inside it.
    animationEnd(screen.getByText('list'), 'ws2-pane-out');
    expect(nav).toHaveAttribute('data-side-motion', 'fold');
    animationEnd(pane, 'ws2-pane-out');
    expect(nav).toHaveAttribute('data-side-motion', 'rail');
    expect(screen.getByText('rail')).toBeInTheDocument();
    expect(pane).not.toHaveAttribute('inert');
    expect(pane).toHaveAttribute('data-reduced-fade', 'in');
    animationEnd(pane, 'ws2-rail-in');
    expect(nav).not.toHaveAttribute('data-side-motion');
    expect(pane).not.toHaveAttribute('data-reduced-fade');
    set(false);
    expect(nav).toHaveAttribute('data-side-motion', 'open');
    expect(screen.getByText('list')).toBeInTheDocument();
    expect(nav).toHaveAttribute('data-reduced-fade', 'in');
    animationEnd(pane, 'ws2-pane-in');
    expect(nav).not.toHaveAttribute('data-side-motion');
  });

  it('settles even if a fade never reports its end', () => {
    vi.useFakeTimers();
    const { nav, set } = column();
    set(true);
    act(() => { vi.advanceTimersByTime(400); });
    expect(nav).toHaveAttribute('data-side-motion', 'rail');
    expect(screen.getByText('rail')).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(400); });
    expect(nav).not.toHaveAttribute('data-side-motion');
  });

  it('under reduced motion a wide window goes straight to the rail; the drawer still fades away', () => {
    const wide = column({ reduced: true });
    wide.set(true);
    expect(wide.nav).toHaveAttribute('data-side-motion', 'rail');
    expect(screen.getByText('rail')).toBeInTheDocument();
    cleanup();
    const narrow = column({ reduced: true, innerWidth: 1180 });
    narrow.set(true);
    expect(narrow.nav).toHaveAttribute('data-side-motion', 'fold');
    expect(narrow.nav).toHaveAttribute('data-reduced-fade', 'out');
  });

  it("lands the list with the column: the rows' arrival cascade is finished, the pane's own fade is not", () => {
    const made: { animationName: string; finish: ReturnType<typeof vi.fn> }[] = [];
    (HTMLElement.prototype as { getAnimations?: unknown }).getAnimations = vi.fn(() => {
      made.length = 0;
      for (const animationName of ['ws2-pane-in', 'ws2-side-in', 'ws2-node-in', 'ws2-spine']) made.push({ animationName, finish: vi.fn() });
      return made;
    });
    const { set } = column({ collapsed: true });
    set(false);
    expect(made.map((a) => [a.animationName, a.finish.mock.calls.length])).toEqual([
      ['ws2-pane-in', 0], ['ws2-side-in', 1], ['ws2-node-in', 1], ['ws2-spine', 1],
    ]);
  });
});
