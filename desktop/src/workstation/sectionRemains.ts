/*
 * What is left on the wall of a page name that is turned away from: SG's chalk (sectionChalk.ts) and β's light
 * (sectionLight.ts) both start from the places along what was written of it.
 */

import { GROUND } from './sectionLines';

export interface Remains {
  /** Takes what is written of the name off the wall, from the side the page is turned from. */
  take: (name: SVGSVGElement, back: boolean) => void;
  stop: () => void;
}

/** A place on the outline and which way the line runs there. */
type Place = [x: number, y: number, along: number, down: number];

export interface Outline {
  places: Place[];
  /** The frame's lower line. */
  ground: number;
  /** How far over the ground the letters are whole; below that they fade into the frame's line. */
  foot: number;
  /** From the canvas's px to the name's own units. */
  inName: (x: number, y: number) => [number, number];
}

/** Places along an outline made of M, L, Q, C and Z, `apart` from one to the next; `from` and `to` are parts of its length. */
function placesOn(path: SVGPathElement, apart: number, from: number, to: number, box: DOMRect): Place[] {
  const m = path.getScreenCTM();
  if (!m || to <= from) return [];
  const flat: [number, number, number][] = [];
  const go = (x: number, y: number) => {
    const last = flat[flat.length - 1];
    flat.push([x, y, last ? last[2] + Math.hypot(x - last[0], y - last[1]) : 0]);
  };
  for (const [, kind, rest] of (path.getAttribute('d') ?? '').matchAll(/([MLQCZ])([^MLQCZ]*)/g)) {
    const n = rest.trim().split(/\s+/).map(Number);
    if (kind === 'M' || kind === 'L') go(n[0], n[1]);
    else if (kind === 'Z') go(flat[0][0], flat[0][1]);
    else {
      const [x, y] = flat[flat.length - 1];
      for (let s = 1; s <= 8; s += 1) {
        const [t, r] = [s / 8, 1 - s / 8];
        if (kind === 'Q') go(r * r * x + 2 * r * t * n[0] + t * t * n[2], r * r * y + 2 * r * t * n[1] + t * t * n[3]);
        else go(r ** 3 * x + 3 * r * r * t * n[0] + 3 * r * t * t * n[2] + t ** 3 * n[4], r ** 3 * y + 3 * r * r * t * n[1] + 3 * r * t * t * n[3] + t ** 3 * n[5]);
      }
    }
  }
  const all = flat[flat.length - 1][2];
  const out: Place[] = [];
  let i = 1;
  for (let at = from * all; at < to * all && i < flat.length; at += apart / m.a) {
    while (i < flat.length - 1 && flat[i][2] < at) i += 1;
    const [[x0, y0, d0], [x1, y1, d1]] = [flat[i - 1], flat[i]];
    const d = Math.max(1e-6, d1 - d0);
    const t = (at - d0) / d;
    out.push([m.a * (x0 + (x1 - x0) * t) + m.e - box.left, m.d * (y0 + (y1 - y0) * t) + m.f - box.top, (x1 - x0) / d, (y1 - y0) / d]);
  }
  return out;
}

/** What is written of the name just now, in CSS px of the canvas; nothing where the wall is not shown (forced colours). */
export function outlineOf(name: SVGSVGElement, canvas: HTMLCanvasElement, apart: number): Outline | null {
  const wall = name.getScreenCTM();
  if (!wall) return null;
  const box = canvas.getBoundingClientRect();
  if (!box.width || !box.height) return null;
  const style = getComputedStyle(name);
  const [a, b] = ['--line-a', '--line-b'].map((part) => Number(style.getPropertyValue(part)));
  const places: Place[] = [];
  for (const path of name.querySelectorAll<SVGPathElement>('.name path')) {
    const [at, len] = ['--at', '--len'].map((part) => Number(path.style.getPropertyValue(part)));
    const written = (part: number) => Math.min(1, Math.max(0, (part - at) / len));
    for (const place of placesOn(path, apart, written(a), written(b), box)) places.push(place);
  }
  return {
    places,
    ground: wall.d * GROUND + wall.f - box.top,
    foot: 0.177 * parseFloat(style.fontSize),
    inName: (x, y) => [(x + box.left - wall.e) / wall.a, (y + box.top - wall.f) / wall.d],
  };
}
