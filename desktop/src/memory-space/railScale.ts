/** The margin is a ruler of real time, today at the top. A short history has room for every day; a long one keeps the
 *  month being read open and folds the others up to share what is left. */

const DAY = 86_400_000;
const ROOMY = 11;
const MOST = 18;

export type Month = { key: string; from: number; to: number; month: number; year: number };
export type Scale = { months: Month[]; /** Height of each month, newest first. */ heights: number[]; folded: boolean };

export function monthsBetween(first: number, today: number): Month[] {
  const months: Month[] = [];
  const end = new Date(today);
  end.setHours(24, 0, 0, 0);
  for (let at = new Date(end.getFullYear(), end.getMonth(), 1); ; at = new Date(at.getFullYear(), at.getMonth() - 1, 1)) {
    const next = new Date(at.getFullYear(), at.getMonth() + 1, 1).getTime();
    months.push({
      key: `${at.getFullYear()}-${at.getMonth() + 1}`, from: Math.max(at.getTime(), new Date(first).setHours(0, 0, 0, 0)), to: Math.min(next, end.getTime()),
      month: at.getMonth() + 1, year: at.getFullYear(),
    });
    if (at.getTime() <= first) return months;
  }
}

const daysIn = (month: Month) => Math.max(1, (month.to - month.from) / DAY);

export function railScale(first: number, today: number, height: number, focus: number): Scale {
  const months = monthsBetween(first, today);
  const days = months.reduce((sum, month) => sum + daysIn(month), 0);
  if (days * ROOMY <= height) {
    const each = Math.min(MOST, height / days);
    return { months, heights: months.map((month) => daysIn(month) * each), folded: false };
  }
  const open = Math.max(0, months.findIndex((month) => focus >= month.from && focus < month.to));
  const wide = Math.min(daysIn(months[open]) * ROOMY, height * .44);
  const rest = days - daysIn(months[open]);
  return { months, heights: months.map((month, i) => (i === open ? wide : rest ? ((height - wide) * daysIn(month)) / rest : 0)), folded: true };
}

export function yOf(scale: Scale, at: number): number {
  let y = 0;
  for (let i = 0; i < scale.months.length; i += 1) {
    const { from, to } = scale.months[i];
    if (at >= from || i === scale.months.length - 1) return y + scale.heights[i] * Math.min(1, Math.max(0, (to - at) / (to - from)));
    y += scale.heights[i];
  }
  return y;
}

/** The nearest of some instants (sorted, oldest first) to a height on the ruler. */
export function nearestTo(scale: Scale, times: readonly number[], y: number): number {
  let best = -1;
  let gap = Infinity;
  times.forEach((time, i) => { const d = Math.abs(yOf(scale, time) - y); if (d <= gap) { gap = d; best = i; } });
  return best;
}
