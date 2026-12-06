import '@testing-library/jest-dom/vitest';
import * as React from 'react';
import { beforeEach } from 'vitest';

// React's development build captures an Error per created element (its owner stack) until 10,000 have been
// created since the last render. Across a whole Workstation that capture is a third of a test's time; reporting
// the budget as spent makes React use its shared "unknown owner" stack. Rendering, warnings and assertion stacks
// are unchanged; only React's own component-stack hints in warnings lose their owner lines.
const reactInternals = (React as unknown as Record<string, object>).__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
Object.defineProperty(reactInternals, 'recentlyCreatedOwnerStacks', { configurable: true, get: () => 1e4, set: () => {} });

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
