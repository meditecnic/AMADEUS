import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import {
  fontsourceWoff2OnlyPlugin,
  isFontsourceCss,
  pruneRedundantS4DsBuildFiles,
  stripWoffFontFallbacks,
} from './vite-plugin-font-assets';

const tempDirs: string[] = [];

function makeTempOutDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'amadeus-font-plugin-'));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length) {
    fs.rmSync(tempDirs.pop()!, { recursive: true, force: true });
  }
});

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

  it('transforms @fontsource and katex stylesheets via the Vite pre-hook and strips .woff and .ttf fallbacks', () => {
    const plugin = fontsourceWoff2OnlyPlugin();
    expect(plugin.enforce).toBe('pre');
    const transform = typeof plugin.transform === 'function' ? plugin.transform : plugin.transform?.handler;
    expect(transform).toBeDefined();
    const css = "src: url(./a.woff2) format('woff2'), url(./a.woff) format('woff');";
    const transformed = transform!.call({} as never, css, '/node_modules/@fontsource/eb-garamond/latin-400.css');
    expect(transformed).toEqual({ code: "src: url(./a.woff2) format('woff2');", map: null });
    const katexCss = 'src:url(fonts/KaTeX_Main-Regular.woff2) format("woff2"),url(fonts/KaTeX_Main-Regular.woff) format("woff"),url(fonts/KaTeX_Main-Regular.ttf) format("truetype");';
    const katexOut = transform!.call({} as never, katexCss, '/node_modules/katex/dist/katex.min.css');
    expect(katexOut).toEqual({ code: 'src:url(fonts/KaTeX_Main-Regular.woff2) format("woff2");', map: null });
    expect(transform!.call({} as never, css, '/src/App.css')).toBeNull();
  });
});

describe('pruneRedundantS4DsBuildFiles', () => {
  it('prunes inlined font-faces.generated.css and manifest.json while preserving license, provenance, and woff2 files', () => {
    const outDir = makeTempOutDir();
    const s4Dir = path.join(outDir, 'assets', 'fonts', 's4-ds');
    fs.mkdirSync(s4Dir, { recursive: true });
    fs.writeFileSync(path.join(outDir, 'assets', 'index-abc.css'), "@font-face{src:url('/assets/fonts/s4-ds/oxanium.woff2') format('woff2')}");
    fs.writeFileSync(path.join(s4Dir, 'font-faces.generated.css'), '/* generated */');
    fs.writeFileSync(path.join(s4Dir, 'manifest.json'), '{}');
    fs.writeFileSync(path.join(s4Dir, 'OFL.txt'), 'OFL 1.1');
    fs.writeFileSync(path.join(s4Dir, 'PROVENANCE.txt'), 'provenance');
    fs.writeFileSync(path.join(s4Dir, 'oxanium.woff2'), 'woff2');

    const removed = pruneRedundantS4DsBuildFiles(outDir);
    expect(removed).toEqual([
      'assets/fonts/s4-ds/font-faces.generated.css',
      'assets/fonts/s4-ds/manifest.json',
    ]);
    expect(fs.existsSync(path.join(s4Dir, 'font-faces.generated.css'))).toBe(false);
    expect(fs.existsSync(path.join(s4Dir, 'manifest.json'))).toBe(false);
    expect(fs.existsSync(path.join(s4Dir, 'OFL.txt'))).toBe(true);
    expect(fs.existsSync(path.join(s4Dir, 'PROVENANCE.txt'))).toBe(true);
    expect(fs.existsSync(path.join(s4Dir, 'oxanium.woff2'))).toBe(true);
  });

  it('keeps font-faces.generated.css when not inlined into the bundled CSS', () => {
    const outDir = makeTempOutDir();
    const s4Dir = path.join(outDir, 'assets', 'fonts', 's4-ds');
    fs.mkdirSync(s4Dir, { recursive: true });
    fs.writeFileSync(path.join(outDir, 'assets', 'index-abc.css'), "@import url('/assets/fonts/s4-ds/font-faces.generated.css');");
    fs.writeFileSync(path.join(s4Dir, 'font-faces.generated.css'), '/* generated */');

    const removed = pruneRedundantS4DsBuildFiles(outDir);
    expect(removed).toEqual([]);
    expect(fs.existsSync(path.join(s4Dir, 'font-faces.generated.css'))).toBe(true);
  });
});
