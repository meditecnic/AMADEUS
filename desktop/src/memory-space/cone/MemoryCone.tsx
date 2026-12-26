import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';

import { plateGeometry, type ChartModel } from '../chartCoordinates';
import { coneFrame } from './coneFrame';
import type { ChartSelection } from '../MemoryPlate';
import { FramePerf, perfSampleVisible } from '../renderCapability';
import type { Worldline } from '../types';
import { createConeRenderer, type ConeHandle, type ConeHover, type ConeView } from './coneRenderer';
import '../MemoryPlate.css';
import './MemoryCone.css';

export type ConeControls = {
  /** Camera up and the cone flat onto the disc; `done` when it is the plate. */
  toPlate: (done: () => void) => void;
  /** And back; `done` when the camera is home. */
  fromPlate: (done: () => void) => void;
};

export type MemoryConeProps = {
  model: ChartModel | null;
  width: number;
  height: number;
  selection: ChartSelection;
  focusTopic: string | null;
  reducedMotion: boolean;
  /** The first showing of this visit: the plate draws itself and sinks into the cone. */
  entering: boolean;
  /** A return visit: instead of the drawing, the cone fades in as the camera settles a few degrees (280 ms). */
  revisit?: boolean;
  /** Mounted flat under the plate, waiting for `fromPlate`. */
  startFlat?: boolean;
  /** Time the frames and give way to the plate when the machine is slow (not when the user chose 3D). */
  timed: boolean;
  worldline: Worldline;
  /** Kept alive behind the archive (out of sight, not unmounted). */
  hidden?: boolean;
  marks?: readonly string[];
  /** What the pointer is over, in words: a date and the first words said then. */
  describe?: (id: string) => { text: string; meta: string } | null;
  /** A point written out beside the cone on a leader, following it as the cone turns: the page you are on. */
  callout?: { id: string; date: string; title: string | null; line: string | null } | null;
  onEntered: () => void;
  onSelect: (selection: ChartSelection) => void;
  onOverview: () => void;
  /** The context could not be made. */
  onUnavailable: () => void;
  onContextLost: () => void;
  /** Two slow windows in a row. */
  onSlow: () => void;
};

function viewOf(props: MemoryConeProps): ConeView {
  return { selection: props.selection, focusTopic: props.focusTopic, marks: props.marks ?? [], reducedMotion: props.reducedMotion, hidden: Boolean(props.hidden) };
}

/** Dev builds only: `?slowgl=34` holds every drawn frame that long, to walk the slow-machine path on a fast one. */
function devSlowMs(): number {
  if (!import.meta.env.DEV || typeof location === 'undefined') return 0;
  const value = Number(new URLSearchParams(location.search).get('slowgl'));
  return Number.isFinite(value) && value > 0 ? value : 0;
}

export const MemoryCone = forwardRef<ConeControls, MemoryConeProps>(function MemoryCone(props, ref) {
  const { model, width, height } = props;
  const g = plateGeometry(width, height);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<ConeHandle | null>(null);
  const propsRef = useRef(props);
  propsRef.current = props;
  const [hover, setHover] = useState<ConeHover>(null);
  const modelRef = useRef<ChartModel | null>(null);
  const entranceStarted = useRef(false);
  const [returning, setReturning] = useState(false);

  // A rise asked for while a renderer was about to be replaced (StrictMode's replay) goes on with the new one.
  const rising = useRef<(() => void) | null>(null);

  useImperativeHandle(ref, () => ({
    toPlate: (done) => { if (handleRef.current) handleRef.current.toPlate(done); else done(); },
    fromPlate: (done) => {
      if (!handleRef.current) { done(); return; }
      const finish = () => { rising.current = null; done(); };
      rising.current = finish;
      handleRef.current.fromPlate(finish);
    },
  }), []);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return undefined;
    const perf = new FramePerf(performance.now());
    const created = createConeRenderer(host, {
      onSelect: (selection) => propsRef.current.onSelect(selection),
      onOverview: () => propsRef.current.onOverview(),
      onHover: setHover,
      onDrawn: ({ at, ms }) => {
        if (!propsRef.current.timed) return;
        const verdict = perf.push({ at, ms, visible: perfSampleVisible(document.visibilityState, document.hasFocus()), focused: document.hasFocus() });
        if (verdict === 'lower-tier') handleRef.current?.setTier(1);
        else if (verdict === 'to-plate') propsRef.current.onSlow();
      },
      onEntering: (entering) => { if (!entering) propsRef.current.onEntered(); },
      onContextLost: () => propsRef.current.onContextLost(),
    });
    if (!created.ok) { propsRef.current.onUnavailable(); return undefined; }
    handleRef.current = created.handle;
    created.handle.setSlow(devSlowMs());
    if (import.meta.env.DEV) (window as unknown as { __amadeusCone?: ConeHandle }).__amadeusCone = created.handle;
    return () => {
      if (import.meta.env.DEV) delete (window as unknown as { __amadeusCone?: ConeHandle }).__amadeusCone;
      created.handle.dispose();
      handleRef.current = null;
      // The next renderer starts with no model; StrictMode replays this effect with the same refs.
      modelRef.current = null;
      entranceStarted.current = false;
    };
  }, []);

  useEffect(() => {
    const handle = handleRef.current;
    if (!handle) return;
    handle.setWorldline(props.worldline === 'beta' ? 'beta' : 'steins_gate');
  }, [props.worldline]);

  useEffect(() => {
    const handle = handleRef.current;
    if (!handle) return;
    const size = { w: width, h: height, cx: g.cx, cy: g.cy, R: g.radius };
    if (modelRef.current !== model) {
      modelRef.current = model;
      handle.setModel(model, size);
      handle.setView(viewOf(props));
      if (model && props.startFlat) {
        handle.holdPlate();
        if (rising.current) handle.fromPlate(rising.current);
      } else if (model && props.entering && !entranceStarted.current) {
        entranceStarted.current = true;
        if (props.reducedMotion) props.onEntered();
        else if (props.revisit) { handle.revisit(); setReturning(true); props.onEntered(); }
        else handle.entrance();
      }
    } else {
      handle.resize(size);
    }
    // The view effect below carries selection, focus and marks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, width, height, g.cx, g.cy, g.radius]);

  useEffect(() => {
    handleRef.current?.setView(viewOf(props));
    // viewOf reads exactly these.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.selection, props.focusTopic, props.marks, props.reducedMotion, props.hidden]);

  useEffect(() => { if (!hover) return; setHover(null); }, [model]); // eslint-disable-line react-hooks/exhaustive-deps

  // The callout rides on its point: projected every frame while it is shown, written straight to the element.
  const calloutRef = useRef<HTMLDivElement | null>(null);
  const calloutId = props.callout?.id ?? null;
  const resting = Boolean(props.hidden);
  useEffect(() => {
    const el = calloutRef.current;
    if (!calloutId || !model || !el || resting) return undefined;
    const star = model.byId.get(calloutId);
    if (!star) { el.style.opacity = '0'; return undefined; }
    const p = coneFrame(model).pos(star.theta, star.phi);
    let raf = 0;
    let lx = Number.NaN;
    let ly = Number.NaN;
    const tick = () => {
      const handle = handleRef.current;
      if (handle) {
        const s = handle.project(p);
        if (!(Math.abs(s.x - lx) <= 0.25 && Math.abs(s.y - ly) <= 0.25) && Number.isFinite(s.x) && Number.isFinite(s.y)) {
          lx = s.x;
          ly = s.y;
          el.style.transform = `translate(${s.x.toFixed(1)}px, ${s.y.toFixed(1)}px)`;
          el.dataset.side = s.x > propsRef.current.width * 0.56 ? 'left' : 'right';
        }
      }
      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [calloutId, model, resting]);

  const tip = useMemo(() => {
    if (!hover || !model || hover.kind !== 'star') return null;
    const said = props.describe?.(hover.id);
    return said ? { x: hover.x, y: hover.y, ...said } : null;
    // describe reads the words of the same model.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hover, model]);

  return (
    <div className="memory-cone" data-testid="memory-cone" role="presentation">
      <div ref={hostRef} className={`c3-host${returning ? ' is-returning' : ''}`} />
      {props.callout ? (
        <div ref={calloutRef} className="c3-callout" data-testid="cone-callout" data-shown={!props.entering || undefined} aria-hidden="true">
          <svg className="lead" viewBox="0 -34 70 36" width="70" height="36"><path d="M0 0L22-30H66" pathLength={1} /></svg>
          <span className="dot" />
          <div className="card">
            <span className="date">{props.callout.date}</span>
            {props.callout.title ? <span className="title">「{props.callout.title}」</span> : null}
            {props.callout.line ? <span className="line">{props.callout.line}</span> : null}
          </div>
        </div>
      ) : null}
      {tip ? (
        <div className="c3-tip" data-testid="cone-hover" style={{ transform: `translate(${Math.round(tip.x + 14)}px, ${Math.round(tip.y - 46)}px)` }}>
          <p>{tip.text}</p>
          <p className="m">{tip.meta}</p>
        </div>
      ) : null}
    </div>
  );
});
