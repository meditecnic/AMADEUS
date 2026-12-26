import { useCallback, useEffect, useLayoutEffect, useRef, type PointerEvent } from 'react';
import type { Worldline } from '../types';
import { draw, type Mark, type Placed, type Scene } from './draw';
import { under, yawFacing, type Shape, type Span } from './geometry';

/** Where the figure stands, in the sheet's own pixels. */
export type Seat = { x: number; y: number; width: number; height: number };

type Pose = Shape & { far: number };
const KEYS: ReadonlyArray<keyof Pose> = ['cx', 'cy', 'radius', 'height', 'tilt', 'yaw', 'far'];

/** Fits the whole funnel, rim and all, into a seat. */
function poseIn(seat: Seat, far: boolean): Omit<Pose, 'yaw'> {
  const tilt = far ? .26 : .2;
  const margin = far ? 46 : 12;
  const radius = Math.max(40, Math.min((seat.width - margin * 2) / 2, (seat.height - margin * 2) / (1.36 + tilt)));
  const height = radius * 1.36;
  const top = seat.y + (seat.height - height - radius * tilt) / 2;
  return { cx: seat.x + seat.width / 2, cy: top + radius * tilt + height, radius, height, tilt, far: far ? 1 : 0 };
}

export function Funnel({ width, height, seat, far, span, marks, here, held, hover, lit, worldline, reduced, onHover, onPick }: {
  width: number;
  height: number;
  seat: Seat;
  far: boolean;
  span: Span;
  marks: readonly Mark[];
  here: number | null;
  held: number | null;
  hover: string | null;
  lit: ReadonlySet<string> | null;
  worldline: Worldline;
  reduced: boolean;
  onHover: (key: string | null) => void;
  /** Everything under the pointer, nearest first: more than one means they lie over each other. */
  onPick: (keys: string[]) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pose = useRef<Pose | null>(null);
  const speed = useRef<Record<keyof Pose, number>>({ cx: 0, cy: 0, radius: 0, height: 0, tilt: 0, yaw: 0, far: 0 });
  const goal = useRef<Pose | null>(null);
  const placed = useRef<Placed[]>([]);
  const frame = useRef(0);
  const drag = useRef<{ x: number; yaw: number; moved: boolean } | null>(null);
  const scene = useRef<Omit<Scene, 'far'>>({ span, marks, here, hover, held, lit });
  scene.current = { span, marks, here, hover, held, lit };
  const box = useRef({ width, height, worldline });
  box.current = { width, height, worldline };

  const paint = useCallback(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext?.('2d');
    if (!canvas || !ctx || !pose.current) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const [w, h] = [Math.round(box.current.width * dpr), Math.round(box.current.height * dpr)];
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    placed.current = draw(ctx, box.current.width, box.current.height, dpr, pose.current, { ...scene.current, far: pose.current.far }, box.current.worldline);
  }, []);

  /** Runs only while something has yet to come to rest. β swings a little past before it settles. */
  const run = useCallback(() => {
    if (frame.current) return;
    let then = performance.now();
    const step = (now: number) => {
      const dt = Math.min(.032, Math.max(.001, (now - then) / 1000));
      then = now;
      const [mine, want] = [pose.current, goal.current];
      let still = true;
      if (mine && want) {
        const omega = box.current.worldline === 'beta' ? 11 : 13.5;
        const damping = box.current.worldline === 'beta' ? .84 : 1;
        for (const key of KEYS) {
          const pull = (want[key] - mine[key]) * omega * omega - 2 * damping * omega * speed.current[key];
          speed.current[key] += pull * dt;
          mine[key] += speed.current[key] * dt;
          const unit = key === 'yaw' || key === 'far' || key === 'tilt' ? .0008 : .08;
          if (Math.abs(want[key] - mine[key]) > unit || Math.abs(speed.current[key]) > unit * 8) still = false;
          else { mine[key] = want[key]; speed.current[key] = 0; }
        }
      }
      paint();
      frame.current = still ? 0 : requestAnimationFrame(step);
    };
    frame.current = requestAnimationFrame(step);
  }, [paint]);

  useEffect(() => () => { cancelAnimationFrame(frame.current); frame.current = 0; }, []);

  const facing = far ? Math.PI * .5 : Math.PI * .66;
  useLayoutEffect(() => {
    const base = poseIn(seat, far);
    const from = goal.current?.yaw ?? 0;
    const yaw = here === null ? from : yawFacing(here, facing, from);
    goal.current = { ...base, yaw };
    if (!pose.current || reduced) { pose.current = { ...goal.current }; for (const key of KEYS) speed.current[key] = 0; paint(); return; }
    run();
  }, [seat.x, seat.y, seat.width, seat.height, far, here, facing, reduced, paint, run]); // eslint-disable-line react-hooks/exhaustive-deps

  // Anything else that changes what is drawn, without moving it.
  useLayoutEffect(() => { if (!frame.current) paint(); }, [paint, width, height, span, marks, held, hover, lit, worldline]);
  // Its numerals are the sheet's own type, which may land after the first frame.
  useEffect(() => { let live = true; void document.fonts?.ready.then(() => { if (live) paint(); }); return () => { live = false; }; }, [paint]);

  const where = (event: PointerEvent) => {
    const box = canvasRef.current!.getBoundingClientRect();
    return under(placed.current, event.clientX - box.left, event.clientY - box.top);
  };
  return (
    <canvas
      ref={canvasRef}
      className="mf"
      aria-hidden="true"
      data-far={far || undefined}
      style={{ width, height }}
      onPointerDown={(event) => {
        if (!far || event.button !== 0 || !goal.current) return;
        event.currentTarget.setPointerCapture?.(event.pointerId);
        drag.current = { x: event.clientX, yaw: goal.current.yaw, moved: false };
      }}
      onPointerMove={(event) => {
        if (!far) return;
        const held = drag.current;
        if (held && goal.current && pose.current) {
          const dx = event.clientX - held.x;
          if (Math.abs(dx) > 4) held.moved = true;
          if (held.moved) {
            // The near side goes with the hand.
            goal.current.yaw = held.yaw - dx / Math.max(80, pose.current.radius);
            if (reduced) { pose.current.yaw = goal.current.yaw; paint(); } else run();
            return;
          }
        }
        onHover(where(event)[0] ?? null);
      }}
      onPointerUp={(event) => {
        const held = drag.current;
        drag.current = null;
        if (!far || !held || held.moved) return;
        const keys = where(event);
        if (keys.length) onPick(keys);
      }}
      onPointerCancel={() => { drag.current = null; }}
      onPointerLeave={() => { if (far && !drag.current) onHover(null); }}
    />
  );
}
