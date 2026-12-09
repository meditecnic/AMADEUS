import { describe, expect, it } from 'vitest';
import {
  fontsourceWoff2OnlyPlugin,
  isFontsourceCss,
  stripWoffFontFallbacks,
} from './vite-plugin-font-assets';

describe('fontsourceWoff2OnlyPlugin', () => {
  it('matches @fontsource CSS module ids on Windows and POSIX paths', () => {
    expect(isFontsourceCss('D:\\repo\\desktop\\node_modules\\@fontsource\\noto-serif-sc\\400.css')).toBe(true);
    expect(isFontsourceCss('/repo/desktop/node_modules/@fontsource/eb-garamond/latin-400.css?used')).toBe(true);
    expect(isFontsourceCss('/repo/desktop/src/workstation/workstation.css')).toBe(false);
    expect(isFontsourceCss('/repo/desktop/node_modules/@fontsource/noto-serif-sc/index.js')).toBe(false);
  });

  it('removes legacy .woff fallbacks while preserving .woff2, weights, and unicode-range', () => {
    const input = `
/* noto-serif-sc-[22]-400-normal */
@font-face {
  font-family: 'Noto Serif SC';
  font-style: normal;
  font-display: swap;
  font-weight: 400;
  src: url(./files/noto-serif-sc-22-400-normal.woff2) format('woff2'), url(./files/noto-serif-sc-22-400-normal.woff) format('woff');
  unicode-range: U+9e30-9e33,U+9f80-9f81;
}
`;
    const out = stripWoffFontFallbacks(input);
    expect(out).toContain("src: url(./files/noto-serif-sc-22-400-normal.woff2) format('woff2');");
    expect(out).not.toContain('.woff)');
    expect(out).toContain('font-weight: 400;');
    expect(out).toContain('unicode-range: U+9e30-9e33,U+9f80-9f81;');
  });

  it('leaves standalone .woff declarations without a .woff2 source untouched', () => {
    const input = "@font-face { font-family: 'Legacy'; src: url(./legacy.woff) format('woff'); }";
    expect(stripWoffFontFallbacks(input)).toBe(input);
  });

  it('transforms only @fontsource stylesheets via the Vite pre-hook', () => {
    const plugin = fontsourceWoff2OnlyPlugin();
    expect(plugin.enforce).toBe('pre');
    const transform = typeof plugin.transform === 'function' ? plugin.transform : plugin.transform?.handler;
    expect(transform).toBeDefined();
    const css = "src: url(./a.woff2) format('woff2'), url(./a.woff) format('woff');";
    const transformed = transform!.call({} as never, css, '/node_modules/@fontsource/eb-garamond/latin-400.css');
    expect(transformed).toEqual({ code: "src: url(./a.woff2) format('woff2');", map: null });
    expect(transform!.call({} as never, css, '/src/App.css')).toBeNull();
  });
});
