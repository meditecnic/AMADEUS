import { describe, expect, it } from 'vitest';
import { coneFrame } from './frame';
import { layout, winding, type Mark } from './layout';

const day = (n: number) => new Date(2026, 8, 1, 21).getTime() + n * 86_400_000;
const mark = (key: string, at: number, extra: Partial<Mark> = {}): Mark => ({ key, at, kind: 'talk', topics: [], ...extra });
const topics = [{ id: 'cat', label: '猫', at: day(0) }, { id: 'tea', label: '茶', at: day(1) }];
const between = (a: number, b: number) => Math.abs(((a - b + 540) % 360) - 180);

describe('where things stand on the funnel', () => {
  it('later is further out and higher, and today is the rim', () => {
    const plan = layout({ marks: [mark('b', day(40)), mark('a', day(0))], topics: [], origin: day(0), today: day(90) });
    const frame = coneFrame(plan);
    const [a, b] = plan.points;
    expect([a.key, b.key]).toEqual(['a', 'b']);
    expect(b.theta).toBeGreaterThan(a.theta);
    expect(frame.y(b.theta)).toBeGreaterThan(frame.y(a.theta));
    expect(frame.y(plan.thetaToday)).toBeCloseTo(0);
  });

  it('what was filed under a subject keeps to its line; a talk belongs to none', () => {
    const plan = layout({ marks: [mark('f1', day(2), { kind: 'fact', topics: ['cat'] }), mark('f2', day(30), { kind: 'fact', topics: ['cat'] }), mark('t', day(30))], topics, origin: day(0), today: day(60) });
    expect(plan.arms.map((arm) => [arm.label, arm.points.map((point) => point.key)])).toEqual([['猫', ['f1', 'f2']]]);
    for (const point of plan.arms[0].points) expect(between(point.phi, plan.arms[0].phi)).toBeLessThanOrEqual(24);
    expect(plan.byKey.get('t')?.arm).toBe(-1);
  });

  it('nothing moves when something newer is noted down', () => {
    const marks = [mark('f1', day(2), { kind: 'fact', topics: ['cat'] }), mark('t', day(9))];
    const before = layout({ marks, topics, origin: day(0), today: day(60) });
    const after = layout({ marks: [...marks, mark('f2', day(40), { kind: 'fact', topics: ['cat'] })], topics, origin: day(0), today: day(60) });
    for (const point of before.points) expect(after.byKey.get(point.key)).toMatchObject({ theta: point.theta, phi: point.phi });
  });

  it('the thread between two days takes a turn a week and ends on both of them', () => {
    const plan = layout({ marks: [mark('a', day(3)), mark('b', day(3 + 28))], topics: [], origin: day(0), today: day(60) });
    const way = winding(plan.points[0], plan.points[1]);
    expect((way[way.length - 1].phi - way[0].phi) / 360).toBeCloseTo(4, 1);
    expect(way[0]).toEqual({ theta: plan.points[0].theta, phi: plan.points[0].phi });
    expect(between(way[way.length - 1].phi, plan.points[1].phi)).toBeCloseTo(0);
  });

  it('three years are told in months for the last one and in seasons before it', () => {
    const plan = layout({ marks: [], topics: [], origin: day(-1100), today: day(0) });
    expect(plan.rings.filter((ring) => ring.year === 2026)).toHaveLength(9);
    expect(plan.rings.filter((ring) => ring.year === 2024).map((ring) => ring.month)).toEqual([1, 4, 7, 10]);
  });

  it('a history of nothing is still a disc', () => {
    const plan = layout({ marks: [], topics, origin: null, today: day(0) });
    expect([plan.points, plan.arms, plan.rings]).toEqual([[], [], []]);
    expect(coneFrame(plan).rToday).toBeGreaterThan(0);
  });
});
