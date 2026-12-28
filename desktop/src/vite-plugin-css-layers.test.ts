import { describe, expect, it } from 'vitest';
import { inLayer, layerOf } from './vite-plugin-css-layers';

describe('css layers', () => {
  it('go by the name of the file, on both kinds of path', () => {
    expect(layerOf('/a/src/design-system/tokens.css')).toBe('tokens');
    expect(layerOf('C:\\a\\src\\workstation\\rail\\rail.state.css')).toBe('state');
    expect(layerOf('/a/src/memory-space/page.overlay.css')).toBe('overlay');
    expect(layerOf('/a/src/App.css')).toBe('module');
    expect(layerOf('/a/node_modules/library/dist/library.min.css')).toBe('module');
    expect(layerOf('/a/node_modules/@fontsource/eb-garamond/latin-400.css')).toBeNull();
  });

  it('leave imports in front, and say their order whichever file loads first', () => {
    const css = inLayer("/* faces; */\n@import url('/faces.css');\n.a { color: red; }", 'state');
    expect(css.indexOf('@import')).toBeLessThan(css.indexOf('@layer'));
    expect(css).toMatch(/@layer tokens, base, module, state, overlay;\s*@layer state \{\s*\.a \{ color: red; \}\s*\}/);
  });
});
