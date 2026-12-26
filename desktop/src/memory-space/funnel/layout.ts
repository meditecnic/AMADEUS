/** What the funnel holds and where: distance from the axis is the day, bearing is what was talked about. A day nobody
 *  filed anything from has no subject to stand under, so it stands by its weekday, in the open. */

const DAY = 86_400_000;
const GOLDEN = 137.508;
const EMPTY_TODAY = 18;
/** A young history is a small cone, drawn at no less than six weeks of scale. */
const MIN_SPAN_DAYS = 42;
const SCATTER = 24;

export type Mark = {
  key: string;
  at: number;
  /** talk: only said; fact / fragment: something was noted down from it; diary: she wrote about it. */
  kind: 'talk' | 'fact' | 'fragment' | 'diary';
  topics: readonly string[];
  pinned?: boolean;
};
export type Point = Mark & { theta: number; phi: number; radius: number; arm: number };
export type Arm = { id: string; label: string; phi: number; points: Point[] };
export type Ring = { theta: number; month: number; year: number; rank: 0 | 1 | 2 };
export type Plan = {
  origin: number | null;
  today: number;
  thetaToday: number;
  thetaFit: number;
  points: Point[];
  byKey: Map<string, Point>;
  arms: Arm[];
  rings: Ring[];
  dense: boolean;
};

export const thetaAt = (origin: number, at: number) => 9 + 6.2 * Math.sqrt(Math.max(0, (at - origin) / DAY));

const hash01 = (text: string) => {
  let h = 2166136261;
  for (const ch of text) { h ^= ch.codePointAt(0)!; h = Math.imul(h, 16777619); }
  return ((h >>> 0) % 100000) / 100000;
};

/** Days since a Monday, by the local clock. */
const weekday = (at: number) => (at - new Date(at).getTimezoneOffset() * 60_000) / DAY + 3;
export const weekBearing = (at: number) => ((weekday(at) / 7) * 360) % 360;

export function layout(input: { marks: readonly Mark[]; topics: ReadonlyArray<{ id: string; label: string; at: number }>; origin: number | null; today: number }): Plan {
  const { today, origin } = input;
  const theta = (at: number) => (origin === null ? 9 : thetaAt(origin, at));
  const thetaToday = origin === null ? EMPTY_TODAY : theta(today);
  const used = new Set(input.marks.flatMap((mark) => mark.topics));
  const arms: Arm[] = [...input.topics].sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1))
    .map((topic, i) => ({ id: topic.id, label: topic.label, phi: (((-28 + i * GOLDEN) % 360) + 360) % 360, points: [] as Point[] }))
    .filter((arm) => used.has(arm.id));
  const armOf = new Map(arms.map((arm, i) => [arm.id, i]));
  const points = [...input.marks].sort((a, b) => a.at - b.at).map((mark): Point => {
    const th = theta(mark.at);
    const arm = mark.topics.map((id) => armOf.get(id)).find((i) => i !== undefined) ?? -1;
    const across = (hash01(mark.key) - 0.5) * 2 * 26;
    const phi = arm < 0 ? weekBearing(mark.at) : arms[arm].phi + Math.max(-SCATTER, Math.min(SCATTER, (across / Math.max(30, th * 5.2)) * 57.3));
    const radius = { talk: 1.5, fact: 2.7, fragment: 3.2, diary: 3.6 }[mark.kind];
    return { ...mark, theta: th, phi: (phi + 360) % 360, radius, arm };
  });
  for (const point of points) for (const id of new Set(point.topics)) { const i = armOf.get(id); if (i !== undefined) arms[i].points.push(point); }

  const rings: Ring[] = [];
  if (origin !== null) {
    const cut = new Date(new Date(today).getFullYear(), new Date(today).getMonth() - 12, 1).getTime();
    const first = new Date(origin);
    for (let at = new Date(first.getFullYear(), first.getMonth() + 1, 1); at.getTime() < today; at = new Date(at.getFullYear(), at.getMonth() + 1, 1)) {
      const rank = at.getMonth() === 0 ? 0 : at.getMonth() % 3 === 0 ? 1 : 2;
      // Further back than a year, quarters are enough.
      if (at.getTime() < cut && rank === 2) continue;
      rings.push({ theta: theta(at.getTime()), month: at.getMonth() + 1, year: at.getFullYear(), rank });
    }
  }
  return {
    origin, today, thetaToday, thetaFit: Math.max(thetaToday, 9 + 6.2 * Math.sqrt(MIN_SPAN_DAYS)),
    points, byKey: new Map(points.map((point) => [point.key, point])), arms, rings, dense: points.length > 220,
  };
}

/** The way from one day to another: a turn for every week between them, and it ends where the other day stands. */
export function winding(from: Point, to: Point): Array<{ theta: number; phi: number }> {
  const [a, b] = from.at <= to.at ? [from, to] : [to, from];
  const short = ((b.phi - a.phi + 540) % 360) - 180;
  const turns = Math.round((b.at - a.at) / (7 * DAY) - short / 360);
  const sweep = short + turns * 360;
  const steps = Math.max(24, Math.min(1400, Math.ceil(Math.abs(sweep) / 5)));
  return Array.from({ length: steps + 1 }, (_, i) => {
    const t = i / steps;
    return { theta: a.theta + (b.theta - a.theta) * t, phi: a.phi + sweep * t };
  });
}
