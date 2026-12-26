import type { Plugin } from 'vite';

/**
 * The order in which stylesheets win, whatever their selectors. `tokens`: tokens.css. `base`: rules for the whole app;
 * none yet. `module`: a surface's own look, and every older file, where the rules keep the order they had. `state`:
 * danger, focus, disabled. `overlay`: what lies over the page. `!important` turns the order round, so a state never
 * needs it.
 */
const ORDER = ['tokens', 'base', 'module', 'state', 'overlay'] as const;

/** The file's name decides: `*.state.css`, `*.overlay.css`, tokens.css, and `module` for the rest. */
export function layerOf(file: string): (typeof ORDER)[number] | null {
  const path = file.replace(/\\/g, '/');
  if (/\/@fontsource\//.test(path)) return null;
  if (/\/design-system\/tokens\.css$/.test(path)) return 'tokens';
  if (/\.state\.css$/.test(path)) return 'state';
  if (/\.overlay\.css$/.test(path)) return 'overlay';
  return 'module';
}

const IMPORTS = /^(?:\s|\/\*[\s\S]*?\*\/|@charset[^;]*;|@import[^;]*;)*/;

/** The stylesheet inside its layer. `@import` stays in front. Every file names the order: which one loads first varies. */
export function inLayer(css: string, layer: string): string {
  const head = /@import|@charset/.test(css) ? IMPORTS.exec(css)![0] : '';
  return `${head}@layer ${ORDER.join(', ')};\n@layer ${layer} {\n${css.slice(head.length)}\n}\n`;
}

export function cssLayersPlugin(): Plugin {
  return {
    name: 'amadeus-css-layers',
    enforce: 'pre',
    transform(code, id) {
      const [file, query = ''] = id.split('?');
      if (!file.endsWith('.css') || /(?:^|&)(?:raw|url|inline)\b/.test(query)) return null;
      const layer = layerOf(file);
      return layer && { code: inLayer(code, layer), map: null };
    },
  };
}
