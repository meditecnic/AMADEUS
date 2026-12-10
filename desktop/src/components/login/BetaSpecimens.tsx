import { forwardRef, memo, useImperativeHandle, useRef, type CSSProperties } from 'react';

/**
 * Specimens about the β sheet, as holograms: the butterflies the β workstation pins about its own sheet
 * (/assets/sheet/specimen-N.webp, generated amber prints, assets/PROVENANCE.md), projected here in the light the
 * wordmark is made of: warm, split orange and teal at the edges, run through with a raster, the wall showing through
 * (U 12-08: the title's holographic feel, carried to the rest). Three of them, butterflies only, one large; the two
 * near ones lie over instruments of the drawing behind them (BetaDiagram).
 *
 * Each print is a mask over its own light. As the sheet comes up they are projected in one by one, top to bottom
 * behind a scan line, left to right as the pen crosses the word; afterwards a scan runs down one of them now and then,
 * as a projector refreshes, and that is all they do while the user types (U 12-08). A refused password throws them all
 * out of register for a moment, red, and once the password is accepted they brighten. Reduced motion: still.
 */

export interface SpecimensHandle {
  /** All of them slip out of register, red (a refusal). */
  glitch: () => void;
  /** All of them brighten (accepted). */
  bloom: () => void;
}

/** lit: near and clear; dim: far off, smaller, fainter and a touch soft. */
type Tone = 'lit' | 'dim';
interface Pin {
  /** specimen-N.webp (1: swallowtail, 3: a faded print, 6: painted lady) */
  n: 1 | 3 | 6;
  /** centre, in % of the sheet */
  x: number; y: number;
  /** width in sheet units (the smaller of 1vw and 1.6vh) */
  w: number;
  /** turn, degrees */
  r: number;
  o: number;
  tone: Tone;
  blur?: number;
  /** a refresh scan every `scan` seconds, the first after `at` */
  scan: number; at: number;
}

/* Native aspect ratios of the prints (width / height). */
const AR: Record<Pin['n'], number> = { 1: 507 / 371, 3: 412 / 220, 6: 461 / 289 };

/* The large swallowtail upper left on the astrolabe, a painted lady on the ring to the right, one small and faint one
   at the foot on the protractor. None over the word or the form. Projections stand upright (the near ones square to the screen,
   so their raster stays crisp). */
const PINS: Pin[] = [
  { n: 1, x: 15, y: 25, w: 19, r: 0, o: 0.9, tone: 'lit', scan: 13, at: 4.5 },
  { n: 6, x: 85.5, y: 58, w: 15, r: 0, o: 0.86, tone: 'lit', scan: 17, at: 9 },
  { n: 1, x: 41, y: 89, w: 10, r: -3, o: 0.5, tone: 'dim', blur: 0.4, scan: 19, at: 12.5 },
];

/** When each is projected in, seconds into the sheet's intro: left to right, about the pace of the pen. */
const IN = PINS.map((p) => 0.3 + (p.x / 100) * 1.6);

const ink = (el: Element) => el.querySelector<HTMLElement>('i');

export const BetaSpecimens = memo(forwardRef<SpecimensHandle, { reduced: boolean }>(function BetaSpecimens({ reduced }, ref) {
  const rootRef = useRef<HTMLDivElement>(null);
  useImperativeHandle(ref, () => {
    const all = () => Array.from(rootRef.current?.children ?? []);
    return {
      glitch: () => {
        if (reduced) return;
        all().forEach((el, k) => {
          const i = ink(el);
          if (!i || typeof i.animate !== 'function') return;
          const d = k % 2 ? -1 : 1;
          i.animate([
            { transform: `translateX(${-4 * d}px)`, filter: 'hue-rotate(-24deg) saturate(1.9) brightness(1.2)' },
            { transform: `translateX(${3 * d}px)`, filter: 'hue-rotate(-24deg) saturate(1.9) brightness(1.1)', offset: 0.2 },
            { transform: `translateX(${-1.5 * d}px)`, filter: 'hue-rotate(-20deg) saturate(1.6) brightness(1.05)', offset: 0.4 },
            { transform: 'translateX(0)', filter: 'hue-rotate(-14deg) saturate(1.4) brightness(1)', offset: 0.6 },
            { transform: 'translateX(0)', filter: 'hue-rotate(0deg) saturate(1) brightness(1)' },
          ], { duration: 640, easing: 'steps(6, end)', delay: k * 24 });
        });
      },
      bloom: () => {
        if (reduced) return;
        all().forEach((el) => {
          const i = ink(el);
          if (!i || typeof i.animate !== 'function') return;
          i.animate([{ filter: 'brightness(1)' }, { filter: 'brightness(1.55)' }], { duration: 700, easing: 'ease-out', fill: 'forwards' });
        });
      },
    };
  }, [reduced]);

  return (
    <div ref={rootRef} className="bt-pins" aria-hidden="true">
      {PINS.map((p, i) => (
        <div
          key={i}
          className={`bt-pin ${p.tone}`}
          style={{
            left: `${p.x}%`, top: `${p.y}%`,
            '--w': p.w, '--ar': AR[p.n], '--r': `${p.r}deg`, '--o': p.o, '--blur': `${p.blur ?? 0}px`,
            '--src': `url(/assets/sheet/specimen-${p.n}.webp)`,
            '--scan': `${p.scan}s`, '--at': `${p.at}s`, '--in': `${IN[i].toFixed(2)}s`,
            // where on the sheet of wear this print was pulled from, so no two wear alike
            '--wear': `${(i * 37) % 100}% ${(i * 61) % 100}%`,
          } as CSSProperties}
        >
          <i /><b />
        </div>
      ))}
    </div>
  );
}));
