import { useLayoutEffect, useRef, useState } from 'react';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { particlesOf, type Particles } from './particles';
import { WAKE_BOX, clearWake, drawWake, flightAt } from './wake';
import './butterfly.css';

const FLIGHT_MS = 2300;
const RETURN_MS = 1250;
/** Sent off and called back, it has only been round the corner. */
const RETURN_FROM = 0.52;
/** The words are SG's, in the size they are chalked there (sheet.css). */
const WORDS = { size: 46, gap: 0.12 };

/** β's empty conversation: a butterfly comes in from the attractor and stands side-on on the composer's edge. At its
 *  touch the way it came (wake.ts) breaks into particles, and they come together as what the page has to say
 *  (particles.ts). All of it goes once there is something written, and comes back when the line is emptied. One
 *  specimen of the sheet, cut into the parts that move. */
export function RestingButterfly({ away, hold = false, says }: {
  away: boolean;
  /** The room is not drawn yet. */
  hold?: boolean;
  says: string;
}) {
  const [flight, setFlight] = useState<'here' | 'leaving' | 'gone'>(away ? 'gone' : 'here');
  const [landing, setLanding] = useState(0);
  const reduced = useReducedMotion();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pointsRef = useRef<HTMLCanvasElement>(null);
  const sendOff = useRef<() => void>(undefined);
  const pathRef = useRef<HTMLSpanElement>(null);
  if (away && flight === 'here') setFlight('leaving');
  if (!away && flight === 'gone') { setFlight('here'); setLanding(landing + 1); }

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const pointsCanvas = pointsRef.current;
    const path = pathRef.current;
    const root = canvas?.parentElement;
    const composer = root?.closest('form');
    if (!canvas || !pointsCanvas || !path || !root || !composer || hold) return undefined;
    const ctx = canvas.getContext?.('2d');
    const pointsCtx = pointsCanvas.getContext?.('2d');
    const style = getComputedStyle(root);
    const serif = style.getPropertyValue('--ws-serif-cjk');
    const { left, right, up, down } = WAKE_BOX;
    let scale = 1;
    let drawn = 0;
    let frame = 0;
    let points: Particles | undefined;
    let touched = 0;
    let sent = 0;
    const fit = () => {
      const at = root.getBoundingClientRect();
      const talk = composer.parentElement?.getBoundingClientRect();
      // It keeps clear of the header and of the conversation list.
      if (talk) scale = Math.max(0.42, Math.min(1.12, (at.top - talk.top - 28) / up, (at.left - talk.left - 14) / (left - 20)));
      const dpr = window.devicePixelRatio || 1;
      for (const [sheet, pen] of [[canvas, ctx], [pointsCanvas, pointsCtx]] as const) {
        sheet.width = Math.ceil((left + right) * scale * dpr);
        sheet.height = Math.ceil((up + down) * scale * dpr);
        sheet.style.cssText = `left:${-left * scale}px;top:${-up * scale}px;width:${(left + right) * scale}px;height:${(up + down) * scale}px`;
        // How much of it lies over her column (butterfly.css).
        if (talk) sheet.style.setProperty('--talk-end', `${talk.right - at.left + left * scale}px`);
        pen?.setTransform(scale * dpr, 0, 0, scale * dpr, left * scale * dpr, up * scale * dpr);
      }
      if (ctx) ctx.strokeStyle = `rgb(${style.getPropertyValue('--orbit')})`;
      drawn = 0;
      // Halfway between the header and the composer, as SG's stand.
      const middle: [number, number] = [0, talk ? (talk.top - at.top) / 2 / scale : -up / 2];
      points = undefined;
      if (pointsCtx) {
        const gather = () => {
          points = particlesOf({ text: says, font: serif, ...WORDS }, scale, middle, Math.max(1, 1.15 / dpr));
        };
        const words = `400 ${WORDS.size}px ${serif}`;
        if (!document.fonts?.load || document.fonts.check(words, says)) gather();
        else {
          void document.fonts.load(words, says).catch(() => undefined).then(() => {
            if (over) return;
            gather();
            if (whole && !frame && !sent) stand();
          });
        }
      }
    };
    /** The words as they stand, with nothing moving. */
    const stand = () => {
      if (!pointsCtx || !points) return;
      pointsCtx.clearRect(-left, -up, left + right, up + down);
      points.stand(pointsCtx);
    };
    /** The ribbon breaking up, its particles coming together as the words, and the words flying apart. */
    const play = (now: number) => {
      frame = 0;
      if (!pointsCtx) return;
      if (!points) touched = now;
      else {
        const ms = now - touched;
        const back = points.front(ms);
        if (ctx) clearWake(ctx, back, drawn);
        drawn = Math.min(drawn, back);
        if (!points.draw(pointsCtx, ms, sent ? now - sent : -1)) return;
      }
      frame = requestAnimationFrame(play);
    };
    const pose = (t: number) => {
      const { x, y, heading, open } = flightAt(t);
      // It turns through edge-on quickly, and shuts its wings as it comes to stand.
      const level = Math.tanh(3.2 * Math.cos(heading));
      const shut = Math.max(0, (t - 0.9) / 0.1) ** 2;
      path.style.transform = `translate(${(x * scale).toFixed(2)}px, ${(y * scale).toFixed(2)}px) rotate(${(Math.sin(heading) * Math.cos(heading) * 40).toFixed(2)}deg) scale(${(0.42 + 0.58 * t * t).toFixed(3)})`;
      path.style.setProperty('--yaw', `${(-90 + 60 * level).toFixed(1)}deg`);
      path.style.setProperty('--open', `${(74 - 64 * open * (1 - shut) - 2 * shut).toFixed(1)}deg`);
    };
    const settle = () => {
      path.removeAttribute('style'); // the stylesheet has it standing
      root.dataset.landed = '';
    };
    let over = false;
    let whole = reduced || typeof requestAnimationFrame === 'undefined';
    fit();
    const from = landing ? RETURN_FROM : 0;
    if (whole) { settle(); stand(); }
    else {
      delete root.dataset.landed;
      const ms = landing ? RETURN_MS : FLIGHT_MS;
      const began = performance.now();
      if (ctx) drawn = drawWake(ctx, 0, from);
      pose(from);
      const fly = (now: number) => {
        const u = Math.min(1, Math.max(0, now - began) / ms);
        // Quick through the air, slow onto the edge.
        const t = from + (1 - from) * (1 - (1 - u) ** 1.9);
        pose(t);
        if (ctx) drawn = drawWake(ctx, drawn, t);
        if (u < 1) { frame = requestAnimationFrame(fly); return; }
        whole = true;
        settle();
        frame = 0;
        if (sent) return; // sent off before it was down
        touched = now;
        points?.reset();
        play(now);
      };
      frame = requestAnimationFrame(fly);
    }
    sendOff.current = () => {
      if (reduced || sent) return;
      sent = performance.now();
      if (whole && !frame) frame = requestAnimationFrame(play);
    };
    const onResize = () => {
      if (!whole || sent) return;
      cancelAnimationFrame(frame);
      frame = 0;
      fit();
      stand();
    };
    window.addEventListener('resize', onResize);
    return () => { over = true; cancelAnimationFrame(frame); window.removeEventListener('resize', onResize); };
  }, [landing, hold, reduced, says]);

  useLayoutEffect(() => { if (flight === 'leaving') sendOff.current?.(); }, [flight]);

  if (flight === 'gone') return null;
  const flown = (event: { target: EventTarget; currentTarget: EventTarget }) => {
    if (flight === 'leaving' && event.target === event.currentTarget) setFlight('gone');
  };
  return (
    <span
      key={landing}
      className="ws2-fly"
      data-flight={hold ? 'waiting' : flight}
      data-back={landing > 0 || undefined}
      data-reduced-fade="transition"
      onTransitionEnd={flown}
    >
      <canvas ref={canvasRef} className="wake" />
      <canvas ref={pointsRef} className="points" />
      {/* Leaving moves the outer box and flying in the inner one, so sent off in mid-air it sweeps on past. */}
      <span className="going" onAnimationEnd={flown}>
        <span ref={pathRef} className="path">
          {/* New parts for the way out: a wingbeat of the same name that has already run would not run again. */}
          <span key={flight} className="parts">
            <b className="shade" /><b className="wing far" /><b className="feelers" /><b className="body" /><b className="wing near" />
          </span>
        </span>
      </span>
    </span>
  );
}
