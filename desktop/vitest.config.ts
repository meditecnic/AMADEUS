import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { isolatedVmForksPool } from './vitest.pool';

// Only disable worker-process isolation when using our unified isolated VM forks pool
// (which isolates every file in a fresh VM context while reusing the worker process).
// If a caller overrides `--pool=forks` or `--pool=threads` on the CLI, keep Vitest's default isolation.
const hasPoolCliOverride = process.argv.some((arg) => arg === '--pool' || arg.startsWith('--pool='));

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    ...(hasPoolCliOverride ? {} : { pool: isolatedVmForksPool, isolate: false }),
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
  },
});
