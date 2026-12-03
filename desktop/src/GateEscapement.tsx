import type { CSSProperties, ReactNode } from 'react';
import { arc, escapeWheel, f1, polar } from './workstation/drafting';

/*
 * Direction A — the login's drafting sheet, empty, with one small figure drawn on it while the local service starts:
 * a clock escapement (escape wheel and anchor) beating once a second. Drawn here, not traced from anything.
 * Figure space is 640 × 440; the wheel and anchor are separate drawings so each turns on its own layer.
 */

const W = { x: 320, y: 262 };
const R = 118;
const TEETH = 30;
const DY = R + 66;
const P = { x: W.x, y: W.y - DY };
const WHEEL = escapeWheel(TEETH, R);
const SPOKES = [0, 72, 144, 216, 288].map((a) => {
  const [x0, y0] = polar(17, a - 7), [x1, y1] = polar(R * 0.7, a - 2), [x2, y2] = polar(R * 0.7, a + 2), [x3, y3] = polar(17, a + 7);
  return `M${x0} ${y0}L${x1} ${y1}M${x2} ${y2}L${x3} ${y3}`;
}).join('');
/*
 * The anchor about its pivot (wheel centre DY below): a band concentric with the wheel spanning a few teeth, a pallet at
 * each end reaching in between the teeth, a stem up to the pivot's hub and the crutch above it.
 */
const ANCHOR = (() => {
  const at = (r: number, a: number) => { const [x, y] = polar(r, a); return `${f1(x)} ${f1(y + DY)}`; };
  const [rin, rout] = [R + 12, R + 30];
  const [a0, a1] = [-126, -54];
  const outer = `M${at(rout, a0)}A${rout} ${rout} 0 0 1 ${at(rout, -96)}L-6 -11.5M6 -11.5L${at(rout, -84)}A${rout} ${rout} 0 0 1 ${at(rout, a1)}`;
  const inner = `M${at(rin, a0 + 9)}A${rin} ${rin} 0 0 1 ${at(rin, a1 - 9)}`;
  const pallet = (a: number, dir: 1 | -1) =>
    `M${at(rout, a)}L${at(R - 14, a + dir * 2)}L${at(R - 10, a + dir * 7)}L${at(rin, a + dir * 9)}`;
  return `${outer}${inner}${pallet(a0, 1)}${pallet(a1, -1)}M0 -13V-60`;
})();
const HUB = [13, 4];
const AR = 104;
/* One tooth's pitch, dimensioned: two extension lines off the rim and an arc between them. */
const DIM = (() => {
  const [a0, a1] = [24, 24 + 360 / TEETH];
  const ext = (a: number) => { const [x0, y0] = polar(R + 6, a); const [x1, y1] = polar(R + 40, a); return `M${x0} ${y0}L${x1} ${y1}`; };
  return { d: `${ext(a0)}${ext(a1)}${arc(R + 32, a0, a1)}`, label: polar(R + 52, (a0 + a1) / 2) };
})();
const LEAD_FROM = polar(R + 2, 152);

const dly = (ms: number) => ({ '--d': `${ms}ms` }) as CSSProperties;
const layer = (cx: number, cy: number, r: number) =>
  ({ left: `${((cx - r) / 640) * 100}%`, top: `${((cy - r) / 440) * 100}%`, width: `${((2 * r) / 640) * 100}%` }) as CSSProperties;

export function GateEscapement({ beta, leaving, children }: { beta: boolean; leaving: boolean; children?: ReactNode }) {
  return (
    <div className={`gate-a${beta ? ' is-beta' : ''}${leaving ? ' is-leaving' : ''}`}>
      <div className="gate-a-paper" aria-hidden="true" />
      <div className="gate-a-grid" aria-hidden="true" />
      <div className="gate-a-frame" aria-hidden="true">
        <div className="zones top">{[1, 2, 3, 4, 5, 6, 7, 8].map((n) => <span key={n}>{n}</span>)}</div>
        <div className="zones bottom">{[1, 2, 3, 4, 5, 6, 7, 8].map((n) => <span key={n}>{n}</span>)}</div>
        <div className="zones left">{['A', 'B', 'C', 'D', 'E', 'F'].map((n) => <span key={n}>{n}</span>)}</div>
        <div className="zones right">{['A', 'B', 'C', 'D', 'E', 'F'].map((n) => <span key={n}>{n}</span>)}</div>
      </div>
      <div className="gate-a-vignette" aria-hidden="true" />
      <div className="gate-a-stack">
      <div className="gate-a-fig" aria-hidden="true">
        <svg className="gate-a-plate" viewBox="0 0 640 440">
          <path className="cl" d={`M${W.x - 186} ${W.y}H${W.x + 186}M${W.x} ${P.y - 70}V${W.y + 160}`} />
          <circle className="dash" cx={W.x} cy={W.y} r={R * 0.92} />
          <g transform={`translate(${W.x} ${W.y})`}>
            <path className="dim" d={DIM.d} />
            <text className="dim-t" x={DIM.label[0]} y={DIM.label[1]} textAnchor="middle" dominantBaseline="central">12°</text>
          </g>
          <path className="lead" d={`M${W.x + LEAD_FROM[0]} ${W.y + LEAD_FROM[1]}L${W.x - 196} ${W.y + 150}H${-40}`} />
          <circle className="lead-dot" cx={W.x + LEAD_FROM[0]} cy={W.y + LEAD_FROM[1]} r={2.4} />
          <text className="cap" x={-36} y={W.y + 138}>FIG. 0 — ESCAPEMENT</text>
          <text className="cap sub" x={-36} y={W.y + 172}>30 T · ONE BEAT A SECOND</text>
        </svg>
        <div className="gate-a-part wheel" style={layer(W.x, W.y, R + 4)}>
          <svg viewBox={`${-R - 4} ${-R - 4} ${2 * R + 8} ${2 * R + 8}`}>
            <path className="ln strong" pathLength={1} style={dly(120)} d={WHEEL} />
            <circle className="ln" pathLength={1} style={dly(260)} r={R * 0.74} />
            <path className="ln" pathLength={1} style={dly(380)} d={SPOKES} />
            <circle className="ln" pathLength={1} style={dly(420)} r={17} />
            <circle className="ln" pathLength={1} style={dly(460)} r={5} />
          </svg>
        </div>
        <div className="gate-a-part anchor" style={layer(P.x, P.y, AR)}>
          <svg viewBox={`${-AR} ${-AR} ${2 * AR} ${2 * AR}`}>
            <path className="ln strong" pathLength={1} style={dly(300)} d={ANCHOR} />
            {HUB.map((r) => <circle key={r} className="ln" pathLength={1} style={dly(340)} r={r} />)}
          </svg>
        </div>
      </div>
      {children}
      </div>
    </div>
  );
}
