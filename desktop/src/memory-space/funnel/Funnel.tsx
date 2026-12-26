import { useEffect, useLayoutEffect, useRef } from 'react';
import type { Worldline } from '../types';
import './Funnel.css';
import { Figure, type FigureEvents, type Seat, type Showing } from './figure';
import type { Plan } from './layout';

export function Funnel({ width, height, seat, far, plan, visit, here, held, kin, hover, lit, worldline, reduced, ...events }: Showing & FigureEvents & {
  width: number;
  height: number;
  seat: Seat;
  far: boolean;
  /** Null until everything it shows has been read. */
  plan: Plan | null;
  /** Whose history it is; each draws itself once. */
  visit: string;
  worldline: Worldline;
  reduced: boolean;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const figure = useRef<Figure | null>(null);
  const seen = useRef<string | null>(null);
  const latest = useRef<FigureEvents>(events);
  latest.current = events;

  useLayoutEffect(() => {
    const made = new Figure(hostRef.current!, svgRef.current!, {
      onHover: (key) => latest.current.onHover(key), onPick: (keys) => latest.current.onPick(keys), onTopic: (id) => latest.current.onTopic(id),
    });
    figure.current = made;
    seen.current = null;
    return () => { made.dispose(); figure.current = null; };
  }, []);
  useLayoutEffect(() => { figure.current?.setReduced(reduced); }, [reduced]);
  useLayoutEffect(() => { figure.current?.resize(width, height); }, [width, height]);
  useLayoutEffect(() => { figure.current?.setSeat({ x: seat.x, y: seat.y, width: seat.width, height: seat.height }, far); }, [seat.x, seat.y, seat.width, seat.height, far]);
  useEffect(() => { figure.current?.show({ here, held, kin, hover, lit }); }, [here, held, kin, hover, lit]);
  useEffect(() => {
    if (!plan) return;
    figure.current?.setPlan(plan, worldline, seen.current !== visit);
    seen.current = visit;
  }, [plan, worldline, visit]);

  return (
    <div className="mf" ref={hostRef} hidden={!plan}>
      <svg className="mf-words" ref={svgRef} width={width} height={height} />
    </div>
  );
}
