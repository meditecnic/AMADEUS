import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SIDE_WIDTH_KEY, SideGrip, loadSideWidth } from './SideGrip';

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
  render(
    <SideGrip root={root} width={width} collapsed={collapsed} onWidth={onWidth} onCollapsed={onCollapsed} onResizing={onResizing} />,
  );
  const grip = screen.getByRole('separator', { name: '调整会话栏宽度' });
  const live = () => root.style.getPropertyValue('--ws-side-w');
  return { root, grip, live, onWidth, onCollapsed, onResizing };
}

const press = (grip: HTMLElement, x: number) => fireEvent.pointerDown(grip, { button: 0, pointerId: 1, clientX: x });
const move = (grip: HTMLElement, x: number) => fireEvent.pointerMove(grip, { pointerId: 1, clientX: x });
const lift = (grip: HTMLElement, x: number) => fireEvent.pointerUp(grip, { pointerId: 1, clientX: x });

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
    expect(onWidth.mock.calls.map(([w]) => w)).toEqual([316, 252, 200, 420, 256]);
  });

  it('opens the rail at 256px on Enter and ignores the arrows there', () => {
    const { grip, onWidth, onCollapsed } = setup({ width: 340, collapsed: true });
    expect(grip).toHaveAttribute('aria-valuetext', '已收起');
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    expect(onWidth).not.toHaveBeenCalled();
    fireEvent.keyDown(grip, { key: 'Enter' });
    expect(onWidth).toHaveBeenCalledWith(256);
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
    expect(onWidth).toHaveBeenCalledWith(357);
  });

  it('stops at 420px however far it is dragged', () => {
    const { grip, live, onWidth } = setup({ innerWidth: 2560 });
    press(grip, 256);
    move(grip, 900);
    expect(live()).toBe('420px');
    lift(grip, 900);
    expect(onWidth).toHaveBeenCalledWith(420);
  });

  it('keeps the stage and 480px of reading column when the window is narrow', () => {
    // 1500 - 641 (stage) - 480 = 379.
    const narrow = setup({ innerWidth: 1500 });
    expect(narrow.grip).toHaveAttribute('aria-valuemax', '379');
    press(narrow.grip, 256);
    move(narrow.grip, 500);
    expect(narrow.live()).toBe('379px');
    lift(narrow.grip, 500);
    expect(narrow.onWidth).toHaveBeenCalledWith(379);
    cleanup();
    // Where even the default does not leave 480px, the default stays as it was and cannot be widened.
    const tight = setup({ innerWidth: 1240, width: 400 });
    expect(tight.grip).toHaveAttribute('aria-valuemax', '256');
    expect(tight.grip).toHaveAttribute('aria-valuenow', '256');
    fireEvent.keyDown(tight.grip, { key: 'ArrowRight' });
    expect(tight.onWidth).toHaveBeenCalledWith(256);
  });

  it('previews the rail past 140px, folds on release and keeps the remembered width', () => {
    const { grip, live, onWidth, onCollapsed } = setup({ width: 300 });
    press(grip, 300);
    move(grip, 139);
    expect(live()).toBe('60px');
    move(grip, 150);
    expect(live()).toBe('150px');
    move(grip, 120);
    expect(live()).toBe('60px');
    expect(onCollapsed).not.toHaveBeenCalled();
    lift(grip, 120);
    expect(onCollapsed).toHaveBeenCalledWith(true);
    expect(onWidth).not.toHaveBeenCalled();
    expect(live()).toBe('300px');
  });

  it('springs back to 200px when let go between 140px and 200px', () => {
    const { grip, live, onWidth, onCollapsed } = setup();
    press(grip, 256);
    move(grip, 160);
    expect(live()).toBe('160px');
    lift(grip, 160);
    expect(onCollapsed).not.toHaveBeenCalled();
    expect(onWidth).toHaveBeenCalledWith(200);
    expect(live()).toBe('200px');
  });

  it('pulls the list out of the rail at its remembered width once a drag passes 160px', () => {
    const { grip, live, onWidth, onCollapsed, onResizing } = setup({ width: 330, collapsed: true });
    press(grip, 60);
    move(grip, 160);
    expect(onCollapsed).not.toHaveBeenCalled();
    move(grip, 161);
    expect(onCollapsed).toHaveBeenCalledWith(false);
    expect(onResizing).toHaveBeenLastCalledWith(false);
    move(grip, 250);
    lift(grip, 250);
    expect(onWidth).not.toHaveBeenCalled();
    expect(live()).toBe('330px');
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
    expect(open.onWidth).toHaveBeenCalledWith(256);
    expect(open.onCollapsed).not.toHaveBeenCalled();
    cleanup();
    const rail = setup({ width: 380, collapsed: true });
    fireEvent.doubleClick(rail.grip);
    expect(rail.onWidth).toHaveBeenCalledWith(256);
    expect(rail.onCollapsed).toHaveBeenCalledWith(false);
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
});
