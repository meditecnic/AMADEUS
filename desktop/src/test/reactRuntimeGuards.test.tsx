import { cleanup, render, screen, waitFor } from '@testing-library/react';
import * as jsxDevRuntime from 'react/jsx-dev-runtime';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { getOriginalComputedStyle } from './fastComputedStyle';
import { installReactOwnerStackCap, type JsxDevModuleLike } from './reactOwnerStackCap';
import { isSingleWorkerInvocation, VmBatchSplitter } from './vmBatchSplitter';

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

describe('VmBatchSplitter single-worker isolation', () => {
  it('splits a multi-file run batch into one file per request, preserves first error, and emits one final response', () => {
    const sent: unknown[] = [];
    const received: unknown[] = [];
    const splitter = new VmBatchSplitter((msg) => sent.push(msg), (res) => received.push(res));

    splitter.send({
      __vitest_worker_request__: true,
      type: 'run',
      context: { files: [{ filepath: 'a.test.ts' }, { filepath: 'b.test.ts' }, { filepath: 'c.test.ts' }], workerId: 1 },
    });

    expect(sent).toHaveLength(1);
    expect((sent[0] as { context: { files: unknown[] } }).context.files).toEqual([{ filepath: 'a.test.ts' }]);

    // File 1 finishes with an error; batch advances to file 2 and does not emit early.
    splitter.receive({ __vitest_worker_response__: true, type: 'testfileFinished', error: 'err-from-a' });
    expect(received).toHaveLength(0);
    expect(sent).toHaveLength(2);
    expect((sent[1] as { context: { files: unknown[] } }).context.files).toEqual([{ filepath: 'b.test.ts' }]);

    // File 2 finishes cleanly; batch advances to file 3.
    splitter.receive({ __vitest_worker_response__: true, type: 'testfileFinished' });
    expect(received).toHaveLength(0);
    expect(sent).toHaveLength(3);
    expect((sent[2] as { context: { files: unknown[] } }).context.files).toEqual([{ filepath: 'c.test.ts' }]);

    // File 3 finishes cleanly; single final response emitted carrying the preserved first error.
    splitter.receive({ __vitest_worker_response__: true, type: 'testfileFinished' });
    expect(received).toEqual([{ __vitest_worker_response__: true, type: 'testfileFinished', error: 'err-from-a' }]);
  });

  it('passes single-file requests untouched and clears pending files on stop', () => {
    const sent: unknown[] = [];
    const received: unknown[] = [];
    const splitter = new VmBatchSplitter((msg) => sent.push(msg), (res) => received.push(res));

    const single = {
      __vitest_worker_request__: true,
      type: 'run',
      context: { files: [{ filepath: 'only.test.ts' }], workerId: 1 },
    };
    splitter.send(single);
    expect(sent).toEqual([single]);
    splitter.receive({ __vitest_worker_response__: true, type: 'testfileFinished' });
    expect(received).toHaveLength(1);

    // Start a batch then stop mid-way: stop must clear remaining files.
    sent.length = 0;
    splitter.send({
      __vitest_worker_request__: true,
      type: 'run',
      context: { files: [{ filepath: 'x.test.ts' }, { filepath: 'y.test.ts' }], workerId: 2 },
    });
    splitter.send({ __vitest_worker_request__: true, type: 'stop' });
    splitter.receive({ __vitest_worker_response__: true, type: 'testfileFinished' });
    expect(sent).toHaveLength(2); // x.test.ts + stop, never y.test.ts
  });

  it('detects single-worker invocations across CLI flags, env vars, and low-CPU hosts', () => {
    expect(isSingleWorkerInvocation(['node', 'vitest', '--maxWorkers=1'], {}, 16)).toBe(true);
    expect(isSingleWorkerInvocation(['node', 'vitest', '--max-workers', '1'], {}, 16)).toBe(true);
    expect(isSingleWorkerInvocation(['node', 'vitest', '--no-file-parallelism'], {}, 16)).toBe(true);
    expect(isSingleWorkerInvocation(['node', 'vitest'], { VITEST_MAX_WORKERS: '1' }, 16)).toBe(true);
    expect(isSingleWorkerInvocation(['node', 'vitest'], {}, 2)).toBe(true);
    expect(isSingleWorkerInvocation(['node', 'vitest', '--maxWorkers=2'], {}, 2)).toBe(false);
    expect(isSingleWorkerInvocation(['node', 'vitest', '--maxWorkers=2'], {}, 16)).toBe(false);
    expect(isSingleWorkerInvocation(['node', 'vitest'], {}, 4)).toBe(false);
  });
});
