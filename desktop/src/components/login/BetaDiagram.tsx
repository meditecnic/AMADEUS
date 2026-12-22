import { memo, type CSSProperties } from 'react';

/**
 * The faint drawing under the β sheet's specimens: instruments of an old astronomy set out in a cold, pale silver
 * line, as if drafted on the wall long before the prints were pinned over it. An astrolabe rose under the large print
 * at the top left, a double-rimmed dial, a ruled ring with small circles riding it under the print on the right, a
 * target, a protractor at the foot, and small reticles, all joined rim to rim by straight construction lines into one
 * closed circuit round the sheet (U 12-08), a lit node only at the centres (U 12-08: no more). A few of the rings
 * turn, very slowly. Drawn here, not traced from any picture; 1920 × 1080 user space, cut to the window the way the Steins;Gate
 * plate is.
 */

const f = (n: number) => n.toFixed(1);
const pt = (cx: number, cy: number, r: number, deg: number) => {
  const a = ((deg - 90) * Math.PI) / 180;
  return [cx + Math.cos(a) * r, cy + Math.sin(a) * r] as const;
};
function ticks(cx: number, cy: number, r: number, n: number, len: (i: number) => number, from = 0, to = 360) {
  let d = '';
  for (let i = 0; i < n; i++) {
    const deg = from + ((to - from) * i) / (to - from === 360 ? n : n - 1);
    const l = len(i);
    if (!l) continue;
    const [x0, y0] = pt(cx, cy, r, deg), [x1, y1] = pt(cx, cy, r - l, deg);
    d += `M${f(x0)} ${f(y0)}L${f(x1)} ${f(y1)}`;
  }
  return d;
}
function spokes(cx: number, cy: number, r0: number, r1: number, n: number, off = 0) {
  let d = '';
  for (let i = 0; i < n; i++) {
    const [x0, y0] = pt(cx, cy, r0, off + (360 * i) / n), [x1, y1] = pt(cx, cy, r1, off + (360 * i) / n);
    d += `M${f(x0)} ${f(y0)}L${f(x1)} ${f(y1)}`;
  }
  return d;
}
function arc(cx: number, cy: number, r: number, a0: number, a1: number) {
  const [x0, y0] = pt(cx, cy, r, a0), [x1, y1] = pt(cx, cy, r, a1);
  return `M${f(x0)} ${f(y0)}A${r} ${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${f(x1)} ${f(y1)}`;
}

function sector(cx: number, cy: number, r: number, a0: number, a1: number) {
  const [x0, y0] = pt(cx, cy, r, a0), [x1, y1] = pt(cx, cy, r, a1);
  return `M${cx} ${cy}L${f(x0)} ${f(y0)}A${r} ${r} 0 0 1 ${f(x1)} ${f(y1)}Z`;
}

/* the instruments */
interface Stop { x: number; y: number; r: number }
const ROSE: Stop = { x: 330, y: 300, r: 150 };
const DIAL: Stop = { x: 1010, y: 118, r: 128 };
const RING: Stop = { x: 1712, y: 690, r: 214 };
const TARGET: Stop = { x: 1760, y: 330, r: 64 };
const PROT: Stop = { x: 560, y: 1000, r: 196 };
const RIDERS: Stop[] = [204, 238, 292].map((deg) => {
  const [x, y] = pt(RING.x, RING.y, RING.r, deg);
  return { x, y, r: deg === 238 ? 34 : 24 };
});
const RETICLES: Stop[] = [
  { x: 92, y: 160, r: 16 }, { x: 700, y: 240, r: 22 }, { x: 1792, y: 128, r: 20 }, { x: 1390, y: 560, r: 14 },
  { x: 1460, y: 840, r: 18 }, { x: 1290, y: 772, r: 30 }, { x: 900, y: 1010, r: 24 }, { x: 380, y: 730, r: 24 },
];
const [R0, R1, R2, R3, R4, R5, R6, R7] = RETICLES;

/* the circuit, clockwise from the rose: over the top through the dial, down the right through the target, into the
   ring at its upper rider and out at its middle one, back along under the form and the foot of the wall through the
   protractor, and up again to the rose, kept clear of the equations; one spur out to the corner */
const CIRCUIT: [Stop, Stop][] = [
  [ROSE, R1], [R1, DIAL], [DIAL, R2], [R2, TARGET], [TARGET, R3], [R3, RIDERS[2]], [RIDERS[1], R4], [R4, R5],
  [R5, R6], [R6, PROT], [PROT, R7], [R7, ROSE], [R0, ROSE],
];
const rimToRim = ([a, b]: [Stop, Stop]) => {
  const d = Math.hypot(b.x - a.x, b.y - a.y), ux = (b.x - a.x) / d, uy = (b.y - a.y) / d;
  return [a.x + ux * a.r, a.y + uy * a.r, b.x - ux * b.r, b.y - uy * b.r] as const;
};
const LINKS = CIRCUIT.map(rimToRim);
const NODES: [number, number][] = [ROSE, DIAL, TARGET, ...RETICLES].map(({ x, y }) => [x, y]);

const ROSE_QUADS_LOCAL = [0, 90, 180, 270].map((a) => sector(0, 0, 44, a, a + 45)).join('');
const ROSE_SPOKES_LOCAL = spokes(0, 0, 0, 44, 8);
const DIAL_SPOKES_LOCAL = spokes(0, 0, 30, DIAL.r - 8, 36);
const RING_TICKS_LOCAL = ticks(0, 0, RING.r, 180, (i) => (i % 15 ? 6 : 16));

const STATIC_LINKS_D = LINKS.map(([a, b, c, d]) => `M${f(a)} ${f(b)}L${f(c)} ${f(d)}`).join('');
const ROSE_TICKS_D = ticks(ROSE.x, ROSE.y, ROSE.r, 120, (i) => (i % 10 ? 5 : 13));
const ROSE_OUTER_SPOKES_D = spokes(ROSE.x, ROSE.y, 46, ROSE.r - 12, 12);
const DIAL_TICKS_D = ticks(DIAL.x, DIAL.y, DIAL.r + 26, 31, (i) => (i % 5 ? 5 : 11), 110, 170);
const DIAL_ARC_D = arc(DIAL.x, DIAL.y, DIAL.r + 26, 110, 170);
const RING_SPOKES_D = spokes(RING.x, RING.y, RING.r * 0.62, RING.r - 12, 8, 22.5);
const PROT_OUTER_D = `${arc(PROT.x, PROT.y, PROT.r, -90, 90)}M${PROT.x - PROT.r - 20} ${PROT.y}H${PROT.x + PROT.r + 20}`;
const PROT_INNER_D = arc(PROT.x, PROT.y, PROT.r - 34, -90, 90);
const PROT_TICKS_D = ticks(PROT.x, PROT.y, PROT.r, 91, (i) => (i % 10 ? (i % 5 ? 5 : 9) : 15), -90, 90);
const PROT_RADIALS_D = [-60, -30, 0, 30, 60].map((deg) => {
  const [x0, y0] = pt(PROT.x, PROT.y, 18, deg), [x1, y1] = pt(PROT.x, PROT.y, PROT.r - 34, deg);
  return `M${f(x0)} ${f(y0)}L${f(x1)} ${f(y1)}`;
}).join('');

export const BetaDiagram = memo(function BetaDiagram() {
  const roseR = 46;
  const dialR = DIAL.r - 6;
  const ringR = RING.r + 2;
  return (
    <div className="bt-diagram-wrap" aria-hidden="true">
      <svg className="bt-diagram" viewBox="0 0 1920 1080" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
        <path className="d-link" d={STATIC_LINKS_D} />

        {/* astrolabe rose */}
        <g className="d-rose">
          <circle className="d-line" cx={ROSE.x} cy={ROSE.y} r={ROSE.r} />
          <circle className="d-faint" cx={ROSE.x} cy={ROSE.y} r={ROSE.r - 12} />
          <circle className="d-dash" cx={ROSE.x} cy={ROSE.y} r={92} />
          <path className="d-tick" d={ROSE_TICKS_D} />
          <path className="d-faint" d={ROSE_OUTER_SPOKES_D} />
        </g>

        {/* the double-rimmed dial */}
        <g>
          <circle className="d-line" cx={DIAL.x} cy={DIAL.y} r={DIAL.r} />
          <circle className="d-line" cx={DIAL.x} cy={DIAL.y} r={DIAL.r - 8} />
          <circle className="d-faint" cx={DIAL.x} cy={DIAL.y} r={30} />
          <path className="d-dot" d={`M${DIAL.x - 190} ${DIAL.y}H${DIAL.x + 190}M${DIAL.x} ${DIAL.y - 170}V${DIAL.y + 180}`} />
          <path className="d-tick" d={DIAL_TICKS_D} />
          <path className="d-line" d={DIAL_ARC_D} />
        </g>

        {/* the ruled ring, low on the right, with circles riding its rim */}
        <g>
          <circle className="d-line" cx={RING.x} cy={RING.y} r={RING.r} />
          <circle className="d-faint" cx={RING.x} cy={RING.y} r={RING.r - 12} />
          <circle className="d-dash" cx={RING.x} cy={RING.y} r={RING.r * 0.62} />
          <path className="d-faint" d={RING_SPOKES_D} />
          {RIDERS.map(({ x, y, r }, i) => (
            <g key={i}><circle className="d-line" cx={f(x)} cy={f(y)} r={r} /><circle className="d-faint" cx={f(x)} cy={f(y)} r={r - 10} /></g>
          ))}
        </g>

        {/* the target */}
        <g>
          {[64, 50, 36, 22].map((r) => <circle key={r} className={r === 64 ? 'd-line' : 'd-faint'} cx={TARGET.x} cy={TARGET.y} r={r} />)}
          <path className="d-faint" d={`M${TARGET.x - 96} ${TARGET.y}H${TARGET.x + 96}M${TARGET.x} ${TARGET.y - 96}V${TARGET.y + 96}`} />
        </g>

        {/* the protractor, standing on the foot of the wall */}
        <g>
          <path className="d-line" d={PROT_OUTER_D} />
          <path className="d-faint" d={PROT_INNER_D} />
          <path className="d-tick" d={PROT_TICKS_D} />
          <path className="d-faint" d={PROT_RADIALS_D} />
        </g>

        {/* small reticles on the circuit */}
        {RETICLES.map(({ x, y, r }, i) => (
          <g key={i}>
            <circle className="d-line" cx={x} cy={y} r={r} />
            <path className="d-faint" d={`M${x - r - 8} ${y}H${x + r + 8}M${x} ${y - r - 8}V${y + r + 8}`} />
          </g>
        ))}

        {NODES.map(([x, y], i) => <circle key={i} className="d-node" cx={f(x)} cy={f(y)} r={2.6} />)}
      </svg>

      <div className="bt-turns">
        <div className="bt-turn-part" style={{ '--ux': ROSE.x, '--uy': ROSE.y, '--r': roseR } as CSSProperties}>
          <svg className="bt-diagram d-turn slow" viewBox={`${-roseR} ${-roseR} ${roseR * 2} ${roseR * 2}`} focusable="false">
            <circle className="d-line" cx={0} cy={0} r={44} />
            <path className="d-fill" d={ROSE_QUADS_LOCAL} />
            <path className="d-faint" d={ROSE_SPOKES_LOCAL} />
          </svg>
        </div>
        <div className="bt-turn-part" style={{ '--ux': DIAL.x, '--uy': DIAL.y, '--r': dialR } as CSSProperties}>
          <svg className="bt-diagram d-turn" viewBox={`${-dialR} ${-dialR} ${dialR * 2} ${dialR * 2}`} focusable="false">
            <path className="d-faint" d={DIAL_SPOKES_LOCAL} />
          </svg>
        </div>
        <div className="bt-turn-part" style={{ '--ux': RING.x, '--uy': RING.y, '--r': ringR } as CSSProperties}>
          <svg className="bt-diagram d-turn back" viewBox={`${-ringR} ${-ringR} ${ringR * 2} ${ringR * 2}`} focusable="false">
            <path className="d-tick" d={RING_TICKS_LOCAL} />
          </svg>
        </div>
      </div>
    </div>
  );
});
