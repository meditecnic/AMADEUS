import type { DiagramPlugin } from 'streamdown';

/*
 * Streamdown's diagram plugin, loading mermaid (≈1.7 MB with its diagram types) the first time a diagram is drawn
 * rather than with the sheet. Same defaults as @streamdown/mermaid: strict security, no auto-start, no error SVGs.
 */
type Config = Record<string, unknown>;
const BASE: Config = { startOnLoad: false, securityLevel: 'strict', suppressErrorRendering: true, theme: 'base' };

export function lazyMermaid(): DiagramPlugin {
  let config: Config = BASE;
  let ready = false;
  const instance = {
    initialize(next: Config) { config = { ...BASE, ...next }; ready = false; },
    async render(id: string, source: string) {
      const mermaid = (await import('mermaid')).default;
      if (!ready) { mermaid.initialize(config as Parameters<typeof mermaid.initialize>[0]); ready = true; }
      return mermaid.render(id, source);
    },
  };
  return {
    name: 'mermaid',
    type: 'diagram',
    language: 'mermaid',
    getMermaid(next?: Config) { if (next) instance.initialize(next); return instance; },
  } as DiagramPlugin;
}
