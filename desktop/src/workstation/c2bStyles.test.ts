import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

const read = (file: string) => fs.readFileSync(path.resolve(__dirname, file), 'utf8');
const rule = (css: string, selector: string) => {
  const at = css.indexOf(`${selector} {`);
  expect(at, selector).toBeGreaterThanOrEqual(0);
  return css.slice(at, css.indexOf('}', at) + 1);
};

describe('[427] C2b temporary style guards', () => {
  // Temporary guard: remove in stage 1 once the 1240×1008 toast-wrapping fix replaces #159's
  // `test.fail` width check in `look.journey.ts` with a passing assertion ([494]).
  it('[405] a toast is never narrower than a sentence', () => {
    const toasts = rule(read('./workstation.css'), '.ws2-toasts');
    // 1240×1008 with the list open leaves 1240 − 256 − 641 − 300 ≈ 43px of the old formula; a 300px floor wins there.
    expect(toasts).toMatch(/max-width: max\(min\(300px, calc\(100vw - 32px\)\), calc\(100vw - var\(--ws-side\) - var\(--ws-stage\) - 300px\)\);/);
  });

  // Temporary guard: remove once PR #159's multi-toast stacking Playwright journey merges into main ([492]).
  it('[397] up to seven stacked toasts stop above the composer and scroll past that', () => {
    const toasts = rule(read('./workstation.css'), '.ws2-toasts');
    expect(toasts).toMatch(/max-height: calc\(100vh - 8px - 26px - 240px\);/);
    expect(toasts).toMatch(/overflow-y: auto;/);
  });

  // Temporary guard: remove once `look.journey.ts` covers β streaming stop-key transitions under
  // `prefers-reduced-motion: reduce` ([494]).
  it('[408] under reduced motion β\'s filament and stop ring trade places on the same 120ms fade', () => {
    const css = read('./log.css');
    const reduced = css.slice(css.lastIndexOf('@media (prefers-reduced-motion: reduce) {', css.indexOf('.ws2 .ws2-key .bezel { transition: none')));
    const block = reduced.slice(0, reduced.indexOf('\n}\n'));
    expect(block).toMatch(/\.ws2 \.ws2-key \.bezel \{ transition: none !important; animation: none !important; \}/);
    expect(block).toMatch(/\.ws2 \.ws2-key :is\(\.filament, \.hand, \.stop-square, \.stop-ring\) \{\s*transform: none !important;\s*transition: opacity var\(--dur-reduced-fade\) ease-out !important;/);
    expect(block).not.toMatch(/:is\(\.bezel, \.filament\)/);
  });
});
