import { forwardRef, memo, useEffect, useImperativeHandle, useRef } from 'react';
import type { BlueprintHandle } from './Blueprint';
import { createFlow, type Flow } from './betaFlow';
import { BetaDiagram } from './BetaDiagram';
import { BetaFormulas } from './BetaFormulas';
import { BetaSpecimens, type SpecimensHandle } from './BetaSpecimens';
import './BetaScope.css';

/**
 * The β sheet ([480] direction B): open to the window's
 * edges like the Steins;Gate sheet, on the β workstation's slate wall. In layers, back to front: a faint drawing of
 * old astronomical instruments in pale silver (BetaDiagram); the rain of ones and zeros over all of it (betaFlow);
 * butterflies, the butterfly effect's own animal, projected about the word and the form in the wordmark's
 * holographic light (BetaSpecimens); and equations written among them in amber (BetaFormulas). The word and the
 * form stand in the middle.
 * Typing quickens the rain and sends a drop down it with each key (the β counterpart of the Steins;Gate escapement);
 * the butterflies keep to their own slow scans (U 12-08). Checking speeds the rain up, a refused password stalls it
 * red and throws the butterflies out of register for a moment, and once accepted they brighten. Everything here is drawn by this code or is the repository's own texture.
 */
export const BetaScope = memo(forwardRef<BlueprintHandle, {
  reduced: boolean;
  busy: boolean;
  /** The password was accepted. */
  admitted?: boolean;
}>(function BetaScope({ reduced, busy, admitted = false }, ref) {
  const rootRef = useRef<HTMLDivElement>(null);
  const residueRef = useRef<HTMLCanvasElement>(null);
  const rainRef = useRef<HTMLCanvasElement>(null);
  const engine = useRef<Flow | null>(null);
  const pins = useRef<SpecimensHandle>(null);

  useImperativeHandle(ref, () => ({
    tick: (n = 1) => {
      for (let i = 0; i < n; i++) engine.current?.key();
    },
    jam: () => { engine.current?.jam(); pins.current?.glitch(); },
  }), []);

  useEffect(() => {
    const root = rootRef.current, residue = residueRef.current, rain = rainRef.current;
    if (!root || !residue || !rain) return undefined;
    const fl = createFlow(residue, rain, reduced);
    engine.current = fl;
    if (!fl) return undefined;
    let raf = 0, gone = false;
    let lastSig = '';
    const lay = () => {
      raf = 0;
      if (gone) return;
      const r = root.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1) return;
      // the rain thins behind the equations so they read
      const quiet = Array.from(root.querySelectorAll('.bt-eq'), (el) => {
        const b = el.getBoundingClientRect();
        return { x: b.left - r.left, y: b.top - r.top, w: b.width, h: b.height };
      });
      const sig = `${Math.round(r.width)}x${Math.round(r.height)}:` + quiet.map((q) => `${Math.round(q.x / 2)},${Math.round(q.y / 2)},${Math.round(q.w / 2)},${Math.round(q.h / 2)}`).join('|');
      if (sig === lastSig) return;
      lastSig = sig;
      fl.layout(r.width, r.height, quiet);
    };
    lay();
    const onResize = () => { if (!raf) raf = requestAnimationFrame(lay); };
    window.addEventListener('resize', onResize);
    // the equations' serif may arrive after the first layout
    document.fonts?.ready.then(onResize, () => undefined);
    return () => {
      gone = true;
      window.removeEventListener('resize', onResize);
      if (raf) cancelAnimationFrame(raf);
      fl.dispose();
      engine.current = null;
    };
  }, [reduced]);
  useEffect(() => { engine.current?.busy(busy); }, [busy, reduced]);
  useEffect(() => { if (admitted) pins.current?.bloom(); }, [admitted]);

  return (
    <div ref={rootRef} className={`bt${busy ? ' is-busy' : ''}${admitted ? ' is-ok' : ''}`} aria-hidden="true">
      <BetaDiagram />
      <canvas ref={residueRef} className="bt-residue" />
      <canvas ref={rainRef} className="bt-rain" />
      <BetaSpecimens ref={pins} reduced={reduced} />
      <BetaFormulas />
    </div>
  );
}));
