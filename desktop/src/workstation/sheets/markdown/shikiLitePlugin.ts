import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

/** Points @streamdown/code's own `import … from 'shiki'` at shikiLite.ts; every other importer keeps the real shiki. */
export function shikiLitePlugin(): Plugin {
  const lite = fileURLToPath(new URL('./shikiLite.ts', import.meta.url));
  return {
    name: 'amadeus:shiki-lite',
    enforce: 'pre',
    resolveId(source, importer) {
      if (source === 'shiki' && importer && /[\\/]@streamdown[\\/]code[\\/]/.test(importer)) return lite;
      return null;
    },
  };
}
