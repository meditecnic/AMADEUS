import os from 'node:os';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { shikiLitePlugin } from './src/workstation/sheets/markdown/shikiLitePlugin';
import {
  enforceIsolatedSingleWorkerPool,
  hasExplicitPoolFlag,
  selectInitialPool,
} from './src/test/vitestPoolPolicy';

// Use Vitest's native `vmForks` pool on both Linux and Windows only when `>= 2` workers are
// guaranteed (CI and regular local runs). Under `vmForks`, Vitest 4.1.10 forces `isolate = false`
// and packs all files into a single shared VM context whenever `maxWorkers === 1`, leaking
// `vi.mock()` registries and `window` state across files. Whenever worker count is 1 or uncertain
// (`--maxWorkers=1`, `--maxWorkers=50%` on 2 CPUs, `VITEST_MAX_WORKERS=1`, `--no-file-parallelism`,
// 3-CPU watch default, etc.), fall back to Vitest's native isolated `forks` pool.
const cpuCount = typeof os.availableParallelism === 'function' ? os.availableParallelism() : os.cpus().length;
const hasPoolCliOverride = hasExplicitPoolFlag(process.argv);
const initialPool = selectInitialPool(process.argv, process.env, cpuCount);

export default defineConfig({
  plugins: [
    shikiLitePlugin(),
    react(),
    {
      name: 'amadeus:safe-vm-forks-pool',
      configureVitest({ project, vitest }) {
        enforceIsolatedSingleWorkerPool(
          {
            projectConfig: project.config,
            vitestConfig: vitest.config,
          },
          { hasPoolCliOverride, cpuCount },
        );
      },
    },
  ],
  test: {
    environment: 'jsdom',
    ...(initialPool ? { pool: initialPool } : {}),
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
  },
});
