import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

const read = (file: string) => fs.readFileSync(path.resolve(__dirname, file), 'utf8');
const rule = (css: string, selector: string) => {
  const at = css.indexOf(`${selector} {`);
  expect(at, selector).toBeGreaterThanOrEqual(0);
  return css.slice(at, css.indexOf('}', at) + 1);
};

// Kept until PR #159's multi-toast stacking Playwright journey merges into main ([492]).
describe('[427] C2b toast stack boundary', () => {
  it('[397] up to seven stacked toasts stop above the composer and scroll past that', () => {
    const toasts = rule(read('./workstation.css'), '.ws2-toasts');
    expect(toasts).toMatch(/max-height: calc\(100vh - 8px - 26px - 240px\);/);
    expect(toasts).toMatch(/overflow-y: auto;/);
  });
});
