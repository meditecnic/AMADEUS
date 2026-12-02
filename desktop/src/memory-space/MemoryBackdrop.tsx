import { memo, useId } from 'react';

import { arc, f1 } from '../workstation/drafting';
import { plateGeometry } from './chartCoordinates';
import type { Worldline } from './types';

/*
 * The memory space is the workstation's sheet turned over (audit #1): the back of the drawing, where the working for
 * the light cone was done and the records were filed. Same family as the front (DraftSheet): code-drawn lines in its
 * tiers, non-scaling hairlines, EB Garamond numerals; SG in cold grey, β in warm copper (β draws its curves dotted, as
 * the cone draws its rings).
 *  - right: the construction of a light cone in Minkowski space: the ct and x axes with their scales, the two 45°
 *    light lines, invariant hyperbolae, and one world line with its events, each with its own small cone;
 *  - left: the time scale the chart is laid out on;
 *  - lower right: a catalogue card, ruled and numbered, with the rod hole; registration marks at the corners.
 * Nothing is drawn where the chart is: the middle of the sheet is masked out, feathered, so the cone's matte band and
 * the plate always lie on bare paper. Static; drawn in pixels for the sheet's own size.
 */

type Props = { width: number; height: number; worldline: Worldline };

const U = 44;
/** Half the length of the construction's axes (its arrows' tips), in units before scaling. */
const L = 5.6 * U;
/** The construction's reach above its origin (the ct label) and below it (FIG. 0 under the axes), before scaling. */
const REACH_UP = L + 16;
const REACH_DOWN = L + 37;
/** The catalogue card: its size, and its place off the sheet's lower right corner. */
const CARD = { w: 260, h: 170, right: 70, bottom: 36 };
/** The sheet's frame (MemorySpace.css .m-frame): nothing is drawn across it or in the margin outside. */
const FRAME = 15;
/** Inside the frame the drawing keeps the panes' margins: the title block above, 44px to the right edge. */
const TOP = 190;
const EDGE = 58;
/** Clear paper between FIG. 0 and the card. */
const GAP = 32;

/**
 * Where the construction goes and how large: sized to the height between the title block and the card (never above
 * its drawn size), its axes' tips and FIG. 0 inside the frame, FIG. 0 clear of the card.
 */
export function backdropLayout(width: number, height: number) {
  const card = { x: width - CARD.right - CARD.w, y: height - CARD.bottom - CARD.h, w: CARD.w, h: CARD.h };
  const room = card.y - GAP - TOP;
  const s = Math.min(1, Math.floor((room / (REACH_UP + REACH_DOWN)) * 1000) / 1000);
  const fig = { x: width - EDGE - L * s, y: TOP + (room - (REACH_UP + REACH_DOWN) * s) / 2 + REACH_UP * s };
  return { s, fig, card, axisEnd: fig.x + L * s, captionBottom: fig.y + REACH_DOWN * s };
}

function hyperbola(a: number, span: number, timelike: boolean): string {
  // t² − x² = a² (timelike, future branch, t up the page) or x² − t² = a² (spacelike, right branch)
  let d = '';
  for (let k = -span; k <= span; k += 0.08) {
    const p = a * Math.cosh(k);
    const q = a * Math.sinh(k);
    const [x, y] = timelike ? [q, -p] : [p, -q];
    d += `${d ? 'L' : 'M'}${f1(x)} ${f1(y)}`;
  }
  return d;
}

/** The world line: x(t), never steeper than light (|dx/dt| < 0.6). */
const worldX = (t: number) => 0.9 * U * Math.sin(t / (2.2 * U)) + 0.15 * t;

function worldLine(t0: number, t1: number): string {
  let d = '';
  for (let t = t0; t <= t1; t += 6) d += `${d ? 'L' : 'M'}${f1(worldX(t))} ${f1(-t)}`;
  return d;
}

const EVENTS = [-3.4, -1, 1.5, 3.9].map((k) => k * U);
const SUB = ['₁', '₂', '₃', '₄'];

function Construction() {
  const axisTicks = [];
  for (let k = -5; k <= 5; k += 1) {
    if (!k) continue;
    const major = k % 2 === 0;
    axisTicks.push(<path key={`t${k}`} className={major ? 'tk' : 'tk fine'} d={`M${major ? -7 : -4} ${-k * U}H${major ? 7 : 4}`} />);
    axisTicks.push(<path key={`x${k}`} className={major ? 'tk' : 'tk fine'} d={`M${k * U} ${major ? -7 : -4}V${major ? 7 : 4}`} />);
  }
  return (
    <g>
      {/* axes, light lines and their continuation */}
      <path className="ln strong" d={`M0 ${L}V${-L}M${-L} 0H${L}`} />
      <path className="ln" d={`M0 ${-L}l-4 10M0 ${-L}l4 10M${L} 0l-10 -4M${L} 0l-10 4`} />
      <path className="ln" d={`M${-L} ${L}L${L} ${-L}M${-L} ${-L}L${L} ${L}`} />
      <path className="cl" d={`M${L} ${-L}l${2 * U} ${-2 * U}M${-L} ${-L}l${-2 * U} ${-2 * U}`} />
      {axisTicks}
      {[2, 4].map((k) => <text key={k} className="num" x={-14} y={-k * U + 6} textAnchor="end">{k}</text>)}
      {[2, 4].map((k) => <text key={k} className="num" x={k * U} y={30} textAnchor="middle">{k}</text>)}
      <text className="ax" x={12} y={-L + 6}>ct</text>
      <text className="ax" x={L - 6} y={-14} textAnchor="end">x</text>
      {/* invariant hyperbolae, the future and the elsewhere */}
      {[1.5, 2.8, 4].map((a) => <path key={`f${a}`} className="curve" d={hyperbola(a * U, a > 2 ? 0.85 : 1.3, true)} />)}
      {[2, 3.6].map((a) => <path key={`s${a}`} className="curve faint" d={hyperbola(a * U, a > 3 ? 0.6 : 1, false)} />)}
      {/* one world line through it, each event with its own small cone and proper time */}
      <path className="wl" d={worldLine(-5.4 * U, 5.4 * U)} />
      {EVENTS.map((t, i) => {
        const x = worldX(t);
        const y = -t;
        return (
          <g key={t} transform={`translate(${f1(x)} ${f1(y)})`}>
            <path className="dash" d={`M-26 -26L0 0L26 -26M-18 18L0 0L18 18`} />
            <circle className="ev" r={3} />
            <text className="ax small" x={12} y={4}>τ{SUB[i]}</text>
          </g>
        );
      })}
      <path className="ln" d={arc(1.2 * U, -90, -45)} />
      <text className="cap sub" x={-L} y={L + 34}>FIG. 0 — LIGHT CONE · CONSTRUCTION · VERSO</text>
    </g>
  );
}

function TimeScale({ top, bottom }: { top: number; bottom: number }) {
  const ticks = [];
  let n = 0;
  for (let y = bottom; y >= top; y -= 12, n += 1) {
    const major = n % 5 === 0;
    ticks.push(<path key={y} className={major ? 'tk' : 'tk fine'} d={`M0 ${y}H${major ? 14 : 7}`} />);
    if (major && n % 10 === 0) ticks.push(<text key={`n${y}`} className="num small" x={22} y={y + 5}>{n / 10}</text>);
  }
  return (
    <g>
      <path className="ln" d={`M0 ${bottom}V${top}M-4 ${top}H4`} />
      <path className="cl" d={`M-10 ${bottom}V${top}`} />
      {ticks}
      <text className="ax" x={-2} y={top - 14} textAnchor="middle">t</text>
    </g>
  );
}

function Card() {
  const rows = [0, 1, 2, 3, 4];
  return (
    <g>
      <path className="ln" d={`M0 0H${CARD.w}V${CARD.h}H0Z`} />
      <path className="tk" d="M0 30H260" />
      <path className="dash" d="M38 0V170" />
      {rows.map((r) => <path key={r} className="tk fine" d={`M44 ${54 + r * 20}H248`} />)}
      {rows.map((r) => <text key={r} className="cap sub" x={8} y={58 + r * 20}>{String(r + 1).padStart(2, '0')}</text>)}
      <text className="cap" x={12} y={20}>NO. 0000 — INDEX</text>
      <circle className="ln" cx={130} cy={155} r={6} />
    </g>
  );
}

function Registration({ x, y }: { x: number; y: number }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <circle className="ln" r={9} />
      <path className="ln" d="M-15 0H15M0 -15V15" />
    </g>
  );
}

export const MemoryBackdrop = memo(function MemoryBackdrop({ width, height, worldline }: Props) {
  const id = useId().replace(/:/g, '');
  const { cx, cy, radius: R } = plateGeometry(width, height);
  const { s, fig, card } = backdropLayout(width, height);
  return (
    <svg className="m-backdrop" data-testid="memory-backdrop" data-worldline={worldline} aria-hidden="true"
      width={width} height={height} viewBox={`0 0 ${width} ${height}`} data-reduced-fade="transition">
      <defs>
        {/* The chart's ground: the plate's disc, the cone seen from its usual pitch (disc above, body below) and the
            labels round them stay bare paper; the drawing feathers out before it gets there. */}
        <filter id={`${id}-feather`} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation={f1(R * 0.12)} />
        </filter>
        <mask id={`${id}-clear`} maskUnits="userSpaceOnUse" x={0} y={0} width={width} height={height}>
          <rect x={FRAME} y={FRAME} width={Math.max(0, width - 2 * FRAME)} height={Math.max(0, height - 2 * FRAME)} fill="#fff" />
          <g fill="#000" filter={`url(#${id}-feather)`}>
            <ellipse data-zone="disc" cx={cx} cy={f1(cy - 0.53 * R)} rx={f1(1.5 * R)} ry={f1(0.72 * R)} />
            <circle data-zone="body" cx={cx} cy={f1(cy + 0.1 * R)} r={f1(1.2 * R)} />
          </g>
        </mask>
      </defs>
      <g mask={`url(#${id}-clear)`}>
        <g transform={`translate(${f1(fig.x)} ${f1(fig.y)}) scale(${s})`}><Construction /></g>
        <g transform={`translate(64 0)`}><TimeScale top={200} bottom={height - 190} /></g>
        <g transform={`translate(${f1(card.x)} ${f1(card.y)})`}><Card /></g>
        <Registration x={width - 56} y={f1(height * 0.24)} />
        <Registration x={44} y={height - 150} />
      </g>
    </svg>
  );
});
