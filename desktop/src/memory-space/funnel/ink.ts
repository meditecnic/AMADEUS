// The same funnel, same place, same eye, on a plain 2D canvas: for machines without a graphics card to draw it.
import type { Layers, Seg } from './build';
import { clamp, projector, type ConeFrame, type Vec3 } from './frame';
import type { Plan } from './layout';
import type { Painter, View } from './painter';
import { BEZEL_PAPER_GAIN, rgb, type Theme } from './theme';

const css = (hex: string, a: number, gain = 1) => { const [r, g, b] = rgb(hex); return `rgba(${[r, g, b].map((v) => Math.round(clamp(v * gain, 0, 1) * 255)).join()},${clamp(a, 0, 1).toFixed(3)})`; };
const TAU = Math.PI * 2;
const DASH: Record<number, number[]> = { 0: [], 1: [5, 6], 2: [34, 7, 5, 7], 3: [1.6, 3.4] };

/** Is `p` behind the cone's skin, seen from `o`? The shader's own test. */
export function hiddenBy(o: Vec3, p: Vec3, frame: ConeFrame): boolean {
  const [dx, dy, dz] = [p[0] - o[0], p[1] - o[1], p[2] - o[2]];
  const qy = o[1] + frame.hc;
  const k = (frame.rToday / frame.hc) ** 2;
  const A = dx * dx + dz * dz - k * dy * dy;
  const B = 2 * (o[0] * dx + o[2] * dz - k * qy * dy);
  const C = o[0] * o[0] + o[2] * o[2] - k * qy * qy;
  const disc = B * B - 4 * A * C;
  if (Math.abs(A) < 1e-7 || disc < 0) return false;
  return [-1, 1].some((sign) => {
    const t = (-B + sign * Math.sqrt(disc)) / (2 * A);
    const y = o[1] + dy * t;
    return t > 1e-3 && t < 0.996 && y > -frame.hc && y < 0.002;
  });
}

export function inkPainter(canvas: HTMLCanvasElement): Painter | null {
  const ctx = canvas.getContext?.('2d');
  if (!ctx) return null;
  let made: { plan: Plan; frame: ConeFrame; theme: Theme; layers: Layers } | null = null;
  let over: { thread: Seg[]; plumb: Seg[] } = { thread: [], plumb: [] };
  let ratio = 1;

  const paint = (view: View) => {
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, view.viewport.w, view.viewport.h);
    if (!made) return;
    const { plan, frame, theme, layers } = made;
    const project = projector(view.camera, view.viewport, view.flat);
    const eye = view.camera.position.toArray() as Vec3;
    const fog = (p: Vec3) => 1 - 0.55 * clamp((Math.hypot(p[0] - eye[0], p[1] - eye[1], p[2] - eye[2]) - view.away + 0.9) / 2.3, 0, 1);
    const ring = (radius: number, y: number) => {
      ctx.beginPath();
      for (let i = 0; i <= 96; i += 1) { const a = (i / 96) * TAU; const s = project([Math.sin(a) * radius, y, Math.cos(a) * radius]); if (i) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y); }
    };

    if (plan.origin !== null && view.flat < 1) {
      const [top, foot] = [project([0, 0, 0]), project(frame.apex)];
      const rim = Array.from({ length: 97 }, (_, i) => { const a = (i / 96) * TAU; return project([Math.sin(a) * frame.rToday, 0, Math.cos(a) * frame.rToday]); });
      const [left, right] = [rim.reduce((a, b) => (b.x < a.x ? b : a)), rim.reduce((a, b) => (b.x > a.x ? b : a))];
      const tone = theme.dots ? theme.struct : theme.ink;
      const a = theme.skin * 2.1 * (1 - view.flat) * Math.min(1, view.reveal.struct);
      const light = ctx.createLinearGradient(left.x, 0, right.x, 0);
      ([[0, 1.5], [0.12, 0.8], [0.4, 0.6], [0.8, 0.4], [1, 1.2]] as const).forEach(([at, gain]) => light.addColorStop(at, css(tone, a * gain)));
      ctx.fillStyle = light;
      ctx.beginPath(); ctx.moveTo(foot.x, foot.y); ctx.lineTo(left.x, left.y);
      rim.filter((p) => p.y >= top.y).sort((p, q) => p.x - q.x).forEach((p) => ctx.lineTo(p.x, p.y));
      ctx.lineTo(right.x, right.y); ctx.closePath(); ctx.fill();
    }

    /** Neighbouring segments that look alike go down in one stroke. */
    const strokes = (segs: readonly Seg[], reveal: number, opacity = 1, focus = -1) => {
      let look = '';
      let end: Vec3 | null = null;
      const flush = () => { if (look) ctx.stroke(); look = ''; };
      for (const s of segs) {
        if (s.r0 > reveal) continue;
        const mid: Vec3 = [(s.a[0] + s.b[0]) / 2, (s.a[1] + s.b[1]) / 2, (s.a[2] + s.b[2]) / 2];
        const behind = s.hid && view.flat < 0.5 && hiddenBy(eye, mid, frame);
        if (behind && s.shade) continue;
        const mine = focus >= 0 && s.g === focus;
        const a = s.alpha * opacity * fog(mid) * (behind ? 0.4 : 1) * (s.shade ? 0.5 : 1) * (focus >= 0 && s.g >= 0 && !mine ? 0.16 : 1);
        const step = Math.round(a * 24) / 24;
        if (step <= 0) { flush(); end = null; continue; }
        const next = `${s.kind}|${behind}|${step}|${s.w}|${mine}|${s.col.join()}`;
        if (next !== look) {
          flush();
          look = next;
          ctx.beginPath();
          ctx.lineWidth = Math.max(0.6, s.w);
          ctx.setLineDash(behind ? [2.5, 3.5] : DASH[s.kind]);
          ctx.strokeStyle = mine ? css(theme.acc, step) : `rgba(${s.col.map((v) => Math.round(v * 255)).join()},${step})`;
          end = null;
        }
        const b = project(s.b);
        if (!end || end !== s.a) { const from = project(s.a); ctx.moveTo(from.x, from.y); }
        ctx.lineTo(b.x, b.y);
        end = s.b;
      }
      flush();
      ctx.setLineDash([]);
    };

    strokes(layers.struct, view.reveal.struct);
    strokes(layers.world, view.reveal.world, 1, view.focus);
    strokes(over.thread, view.thread);
    plan.points.forEach((point, i) => {
      if (i / plan.points.length > view.reveal.points) return;
      const p = frame.pos(point.theta, point.phi);
      const s = project(p);
      const found = view.lit?.has(point.key) ?? false;
      const a = fog(p) * (view.focus >= 0 && point.arm !== view.focus ? 0.2 : 1) * (view.lit && !found ? 0.3 : 1);
      const r = (plan.dense ? Math.max(1.1, point.radius * 0.68) : point.radius) * (view.hover === point.key ? 1.4 : 1) + (found ? 1.2 : 0);
      const behind = view.flat < 0.5 && hiddenBy(eye, p, frame);
      ctx.beginPath();
      if (point.kind === 'diary') { ctx.moveTo(s.x, s.y - r); ctx.lineTo(s.x + r, s.y); ctx.lineTo(s.x, s.y + r); ctx.lineTo(s.x - r, s.y); ctx.closePath(); } else ctx.arc(s.x, s.y, r, 0, TAU);
      const tone = found ? theme.pencil : point.kind === 'diary' ? theme.her : theme.ink;
      if (point.kind === 'fragment' && !found) { ctx.fillStyle = css(theme.paper, a * 0.9); ctx.fill(); }
      if ((point.kind === 'fragment' || (behind && point.kind !== 'diary')) && !found) { ctx.lineWidth = 1.1; ctx.strokeStyle = css(tone, a * (behind ? 0.5 : 1)); ctx.stroke(); } else { ctx.fillStyle = css(tone, a * (point.kind === 'talk' && !found ? 0.72 : behind ? 0.5 : 1)); ctx.fill(); }
      if (point.pinned) { ctx.lineWidth = 1; ctx.strokeStyle = css(theme.ink, a * 0.55); ctx.beginPath(); ctx.arc(s.x, s.y, r + 3.6, 0, TAU); ctx.stroke(); }
    });
    if (view.flat < 1) {
      ctx.save(); ring(frame.rim, 0); ctx.clip(); ctx.lineWidth = 0;
      ctx.fillStyle = css(theme.paper, 0.5 * (1 - view.flat), BEZEL_PAPER_GAIN);
      ctx.beginPath(); ring(frame.rim, 0);
      for (let i = 96; i >= 0; i -= 1) { const a = (i / 96) * TAU; const s = project([Math.sin(a) * frame.rToday, 0, Math.cos(a) * frame.rToday]); if (i === 96) ctx.moveTo(s.x, s.y); else ctx.lineTo(s.x, s.y); }
      ctx.fill('evenodd'); ctx.restore();
    }
    strokes(layers.rim, view.reveal.rim, 1, view.focus);
    strokes(over.plumb, 2, view.far);
  };
  return {
    setPlan(plan, frame, theme, layers) { made = { plan, frame, theme, layers }; },
    setOver(next) { over = next; },
    resize(width, height, by) { ratio = by; canvas.width = Math.round(width * by); canvas.height = Math.round(height * by); },
    draw: paint,
    dispose() { made = null; },
  };
}
