/**
 * How the picture and the workstation change places at both ends of a shift: in horizontal bands, like a
 * signal losing its line. The same rows serve both ends. Going in, they are taken from the instrument's
 * height outwards; coming back they are given up in the reverse order, so the reading leaves last.
 */

/** [top %, bottom %, when it is taken (0-1), the side it comes in from] */
type Row = readonly [top: number, bottom: number, at: number, side: 'l' | 'r'];

const ROWS: readonly Row[] = [
  [0, 6, .84, 'r'], [6, 8, .5, 'l'], [8, 17, .74, 'l'], [17, 25, .6, 'r'], [25, 27, .2, 'l'],
  [27, 36, .46, 'l'], [36, 38, .1, 'r'], [38, 47, .32, 'r'], [47, 50, 0, 'l'], [50, 59, .24, 'l'],
  [59, 61, .06, 'r'], [61, 70, .4, 'r'], [70, 72, .16, 'l'], [72, 82, .56, 'r'], [82, 85, .36, 'l'],
  [85, 94, .7, 'l'], [94, 100, .8, 'r'],
];

/** A row crosses the screen in this share of the change: a part of it first, then all of it. */
const CROSS = .14;
const PART = [38, 71];
/** Going in, the workstation is left to falter on its own for this share first. */
const LEAD = .14;

function clipAt(t: number): string {
  const points = ['0% 0%'];
  for (const [top, bottom, at, side] of ROWS) {
    const p = (t - at) / CROSS;
    if (p < 0) continue;
    const reach = p >= 1 ? 100 : PART[Math.floor(p * PART.length)];
    const [a, b] = side === 'l' ? [0, reach] : [100 - reach, 100];
    // Every row starts and ends at the corner, so the joins between rows enclose nothing.
    points.push(`${a}% ${top}%`, `${b}% ${top}%`, `${b}% ${bottom}%`, `${a}% ${bottom}%`, `${a}% ${top}%`, '0% 0%');
  }
  return `polygon(${points.join(', ')})`;
}

/** Keyframes that take the picture in (`in`) or give it up (`out`), held still between steps of `step` ms. */
export function bandFrames(way: 'in' | 'out', duration: number, step = 32): Keyframe[] {
  const count = Math.round(duration / step);
  return Array.from({ length: count + 1 }, (_, i) => ({
    offset: i / count,
    clipPath: clipAt(way === 'in' ? (i / count - LEAD) / (1 - LEAD) : 1 - i / count - .001),
    easing: 'steps(1, end)',
  }));
}
