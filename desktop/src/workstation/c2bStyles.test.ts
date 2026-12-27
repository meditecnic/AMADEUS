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
  // Temporary guard: remove once `look.journey.ts` covers β streaming stop-key transitions under
  // `prefers-reduced-motion: reduce` ([494]).
  it('[408] under reduced motion β\'s arrow and its stop round trade places on the same 120ms fade', () => {
    const css = read('./log.css');
    const reduced = css.slice(css.lastIndexOf('@media (prefers-reduced-motion: reduce) {', css.indexOf('.ws2 .ws2-key .bezel { transition: none')));
    const block = reduced.slice(0, reduced.indexOf('\n}\n'));
    expect(block).toMatch(/\.ws2 \.ws2-key \.bezel \{ transition: none !important; animation: none !important; \}/);
    expect(block).toMatch(/\.ws2 \.ws2-key :is\(\.arrow, \.rounds, \.round, \.hand, \.stop-square\) \{\s*transform: none !important;\s*transition: opacity var\(--dur-reduced-fade\) ease-out !important;/);
    expect(block).not.toMatch(/:is\(\.bezel, \.arrow\)/);
  });
});
