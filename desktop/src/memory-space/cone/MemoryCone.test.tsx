import { act, cleanup, render, screen } from '@testing-library/react';
import { createRef, StrictMode, useEffect, useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { plateGeometry } from '../chartCoordinates';
import { MemoryCone, type ConeControls, type MemoryConeProps } from './MemoryCone';
import { modelOf } from './coneFixtures';
import type { ConeCallbacks } from './coneRenderer';

const h = vi.hoisted(() => ({
  made: [] as Array<{ cb: ConeCallbacks; handle: Record<string, ReturnType<typeof vi.fn>> }>,
  fail: false,
  /** `fromPlate` waits for the test to finish it. */
  hold: false,
}));

vi.mock('./coneRenderer', () => ({
  createConeRenderer: (_host: HTMLElement, cb: ConeCallbacks) => {
    if (h.fail) return { ok: false, reason: 'nogl', error: 'x' };
    const handle = {
      setModel: vi.fn(), setWorldline: vi.fn(), setView: vi.fn(), resize: vi.fn(), setTier: vi.fn(), entrance: vi.fn(), holdPlate: vi.fn(),
      toPlate: vi.fn((done: () => void) => done()), fromPlate: vi.fn((done: () => void) => { if (!h.hold) done(); }), setSlow: vi.fn(), dispose: vi.fn(),
      project: vi.fn(() => ({ x: 120, y: 240, z: 0 })),
    };
    h.made.push({ cb, handle });
    return { ok: true, handle };
  },
}));

const model = modelOf(25);
const g = plateGeometry(1440, 840);
const props = (over: Partial<MemoryConeProps> = {}): MemoryConeProps => ({
  model, width: 1440, height: 840, selection: null, focusTopic: null, reducedMotion: false, entering: true, timed: true, worldline: 'steins_gate',
  marks: [], onEntered: vi.fn(), onSelect: vi.fn(), onOverview: vi.fn(), onUnavailable: vi.fn(), onContextLost: vi.fn(), onSlow: vi.fn(), ...over,
});
const latest = () => h.made[h.made.length - 1];

beforeEach(() => { h.made.length = 0; h.fail = false; h.hold = false; });
afterEach(() => cleanup());

describe('MemoryCone', () => {
  it('hands the renderer the model and the plate circle it is fitted to, and plays the entrance once', () => {
    const p = props();
    const { rerender } = render(<MemoryCone {...p} />);
    expect(latest().handle.setModel).toHaveBeenCalledWith(model, { w: 1440, h: 840, cx: g.cx, cy: g.cy, R: g.radius });
    expect(latest().handle.entrance).toHaveBeenCalledTimes(1);
    expect(latest().handle.setWorldline).toHaveBeenCalledWith('steins_gate');
    rerender(<MemoryCone {...p} width={1200} height={800} />);
    expect(latest().handle.resize).toHaveBeenCalledWith(expect.objectContaining({ w: 1200, h: 800 }));
    expect(latest().handle.entrance).toHaveBeenCalledTimes(1);
    expect(latest().handle.setModel).toHaveBeenCalledTimes(1);
  });

  it('gives the model to the renderer a replayed mount builds, not only to the first one (StrictMode)', () => {
    render(<StrictMode><MemoryCone {...props({ entering: false })} /></StrictMode>);
    expect(h.made.length).toBeGreaterThanOrEqual(2);
    expect(h.made[0].handle.dispose).toHaveBeenCalled();
    expect(latest().handle.setModel).toHaveBeenCalledWith(model, { w: 1440, h: 840, cx: g.cx, cy: g.cy, R: g.radius });
    expect(latest().handle.setView).toHaveBeenCalled();
  });

  it('plays the entrance on the replayed renderer too', () => {
    render(<StrictMode><MemoryCone {...props()} /></StrictMode>);
    expect(latest().handle.setModel).toHaveBeenCalledTimes(1);
    expect(latest().handle.entrance).toHaveBeenCalledTimes(1);
  });

  it('carries a rise asked for in the mounting commit over to the renderer that replaces the first (StrictMode)', () => {
    h.hold = true;
    const done = vi.fn();
    function Page() {
      const cone = useRef<ConeControls | null>(null);
      const asked = useRef(false);
      // the page is already mounted when it asks in the real app, so its own effect must not be replayed here
      useEffect(() => { if (asked.current) return; asked.current = true; cone.current?.fromPlate(done); }, []);
      return <MemoryCone ref={cone} {...props({ entering: false, startFlat: true })} />;
    }
    render(<StrictMode><Page /></StrictMode>);
    const newest = latest().handle;
    expect(h.made.length).toBeGreaterThanOrEqual(2);
    expect(newest.holdPlate).toHaveBeenCalledTimes(1);
    expect(newest.fromPlate).toHaveBeenCalledTimes(1);
    expect(done).not.toHaveBeenCalled();
    act(() => { (newest.fromPlate.mock.calls[0][0] as () => void)(); });
    expect(done).toHaveBeenCalledTimes(1);
  });

  it('tells the page when the entrance is over', () => {
    const p = props();
    render(<MemoryCone {...p} />);
    expect(p.onEntered).not.toHaveBeenCalled();
    act(() => latest().cb.onEntering(true));
    expect(p.onEntered).not.toHaveBeenCalled();
    act(() => latest().cb.onEntering(false));
    expect(p.onEntered).toHaveBeenCalledTimes(1);
  });

  it('plays no entrance when motion is reduced: the camera is simply there', () => {
    const p = props({ reducedMotion: true });
    render(<MemoryCone {...p} />);
    expect(latest().handle.entrance).not.toHaveBeenCalled();
    expect(p.onEntered).toHaveBeenCalledTimes(1);
  });

  it('waits flat under the plate, without an entrance, when it is mounted for a switch', () => {
    render(<MemoryCone {...props({ startFlat: true })} />);
    expect(latest().handle.holdPlate).toHaveBeenCalledTimes(1);
    expect(latest().handle.entrance).not.toHaveBeenCalled();
  });

  it('passes selection, focus and marks to the renderer whenever they change', () => {
    const p = props();
    const { rerender } = render(<MemoryCone {...p} />);
    const star = model.stars[3];
    rerender(<MemoryCone {...p} selection={{ kind: 'star', id: star.id }} focusTopic="t1" marks={[star.id]} />);
    expect(latest().handle.setView).toHaveBeenLastCalledWith({ selection: { kind: 'star', id: star.id }, focusTopic: 't1', marks: [star.id], reducedMotion: false, hidden: false });
  });

  it('forwards the renderer\'s clicks and lost contexts', () => {
    const p = props();
    render(<MemoryCone {...p} />);
    latest().cb.onSelect({ kind: 'soul' });
    latest().cb.onOverview();
    latest().cb.onContextLost();
    expect(p.onSelect).toHaveBeenCalledWith({ kind: 'soul' });
    expect(p.onOverview).toHaveBeenCalled();
    expect(p.onContextLost).toHaveBeenCalled();
  });

  it('says so when no context can be made', () => {
    h.fail = true;
    const p = props();
    render(<MemoryCone {...p} />);
    expect(p.onUnavailable).toHaveBeenCalledTimes(1);
  });

  it('describes a hovered point in the words the page gives it, and says nothing for a point it has no words for', () => {
    const star = model.stars[2];
    render(<MemoryCone {...props({ describe: (id) => (id === star.id ? { text: '只洗一张就选甲。', meta: '10/27 · 17:00' } : null) })} />);
    act(() => latest().cb.onHover({ kind: 'star', id: star.id, x: 300, y: 200 }));
    expect(screen.getByTestId('cone-hover')).toHaveTextContent('只洗一张就选甲。');
    expect(screen.getByTestId('cone-hover')).toHaveTextContent('10/27 · 17:00');
    act(() => latest().cb.onHover({ kind: 'star', id: model.stars[3].id, x: 300, y: 200 }));
    expect(screen.queryByTestId('cone-hover')).toBeNull();
    act(() => latest().cb.onHover({ kind: 'cell', key: 'x', group: 'y', x: 300, y: 200 }));
    expect(screen.queryByTestId('cone-hover')).toBeNull();
  });

  it('writes the point of the page out beside the cone, only once the cone has finished drawing itself', () => {
    const callout = { id: model.stars[4].id, date: '10/27', title: '两张相纸', line: '只洗一张就选甲。' };
    const { rerender } = render(<MemoryCone {...props({ callout })} />);
    const note = screen.getByTestId('cone-callout');
    expect(note).toHaveTextContent('10/27');
    expect(note).toHaveTextContent('「两张相纸」');
    expect(note).toHaveTextContent('只洗一张就选甲。');
    expect(note).not.toHaveAttribute('data-shown');
    rerender(<MemoryCone {...props({ callout, entering: false })} />);
    expect(screen.getByTestId('cone-callout')).toHaveAttribute('data-shown');
    rerender(<MemoryCone {...props({ callout: null, entering: false })} />);
    expect(screen.queryByTestId('cone-callout')).toBeNull();
  });

  it('lowers the pixel ratio after one slow window and gives way to the plate after the second', () => {
    const p = props();
    render(<MemoryCone {...p} />);
    let at = performance.now() + 1600;
    const feed = (seconds: number, ms: number) => { for (let i = 0; i < (seconds * 1000) / ms; i += 1) { at += ms; latest().cb.onDrawn({ at, ms }); } };
    vi.spyOn(document, 'hasFocus').mockReturnValue(true);
    feed(5.5, 40);
    expect(latest().handle.setTier).toHaveBeenCalledWith(1);
    expect(p.onSlow).not.toHaveBeenCalled();
    feed(5.5, 40);
    expect(p.onSlow).toHaveBeenCalledTimes(1);
  });

  it('does not time the frames of a cone the user asked for', () => {
    const p = props({ timed: false });
    render(<MemoryCone {...p} />);
    vi.spyOn(document, 'hasFocus').mockReturnValue(true);
    let at = performance.now() + 1600;
    for (let i = 0; i < 400; i += 1) { at += 40; latest().cb.onDrawn({ at, ms: 40 }); }
    expect(latest().handle.setTier).not.toHaveBeenCalled();
    expect(p.onSlow).not.toHaveBeenCalled();
  });

  it('lets the page flatten and raise the cone, and lets go of the renderer when it leaves', () => {
    const ref = createRef<ConeControls>();
    const { unmount } = render(<MemoryCone ref={ref} {...props()} />);
    const done = vi.fn();
    ref.current!.toPlate(done);
    ref.current!.fromPlate(done);
    expect(done).toHaveBeenCalledTimes(2);
    expect(latest().handle.toPlate).toHaveBeenCalled();
    expect(latest().handle.fromPlate).toHaveBeenCalled();
    const handle = latest().handle;
    unmount();
    expect(handle.dispose).toHaveBeenCalledTimes(1);
  });
});
