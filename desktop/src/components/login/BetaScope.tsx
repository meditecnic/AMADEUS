import { forwardRef, memo, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import type { BlueprintHandle } from './Blueprint';
import { createFlow, type Flow } from './betaFlow';
import { buildNet, fallbackBox, polyline, type FormBox, type Net, type Port } from './betaNet';
import './BetaScope.css';

/**
 * The β terminal's viewport ([480] direction B, centred after U 12-08): a dark screen behind an amber double frame,
 * seen on a darkroom wall. The wordmark and the form sit in the middle of it; from both sides of the screen two data
 * buses fan in and plug into the form, one at each field, and ones and zeros run along them into it. Far behind the
 * glass, faint rows of bits drift in from the edges. A key sends a packet in (the β counterpart of the Steins;Gate
 * escapement), checking speeds every bus up, a refused password stalls them red. Everything here is drawn by this
 * code; nothing is traced from anything.
 */

const f1 = (v: number) => Math.round(v * 10) / 10;

/** An arc about (cx, cy) from a to b degrees. */
const arc = (cx: number, cy: number, r: number, a: number, b: number) => {
  const p = (d: number) => `${f1(cx + r * Math.cos((d * Math.PI) / 180))} ${f1(cy + r * Math.sin((d * Math.PI) / 180))}`;
  return `M${p(a)}A${r} ${r} 0 0 1 ${p(b)}`;
};
const ticks = (cx: number, cy: number, r: number, a: number, b: number, n: number, len: number) => Array.from({ length: n + 1 }, (_, i) => {
  const d = ((a + ((b - a) * i) / n) * Math.PI) / 180;
  const l = i % 3 === 0 ? len * 1.8 : len;
  return `M${f1(cx + r * Math.cos(d))} ${f1(cy + r * Math.sin(d))}L${f1(cx + (r + l) * Math.cos(d))} ${f1(cy + (r + l) * Math.sin(d))}`;
}).join('');

/**
 * Where a bus meets the form: the vias, a clamp bar across the bus, and round it, facing out, a socket's two arcs: an
 * inner one ticked like a scale, an outer one whose dashes creep towards the field.
 */
function Socket({ p, k }: { p: Port; k: number }) {
  const out = p.side < 0 ? 180 : 0;
  const r1 = p.half + 11;
  const r2 = r1 + 7;
  return (
    <g className="bt-socket" style={{ '--k': k } as CSSProperties}>
      <path className="bar" d={`M${p.bar} ${f1(p.y - p.half)}V${f1(p.y + p.half)}M${p.bar - 3} ${f1(p.y - p.half)}h6M${p.bar - 3} ${f1(p.y + p.half)}h6`} />
      <path className="ring" pathLength={1} d={arc(p.bar, p.y, r1, out - 52, out + 52)} />
      <path className="scale" d={ticks(p.bar, p.y, r1, out - 48, out + 48, 12, 2.5)} />
      <path className={`creep${p.side < 0 ? '' : ' rev'}`} d={arc(p.bar, p.y, r2, out - 40, out + 40)} />
    </g>
  );
}

const Bus = memo(function Bus({ net }: { net: Net }) {
  return (
    <svg className="bt-bus" viewBox={`0 0 ${f1(net.w)} ${f1(net.h)}`} preserveAspectRatio="none" focusable="false">
      <g className="runs">
        {net.traces.map((t, i) => (
          <path key={i} pathLength={1} d={polyline(t.pts)} style={{ '--k': (i % 4) + t.row * 2 } as CSSProperties} />
        ))}
      </g>
      <g className="stubs">
        {net.stubs.map((s, i) => <path key={i} d={polyline(s)} />)}
        {net.stubs.map((s, i) => <circle key={`v${i}`} className="via" cx={s[s.length - 1][0]} cy={s[s.length - 1][1]} r="2.2" />)}
      </g>
      {net.ports.map((p, i) => <Socket key={i} p={p} k={i} />)}
      <g className="vias">
        {net.traces.map((t, i) => {
          const [x, y] = t.pts[t.pts.length - 1];
          return <circle key={i} className="via" cx={x} cy={y} r="2.3" />;
        })}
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

/**
 * The form's two rows (and the top of the verse), in the screen's pixels; the centred layout's proportions when they
 * cannot be measured. Read
 * from the document rather than through refs: this runs in the screen's layout effect, before the form's own refs
 * (later in the tree) are attached, and the buses have to be in place for the first frame.
 */
function measure(screen: HTMLElement | null): Net {
  const sr = screen?.getBoundingClientRect();
  const w = sr && sr.width > 1 ? sr.width : 1600;
  const h = sr && sr.height > 1 ? sr.height : 900;
  const form = screen?.closest('.sl-root')?.querySelector('.salieri-login-form');
  const a = form?.querySelector('.sl-row.user')?.getBoundingClientRect();
  const b = form?.querySelector('.sl-row.pwd')?.getBoundingClientRect();
  const verse = screen?.closest('.sl-root')?.querySelector('.sl-verse')?.getBoundingClientRect();
  let box: FormBox = fallbackBox(w, h);
  if (sr && a && b && a.width > 1 && b.width > 1) {
    box = {
      left: Math.min(a.left, b.left) - sr.left,
      right: Math.max(a.right, b.right) - sr.left,
      rows: [a.top + a.height / 2 - sr.top, b.top + b.height / 2 - sr.top],
      floor: verse && verse.height > 1 ? verse.top - sr.top - 14 : undefined,
    };
  }
  return buildNet(w, h, box);
}

export const BetaScope = forwardRef<BlueprintHandle, { reduced: boolean; busy: boolean }>(function BetaScope({ reduced, busy }, ref) {
  const [net, setNet] = useState<Net>(() => buildNet(1600, 900, fallbackBox(1600, 900)));
  const screenRef = useRef<HTMLDivElement>(null);
  const deepRef = useRef<HTMLCanvasElement>(null);
  const flowRef = useRef<HTMLCanvasElement>(null);
  const engine = useRef<Flow | null>(null);

  useImperativeHandle(ref, () => ({
    tick: (n = 1) => { for (let i = 0; i < n; i++) engine.current?.key(); },
    jam: () => { engine.current?.jam(); },
  }), []);

  /* lay the buses out to the form as it stands, and again whenever the window changes size */
  useLayoutEffect(() => {
    let raf = 0;
    const lay = () => { raf = 0; setNet(measure(screenRef.current)); };
    lay();
    const onResize = () => { if (!raf) raf = requestAnimationFrame(lay); };
    window.addEventListener('resize', onResize);
    return () => { window.removeEventListener('resize', onResize); if (raf) cancelAnimationFrame(raf); };
  }, []);

  useEffect(() => {
    const deep = deepRef.current, flow = flowRef.current;
    if (!deep || !flow) return undefined;
    const fl = createFlow(deep, flow, reduced);
    engine.current = fl;
    return () => { fl?.dispose(); engine.current = null; };
  }, [reduced]);
  useEffect(() => { engine.current?.layout(net); }, [net, reduced]);
  useEffect(() => { engine.current?.busy(busy); }, [busy, reduced]);

  return (
    <div className={`bt${busy ? ' is-busy' : ''}`} aria-hidden="true">
      <div ref={screenRef} className="bt-screen">
        <div className="bt-glass" />
        <div className="bt-grid" />
        <canvas ref={deepRef} className="bt-deep" />
        <Bus net={net} />
        <canvas ref={flowRef} className="bt-flow" />
        <div className="bt-scan" />
        <div className="bt-crt" />
      </div>
      <span className="bt-frame" />
      <Corner at="tl" /><Corner at="tr" /><Corner at="bl" /><Corner at="br" />
    </div>
  );
});
