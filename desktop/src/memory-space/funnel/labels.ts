// Words on the funnel: what was talked about round the disc, months down its edge, today on the rim. They are laid out
// anew for every frame: a name that would touch another slides round by a few degrees, then gives way to a dot.
import { md } from '../chartFormat';
import { clamp, rad, type ConeFrame, type Screen, type Vec3 } from './frame';
import type { Plan } from './layout';

type Box = { x0: number; y0: number; x1: number; y1: number };
const touch = (a: Box, b: Box) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
const SHIFTS = [0, 3, -3, 6, -6, 9, -9, 13, -13];

/** `x` is where the words begin. A dot stands at its own place and says its name when pointed at. */
export type Name = { id: string; x: number; y: number; dot: boolean; width: number; opacity: number };
export type Month = { key: string; text: string; year: boolean; x: number; y: number };
export type Words = { today: { x: number; y: number }; names: Name[]; months: Month[] };

const wide = (text: string) => [...text].reduce((sum, ch) => sum + (ch.charCodeAt(0) < 0x2e80 ? 9 : 16.4), 0);

export function words(plan: Plan, frame: ConeFrame, project: (p: Vec3) => Screen, yaw: number, focus: number, limit: number): Words {
  const placed: Box[] = [];
  const free = (box: Box) => !placed.some((other) => touch(box, other));
  const around = (radius: number, phi: number) => project([Math.sin(rad(phi)) * radius, 0, Math.cos(rad(phi)) * radius]);
  const facing = (yaw * 180) / Math.PI;
  const centre = project([0, 0, 0]);

  const reach = Math.max(1, around(frame.rim, facing + 90).x - centre.x);
  const deep = Math.max(1, around(frame.rim, facing).y - centre.y);
  /** Round the outside of the disc: above it at the back, below it in front, and past its ends at the sides, with no step between. */
  const seat = (phi: number, width: number) => {
    const p = around(frame.rim, phi);
    const along = clamp((p.x - centre.x) / reach, -1, 1);
    const x = Math.min(limit - width - 10, p.x + along * 14 - width * (0.5 - 0.5 * clamp(along * 1.5, -1, 1)));
    const y = p.y + clamp((p.y - centre.y) / deep, -1, 1) * 14;
    return { x, y, box: { x0: x - 6, x1: x + width + 6, y0: y - 10, y1: y + 10 } };
  };

  const now = seat(facing + 32, 74);
  placed.push(now.box);
  const today = { x: now.x, y: now.y };

  const order = plan.arms.map((_, i) => i).sort((a, b) => Number(b === focus) - Number(a === focus) || plan.arms[b].points.length - plan.arms[a].points.length);
  const names = order.map((i): Name => {
    const arm = plan.arms[i];
    const width = wide(arm.label);
    const all = width + String(arm.points.length).length * 7 + 5;
    const behind = around(frame.rToday, arm.phi).y < centre.y - 4;
    const opacity = (behind ? 0.7 : 1) * (focus >= 0 && focus !== i ? 0.35 : 1);
    for (const shift of SHIFTS) {
      const at = seat(arm.phi + shift, all);
      if (!free(at.box)) continue;
      placed.push(at.box);
      return { id: arm.id, x: at.x, y: at.y, dot: false, width, opacity };
    }
    const p = around(frame.rim + 0.02, arm.phi);
    return { id: arm.id, x: p.x, y: p.y, dot: true, width, opacity };
  });

  // Years before seasons before months, the newer first; each needs its own line of height.
  const rows: number[] = [];
  const months: Month[] = [];
  for (const ring of [...plan.rings].sort((a, b) => a.rank - b.rank || b.theta - a.theta)) {
    const p = project(frame.pos(ring.theta, facing + 74));
    const [x, y] = [p.x + 15, p.y + 3];
    const onDisc = ((x - 6 - centre.x) / reach) ** 2 + ((y - centre.y) / deep) ** 2 < 1.1;
    if (onDisc || rows.some((row) => Math.abs(row - y) < 15) || !free({ x0: x - 2, x1: x + 30, y0: y - 9, y1: y + 3 }) || plan.thetaToday - ring.theta < 1.4) continue;
    rows.push(y);
    months.push({ key: `${ring.year}-${ring.month}`, text: ring.rank === 0 ? String(ring.year) : String(ring.month), year: ring.rank === 0, x, y });
  }
  return { today, names, months };
}

const NS = 'http://www.w3.org/2000/svg';
function el(tag: string, attrs: Record<string, string | number>, parent: Element): SVGElement {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  parent.appendChild(node);
  return node;
}
const n1 = (v: number) => v.toFixed(1);

/** The SVG over the drawing. Elements are made once a plan and only moved after that. */
export class WordLayer {
  private names = new Map<string, { g: SVGElement; name: SVGElement; count: SVGElement; dot: SVGElement }>();
  private months: SVGElement;
  private today: SVGElement;
  private spots: Record<'held' | 'here' | 'hover', SVGElement>;
  private topics: SVGElement;

  constructor(readonly svg: SVGSVGElement, private onTopic: (id: string) => void, private onFocus: (id: string | null) => void) {
    this.months = el('g', { class: 'mf-months', 'aria-hidden': 'true' }, svg);
    this.today = el('text', { class: 'mf-today', 'aria-hidden': 'true' }, svg);
    this.topics = el('g', {}, svg);
    const spot = (kind: string, glow: boolean) => {
      const g = el('g', { class: `mf-spot is-${kind}`, 'aria-hidden': 'true' }, svg);
      if (glow) el('circle', { class: 'glow', r: 26 }, g);
      if (kind !== 'hover') el('circle', { class: 'core', r: 2.6 }, g);
      el('circle', { class: 'ring', r: 7.5 }, g);
      return g;
    };
    this.spots = { held: spot('held', false), here: spot('here', true), hover: spot('hover', false) };
  }

  build(plan: Plan) {
    this.topics.replaceChildren();
    this.names.clear();
    this.today.textContent = plan.origin === null ? '' : `今天 ${md(plan.today)}`;
    for (const arm of plan.arms) {
      const g = el('g', { class: 'mf-name', role: 'button', tabindex: 0, 'aria-label': `${arm.label}，${arm.points.length} 条` }, this.topics);
      const dot = el('circle', { class: 'dot', r: 2.4 }, g);
      const name = el('text', { class: 'n' }, g);
      name.textContent = arm.label;
      const count = el('text', { class: 'c' }, g);
      count.textContent = String(arm.points.length);
      g.addEventListener('click', () => this.onTopic(arm.id));
      g.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); event.stopPropagation(); this.onTopic(arm.id); } });
      for (const type of ['pointerenter', 'focus']) g.addEventListener(type, () => this.onFocus(arm.id));
      for (const type of ['pointerleave', 'blur']) g.addEventListener(type, () => this.onFocus(null));
      this.names.set(arm.id, { g, name, count, dot });
    }
  }

  place(at: Words, focus: string | null) {
    this.today.setAttribute('x', n1(at.today.x));
    this.today.setAttribute('y', n1(at.today.y));
    for (const word of at.names) {
      const nodes = this.names.get(word.id);
      if (!nodes) continue;
      nodes.g.setAttribute('transform', `translate(${n1(word.x)} ${n1(word.y)})`);
      nodes.g.style.opacity = String(word.opacity);
      nodes.g.toggleAttribute('data-dot', word.dot && focus !== word.id);
      nodes.g.toggleAttribute('data-on', focus === word.id);
      nodes.name.setAttribute('x', word.dot ? '9' : '0');
      nodes.count.setAttribute('x', n1((word.dot ? 9 : 0) + word.width + 4));
    }
    while (this.months.childElementCount < at.months.length) el('text', {}, this.months);
    [...this.months.children].forEach((node, i) => {
      const month = at.months[i];
      (node as SVGElement).style.display = month ? '' : 'none';
      if (!month) return;
      node.textContent = month.text;
      node.toggleAttribute('data-year', month.year);
      node.setAttribute('x', n1(month.x));
      node.setAttribute('y', n1(month.y));
    });
  }

  spot(kind: 'held' | 'here' | 'hover', at: Screen | null) {
    const node = this.spots[kind];
    node.style.display = at ? '' : 'none';
    if (at) node.setAttribute('transform', `translate(${n1(at.x)} ${n1(at.y)})`);
  }

  fade(words: number, spots: number) {
    this.svg.style.setProperty('--words', words.toFixed(3));
    this.svg.style.setProperty('--spots', spots.toFixed(3));
    this.topics.style.visibility = words > 0.5 ? '' : 'hidden';
  }
}
