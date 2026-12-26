import type { Worldline } from '../types';
import { angleOf, growth, heightOf, monthRings, project, type Point, type Shape, type Span } from './geometry';

export type Mark = {
  key: string;
  at: number;
  /** talk: a ring, as your line's node in the log; written: something was noted down while it went on; diary: her lozenge. */
  kind: 'talk' | 'written' | 'diary' | 'note';
};
export type Placed = Point & { of: string };

export type Scene = {
  span: Span;
  marks: readonly Mark[];
  /** Where the reader is. */
  here: number | null;
  hover: string | null;
  /** The passage kept beside this one: the thread between the two is drawn in pencil. */
  held: number | null;
  /** Found by the search; the rest steps back. */
  lit: ReadonlySet<string> | null;
  /** 0 beside the page, 1 stepped back. */
  far: number;
};

type Ink = { line: string; rim: string; point: string; her: string; pencil: string; fill: string; dash: number[]; lift: number };

const INK: Record<Worldline, Ink> = {
  steins_gate: { line: '226, 232, 235', rim: '205, 216, 218', point: '240, 243, 243', her: '255, 156, 195', pencil: '222, 62, 66', fill: '190, 206, 214', dash: [], lift: 1 },
  beta: { line: '226, 104, 62', rim: '236, 74, 32', point: '255, 214, 176', her: '242, 140, 168', pencil: '240, 90, 44', fill: '206, 74, 34', dash: [1, 3.5], lift: 1.35 },
};

const TAU = Math.PI * 2;
const DAY = 86_400_000;
const WEEKDAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'];

export function draw(ctx: CanvasRenderingContext2D, width: number, height: number, dpr: number, full: Shape, scene: Scene, worldline: Worldline): Placed[] {
  const ink = INK[worldline];
  const { span, far } = scene;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const size = growth(span);
  const shape = { ...full, radius: full.radius * size, height: full.height * size };
  // The page is what is read: beside it the figure keeps to the background, as the clock does behind the conversation.
  const tone = (.7 + .3 * far) * ink.lift;
  const rgba = (rgb: string, a: number) => `rgba(${rgb}, ${Math.min(1, a).toFixed(3)})`;
  const ellipse = (u: number, from: number, to: number, grow = 0) => {
    const r = shape.radius * u + grow;
    ctx.beginPath();
    ctx.ellipse(shape.cx, shape.cy - shape.height * u, r, r * shape.tilt, 0, from, to);
    ctx.stroke();
  };
  const alone = scene.marks.length === 0;

  // The cone itself: a breath of light down to the first day, heavier along its two edges.
  const rimY = shape.cy - shape.height;
  const body = ctx.createLinearGradient(0, rimY, 0, shape.cy);
  body.addColorStop(0, rgba(ink.fill, .085 * tone));
  body.addColorStop(1, rgba(ink.fill, .012));
  ctx.fillStyle = body;
  ctx.beginPath();
  ctx.moveTo(shape.cx - shape.radius, rimY);
  ctx.ellipse(shape.cx, rimY, shape.radius, shape.radius * shape.tilt, 0, Math.PI, 0, true);
  ctx.lineTo(shape.cx, shape.cy);
  ctx.closePath();
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.setLineDash([]);
  const edge = ctx.createLinearGradient(0, rimY, 0, shape.cy);
  edge.addColorStop(0, rgba(ink.line, .2 * tone));
  edge.addColorStop(1, rgba(ink.line, .5 * tone));
  ctx.strokeStyle = edge;
  // Edges start where the rim's outline turns, so they meet it instead of crossing it.
  const turn = Math.asin(Math.min(1, (shape.radius * shape.tilt) / shape.height));
  for (const side of [-1, 1]) {
    ctx.beginPath();
    ctx.moveTo(shape.cx + side * shape.radius * Math.cos(turn), rimY + shape.radius * shape.tilt * Math.sin(turn));
    ctx.lineTo(shape.cx, shape.cy);
    ctx.stroke();
  }

  // One ring a month.
  const rings = monthRings(span);
  ctx.setLineDash(ink.dash);
  let lastY = Infinity;
  for (const ring of rings) {
    const u = heightOf(ring.at, span);
    const y = shape.cy - shape.height * u;
    if (lastY - y < 5) continue;
    lastY = y;
    const a = (ring.year ? .34 : .2) * tone;
    ctx.strokeStyle = rgba(ink.line, a * .42);
    ellipse(u, Math.PI, TAU);
    ctx.strokeStyle = rgba(ink.line, a);
    ellipse(u, 0, Math.PI);
  }
  ctx.setLineDash([]);

  // The thread, while its turns stand apart; where they close up the months carry the eye.
  const at = (time: number) => project(heightOf(time, span), angleOf(time), shape);
  const step = DAY / 6;
  const apart = (time: number) => shape.height * (heightOf(time + 3.5 * DAY, span) - heightOf(time - 3.5 * DAY, span));
  const thread = (from: number, to: number, paint: (near: boolean) => string, wide: number, always = false) => {
    for (const near of [false, true]) {
      ctx.beginPath();
      let down = false;
      for (let time = from; time < to; time += step) {
        const [a, b] = [at(time), at(Math.min(to, time + step))];
        if ((a.depth + b.depth > 0) !== near || (!always && apart(time) < 6)) { down = false; continue; }
        if (!down) ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        down = true;
      }
      ctx.lineWidth = wide;
      ctx.strokeStyle = paint(near);
      ctx.stroke();
    }
  };
  if (!alone) thread(span.origin, span.today, (near) => rgba(ink.line, (near ? .3 : .1) * tone), .8);
  if (scene.held !== null && scene.here !== null && scene.held !== scene.here) {
    const [from, to] = [Math.min(scene.held, scene.here), Math.max(scene.held, scene.here)];
    thread(from, to, (near) => rgba(ink.pencil, near ? .95 : .4), 1.4, true);
  }

  // Today, the rim.
  ctx.lineWidth = 1.1;
  ctx.strokeStyle = rgba(ink.rim, (alone ? .4 : .5) * tone);
  ellipse(1, Math.PI, TAU);
  ctx.strokeStyle = rgba(ink.rim, Math.min(1, (alone ? .6 : .95) * tone));
  ellipse(1, 0, Math.PI);
  // The dial: seven days, told apart only once the figure is what is being read.
  if (far > .02) {
    const out = -9;
    ctx.lineWidth = 1;
    for (let day = 0; day < 7; day += 1) {
      const a = (day / 7) * TAU + shape.yaw;
      const [c, s] = [Math.cos(a), Math.sin(a)];
      const dim = (s < 0 ? .4 : 1) * far;
      ctx.strokeStyle = rgba(ink.line, .5 * dim);
      ctx.beginPath();
      ctx.moveTo(shape.cx + shape.radius * c, rimY + shape.radius * s * shape.tilt);
      ctx.lineTo(shape.cx + (shape.radius + out) * c, rimY + (shape.radius + out) * s * shape.tilt);
      ctx.stroke();
      const mid = a + TAU / 14;
      const [mc, ms] = [Math.cos(mid), Math.sin(mid)];
      ctx.fillStyle = rgba(ink.line, .62 * (ms < 0 ? .5 : 1) * far);
      ctx.font = '500 9.5px "IBM Plex Mono", monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      // Inside the rim, as on a watch: outside it the near ones would lie on the threads.
      ctx.fillText(WEEKDAYS[day], shape.cx + shape.radius * .9 * mc, rimY + shape.radius * .84 * ms * shape.tilt);
    }
  }

  // The first day.
  ctx.save();
  ctx.translate(shape.cx, shape.cy);
  ctx.rotate(Math.PI / 4);
  ctx.fillStyle = rgba(ink.point, .85 * Math.min(1, tone));
  ctx.fillRect(-2.2, -2.2, 4.4, 4.4);
  ctx.restore();

  // Every sitting, the far side first.
  const dense = scene.marks.length > 260;
  const placed: Placed[] = scene.marks.map((mark) => ({ ...at(mark.at), of: mark.key }));
  const order = placed.map((_, i) => i).sort((a, b) => placed[a].depth - placed[b].depth);
  for (const i of order) {
    const mark = scene.marks[i];
    const { x, y, depth } = placed[i];
    const found = scene.lit?.has(mark.key) ?? false;
    const front = .34 + .66 * ((depth + 1) / 2);
    const a = (scene.lit && !found ? .4 : 1) * front * Math.min(1, .8 * tone + (found ? .5 : 0));
    const r = dense ? 1.5 : 2.3;
    if (mark.kind === 'diary') {
      const d = dense ? 2.6 : 3.6;
      ctx.fillStyle = rgba(ink.her, found || !scene.lit ? Math.min(1, a * 1.25) : a);
      ctx.beginPath(); ctx.moveTo(x, y - d); ctx.lineTo(x + d, y); ctx.lineTo(x, y + d); ctx.lineTo(x - d, y); ctx.closePath(); ctx.fill();
    } else if (mark.kind === 'note') {
      ctx.fillStyle = rgba(ink.her, a * .8);
      ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
    } else {
      ctx.beginPath();
      ctx.arc(x, y, found ? r + .8 : r, 0, TAU);
      if (mark.kind === 'written' || dense || found) { ctx.fillStyle = rgba(found ? ink.pencil : ink.point, a); ctx.fill(); }
      else { ctx.lineWidth = 1; ctx.strokeStyle = rgba(ink.point, a * .85); ctx.stroke(); }
    }
  }

  // Months down the right edge.
  if (far > .02) {
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    const told: number[] = [];
    // Years before months; over years, a month a season is enough.
    const long = rings.length > 15;
    for (const ring of [...rings.filter((one) => one.year), ...rings.filter((one) => !one.year && (!long || (Number(one.label) - 1) % 3 === 0)).reverse()]) {
      const u = heightOf(ring.at, span);
      const y = shape.cy - shape.height * u + shape.radius * u * shape.tilt * .35;
      if (told.some((other) => Math.abs(other - y) < 15)) continue;
      told.push(y);
      ctx.fillStyle = rgba(ink.line, (ring.year ? .8 : .55) * far);
      ctx.font = `500 10px "IBM Plex Mono", monospace`;
      ctx.fillText(ring.year ?? ring.label, shape.cx + shape.radius * u + 12, y);
    }
  }

  const spot = (time: number, strength: number, ring: boolean) => {
    const { x, y } = at(time);
    const glow = ctx.createRadialGradient(x, y, 0, x, y, 22);
    glow.addColorStop(0, rgba(ink.pencil, .5 * strength));
    glow.addColorStop(1, rgba(ink.pencil, 0));
    ctx.fillStyle = glow;
    ctx.fillRect(x - 22, y - 22, 44, 44);
    ctx.beginPath(); ctx.arc(x, y, 3, 0, TAU); ctx.fillStyle = rgba(ink.point, strength); ctx.fill();
    if (ring) { ctx.lineWidth = 1.3; ctx.strokeStyle = rgba(ink.pencil, .95 * strength); ctx.beginPath(); ctx.arc(x, y, 7.5, 0, TAU); ctx.stroke(); }
  };
  if (scene.held !== null) spot(scene.held, .7, false);
  if (scene.here !== null) spot(scene.here, 1, true);
  const hovered = scene.hover ? scene.marks.find((mark) => mark.key === scene.hover) : null;
  if (hovered && hovered.at !== scene.here) {
    const { x, y } = at(hovered.at);
    ctx.lineWidth = 1.2; ctx.strokeStyle = rgba(ink.point, .95); ctx.beginPath(); ctx.arc(x, y, 7.5, 0, TAU); ctx.stroke();
  }
  return placed;
}
