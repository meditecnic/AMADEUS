import os from 'node:os';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { isSingleWorkerInvocation } from './src/test/vmBatchSplitter';
import { isolatedVmForksPool } from './vitest.pool';

// Use Vitest's native `vmForks` pool on both Linux and Windows so both platforms share one
// pool implementation and retain Vitest's built-in `__vitest_vm__` Vite environment and
// `vmMemoryLimit` worker recycling. When running single-worker (`--maxWorkers=1`,
// `--no-file-parallelism`, `VITEST_MAX_WORKERS=1`, or <=2 CPUs), Vitest's `groupSpecs()`
// packs all files into one shared VM context; `isolatedVmForksPool` splits those batches
// back to one file per fresh VM context while keeping the single worker process reused.
// If a caller passes `--pool=...`, defer completely to the CLI override and default isolation.
const hasPoolCliOverride = process.argv.some((arg) => arg === '--pool' || arg.startsWith('--pool='));
const cpuCount = typeof os.availableParallelism === 'function' ? os.availableParallelism() : os.cpus().length;
const useSingleWorkerSplitter = !hasPoolCliOverride && isSingleWorkerInvocation(process.argv, process.env, cpuCount);

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    ...(hasPoolCliOverride
      ? {}
      : useSingleWorkerSplitter
        ? { pool: isolatedVmForksPool, isolate: false }
        : { pool: 'vmForks' }),
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
  },
});
