import { useEffect, useRef, useState } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { Controller, parseReading, successEndFrame, type FrameState, type Renderer } from '../worldline-engine';
import { DIVERGENCE, WORLDLINE_NAME } from './Nixie';
import { bandFrames } from './shiftBands';
import { ShiftOverlay } from './ShiftOverlay';
import { SIGNAL_MS } from './shiftFaults';
import { ShiftSignal } from './ShiftSignal';
import { ShiftTransaction } from './shiftTransaction';
import { ShiftPerformance } from './shiftPerformance';
import { acquireShiftStage, prewarmShiftStage, scrubStageCanvas, shiftStageAvailable, type ShiftStageLease } from './shiftStage';
import './WorldlineShift.css';

/** Presentation timings (ms). None of them gates the transaction: publication follows the real lock. */
export const SHIFT_TIMING = {
  /** The bands have taken the whole workstation (the menu underneath closes once covered). */
  cover: SIGNAL_MS.depart,
  /** A cold start waits at most this long for the GPU stage, then presents with CSS. */
  coldWait: 2500,
  /** Skip during the GPU show: dip to dark, cut, lift. */
  dipIn: 140,
  dipOut: 260,
  /** Success: the workstation comes up straight out of the show's white. */
  exit: 560,
  /** CSS presentation: time for the tubes to tune before the workstation comes back. */
  cssHold: 1250,
  /** Failure: the readable source frame, then the dissolve. */
  failHold: 900,
  failExit: 420,
  /** Reduced motion: a static beat on the result, no dissolve. */
  reducedHold: 400,
  /** GPU show: the picture speaks for itself; a caption appears only once a wait has lasted this long. */
  captionDelay: 700,
  /** The skip hint shows on pointer/key activity and hides after this much idle time. */
  hintIdle: 2000,
  /** The first few shifts show the hint briefly by themselves. */
  hintIntro: 900,
  hintIntroShow: 1600,
} as const;

/** How many shifts have shown the skip hint by themselves (the first SKIP_HINT_INTROS do). */
export const SKIP_HINT_STORE = 'amadeus_pc_shift_skip_hint';
export const SKIP_HINT_INTROS = 3;
const hintIntros = () => {
  try { return Number(localStorage.getItem(SKIP_HINT_STORE)) || 0; } catch { return SKIP_HINT_INTROS; }
};
const countHintIntro = () => {
  try { localStorage.setItem(SKIP_HINT_STORE, String(hintIntros() + 1)); } catch { /* the hint is best effort */ }
};

const fade = (el: Element, duration: number, easing: string) => {
  if (typeof el.animate === 'function') el.animate([{ opacity: 1 }, { opacity: 0 }], { duration, easing, fill: 'forwards' });
};

export function WorldlineShift({ transaction, onDone, onCovered, onLanding }: {
  transaction: ShiftTransaction;
  onDone: () => void;
  /** The overlay fully covers the workstation. */
  onCovered?: () => void;
  /** The target workstation starts to come through. Not called for a failed shift or under reduced motion. */
  onLanding?: () => void;
}) {
  const root = useRef<HTMLDivElement>(null);
  const picture = useRef<HTMLDivElement>(null);
  const skip = useRef<() => void>(() => {});
  const reduce = useReducedMotion();
  const reduced = useRef(reduce);
  reduced.current = reduce;
  const fallback = useRef<() => void>(() => {});
  const done = useRef(onDone);
  done.current = onDone;
  const covered = useRef(onCovered);
  covered.current = onCovered;
  const landing = useRef(onLanding);
  landing.current = onLanding;
  /** Until the bands have taken the workstation; nothing of it is kept under the show. */
  const [departing, setDeparting] = useState(true);
  const [cssReading, setCssReading] = useState(DIVERGENCE[transaction.from]);

  useEffect(() => {
    const el = root.current!;
    const pic = picture.current!;
    const lease = transaction.attach();
    let active = true;
    const timers: number[] = [];
    const later = (fn: () => void, ms: number) => {
      timers.push(window.setTimeout(() => { if (active) fn(); }, ms));
    };
    let raf = 0;
    let started = false;
    let ending = false;
    let dipping = false;
    /** The user asked to skip (click/Esc); fallbacks and the CSS lock skip internally. */
    let userSkipped = false;
    let css = true;
    let stage: ShiftStageLease | null = null;
    let gpu: Renderer | null = null;
    let observer: ResizeObserver | null = null;
    let lastCss = DIVERGENCE[transaction.from];
    const monitor = new ShiftPerformance();
    const origin = parseReading(DIVERGENCE[transaction.from])!;
    const target = parseReading(DIVERGENCE[transaction.to])!;
    /** The engine's resting picture after the white. The GPU show never gets there: the white opens on the workstation. */
    const restShot = successEndFrame(target).shot;
    const forceFallback = import.meta.env.DEV && new URLSearchParams(window.location.search).get('force-fallback') === '1';
    const reading = el.querySelector<HTMLElement>('[data-shift-reading]')!;
    const status = el.querySelector<HTMLElement>('[data-shift-status]')!;

    // Captions. The status line always carries the state for assistive tech; over the GPU picture it is
    // shown only when there is something to say: a wait that has lasted, or a failure.
    let captionTimer = 0;
    const caption = (when: 'now' | 'delayed' | 'off') => {
      if (when === 'delayed') {
        if (captionTimer || 'caption' in el.dataset) return;
        captionTimer = window.setTimeout(() => { captionTimer = 0; if (active) el.dataset.caption = ''; }, SHIFT_TIMING.captionDelay);
        return;
      }
      window.clearTimeout(captionTimer);
      captionTimer = 0;
      if (when === 'now') el.dataset.caption = ''; else delete el.dataset.caption;
    };
    // The skip hint: out of the picture until the user reaches for the pointer or the keyboard.
    let hintTimer = 0;
    const hint = (ms: number) => {
      if (!active || ending) return;
      el.dataset.hint = '';
      window.clearTimeout(hintTimer);
      hintTimer = window.setTimeout(() => { hintTimer = 0; delete el.dataset.hint; }, ms);
    };
    let pointer: { x: number; y: number } | null = null;
    const moved = (event: PointerEvent) => {
      // The first event only places the pointer: an overlay appearing under a still cursor is not a reach for it.
      const last = pointer;
      pointer = { x: event.clientX, y: event.clientY };
      if (last && Math.abs(event.clientX - last.x) + Math.abs(event.clientY - last.y) >= 3) hint(SHIFT_TIMING.hintIdle);
    };

    const releaseGPU = (keep: boolean) => {
      observer?.disconnect();
      observer = null;
      if (gpu) {
        gpu.onLost = null;
        gpu = null;
      }
      if (stage) {
        const s = stage;
        stage = null;
        // A healthy stage stays warm for the next shift; a failing one is dropped with its context.
        if (keep) s.release(); else s.discard();
      }
    };
    const drawWithCss = (reason: string) => {
      if (!active || css) return;
      css = true;
      el.dataset.renderer = 'css';
      el.dataset.fallback = reason;
      delete el.dataset.dip;
      dipping = false;
      releaseGPU(reason === 'reduced-motion');
      // Same controller/run/outcome: pending goes to GATE, ready draws final lock.
      controller.skip();
    };
    const controller = new Controller({
      render(frame: FrameState) {
        if (!active) return;
        const over = !css && frame.shot === restShot;
        if (gpu && !over) {
          try { gpu.render(frame); }
          catch { drawWithCss('render-error'); return; }
        }
        const locked = frame.readout.locked.every(Boolean);
        reading.textContent = frame.readout.shown;
        el.dataset.shot = frame.shot;
        el.dataset.locked = String(locked);
        if (css) {
          // The static instrument shows what is locked, never the scramble.
          const shown = locked ? frame.readout.shown : DIVERGENCE[transaction.from];
          if (shown !== lastCss) { lastCss = shown; setCssReading(shown); }
        }
        transaction.observe(lease, frame);
        if (!css && monitor.sample(performance.now(), document.visibilityState !== 'hidden')) {
          drawWithCss('low-fps');
        }
        // Ends the run here and now (already ended when the user skipped).
        if (over) controller.skip();
      },
      finish() {},
    }, origin, {
      onChange(snapshot) {
        if (!active) return;
        el.dataset.state = snapshot.waiting ? 'waiting' : snapshot.outcome === 'fail' ? 'failed' : snapshot.phase === 'ended' ? 'settled' : 'running';
        caption(snapshot.outcome === 'fail' ? 'now' : snapshot.waiting ? 'delayed' : 'off');
        status.textContent = snapshot.waiting ? 'SYNC · 等待目标世界线确认'
          : snapshot.outcome === 'fail' ? '跃迁失败 · 已保留源世界线'
            : snapshot.phase === 'ended' ? '世界线已锁定' : '世界线跃迁中';
        if (snapshot.phase === 'ended' && !ending) {
          ending = true;
          leave(snapshot.outcome === 'fail', userSkipped);
        }
      },
    });

    /** Hand back to the workstation without a hard cut. */
    const leave = (failed: boolean, skipped: boolean) => {
      // Only the overlay's own elements animate. The stage canvas is shared by every shift, so nothing is ever
      // animated on it here: an effect left on it would carry into the next show.
      const finish = (hold: number, duration: number, landed = false) => later(() => {
        el.dataset.exit = '';
        // Landing, the light goes quickly at first and leaves a tail; a failure eases back.
        if (duration > 0) fade(el, duration, landed ? 'cubic-bezier(.22, .5, .3, 1)' : 'cubic-bezier(.45, 0, .4, 1)');
        if (landed) landing.current?.();
        later(() => done.current(), duration);
      }, hold);
      const land = (hold: number) => finish(hold, SHIFT_TIMING.exit, true);
      if (reduced.current) return finish(SHIFT_TIMING.reducedHold, 0);
      if (failed) return finish(SHIFT_TIMING.failHold, SHIFT_TIMING.failExit);
      if (css) return land(skipped ? 200 : SHIFT_TIMING.cssHold);
      if (!skipped) {
        el.dataset.white = '';
        return land(0);
      }
      // Skipped into the result: out of the dark veil.
      if (el.dataset.dip === 'in') return land(0);
      el.dataset.dip = 'in';
      land(SHIFT_TIMING.dipIn);
    };

    const begin = (withGPU: boolean, reason?: string) => {
      if (!active || started) return;
      started = true;
      if (withGPU && stage) {
        const s = stage;
        gpu = s.renderer;
        css = false;
        pic.prepend(s.canvas);
        // Whatever an earlier show left on the shared canvas does not carry into this one.
        scrubStageCanvas(s.canvas);
        el.dataset.renderer = 'webgl2';
        delete el.dataset.fallback;
        gpu.onLost = () => drawWithCss('context-lost');
        const size = () => {
          const w = s.canvas.clientWidth || el.clientWidth;
          const width = Math.min(1600, Math.round(w * Math.min(window.devicePixelRatio || 1, 1.5)));
          gpu!.resize(width, width * 9 / 16);
        };
        try { size(); }
        catch { releaseGPU(false); gpu = null; css = true; }
        if (!css) {
          observer = new ResizeObserver(() => {
            if (!gpu || !active) return;
            try { size(); controller.draw(); }
            catch { drawWithCss('resize-error'); }
          });
          observer.observe(s.canvas);
        }
      }
      if (css) {
        el.dataset.renderer = 'css';
        el.dataset.fallback = reason ?? 'unavailable';
      }
      controller.start({ origin, target, scenario: 'success', reduced: css, outcome: transaction.outcome });
      el.dataset.started = '';
      // Static lock after the real outcome. The same controller draws its final frame.
      void transaction.outcome.then(() => { if (active && css) controller.skip(); });
    };

    /** Runs before the overlay's first paint: a warm stage starts on this very frame. */
    const boot = () => {
      raf = 0;
      if (!active || started) return;
      if (reduced.current) return begin(false, 'reduced-motion');
      if (forceFallback) return begin(false, 'forced-preview');
      const ready = acquireShiftStage();
      if (ready) { stage = ready; return begin(true); }
      if (!shiftStageAvailable()) return begin(false, 'unavailable');
      // Cold start: the overlay is already up and the page stays responsive while the stage
      // compiles; bounded, then the same run continues in CSS.
      el.dataset.boot = 'warming';
      caption('delayed');
      later(() => begin(false, 'warming'), SHIFT_TIMING.coldWait);
      void prewarmShiftStage({ urgent: true }).then(() => {
        if (!active || started) return;
        const s = acquireShiftStage();
        if (s) { stage = s; begin(true); } else begin(false, 'unavailable');
      });
    };

    skip.current = () => {
      if (!active || ending) return;
      userSkipped = true;
      if (!started) {
        // Skipped before the first frame: start with whatever is ready and skip at once.
        if (raf) cancelAnimationFrame(raf);
        raf = 0;
        const s = !reduced.current && !forceFallback ? acquireShiftStage() : null;
        if (s) { stage = s; begin(true); } else begin(false, reduced.current ? 'reduced-motion' : 'skipped');
        controller.skip();
        return;
      }
      if (css || reduced.current) { controller.skip(); return; }
      if (dipping) return;
      dipping = true;
      el.dataset.dip = 'in';
      later(() => {
        dipping = false;
        controller.skip();
        if (ending || css) return;
        el.dataset.dip = 'out';
        later(() => { if (el.dataset.dip === 'out') delete el.dataset.dip; }, SHIFT_TIMING.dipOut);
      }, SHIFT_TIMING.dipIn);
    };
    fallback.current = () => drawWithCss('reduced-motion');
    const key = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) {
        hint(SHIFT_TIMING.hintIdle);
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      skip.current();
    };
    window.addEventListener('keydown', key, true);
    el.addEventListener('pointermove', moved);
    if (hintIntros() < SKIP_HINT_INTROS) later(() => { countHintIntro(); hint(SHIFT_TIMING.hintIntroShow); }, SHIFT_TIMING.hintIntro);
    el.dataset.renderer = 'pending';
    // The show's clock starts on the next frame, as it always has: its opening is what the bands uncover.
    const take = !reduced.current && typeof pic.animate === 'function'
      ? pic.animate(bandFrames(SHIFT_TIMING.cover), { duration: SHIFT_TIMING.cover }) : null;
    // StrictMode's discarded setup is cleaned up before this frame, so it never takes the stage.
    raf = requestAnimationFrame(boot);
    later(() => { setDeparting(false); covered.current?.(); }, reduced.current ? 0 : SHIFT_TIMING.cover);
    return () => {
      active = false;
      take?.cancel();
      if (raf) cancelAnimationFrame(raf);
      transaction.detach(lease);
      controller.dispose();
      releaseGPU(true);
      timers.forEach(id => window.clearTimeout(id));
      window.clearTimeout(captionTimer);
      window.clearTimeout(hintTimer);
      window.removeEventListener('keydown', key, true);
      el.removeEventListener('pointermove', moved);
      skip.current = () => {};
      fallback.current = () => {};
    };
  }, [transaction]);

  useEffect(() => { if (reduce) fallback.current(); }, [reduce]);

  return (
    <div ref={root} className="worldline-shift" data-to={transaction.to} data-renderer="pending" role="status" aria-live="polite"
      aria-label={`世界线跃迁：${WORLDLINE_NAME[transaction.to]}`} onClick={() => skip.current()}>
      {departing && !reduce && <ShiftSignal mode="depart" line={transaction.from} />}
      <div ref={picture} className="shift-picture">
        <ShiftOverlay from={transaction.from} to={transaction.to} reading={cssReading} />
        <div className="shift-veil" aria-hidden="true" />
      </div>
      <span className="shift-sr" data-shift-reading aria-hidden="true">{DIVERGENCE[transaction.from]}</span>
      <p className="shift-status" data-shift-status>SYNC · 等待目标世界线确认</p>
      <button type="button" className="shift-skip" aria-label="跳过跃迁（Esc 或点击画面）"
        onClick={event => { event.stopPropagation(); skip.current(); }}><kbd>Esc</kbd>跳过</button>
    </div>
  );
}
