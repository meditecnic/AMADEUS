import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { PencilRing } from '../workstation/TitleStrip';
import { md } from './chartFormat';
import type { Line, Sitting } from './library';
import { nearestTo, railScale, yOf, type Scale } from './railScale';
import { slot } from './slots';

export const WEEKDAY = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'];

/** Heights glide to where the ruler folds next. */
function useGlide(target: Scale, reduced: boolean): Scale {
  const [shown, setShown] = useState(target);
  const now = useRef(target);
  useEffect(() => {
    const from = now.current;
    const same = from.months.length === target.months.length;
    if (reduced || !same) { now.current = target; setShown(target); return undefined; }
    if (from.heights.every((height, i) => Math.abs(height - target.heights[i]) < .5)) { now.current = target; setShown(target); return undefined; }
    const start = performance.now();
    let frame = 0;
    const step = (time: number) => {
      const t = Math.min(1, (time - start) / 260);
      const ease = 1 - (1 - t) ** 3;
      now.current = { ...target, heights: target.heights.map((height, i) => from.heights[i] + (height - from.heights[i]) * ease) };
      setShown(now.current);
      if (t < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target, reduced]);
  return shown;
}

/** The first thing said in a sitting, and in answer: enough to know it by. */
export function glimpse(lines: readonly Line[]): { you: string; her: string } {
  const you = lines.find((line) => line.who === 'you');
  const her = lines.find((line) => line.who === 'her' && (!you || line.id > you.id)) ?? lines.find((line) => line.who === 'her');
  return { you: you?.text.trim() || you?.attachments[0]?.name || '', her: her ? her.zh || her.text : '' };
}

export function Rail({ sittings, today, height, here, day, held, lit, pointed, open, reduced, onPoint, onGo }: {
  sittings: readonly Sitting[];
  today: number;
  height: number;
  here: Sitting | null;
  /** The day of the line being read: a talk can run past midnight. */
  day: number;
  held: number | null;
  lit: ReadonlySet<string> | null;
  /** Pointed at here or on the funnel. Pointing only looks. */
  pointed: { sitting: Sitting; lines: readonly Line[] | undefined } | null;
  /** Room beside the ruler for a day's first words. */
  open: boolean;
  reduced: boolean;
  onPoint: (sitting: Sitting | null) => void;
  onGo: (sitting: Sitting) => void;
}) {
  const first = sittings[0]?.at ?? today;
  const focus = here?.at ?? today;
  const target = useMemo(() => railScale(first, today, height, focus), [first, today, height, focus]);
  const scale = useGlide(target, reduced);
  const times = useMemo(() => sittings.map((sitting) => sitting.at), [sittings]);
  const total = scale.heights.reduce((sum, h) => sum + h, 0);

  const { plain, found, longest } = useMemo(() => {
    const most = Math.max(6, ...sittings.map((sitting) => sitting.lines ?? 0));
    let [a, b] = ['', ''];
    for (const sitting of sittings) {
      const y = Math.round(yOf(scale, sitting.at)) + .5;
      const length = 7 + 11 * Math.sqrt((sitting.lines ?? 2) / most);
      if (lit?.has(sitting.key)) b += `M0 ${y}h${Math.max(16, length).toFixed(1)}`;
      else a += `M0 ${y}h${length.toFixed(1)}`;
    }
    return { plain: a, found: b, longest: most };
  }, [sittings, scale, lit]);

  const labels = useMemo(() => {
    const out: Array<{ key: string; y: number; month: string; year: string | null; index: number }> = [];
    let y = 0;
    let below = -Infinity;
    scale.months.forEach((month, i) => {
      const turned = month.month === 12 || i === 0 ? String(month.year) : null;
      // The top month carries the year, then each December does: that is where the ruler crosses into another one.
      if (y - below >= 20 || (turned && y - below >= 11)) {
        out.push({ key: month.key, y, month: String(month.month), year: i > 0 && month.month === 12 ? turned : null, index: i });
        below = y;
      }
      y += scale.heights[i];
    });
    return out;
  }, [scale]);

  const areaRef = useRef<HTMLDivElement>(null);
  const at = (clientY: number) => {
    const box = areaRef.current!.getBoundingClientRect();
    return sittings[nearestTo(scale, times, clientY - box.top)] ?? null;
  };
  const cursor = pointed?.sitting ?? here;
  const onKeyDown = (event: KeyboardEvent) => {
    const from = cursor ? sittings.findIndex((sitting) => sitting.key === cursor.key) : sittings.length - 1;
    const by = { ArrowUp: 1, ArrowDown: -1, PageUp: 8, PageDown: -8, Home: Infinity, End: -Infinity }[event.key];
    if (by !== undefined) {
      event.preventDefault();
      event.stopPropagation();
      onPoint(sittings[Math.min(sittings.length - 1, Math.max(0, from + by))] ?? null);
    } else if ((event.key === 'Enter' || event.key === ' ') && cursor) {
      event.preventDefault();
      onGo(cursor);
    } else if (event.key === 'Escape' && pointed) {
      event.stopPropagation();
      event.preventDefault();
      onPoint(null);
    }
  };

  const hereY = here ? Math.round(yOf(scale, here.at)) : null;
  const pointY = pointed ? Math.round(yOf(scale, pointed.sitting.at)) : null;
  const words = pointed?.lines ? glimpse(pointed.lines) : null;
  const say = (sitting: Sitting) => { const d = new Date(sitting.at); return `${d.getFullYear()}/${md(sitting.at)} (${WEEKDAY[d.getDay()]})`; };
  return (
    <div className="mr" style={{ height: total }} data-folded={scale.folded || undefined}>
      <i className="mr-spine" aria-hidden="true" />
      <div className="mr-months">
        {labels.map((label) => {
          const month = scale.months[label.index];
          const goal = [...sittings].reverse().find((sitting) => sitting.at >= month.from && sitting.at < month.to);
          return (
            <button key={label.key} type="button" tabIndex={-1} disabled={!goal} style={{ top: label.y }} aria-label={`${month.year}/${label.month}`}
              data-on={here && here.at >= month.from && here.at < month.to ? true : undefined}
              onClick={() => { if (goal) onGo(goal); }}>
              {label.year ? <small>{label.year}</small> : null}
              <span>{label.month}</span>
            </button>
          );
        })}
      </div>
      <svg className="mr-ticks" width="40" height={Math.max(1, total)} aria-hidden="true" data-most={longest}>
        <path className="plain" d={plain} />
        <path className="found" d={found} />
        {held !== null ? <path className="kept" d={`M-6 ${Math.round(yOf(scale, held)) + .5}h26`} /> : null}
        {hereY !== null ? <path className="here" d={`M0 ${hereY + .5}h28`} /> : null}
        {pointY !== null ? <path className="at" d={`M0 ${pointY + .5}h28`} /> : null}
      </svg>
      <div
        ref={areaRef}
        className="mr-area"
        role="slider"
        tabIndex={sittings.length ? 0 : -1}
        aria-orientation="vertical"
        aria-label={slot('rail')}
        aria-valuemin={0}
        aria-valuemax={Math.max(0, sittings.length - 1)}
        aria-valuenow={cursor ? Math.max(0, sittings.findIndex((sitting) => sitting.key === cursor.key)) : 0}
        aria-valuetext={cursor ? [say(cursor), pointed ? words?.you || words?.her : ''].filter(Boolean).join(' ') : undefined}
        onPointerMove={(event) => onPoint(at(event.clientY))}
        onPointerLeave={() => onPoint(null)}
        onBlur={() => onPoint(null)}
        onClick={(event) => { const goal = at(event.clientY); if (goal) onGo(goal); }}
        onKeyDown={onKeyDown}
      />
      {here && hereY !== null ? (
        <p className="mr-here" style={{ top: hereY }} data-away={pointY !== null && Math.abs(pointY - hereY) < 76 && pointed?.sitting.key !== here.key ? true : undefined} aria-hidden="true">
          <span>{md(day)}<PencilRing key={here.key} seed={here.key} rx={24} ry={11.5} /></span>
        </p>
      ) : null}
      {pointed && pointY !== null && pointed.sitting.key !== here?.key ? (
        <div className="mr-look" style={{ top: pointY }} data-open={open || undefined} data-up={pointY > total - 96 || undefined} aria-hidden="true">
          <b>{md(pointed.sitting.at)}<small>({WEEKDAY[new Date(pointed.sitting.at).getDay()]})</small></b>
          {words ? <><span className="you">{words.you}</span><span className="her">{words.her}</span></> : null}
        </div>
      ) : null}
    </div>
  );
}
