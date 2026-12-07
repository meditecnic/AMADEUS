import '@testing-library/jest-dom/vitest';
import * as React from 'react';
import * as jsxDevRuntime from 'react/jsx-dev-runtime';
import { beforeAll, beforeEach, expect } from 'vitest';

import { installFastComputedStyle } from './fastComputedStyle';
import { installReactOwnerStackCap } from './reactOwnerStackCap';

installReactOwnerStackCap(
  React as unknown as Record<string, unknown>,
  jsxDevRuntime as unknown as {
    jsxDEV: (
      type: unknown,
      config: Record<string, unknown>,
      maybeKey?: unknown,
      isStaticChildren?: boolean,
    ) => unknown;
  },
);

if (typeof window !== 'undefined') {
  installFastComputedStyle(window);

  // `waitFor` / `findBy*` disable expensive role diagnostics during transient retries, but
  // `getElementError` still serialized the entire DOM with `prettyDOM` on every failed tick.
  // Configure `@testing-library/dom` in `beforeAll` only for `.tsx` component suites (which
  // already imported it via `@testing-library/react`), so pure `.test.ts` files never load
  // `@testing-library/dom` in setup. Direct `getBy*` failures and `waitFor` timeouts still run
  // outside `_disableExpensiveErrorDiagnostics` and emit full DOM snapshots.
  let configuredFastWaitForErrors = false;
  beforeAll(async () => {
    if (configuredFastWaitForErrors) return;
    if (!expect.getState().testPath?.endsWith('.tsx')) return;
    configuredFastWaitForErrors = true;
    const { configure, getConfig } = await import('@testing-library/dom');
    const defaultGetElementError = getConfig().getElementError;
    configure({
      getElementError(message, container) {
        if ((getConfig() as { _disableExpensiveErrorDiagnostics?: boolean })._disableExpensiveErrorDiagnostics) {
          const error = new Error(message ?? '');
          error.name = 'TestingLibraryElementError';
          return error;
        }
        return defaultGetElementError(message, container);
      },
    });
  });
}

// Component tests mount below the real bootstrap gate. Use the supported manual
// development contract here; authentication tests initialize fresh modules themselves.
beforeEach(async () => {
  if (typeof window === 'undefined') return;
  const { initializeLocalBackend } = await import('../apiBase');
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({
    version: 1, http_origin: '', ws_origin: '', token: '',
  }), { headers: { 'Content-Type': 'application/json' } });
  try { await initializeLocalBackend(); }
  finally { globalThis.fetch = original; }
});
