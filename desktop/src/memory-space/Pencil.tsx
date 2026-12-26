// Marks made by hand on the page, in the workstation's red pencil: a bracket in the margin beside the line you came
// for. Drawn in once when it appears, and the pencil skips the paper's pits as the ring round the current day does.
import { useMemo } from 'react';

const f1 = (n: number) => n.toFixed(1);

function wobble(seed: string) {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) h = Math.imul(h ^ seed.charCodeAt(i), 16777619);
  return (k: number) => ((h >>> ((k * 7) % 27)) & 31) / 31 - 0.5;
}

/** A bracket opening to the right, in a 12 × 100 box that stretches to the line's height. */
export function bracketPath(seed: string): string {
  const r = wobble(seed);
  const top = 2 + r(1) * 2;
  const bottom = 98 + r(2) * 2;
  const x = 3 + r(3) * 0.8;
  const lean = r(4) * 1.4;
  return `M${f1(10 + r(5))} ${f1(top - 0.5)}C${f1(6 + r(6))} ${f1(top - 1)} ${f1(x + 0.6)} ${f1(top + 1)} ${f1(x)} ${f1(top + 6)}`
    + `C${f1(x + lean)} ${f1(40)} ${f1(x - lean)} ${f1(62)} ${f1(x + r(7) * 0.6)} ${f1(bottom - 6)}`
    + `C${f1(x + 0.4)} ${f1(bottom - 1)} ${f1(6 + r(8))} ${f1(bottom + 0.6)} ${f1(11 + r(9))} ${f1(bottom)}`;
}

export function PencilBracket({ seed }: { seed: string }) {
  const d = useMemo(() => bracketPath(seed), [seed]);
  return (
    <svg className="m-pencil m-bracket" viewBox="0 0 12 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <path d={d} pathLength={1} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
