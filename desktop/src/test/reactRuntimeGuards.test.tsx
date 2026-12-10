import { cleanup, render, screen, waitFor } from '@testing-library/react';
import * as jsxDevRuntime from 'react/jsx-dev-runtime';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { getOriginalComputedStyle } from './fastComputedStyle';
import { installReactOwnerStackCap, type JsxDevModuleLike } from './reactOwnerStackCap';
import {
  enforceIsolatedSingleWorkerPool,
  resolveEffectiveMaxWorkers,
  selectInitialPool,
} from './vitestPoolPolicy';

const INTERNALS_KEY = '__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('JSX dev runtime missing-key contrast guard (Sol P1)', () => {
  it('matches native react/jsx-dev-runtime: 0 warnings for static children, 1 warning for unkeyed dynamic list on same component', () => {
    function DynamicAfterStatic({ dynamic }: { dynamic: boolean }) {
      if (!dynamic) {
        return (
          <div>
            <span>one</span>
            <span>two</span>
          </div>
        );
      }
      return (
        <div>
          {['one', 'two'].map((label) => (
            <span>{label}</span>
          ))}
        </div>
      );
    }

    const jsxErrors = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { rerender, unmount } = render(<DynamicAfterStatic dynamic={false} />);
    const staticCount = jsxErrors.mock.calls.length;
    jsxErrors.mockClear();
    rerender(<DynamicAfterStatic dynamic={true} />);
    const dynamicCount = jsxErrors.mock.calls.length;
    const dynamicMessage = jsxErrors.mock.calls.map((args) => args.map(String).join(' ')).join('\n');
    unmount();

    // Direct reference using native react/jsx-dev-runtime.jsxDEV with explicit isStaticChildren.
    // Use a distinct parent tag (<section>) because React deduplicates missing-key warnings per parent tag name.
    function NativeReference({ dynamic }: { dynamic: boolean }) {
      const children = ['one', 'two'].map((label) => jsxDevRuntime.jsxDEV('span', { children: label }, undefined, false));
      return jsxDevRuntime.jsxDEV('section', { children }, undefined, !dynamic);
    }

    jsxErrors.mockClear();
    const native = render(jsxDevRuntime.jsxDEV(NativeReference, { dynamic: false }, undefined, false));
    const nativeStaticCount = jsxErrors.mock.calls.length;
    jsxErrors.mockClear();
    native.rerender(jsxDevRuntime.jsxDEV(NativeReference, { dynamic: true }, undefined, false));
    const nativeDynamicCount = jsxErrors.mock.calls.length;
    native.unmount();

    expect([staticCount, dynamicCount]).toEqual([0, 1]);
    expect([staticCount, dynamicCount]).toEqual([nativeStaticCount, nativeDynamicCount]);
    expect(dynamicMessage).toMatch(/unique "key" prop/i);
  });
});

describe('React owner-stack fast-path fail-loud contract (Sol P2)', () => {
  const sharedStack = new Error('shared-unknown-owner');

  function makeWorkingPair() {
    const internals = { recentlyCreatedOwnerStacks: 0 };
    const reactMod = { [INTERNALS_KEY]: internals };
    const jsxDevMod: JsxDevModuleLike = {
      jsxDEV: () => ({
        _debugStack: 1e4 > internals.recentlyCreatedOwnerStacks++ ? new Error('fresh') : sharedStack,
      }),
    };
    return { internals, reactMod, jsxDevMod };
  }

  it('installs cleanly on expected React internals and is idempotent on repeat calls', () => {
    const { reactMod, jsxDevMod } = makeWorkingPair();
    expect(() => installReactOwnerStackCap(reactMod, jsxDevMod)).not.toThrow();
    expect(() => installReactOwnerStackCap(reactMod, jsxDevMod)).not.toThrow();
    const a = jsxDevMod.jsxDEV('div', {}, undefined, false) as { _debugStack: unknown };
    const b = jsxDevMod.jsxDEV('div', {}, undefined, false) as { _debugStack: unknown };
    expect(Object.is(a._debugStack, b._debugStack)).toBe(true);
  });

  it('throws pointing to React/Vitest upgrade when internals object is missing', () => {
    const { jsxDevMod } = makeWorkingPair();
    expect(() => installReactOwnerStackCap({}, jsxDevMod)).toThrow(/React or Vitest was likely upgraded/);
    expect(() => installReactOwnerStackCap({ [INTERNALS_KEY]: undefined }, jsxDevMod)).toThrow(/missing or not an object/);
  });

  it('throws and does not define a dead property when recentlyCreatedOwnerStacks was renamed', () => {
    const renamedInternals: Record<string, unknown> = { ownerStackCount: 0 };
    const { jsxDevMod } = makeWorkingPair();
    expect(() => installReactOwnerStackCap({ [INTERNALS_KEY]: renamedInternals }, jsxDevMod))
      .toThrow(/recentlyCreatedOwnerStacks is missing[\s\S]*React or Vitest/);
    expect('recentlyCreatedOwnerStacks' in renamedInternals).toBe(false);
  });

  it('throws when recentlyCreatedOwnerStacks has an unexpected type or is non-configurable', () => {
    const { jsxDevMod } = makeWorkingPair();
    expect(() => installReactOwnerStackCap(
      { [INTERNALS_KEY]: { recentlyCreatedOwnerStacks: '0' } },
      jsxDevMod,
    )).toThrow(/numeric data property/);

    const locked = {};
    Object.defineProperty(locked, 'recentlyCreatedOwnerStacks', {
      value: 0,
      writable: true,
      configurable: false,
    });
    expect(() => installReactOwnerStackCap({ [INTERNALS_KEY]: locked }, jsxDevMod))
      .toThrow(/not configurable/);
  });

  it('throws and restores original property when jsxDEV stops reading the counter or still captures fresh stacks', () => {
    const unreadInternals = { recentlyCreatedOwnerStacks: 0 };
    const unreadJsx: JsxDevModuleLike = { jsxDEV: () => ({ _debugStack: sharedStack }) };
    expect(() => installReactOwnerStackCap({ [INTERNALS_KEY]: unreadInternals }, unreadJsx))
      .toThrow(/did not read recentlyCreatedOwnerStacks/);
    expect(Object.getOwnPropertyDescriptor(unreadInternals, 'recentlyCreatedOwnerStacks')?.value).toBe(0);

    const uncappedInternals = { recentlyCreatedOwnerStacks: 0 };
    const uncappedJsx: JsxDevModuleLike = {
      jsxDEV: () => {
        void uncappedInternals.recentlyCreatedOwnerStacks;
        return { _debugStack: new Error('always-fresh') };
      },
    };
    expect(() => installReactOwnerStackCap({ [INTERNALS_KEY]: uncappedInternals }, uncappedJsx))
      .toThrow(/still allocated distinct _debugStack objects/);
    expect(Object.getOwnPropertyDescriptor(uncappedInternals, 'recentlyCreatedOwnerStacks')?.value).toBe(0);
  });
});

describe('fast getComputedStyle parity with jsdom & prettyDOM error diagnostics', () => {
  it('matches jsdom original getComputedStyle for display and visibility across UA defaults, inline styles, and <style> bypass', () => {
    const container = document.createElement('div');
    container.innerHTML = `
      <div id="d-div"></div>
      <span id="d-span"></span>
      <button id="d-btn" type="button">ok</button>
      <input id="d-input" type="text" />
      <input id="d-hidden-input" type="hidden" style="display: block" />
      <div id="d-hidden-attr" hidden></div>
      <div id="d-until-found" hidden="until-found"></div>
      <embed id="d-embed-hidden" hidden />
      <dialog id="d-dialog-closed"></dialog>
      <dialog id="d-dialog-open" open></dialog>
      <details><summary id="d-summary-first">a</summary><summary id="d-summary-second">b</summary></details>
      <ul><li id="d-li">item</li></ul>
      <table id="d-table"><tbody id="d-tbody"><tr id="d-tr"><td id="d-td">c</td></tr><tr id="d-tr-hidden" hidden><td id="d-td-in-hidden-tr">x</td></tr></tbody></table>
      <slot id="d-slot"></slot>
      <script id="d-script"></script>
      <template id="d-template"></template>
      <div id="d-inline-none" style="display: none"></div>
      <div id="d-inline-flex" style="display: flex"></div>
      <div id="v-parent" style="visibility: hidden">
        <span id="v-child"></span>
        <span id="v-override" style="visibility: visible"></span>
        <span id="v-inherit" style="visibility: inherit"></span>
      </div>
    `;
    document.body.appendChild(container);
    const orig = getOriginalComputedStyle(window);

    try {
      const nodes = container.querySelectorAll('[id]');
      expect(nodes.length).toBeGreaterThan(20);
      for (const node of nodes) {
        const fast = window.getComputedStyle(node);
        const real = orig(node);
        expect(fast.display, `#${node.id} .display`).toBe(real.display);
        expect(fast.getPropertyValue('display'), `#${node.id} getPropertyValue(display)`).toBe(real.getPropertyValue('display'));
        expect(fast.visibility, `#${node.id} .visibility`).toBe(real.visibility);
        expect(fast.getPropertyValue('visibility'), `#${node.id} getPropertyValue(visibility)`).toBe(real.getPropertyValue('visibility'));
      }

      // Intentional browser-spec divergences from jsdom (verified & kept in [494]):
      // 1) HTML Living Standard §15.3.1 ("Hidden elements"): the UA stylesheet defines
      //    `input[type="hidden" i] { display: none !important; }`, and per CSS Cascading and
      //    Inheritance Level 4 §6.1 UA `!important` declarations outrank author `!important`.
      //    jsdom returns `'block'` here; the fast path follows real browsers and returns `'none'`.
      const hiddenImportant = document.createElement('input');
      hiddenImportant.type = 'hidden';
      hiddenImportant.setAttribute('style', 'display: block !important');
      container.appendChild(hiddenImportant);
      expect(window.getComputedStyle(hiddenImportant).display).toBe('none');
      expect(window.getComputedStyle(hiddenImportant).getPropertyValue('display')).toBe('none');

      // 2) CSSOM §7.2 `Window.getComputedStyle()` & MDN: the returned `CSSStyleDeclaration` is
      //    a live object that reflects subsequent style mutations on the element. jsdom returns
      //    a static snapshot; the fast path intentionally follows browser live-object semantics.
      const liveBtn = container.querySelector<HTMLButtonElement>('#d-btn')!;
      const liveStyle = window.getComputedStyle(liveBtn);
      expect(liveStyle.display).toBe('inline-block');
      liveBtn.style.display = 'none';
      expect(liveStyle.display).toBe('none');
      expect(liveStyle.getPropertyValue('display')).toBe('none');
      liveBtn.style.display = '';
      expect(liveStyle.display).toBe('inline-block');

      // Adding an author stylesheet must bypass the fast path and reflect stylesheet rules.
      const style = document.createElement('style');
      style.textContent = '#d-span { display: none; visibility: hidden; }';
      document.head.appendChild(style);
      try {
        const span = container.querySelector('#d-span')!;
        expect(window.getComputedStyle(span).display).toBe('none');
        expect(window.getComputedStyle(span).visibility).toBe('hidden');
      } finally {
        style.remove();
      }
    } finally {
      container.remove();
    }
  });

  it('preserves full prettyDOM snapshots for direct getBy* failures and waitFor timeouts', async () => {
    const stripAnsi = (s: string) => s.replace(/\x1b\[[0-9;]*m/g, '');
    render(<div data-testid="diag-marker">visible marker</div>);

    let directMessage = '';
    try {
      screen.getByRole('button', { name: 'definitely-missing-direct' });
    } catch (err) {
      directMessage = stripAnsi((err as Error).message);
    }
    expect(directMessage).toContain('data-testid="diag-marker"');
    expect(directMessage).toContain('visible marker');

    let timeoutMessage = '';
    try {
      await waitFor(
        () => expect(screen.getByRole('button', { name: 'definitely-missing-timeout' })).toBeInTheDocument(),
        { timeout: 60, interval: 15 },
      );
    } catch (err) {
      timeoutMessage = stripAnsi((err as Error).message);
    }
    expect(timeoutMessage).toContain('data-testid="diag-marker"');
    expect(timeoutMessage).toContain('visible marker');
  });
});

describe('vitestPoolPolicy safe native vmForks vs forks selection ([494])', () => {
  it('uses vmForks only when >= 2 workers are provable and falls back to native forks on every single-worker or uncertain entry', () => {
    // Sol [494] P1 repro cases:
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=50%'], {}, 2)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=2'], { VITEST_MAX_WORKERS: '1' }, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest'], {}, 3)).toBe('forks'); // 3-CPU watch default floor(3/2) = 1

    // Other single-worker or ambiguous entries fall back to native forks:
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=1'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--max-workers', '1'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--no-file-parallelism'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--fileParallelism=false'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run'], {}, 2)).toBe('forks'); // 2-CPU run default 2-1 = 1
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=abc'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=2'], { VITEST_MAX_WORKERS: 'bad' }, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--inspect'], {}, 16)).toBe('forks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--watch'], {}, 3)).toBe('forks');

    // Provably >= 2 workers use native vmForks:
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=2'], {}, 2)).toBe('vmForks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=2'], {}, 16)).toBe('vmForks');
    expect(selectInitialPool(['node', 'vitest', 'run', '--maxWorkers=50%'], {}, 4)).toBe('vmForks');
    expect(selectInitialPool(['node', 'vitest', 'run'], {}, 3)).toBe('vmForks');
    expect(selectInitialPool(['node', 'vitest'], {}, 4)).toBe('vmForks'); // 4-CPU watch default floor(4/2) = 2
    expect(selectInitialPool(['node', 'vitest', '--maxWorkers=1'], { VITEST_MAX_WORKERS: '2' }, 16)).toBe('vmForks');

    // Explicit CLI --pool override defers to Vitest directly:
    expect(selectInitialPool(['node', 'vitest', 'run', '--pool=forks', '--maxWorkers=2'], {}, 16)).toBeUndefined();
    expect(selectInitialPool(['node', 'vitest', 'run', '--pool', 'threads'], {}, 16)).toBeUndefined();
  });

  it('downgrades vmForks to isolated native forks in configureVitest whenever resolved effective workers < 2', () => {
    expect(resolveEffectiveMaxWorkers({ maxWorkers: 1, watch: false, cpuCount: 16 })).toBe(1);
    expect(resolveEffectiveMaxWorkers({ maxWorkers: '50%', watch: false, cpuCount: 2 })).toBe(1);
    expect(resolveEffectiveMaxWorkers({ maxWorkers: undefined, watch: true, cpuCount: 3 })).toBe(1);
    expect(resolveEffectiveMaxWorkers({ maxWorkers: undefined, watch: false, cpuCount: 2 })).toBe(1);
    expect(resolveEffectiveMaxWorkers({ maxWorkers: 2, fileParallelism: false, watch: false, cpuCount: 16 })).toBe(1);
    expect(resolveEffectiveMaxWorkers({ maxWorkers: 2, watch: false, cpuCount: 2 })).toBe(2);

    const projectConfig = { pool: 'vmForks', isolate: false, maxWorkers: 1 };
    const vitestConfig = { pool: 'vmForks', isolate: false, maxWorkers: 1, watch: false };
    expect(enforceIsolatedSingleWorkerPool({ projectConfig, vitestConfig }, { hasPoolCliOverride: false, cpuCount: 16 })).toBe(true);
    expect(projectConfig.pool).toBe('forks');
    expect(projectConfig.isolate).toBe(true);
    expect(vitestConfig.pool).toBe('forks');
    expect(vitestConfig.isolate).toBe(true);

    // Watch mode on 3 CPUs with no explicit maxWorkers also downgrades:
    const watchProj = { pool: 'vmForks', isolate: false };
    const watchVitest = { pool: 'vmForks', isolate: false, watch: true };
    expect(enforceIsolatedSingleWorkerPool({ projectConfig: watchProj, vitestConfig: watchVitest }, { hasPoolCliOverride: false, cpuCount: 3 })).toBe(true);
    expect(watchProj.pool).toBe('forks');
    expect(watchProj.isolate).toBe(true);

    // Multi-worker stays on native vmForks:
    const multiProj = { pool: 'vmForks', isolate: false, maxWorkers: 2 };
    const multiVitest = { pool: 'vmForks', isolate: false, maxWorkers: 2, watch: false };
    expect(enforceIsolatedSingleWorkerPool({ projectConfig: multiProj, vitestConfig: multiVitest }, { hasPoolCliOverride: false, cpuCount: 2 })).toBe(false);
    expect(multiProj.pool).toBe('vmForks');
    expect(multiProj.isolate).toBe(false);

    // Explicit --pool CLI override is left untouched:
    const cliProj = { pool: 'vmForks', isolate: false, maxWorkers: 1 };
    const cliVitest = { pool: 'vmForks', isolate: false, maxWorkers: 1, watch: false };
    expect(enforceIsolatedSingleWorkerPool({ projectConfig: cliProj, vitestConfig: cliVitest }, { hasPoolCliOverride: true, cpuCount: 16 })).toBe(false);
    expect(cliProj.pool).toBe('vmForks');
  });
});
