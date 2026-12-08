import { forwardRef, memo, useImperativeHandle, useState, type CSSProperties } from 'react';
import type { BlueprintHandle } from './Blueprint';
import './BetaScope.css';

/**
 * The β terminal's viewport (design [480] direction B, with direction C's light cone on its right half): a dark
 * screen behind an amber double frame, seen through a darkroom wall. On the right half, a light cone cut along its
 * axis opens from an event low in the frame; one warm worldline runs up through it and out of the window, and the
 * branch that split from it, the other worldline's, is rubbed out with an eraser. A warm beam of tungsten light comes
 * out of the event along the cone. Faint columns of ones and zeros stand behind it, as on a terminal's screen.
 * On the left edge a filament scale lights one division per key (the β counterpart of the Steins;Gate escapement).
 * Drawn here, not traced from anything; the eraser marks are the repository's own texture (assets/PROVENANCE.md).
 *
 * User space: 1600 × 900, sliced to the viewport and kept to its right, so the cone always stays clear of the form.
 */

const W = 1600, H = 900;
const DEG = Math.PI / 180;
const f1 = (v: number) => Math.round(v * 10) / 10;

/* The event the cone opens from, its axis and its half-angle. */
const V = { x: 812, y: 812 };
const AXIS = -54 * DEG;
const HALF = 21 * DEG;
const A: [number, number] = [Math.cos(AXIS), Math.sin(AXIS)];
const N: [number, number] = [Math.cos(AXIS + 90 * DEG), Math.sin(AXIS + 90 * DEG)];
const TAN = Math.tan(HALF);
const FORE = 0.2;
const REACH = 1500;

/** A point at distance t along the axis, offset across it by f of the cone's half-width there (f in −1…1). */
const at = (t: number, f: number): [number, number] => {
  const w = t * TAN * f;
  return [V.x + A[0] * t + N[0] * w, V.y + A[1] * t + N[1] * w];
};
const pts = (ps: [number, number][]) => ps.map(([x, y], i) => `${i ? 'L' : 'M'}${f1(x)} ${f1(y)}`).join('');

/** The cone's rim at distance t: the near half (u from 0 to π) and the far half. */
const rimPt = (t: number, u: number): [number, number] => {
  const w = t * TAN;
  const [cx, cy] = [V.x + A[0] * t, V.y + A[1] * t];
  return [cx + N[0] * w * Math.cos(u) + A[0] * w * FORE * Math.sin(u), cy + N[1] * w * Math.cos(u) + A[1] * w * FORE * Math.sin(u)];
};
const RIMS = [120, 250, 400, 570, 760, 980, 1230];
const rimHalf = (t: number, from: number) => pts(Array.from({ length: 33 }, (_, i) => rimPt(t, from + (Math.PI * i) / 32)));
const RIM_NEAR = RIMS.map((t) => rimHalf(t, 0)).join('');
const RIM_FAR = RIMS.map((t) => rimHalf(t, Math.PI)).join('');
const EDGES = pts([at(REACH, -1), [V.x, V.y], at(REACH, 1)]);
/* generatrices: lines of the cone's surface, from the event to its far rim */
const GEN_NEAR = Array.from({ length: 7 }, (_, i) => pts([[V.x, V.y], rimPt(REACH, (Math.PI * (i + 1)) / 8)])).join('');
const GEN_FAR = Array.from({ length: 7 }, (_, i) => pts([[V.x, V.y], rimPt(REACH, Math.PI + (Math.PI * (i + 1)) / 8)])).join('');

/* Worldlines: a lateral wander f(t) inside the cone, sampled along the axis. */
const line = (f: (t: number) => number, t0: number, t1: number, step = 6) => {
  const ps: [number, number][] = [];
  for (let t = t0; t <= t1; t += step) ps.push(at(Math.max(t, 0.001), f(t)));
  return pts(ps);
};
const main = (t: number) => 0.1 * Math.sin(t / 190 + 0.4) + 0.05 * Math.sin(t / 61) - 0.04;
const SPLIT = 236;
const silver = (t: number) => main(SPLIT) - 0.78 * Math.pow(Math.max(0, t - SPLIT) / 900, 0.82) + 0.03 * Math.sin(t / 47);
const MAIN = line(main, 0, REACH);
const SILVER = line(silver, SPLIT, REACH);
const SPLIT_AT = at(SPLIT, main(SPLIT));
/* the faint bundle of worldlines not taken, each ending where it was given up */
const BUNDLE = [
  { f: (t: number) => 0.62 * Math.pow(t / 900, 0.7) + 0.04 * Math.sin(t / 37), end: 520 },
  { f: (t: number) => 0.34 + 0.12 * Math.sin(t / 140), end: 760 },
  { f: (t: number) => -0.28 + 0.1 * Math.sin(t / 90 + 1), end: 430 },
  { f: (t: number) => 0.82 * Math.pow(t / 1400, 0.5), end: 980 },
  { f: (t: number) => -0.5 * Math.pow(t / 700, 0.9) + 0.05 * Math.sin(t / 29), end: 320 },
  { f: (t: number) => 0.18 - 0.2 * Math.sin(t / 220), end: 1180 },
];
const BUNDLE_D = BUNDLE.map(({ f, end }) => line(f, 0, end, 8)).join('');
const BUNDLE_ENDS = BUNDLE.map(({ f, end }) => at(end, f(end)));
/* the eraser's work runs along the silver branch, from a little past the split */
const ERASE_FROM = at(SPLIT + 120, silver(SPLIT + 120));
const ERASE_TO = at(SPLIT + 760, silver(SPLIT + 760));
const RUB = (() => {
  const [cx, cy] = at(SPLIT + 420, silver(SPLIT + 420));
  const ang = (Math.atan2(ERASE_TO[1] - ERASE_FROM[1], ERASE_TO[0] - ERASE_FROM[0]) * 180) / Math.PI;
  const w = 820, h = 462;
  return { x: f1(cx - w / 2), y: f1(cy - h / 2), w, h, transform: `rotate(${f1(ang)} ${f1(cx)} ${f1(cy)})` };
})();

/* Seeded dust in the beam. */
function seeded(seed: number) {
  let s = seed >>> 0;
  return () => { s = (Math.imul(s ^ (s >>> 15), 2246822507) + 0x9e3779b9) >>> 0; return s / 4294967296; };
}
const MOTES = (() => {
  const rnd = seeded(1129848);
  return Array.from({ length: 64 }, () => {
    const t = 60 + Math.pow(rnd(), 0.7) * 1100;
    const [x, y] = at(t, (rnd() * 2 - 1) * 1.25);
    return { x: f1(x), y: f1(y), r: f1(0.5 + rnd() * 1.3), o: f1(0.18 + rnd() * 0.5) };
  });
})();
/* Columns of the data curtain. */
const RAIN = (() => {
  const rnd = seeded(48596);
  return Array.from({ length: 16 }, () => Array.from({ length: 64 }, () => (rnd() < 0.5 ? '0' : '1')).join(''));
})();
/** Divisions of the filament scale: one lights for each key. */
const FILAMENTS = 28;

const Figure = memo(function Figure() {
  return (
    <svg className="bt-fig" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMaxYMid slice" aria-hidden="true" focusable="false">
      <defs>
        <radialGradient id="bt-beam" cx={V.x} cy={V.y} r="1300" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#ffcf96" stopOpacity=".5" />
          <stop offset=".18" stopColor="#f0a060" stopOpacity=".2" />
          <stop offset=".5" stopColor="#c87a3e" stopOpacity=".07" />
          <stop offset="1" stopColor="#a85f2c" stopOpacity="0" />
        </radialGradient>
        <radialGradient id="bt-core" cx={V.x} cy={V.y} r="150" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#fff1dc" stopOpacity=".95" />
          <stop offset=".12" stopColor="#ffc685" stopOpacity=".55" />
          <stop offset=".45" stopColor="#e88a45" stopOpacity=".14" />
          <stop offset="1" stopColor="#e88a45" stopOpacity="0" />
        </radialGradient>
        <filter id="bt-soft" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="26" /></filter>
        <filter id="bt-softer" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="60" /></filter>
        <filter id="bt-glow" x="-20%" y="-20%" width="140%" height="140%">
          <feGaussianBlur stdDeviation="3.2" result="b" />
          <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
        </filter>
        {/* The eraser: its marks, turned to black ink, rub the silver branch out of a white mask; the rubbing starts
            a little past the split, so the branch is seen leaving before it is gone. */}
        <filter id="bt-ink" colorInterpolationFilters="sRGB">
          <feColorMatrix type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 3.2 -.25" />
        </filter>
        <linearGradient id="bt-fade" gradientUnits="userSpaceOnUse" x1={ERASE_FROM[0]} y1={ERASE_FROM[1]} x2={ERASE_TO[0]} y2={ERASE_TO[1]}>
          <stop offset="0" stopColor="#fff" />
          <stop offset=".42" stopColor="#c8c8c8" />
          <stop offset=".78" stopColor="#2a2a2a" />
          <stop offset="1" stopColor="#000" />
        </linearGradient>
        <mask id="bt-erase" maskUnits="userSpaceOnUse" x="0" y="0" width={W} height={H}>
          <rect width={W} height={H} fill="url(#bt-fade)" />
          <image href="/assets/sheet/eraser.webp" x={RUB.x} y={RUB.y} width={RUB.w} height={RUB.h} filter="url(#bt-ink)" transform={RUB.transform} />
        </mask>
      </defs>

      {/* the beam: a wide soft wash, then the cone's own light, then the hot point it comes from */}
      <g className="bt-beam">
        <path d={pts([[V.x, V.y], at(REACH, -2.1), at(REACH, 2.1)])} fill="url(#bt-beam)" filter="url(#bt-softer)" opacity=".75" />
        <path d={pts([[V.x, V.y], at(REACH, -1.05), at(REACH, 1.05)])} fill="url(#bt-beam)" filter="url(#bt-soft)" />
        <circle cx={V.x} cy={V.y} r="150" fill="url(#bt-core)" />
      </g>
      <g className="bt-motes">
        {MOTES.map((m, i) => <circle key={i} cx={m.x} cy={m.y} r={m.r} style={{ opacity: m.o }} />)}
      </g>

      {/* the cone: rims (near half solid, far half hidden), edges and generatrices */}
      <g className="bt-cone">
        <path className="far" d={RIM_FAR + GEN_FAR} />
        <path className="gen" d={GEN_NEAR} />
        <path className="rim" pathLength={1} d={RIM_NEAR} />
        <path className="edge" pathLength={1} d={EDGES} />
      </g>

      {/* the worldlines not taken, faint, each given up at a small mark */}
      <g className="bt-bundle">
        <path d={BUNDLE_D} />
        {BUNDLE_ENDS.map(([x, y], i) => <path key={i} className="end" d={`M${f1(x - 3)} ${f1(y)}H${f1(x + 3)}M${f1(x)} ${f1(y - 3)}V${f1(y + 3)}`} />)}
      </g>

      {/* the other worldline's branch, rubbed out, and the graphite the rubbing left */}
      <g className="bt-erased">
        <image className="smear" href="/assets/sheet/eraser.webp" x={RUB.x} y={RUB.y} width={RUB.w} height={RUB.h} transform={RUB.transform} />
        <path className="silver" mask="url(#bt-erase)" d={SILVER} />
      </g>

      {/* this worldline: warm, unbroken, out of the window */}
      <g className="bt-main">
        <path className="glow" d={MAIN} filter="url(#bt-glow)" />
        <path className="ink" pathLength={1} d={MAIN} />
        <path className="pulse" pathLength={1} d={MAIN} />
      </g>
      <g className="bt-nodes">
        <circle className="ring" cx={f1(SPLIT_AT[0])} cy={f1(SPLIT_AT[1])} r="6.5" />
        <circle className="dot" cx={f1(SPLIT_AT[0])} cy={f1(SPLIT_AT[1])} r="2" />
        <circle className="ring" cx={V.x} cy={V.y} r="9" />
        <path className="cross" d={`M${V.x - 22} ${V.y}H${V.x - 12}M${V.x + 12} ${V.y}H${V.x + 22}M${V.x} ${V.y - 22}V${V.y - 12}M${V.x} ${V.y + 12}V${V.y + 22}`} />
        <circle className="origin" cx={V.x} cy={V.y} r="2.6" />
      </g>
    </svg>
  );
});

/**
 * A corner of the amber double frame: two small buses of circuit runs leave its edges and turn out onto the wall,
 * each ending in a via, and a metal locating bracket sits on the corner. Drawn for the top left; the others mirror it.
 * The frame's corner is at (90, 70) in the corner's own space.
 */
const RUNS = [
  'M112 70V62L102 52H66', 'M121 70V53L111 43H52', 'M130 70V44L120 34H38',
  'M90 92H82L72 82V64', 'M90 101H73L63 91V70',
];
const VIAS: [number, number][] = [[63, 52], [49, 43], [35, 34], [72, 61], [63, 67]];
const Corner = memo(function Corner({ at: where }: { at: 'tl' | 'tr' | 'bl' | 'br' }) {
  return (
    <span className={`bt-corner ${where}`} aria-hidden="true">
      <svg viewBox="0 0 180 150" focusable="false">
        {RUNS.map((d, i) => <path key={i} className="run" pathLength={1} d={d} style={{ '--k': i } as CSSProperties} />)}
        {VIAS.map(([x, y], i) => <circle key={i} className="via" cx={x} cy={y} r="2.6" style={{ '--k': i } as CSSProperties} />)}
      </svg>
      <i className="bracket" />
    </span>
  );
});

export const BetaScope = forwardRef<BlueprintHandle, { reduced: boolean; busy: boolean }>(function BetaScope({ reduced, busy }, ref) {
  const [lit, setLit] = useState(0);
  const [jammed, setJammed] = useState(0);
  useImperativeHandle(ref, () => ({
    tick: (n = 1) => setLit((c) => (((c + n) % (FILAMENTS + 1)) + FILAMENTS + 1) % (FILAMENTS + 1)),
    jam: () => {
      setLit((c) => Math.max(0, c - 1));
      if (!reduced) setJammed((k) => k + 1);
    },
  }), [reduced]);

  return (
    <div className={`bt${busy ? ' is-busy' : ''}`} aria-hidden="true">
      <div className="bt-screen">
        <div className="bt-glass" />
        <div className="bt-grid" />
        <div className="bt-rain">
          {RAIN.map((col, i) => <span key={i} style={{ '--i': i } as CSSProperties}>{col}{col}</span>)}
        </div>
        <Figure />
        <div className="bt-crt" />
      </div>
      <div key={jammed} className={`bt-filament${jammed ? ' is-jam' : ''}`}>
        {Array.from({ length: FILAMENTS }, (_, i) => <i key={i} className={i < lit ? 'on' : undefined} />)}
      </div>
      <span className="bt-frame" />
      <Corner at="tl" /><Corner at="tr" /><Corner at="bl" /><Corner at="br" />
    </div>
  );
});
