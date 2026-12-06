import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  resolve: {
    // Tests still use React's development renderer and act(); only the JSX elements skip development owner-stack
    // capture. Assertion stacks stay intact, while rendering large workstations costs much less.
    alias: { 'react/jsx-dev-runtime': fileURLToPath(new URL('./src/test/reactJsxRuntime.ts', import.meta.url)) },
  },
  test: {
    environment: 'jsdom',
    // A fresh VM context per file avoids restarting jsdom on Linux. On Windows the VM boundary slows the tests
    // themselves more than it saves, so worker threads with the normal isolated environment win there.
    pool: process.platform === 'win32' ? 'threads' : 'vmThreads',
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
  },
});
