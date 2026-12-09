import type { Plugin } from 'vite';

const FONTSOURCE_CSS_RE = /[\\/]@fontsource[\\/].*\.css(?:\?.*)?$/i;
// Matches a legacy `.woff` fallback listed after a `format('woff2')` entry inside a CSS `src:` declaration.
const WOFF_FALLBACK_RE = /(format\(\s*['"]?woff2['"]?\s*\))\s*,\s*url\(\s*['"]?[^)'"]+\.woff(?:\?[^)'"]*)?['"]?\s*\)\s*format\(\s*['"]?woff['"]?\s*\)/gi;

export function isFontsourceCss(id: string): boolean {
  return FONTSOURCE_CSS_RE.test(id);
}

export function stripWoffFontFallbacks(css: string): string {
  return css.replace(WOFF_FALLBACK_RE, '$1');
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
      if (!isFontsourceCss(id)) return null;
      const next = stripWoffFontFallbacks(code);
      return next === code ? null : { code: next, map: null };
    },
  };
}
