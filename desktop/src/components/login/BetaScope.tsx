import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react';
import type { BlueprintHandle } from './Blueprint';
import { createFlow, type Flow } from './betaFlow';
import './BetaScope.css';

/**
 * The β terminal ([480] direction B, recomposed after U 12-08): one object, a terminal's glass set into a dark metal
 * case. The case is the window itself, its plate held by four screws; the glass is sunk into it behind a machined lip
 * and an amber double rule, the same rule the β workstation draws round its cards. On the glass, the wordmark and the
 * form in the middle and, down its sides, columns of ones and zeros with light running down them (betaFlow.ts).
 * A key sends a drop down the glass (the β counterpart of the Steins;Gate escapement), checking speeds the rain up, a
 * refused password stalls it red. Everything here is drawn by this code or the repository's own textures.
 */
export const BetaScope = forwardRef<BlueprintHandle, { reduced: boolean; busy: boolean }>(function BetaScope({ reduced, busy }, ref) {
  const screenRef = useRef<HTMLDivElement>(null);
  const residueRef = useRef<HTMLCanvasElement>(null);
  const rainRef = useRef<HTMLCanvasElement>(null);
  const engine = useRef<Flow | null>(null);

  useImperativeHandle(ref, () => ({
    tick: (n = 1) => { for (let i = 0; i < n; i++) engine.current?.key(); },
    jam: () => { engine.current?.jam(); },
  }), []);

  useEffect(() => {
    const screen = screenRef.current, residue = residueRef.current, rain = rainRef.current;
    if (!screen || !residue || !rain) return undefined;
    const fl = createFlow(residue, rain, reduced);
    engine.current = fl;
    if (!fl) return undefined;
    let raf = 0;
    const lay = () => {
      raf = 0;
      const r = screen.getBoundingClientRect();
      if (r.width > 1 && r.height > 1) fl.layout(r.width, r.height);
    };
    lay();
    const onResize = () => { if (!raf) raf = requestAnimationFrame(lay); };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      if (raf) cancelAnimationFrame(raf);
      fl.dispose();
      engine.current = null;
    };
  }, [reduced]);
  useEffect(() => { engine.current?.busy(busy); }, [busy, reduced]);

  return (
    <div className={`bt${busy ? ' is-busy' : ''}`} aria-hidden="true">
      <span className="bt-rule" />
      <div ref={screenRef} className="bt-screen">
        <div className="bt-glass" />
        <canvas ref={residueRef} className="bt-residue" />
        <canvas ref={rainRef} className="bt-rain" />
        <div className="bt-scan" />
        <div className="bt-crt" />
      </div>
      <i className="bt-screw tl" /><i className="bt-screw tr" /><i className="bt-screw bl" /><i className="bt-screw br" />
    </div>
  );
});
