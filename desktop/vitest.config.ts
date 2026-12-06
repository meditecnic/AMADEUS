import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    // Each test file gets a fresh VM context instead of a fresh worker with its own jsdom: the same isolation,
    // without paying jsdom's start-up once per file (about a third of the suite's time).
    pool: 'vmThreads',
    setupFiles: ['./src/test/setup.ts'],
    restoreMocks: true,
  },
});
