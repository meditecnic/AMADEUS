import fs from 'node:fs';
import path from 'node:path';
import { cleanup, render } from '@testing-library/react';
import { afterEach, beforeAll, afterAll, describe, expect, it, vi } from 'vitest';
import { ProviderControls, type ModelCatalogEntry, type ProviderMetadata } from '../components/ProviderControls';

/*
 * The composer's model head under the real stylesheets ([427] C2b, designer [418] two must-fixes). jsdom has no
 * layout, so the geometry is asserted through what decides it: the cascade of the shipped CSS on the shipped markup.
 *  1. The model's name and ▾ hug each other: nothing in the key can open space between them, whatever its width.
 *  2. A model without thinking leaves no hole: no placeholder is rendered or kept, and the model slot's free space
 *     lies at its left end, where the dotted leader runs.
 * Plus the C2a guarantee kept: the model slot is one fixed width, so switching models, connections or thinking
 * levels moves nothing else on the row.
 */

const CSS = ['../App.css', '../design-system/motion.css', './workstation.css', './log.css', './slips.css'];
const styles: HTMLStyleElement[] = [];
beforeAll(() => {
  for (const file of CSS) {
    const style = document.createElement('style');
    style.textContent = fs.readFileSync(path.resolve(__dirname, file), 'utf8');
    document.head.appendChild(style);
    styles.push(style);
  }
});
afterAll(() => { for (const style of styles) style.remove(); });
afterEach(cleanup);

const thinking: ModelCatalogEntry = {
  id: 'gpt-5.6-luna', display_name: 'GPT-5.6 Luna', lifecycle: 'stable', callable: true, source: 'manifest',
  thinking_control: {
    kind: 'effort', label: '推理强度', native: true, default: 'medium', request_mode: 'reasoning_effort',
    options: [{ value: 'low', label: 'LOW' }, { value: 'medium', label: 'MEDIUM' }, { value: 'high', label: 'HIGH' }],
  },
};
const plain: ModelCatalogEntry = { ...thinking, id: 'deepseek-flash', display_name: 'DeepSeek Flash', thinking_control: null };
const provider = (model: ModelCatalogEntry): ProviderMetadata => ({
  id: 'openai', display_name: 'OpenAI', default_model: model.id, configured: true, credential_required: true, model_discovery: true,
  catalog_version: 1, catalog_verified_at: '2026-12-01', default_model_capability: model, catalog: [thinking, plain],
});

function head(model: ModelCatalogEntry) {
  return render(
    <div className="ws2" data-wl="sg">
      <section className="ws2-talk">
        <form className="ws2-composer">
          <div className="ws2-entry-head">
            <div className="ws2-model">
              <ProviderControls
                providers={[provider(model)]}
                activeProviderId="openai"
                activeModelId={model.id}
                models={[thinking, plain]}
                disabled={false}
                loadingModels={false}
                thinkingValue={model.thinking_control ? 'medium' : null}
                onProviderChange={vi.fn()}
                onModelChange={vi.fn()}
                onThinkingChange={vi.fn()}
                onRefreshModels={vi.fn()}
                onConfigureCredential={vi.fn()}
              />
            </div>
          </div>
        </form>
      </section>
    </div>,
  );
}

const SPREADING = /space-between|space-around|space-evenly|stretch/;

describe('[427] composer model head (designer [418] must-fixes)', () => {
  it.each([['thinking', thinking], ['plain', plain]] as const)('1: name and ▾ sit together in the model key (%s model)', (_kind, model) => {
    const { container } = head(model);
    const trigger = container.querySelector<HTMLElement>('.ws2-model .ws2-picker-trigger')!;
    const name = trigger.querySelector<HTMLElement>('.name')!;
    const caret = trigger.querySelector<HTMLElement>('.caret')!;
    // ▾ follows the name directly; nothing sits between them.
    expect(name.nextElementSibling).toBe(caret);
    const key = getComputedStyle(trigger);
    // The key hugs its content: it takes no width of its own to spread across ...
    expect(key.width).toBe('auto');
    // ... and nothing pushes name and ▾ apart inside it.
    expect(key.justifyContent).not.toMatch(SPREADING);
    for (const part of [name, caret]) {
      const css = getComputedStyle(part);
      expect(css.flexGrow === '' || css.flexGrow === '0').toBe(true);
      expect(css.marginLeft).not.toBe('auto');
      expect(css.marginRight).not.toBe('auto');
    }
    // The only space between them is the key's own gap: a few pixels, as between any word and its mark.
    expect(parseFloat(key.getPropertyValue('gap'))).toBeLessThanOrEqual(8);
  });

  it('2: a model without thinking leaves no hole, reserved or hidden', () => {
    const { container } = head(plain);
    const controls = container.querySelector<HTMLElement>('.ws2-model .provider-controls')!;
    // Nothing stands in for the missing thinking control: the row holds the model slot alone.
    expect(Array.from(controls.children).map((child) => child.className)).toEqual(['ws2-model-slot']);
    expect(container.querySelector('.reasoning-unavailable, .reasoning-compact')).toBeNull();
    for (const el of Array.from(container.querySelectorAll<HTMLElement>('.ws2-entry-head *'))) {
      expect(getComputedStyle(el).visibility).not.toBe('hidden');
    }
    // What the slot does not need lies at its left end, where the leader runs on up to the mark.
    const slot = getComputedStyle(container.querySelector('.ws2-model-slot')!);
    expect(slot.display).toBe('flex');
    expect(slot.justifyContent).toBe('flex-end');
  });

  it('keeps C2a: the model slot is one fixed width, and thinking stands outside it, just before it', () => {
    const { container } = head(thinking);
    const controls = container.querySelector<HTMLElement>('.ws2-model .provider-controls')!;
    expect(Array.from(controls.children).map((child) => child.className.split(' ')[0])).toEqual(['salieri-select-root', 'ws2-model-slot']);
    expect(controls.children[0]).toHaveClass('reasoning-compact');
    const slot = getComputedStyle(container.querySelector('.ws2-model-slot')!);
    expect(slot.flexGrow).toBe('0');
    expect(slot.flexShrink).toBe('0');
    // One width per column width (a clamp between two fixed lengths), never one that follows its content.
    expect(slot.width).toBe('var(--model-slot)');
    expect(slot.getPropertyValue('--model-slot').trim()).toMatch(/^clamp\(\d+px, ?\d+cqi, ?\d+px\)$/);
    expect(getComputedStyle(controls).justifyContent).toBe('flex-end');
    expect(getComputedStyle(controls.children[0]).flexShrink).toBe('0');
  });
});
