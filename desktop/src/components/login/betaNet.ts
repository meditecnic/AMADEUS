/**
 * The β terminal's data buses (BetaScope.tsx): from both sides of the screen, two buses of four traces each fan in at
 * 45° and plug into the login form, one bus at each field, as a circuit board's traces run into a part. Laid out in
 * the screen's own pixels from where the form's two rows actually sit, so the buses always end at the fields.
 * Pure geometry: the drawing is BetaScope's, the data running along the traces is betaFlow's.
 */
export type Pt = [number, number];

export interface Trace {
  /** Polyline from the screen's edge to the via at the form. */
  pts: Pt[];
  /** Cumulative length at each point; the last entry is the trace's length. */
  at: number[];
  /** Which side of the screen (-1 left, 1 right) and which field (0 user, 1 password) it feeds. */
  side: -1 | 1;
  row: 0 | 1;
}

export interface Port {
  /** Where the bus meets the form: the via column, the clamp bar, and the bus's centre line. */
  x: number;
  bar: number;
  y: number;
  /** Half the bus's height, and which way it faces (-1: comes in from the left). */
  half: number;
  side: -1 | 1;
}

export interface Net {
  w: number;
  h: number;
  pitch: number;
  traces: Trace[];
  ports: Port[];
  /** Short dead-end branches with a test via, off the outer traces. */
  stubs: Pt[][];
}

export interface FormBox {
  left: number;
  right: number;
  /** Centre lines of the two rows (USER ID, PASSWORD), in the screen's pixels. */
  rows: [number, number];
  /** How low the buses may start: above the verse in the lower right, when it is shown. */
  floor?: number;
}

const PER_BUS = 4;
const SQ2 = Math.SQRT2;
const half = (v: number) => Math.round(v * 2) / 2;
/** Lines one pixel wide sit on pixel centres, so the runs are crisp. */
const crisp = (v: number) => Math.floor(v) + 0.5;

function measure(pts: Pt[]) {
  const at = [0];
  for (let i = 1; i < pts.length; i++) at.push(at[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
  return at;
}

/** Where the form sits when it cannot be measured (tests, a hidden window): the centred layout's proportions. */
export function fallbackBox(w: number, h: number): FormBox {
  return { left: w * 0.29, right: w * 0.71, rows: [h * 0.57, h * 0.66] };
}

/**
 * Lays out the buses for a screen of w × h with the form at `box`. Each bus is built on the left in a frame where it
 * runs down to its field (the password's is built the same and flipped about its row), then mirrored for the right.
 */
export function buildNet(w: number, h: number, box: FormBox): Net {
  const pitch = Math.min(9, Math.max(6.5, h * 0.0095));
  const gap = 20;
  const centre = (box.left + box.right) / 2;
  const reach = Math.min(box.left, w - box.right) - gap;
  const traces: Trace[] = [];
  const ports: Port[] = [];
  const stubs: Pt[][] = [];
  if (reach < 110 || h < 200) return { w, h, pitch, traces, ports, stubs };

  const mirror = (side: -1 | 1) => (x: number) => (side < 0 ? x : 2 * centre - x);
  /* on the left, x runs from the screen's edge (0) to the via column (reach) */
  const xT = reach;
  const xE = xT - Math.max(36, reach * 0.24);
  const spread = pitch * 2.7;
  const step = pitch * SQ2;
  const k0 = -(PER_BUS - 1) / 2;
  const fan = -k0 * (spread - pitch);
  /* How far each bus falls (or climbs) to its field: the same for all four, so the figure stays symmetric, and as far
     as the screen allows, the lower buses (and their test branches) staying clear of the verse. */
  const outer = -k0 * spread + 18;
  const floor = Math.min(box.floor ?? h * 0.92, h * 0.92);
  const drop = Math.max(pitch * 4, Math.min(h * 0.24, xE - reach * 0.16 - fan, box.rows[0] - h * 0.06 - outer, floor - box.rows[1] - outer));

  for (const side of [-1, 1] as const) {
    const mx = mirror(side);
    /* off-screen start, so a trace runs in from beyond the frame rather than stopping at its edge */
    const edge = side < 0 ? -12 : mx(-12);
    for (const row of [0, 1] as const) {
      const yc = box.rows[row];
      const dir = row === 0 ? 1 : -1;
      for (let j = 0; j < PER_BUS; j++) {
        const k = k0 + j;
        /* local frame, y measured towards the field: the outermost trace (j = 0) starts furthest out and its 45° run
           ends at xE; each next one runs parallel to it, a pitch inside, so the bus closes up without crossing */
        const ys = -drop + k * spread;
        const yt = k * pitch;
        const xb = xE - drop - fan + j * (spread - step);
        const xe = xE - j * (step - pitch);
        const y = (v: number) => crisp(yc + dir * v);
        const pts: Pt[] = [
          [edge, y(ys)],
          [half(mx(xb)), y(ys)],
          [half(mx(xe)), y(yt)],
          [half(mx(xT)), y(yt)],
        ];
        traces.push({ pts, at: measure(pts), side, row });
        if (j === 0) {
          /* a test branch off the outer trace, turned away from the bus */
          const bx = xb * 0.55;
          const b0: Pt = [half(mx(bx)), y(ys)];
          const b1: Pt = [half(mx(bx + 16)), y(ys - 16)];
          const b2: Pt = [half(mx(bx + 46)), y(ys - 16)];
          stubs.push([b0, b1, b2]);
        }
      }
      ports.push({ x: half(mx(xT)), bar: half(mx(xT + 8)), y: crisp(yc), half: ((PER_BUS - 1) / 2) * pitch + pitch * 0.9, side });
    }
  }
  return { w, h, pitch, traces, ports, stubs };
}

/** A point at distance s along a trace (clamped to its ends). */
export function pointAt(t: Trace, s: number): Pt {
  const { pts, at } = t;
  if (s <= 0) return pts[0];
  const L = at[at.length - 1];
  if (s >= L) return pts[pts.length - 1];
  let i = 1;
  while (at[i] < s) i++;
  const u = (s - at[i - 1]) / (at[i] - at[i - 1]);
  return [pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * u, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * u];
}

export const polyline = (pts: Pt[]) => pts.map(([x, y], i) => `${i ? 'L' : 'M'}${x} ${y}`).join('');
