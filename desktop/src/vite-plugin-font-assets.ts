import fs from 'node:fs';
import path from 'node:path';
import type { Plugin } from 'vite';

const FONTSOURCE_CSS_RE = /[\\/]@fontsource[\\/].*\.css(?:\?.*)?$/i;
const KATEX_CSS_RE = /[\\/]katex[\\/].*\.css(?:\?.*)?$/i;
// Matches legacy `.woff` / `.ttf` fallbacks listed after a `format('woff2')` entry inside a CSS `src:` declaration.
const WOFF_FALLBACK_RE = /(format\(\s*['"]?woff2['"]?\s*\))(?:\s*,\s*url\(\s*['"]?[^)'"]+\.(?:woff|ttf)(?:\?[^)'"]*)?['"]?\s*\)\s*format\(\s*['"]?(?:woff|truetype)['"]?\s*\))+/gi;

export function isFontsourceCss(id: string): boolean {
  return FONTSOURCE_CSS_RE.test(id);
}

export function isWoff2OnlyFontCss(id: string): boolean {
  return FONTSOURCE_CSS_RE.test(id) || KATEX_CSS_RE.test(id);
}

export function stripWoffFontFallbacks(css: string): string {
  return css.replace(WOFF_FALLBACK_RE, '$1');
}

function hasInlinedS4DsFontFaces(outDir: string): boolean {
  const assetsDir = path.join(outDir, 'assets');
  if (!fs.existsSync(assetsDir)) return false;
  for (const name of fs.readdirSync(assetsDir)) {
    if (!name.endsWith('.css')) continue;
    const css = fs.readFileSync(path.join(assetsDir, name), 'utf8');
    if (css.includes('/assets/fonts/s4-ds/') && !css.includes('font-faces.generated.css')) {
      return true;
    }
  }
  return false;
}

/**
 * Removes redundant build-time copies from `assets/fonts/s4-ds/` in the emitted bundle:
 * - `font-faces.generated.css` once Vite has already inlined its `@font-face` rules into `assets/*.css`.
 * - `manifest.json` (font acquisition metadata unused at runtime; source copy stays in `public/`).
 * License and provenance texts (`OFL.txt`, `PROVENANCE.txt`) and all `.woff2` binaries stay intact.
 */
export function pruneRedundantS4DsBuildFiles(outDir: string): string[] {
  const s4Dir = path.join(outDir, 'assets', 'fonts', 's4-ds');
  if (!fs.existsSync(s4Dir)) return [];
  const removed: string[] = [];

  const generatedCss = path.join(s4Dir, 'font-faces.generated.css');
  if (fs.existsSync(generatedCss) && hasInlinedS4DsFontFaces(outDir)) {
    fs.unlinkSync(generatedCss);
    removed.push('assets/fonts/s4-ds/font-faces.generated.css');
  }

  const manifest = path.join(s4Dir, 'manifest.json');
  if (fs.existsSync(manifest)) {
    fs.unlinkSync(manifest);
    removed.push('assets/fonts/s4-ds/manifest.json');
  }

  return removed;
}

/**
 * WebView2 (Chromium) always picks WOFF2 over legacy WOFF. Stripping `.woff` fallbacks
 * from `@fontsource/*` stylesheets before Vite resolves CSS asset URLs prevents hundreds
 * of unused `.woff` binaries from being bundled while keeping npm license notices intact.
 */
export function fontsourceWoff2OnlyPlugin(): Plugin {
  return {
    name: 'amadeus-fontsource-woff2-only',
    enforce: 'pre',
    transform(code, id) {
      if (!isWoff2OnlyFontCss(id)) return null;
      const next = stripWoffFontFallbacks(code);
      return next === code ? null : { code: next, map: null };
    },
  };
}

/**
 * Build-only companion plugin that removes redundant `public/assets/fonts/s4-ds/`
 * build-time files from the emitted output directory without affecting `vite dev`.
 */
export function pruneRedundantFontBuildArtifactsPlugin(): Plugin {
  let resolvedOutDir = '';
  return {
    name: 'amadeus-prune-redundant-font-build-artifacts',
    apply: 'build',
    configResolved(config) {
      resolvedOutDir = path.resolve(config.root, config.build.outDir);
    },
    closeBundle() {
      if (resolvedOutDir) {
        pruneRedundantS4DsBuildFiles(resolvedOutDir);
      }
    },
  };
}
