import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from 'react';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import { useExitPresence } from '../useExitPresence';
import { useWritingReturn } from '../focusHandoff';
import { Tip } from '../Tip';
import { paintFill, type FillTarget } from './thinkingFill';
import './thinking.css';

export interface ThinkingStop { value: string; label: string }

/** Where the knob's centre sits at the two ends of the track, in px from either edge. */
const PAD = 13;

/**
 * The detents ("对应的挡位再做一点吸附的效果"). While dragged, the knob is held by the nearest level and lets go
 * only past the middle between two, where it jumps across: the pointer's offset from a level is compressed near it
 * and stretched near the middle. The mapping stays continuous, so the knob never teleports under the hand.
 */
function detent(fraction: number, n: number): number {
  if (n < 2) return 0;
  const step = 1 / (n - 1);
  const i = Math.round(fraction / step);
  const u = (fraction - i * step) / (step / 2);
  return Math.max(0, Math.min(1, i * step + Math.sign(u) * Math.pow(Math.abs(u), 2.6) * (step / 2)));
}

/**
 * The thinking level as a slider (v0.2 design session 12-09; U wanted the slider of a third-party model menu, redrawn
 * in our style). It is a row of discrete stops, so it stays what it was for assistive tech and for every test: a
 * horizontal listbox「思考」whose options are named by the level. The knob can be dragged (it snaps on release), a stop
 * can be clicked, and ← → Home End move along it; each settled move commits at once. Enter says you are done.
 */
export function ThinkingSlider({ stops, value, onChange, disabled = false, autoFocus = false, onDone }: {
  stops: ThinkingStop[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  autoFocus?: boolean;
  onDone?: () => void;
}) {
  const reduced = useReducedMotion();
  const listId = useId();
  const trackRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const n = stops.length;
  const index = Math.max(0, stops.findIndex((stop) => stop.value === value));
  const [drag, setDrag] = useState<number | null>(null);
  const at = drag === null ? (n > 1 ? index / (n - 1) : 0) : detent(drag, n);
  const shownIndex = drag === null ? index : Math.round(drag * (n - 1));
  const shown = stops[shownIndex];
  const top = n > 2 && shownIndex === n - 1;

  const target = useRef<FillTarget>({ width: 0, level: 0, max: false, pulse: 0 });
  const atRef = useRef(at);
  atRef.current = at;
  target.current.level = at;
  target.current.max = top;
  const knobRef = useRef<HTMLSpanElement>(null);
  /** Each level the knob reaches, by drag or by key, lands with a small knock and a flare of the fill. */
  const lastIndex = useRef(shownIndex);
  useEffect(() => {
    if (lastIndex.current === shownIndex) return;
    lastIndex.current = shownIndex;
    target.current.pulse += 1;
    if (!reduced) knobRef.current?.animate?.([{ scale: '1.22' }, { scale: '0.96', offset: 0.55 }, { scale: '1' }], { duration: 220, easing: 'ease-out' });
  }, [shownIndex, reduced]);

  const paint = useRef<(() => void) | null>(null);
  useEffect(() => {
    const canvas = canvasRef.current;
    const track = trackRef.current;
    // No layout (a test DOM, a hidden panel): nothing to paint, and no canvas context is asked for.
    if (!canvas || !track || !track.clientWidth) return undefined;
    const wl = canvas.closest('[data-wl]')?.getAttribute('data-wl');
    const painter = paintFill(canvas, wl === 'beta' ? 'phosphor' : 'chalk', () => {
      target.current.width = PAD + atRef.current * Math.max(0, track.clientWidth - 2 * PAD);
      return target.current;
    }, reduced);
    paint.current = painter.refresh;
    return () => { paint.current = null; painter.stop(); };
  }, [reduced]);
  // A still fill (reduced motion) is repainted when what it shows changes.
  useEffect(() => { if (reduced) paint.current?.(); }, [reduced, at, top]);

  useEffect(() => {
    if (autoFocus) listRef.current?.focus({ preventScroll: true });
  }, [autoFocus]);

  const select = (i: number) => {
    const next = stops[Math.max(0, Math.min(n - 1, i))];
    if (next && next.value !== value) onChange(next.value);
  };
  const fraction = (clientX: number) => {
    const rect = trackRef.current!.getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientX - rect.left - PAD) / Math.max(1, rect.width - 2 * PAD)));
  };
  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (disabled || event.button !== 0 || n < 2) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    listRef.current?.focus({ preventScroll: true });
    setDrag(fraction(event.clientX));
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (drag !== null) setDrag(fraction(event.clientX));
  };
  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (drag === null) return;
    const i = Math.round(fraction(event.clientX) * (n - 1));
    setDrag(null);
    select(i);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    if (disabled) return;
    const to = event.key === 'ArrowRight' || event.key === 'ArrowUp' ? index + 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowDown' ? index - 1
        : event.key === 'Home' ? 0 : event.key === 'End' ? n - 1 : null;
    // Handled here only: the model panel around it walks its list with the same keys.
    if (to !== null) { event.preventDefault(); event.stopPropagation(); select(to); return; }
    if (event.key === 'Enter') { event.preventDefault(); event.stopPropagation(); onDone?.(); }
  };

  return (
    <div
      className={`ws2-think${drag !== null ? ' is-dragging' : ''}${top ? ' is-top' : ''}${disabled ? ' is-disabled' : ''}`}
      style={{ '--at': at, '--lv': shownIndex, '--n': n } as CSSProperties}
      data-level={shown?.value}
    >
      <div
        ref={trackRef}
        className="ws2-think-track"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => setDrag(null)}
      >
        <canvas ref={canvasRef} className="ws2-think-fill" aria-hidden="true" />
        <ul
          ref={listRef}
          role="listbox"
          aria-label="思考"
          aria-orientation="horizontal"
          aria-activedescendant={`${listId}-${index}`}
          aria-disabled={disabled || undefined}
          tabIndex={disabled ? -1 : 0}
          className="ws2-think-stops"
          onKeyDown={onKeyDown}
        >
          {stops.map((stop, i) => (
            <li
              key={stop.value}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === index}
              className={i <= shownIndex ? 'is-under' : undefined}
              style={{ '--i': n > 1 ? i / (n - 1) : 0 } as CSSProperties}
              onClick={() => { if (!disabled) select(i); }}
            >
              <span className="ws2-vh">{stop.label}</span>
            </li>
          ))}
        </ul>
        <span ref={knobRef} className="ws2-think-knob" aria-hidden="true"><i /></span>
      </div>
    </div>
  );
}

/** Reads out as「思考：<level>」; packaging/windows/rc_checklist.py and the tests match that text. */
export function ThinkingKey({ stops, value, onChange, disabled = false, title }: {
  stops: ThinkingStop[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  title?: string;
}) {
  const [open, setOpen] = useState(false);
  const [hushed, setHushed] = useState(false);
  const reduced = useReducedMotion();
  const presence = useExitPresence(open ? true : null, reduced);
  const rootRef = useRef<HTMLDivElement>(null);
  const keyRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const popId = useId();
  const index = stops.findIndex((stop) => stop.value === value);
  const current = stops[index];
  const top = stops.length > 2 && index === stops.length - 1;
  const writing = useWritingReturn();
  const close = () => {
    setOpen(false);
    writing.back(keyRef.current);
  };
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (event: MouseEvent) => { if (!rootRef.current?.contains(event.target as Node)) { writing.clear(); setOpen(false); } };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open, writing]);
  useEffect(() => { if (disabled) setOpen(false); }, [disabled]);
  // Drawn out of the level's own word along the foot, as far as the ＋: the line being written above it stays in sight.
  useLayoutEffect(() => {
    const [key, first] = [keyRef.current, keyRef.current?.closest('[role="toolbar"]')?.querySelector('[data-bar-item]')];
    const room = key && first ? key.getBoundingClientRect().left - first.getBoundingClientRect().right - 18 : 0;
    if (open && room > 0) popRef.current?.style.setProperty('width', `${Math.min(212, Math.floor(room))}px`);
  }, [open]);

  return (
    <div
      className={`ws2-think-slot${open ? ' open' : ''}`}
      ref={rootRef}
      onBlur={(event) => { if (open && !rootRef.current?.contains(event.relatedTarget as Node | null)) setOpen(false); }}
    >
      <Tip label={open || hushed ? undefined : title} side="top" align="end">
        <button
          type="button"
          ref={keyRef}
          className="reasoning-compact-trigger ws2-think-key"
          data-level={current?.value}
          data-top={top ? '' : undefined}
          aria-label="思考"
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-controls={open ? popId : undefined}
          aria-description={title}
          disabled={disabled}
          onPointerLeave={() => setHushed(false)}
          onPointerDown={writing.mark}
          onClick={(event) => { setHushed(true); if (!event.detail) writing.clear(); if (open) close(); else setOpen(true); }}
        >
          <span className="ws2-vh">思考：</span>
          <span className="word" data-room={stops.map((stop) => stop.label).join('\n')}>{current?.label ?? value}</span>
        </button>
      </Tip>
      {presence.shown && (
        <div
          id={popId}
          ref={popRef}
          tabIndex={-1}
          className={`ws2-think-pop${presence.leaving ? ' leaving' : ''}`}
          inert={presence.leaving}
          aria-hidden={presence.leaving || undefined}
          onAnimationEnd={(e) => { if (presence.leaving && e.animationName === 'ws2-think-shut') presence.done(); }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
          }}
        >
          <ThinkingSlider
            stops={stops} value={value} onChange={onChange} disabled={disabled} autoFocus={!presence.leaving} onDone={() => close()}
          />
        </div>
      )}
    </div>
  );
}
