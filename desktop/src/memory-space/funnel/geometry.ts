/** The funnel is one thread wound from the first day to today. Height is how long ago, the turn is the day of the week
 *  (one turn a week), so the same weekday stands in one line and no two days share a place. The rim is today. */

const DAY = 86_400_000;
const TURN = Math.PI * 2;

export type Span = { origin: number; today: number };
export type Shape = { cx: number; cy: number; radius: number; height: number; tilt: number; yaw: number };
export type Point = { x: number; y: number; /** -1 far side, 1 near side. */ depth: number };

export const daysOf = (span: Span) => Math.max(0, (span.today - span.origin) / DAY);

/** A short history is a small funnel, full size after two months. */
export const growth = (span: Span) => Math.min(1, Math.max(.36, Math.sqrt(daysOf(span) / 60)));

/** 0 at the first day, 1 today. The square root gives every day the same area of the cone. */
export const heightOf = (at: number, span: Span) => (
  span.today > span.origin ? Math.sqrt(Math.min(1, Math.max(0, (at - span.origin) / (span.today - span.origin)))) : 1
);

/** Local days since a Monday, with the hour as the fraction. */
export function weekPhase(at: number): number {
  const local = at - new Date(at).getTimezoneOffset() * 60_000;
  return local / DAY + 3;
}
export const angleOf = (at: number) => (weekPhase(at) / 7) * TURN;

export function project(u: number, angle: number, shape: Shape): Point {
  const r = shape.radius * u;
  const a = angle + shape.yaw;
  return { x: shape.cx + r * Math.cos(a), y: shape.cy - shape.height * u + r * Math.sin(a) * shape.tilt, depth: Math.sin(a) };
}

/** The yaw that brings an instant to face the reader, the short way round from where it stands. */
export function yawFacing(at: number, facing: number, from: number): number {
  const want = facing - angleOf(at);
  return want + Math.round((from - want) / TURN) * TURN;
}

export type Ring = { at: number; label: string; year: string | null };

/** The first of every month inside the span. */
export function monthRings(span: Span): Ring[] {
  const rings: Ring[] = [];
  const first = new Date(span.origin);
  for (let month = new Date(first.getFullYear(), first.getMonth() + 1, 1); month.getTime() < span.today; month = new Date(month.getFullYear(), month.getMonth() + 1, 1)) {
    rings.push({ at: month.getTime(), label: String(month.getMonth() + 1), year: month.getMonth() === 0 ? String(month.getFullYear()) : null });
  }
  return rings;
}

/** Everything within reach of a pointer, nearest first, the near side before the far. */
export function under<T>(points: ReadonlyArray<{ x: number; y: number; depth: number; of: T }>, x: number, y: number, reach = 11): T[] {
  return points.map((point) => ({ point, d: Math.hypot(point.x - x, point.y - y) }))
    .filter(({ d }) => d <= reach)
    .sort((a, b) => (a.d + (a.point.depth < 0 ? 3 : 0)) - (b.d + (b.point.depth < 0 ? 3 : 0)))
    .map(({ point }) => point.of);
}
