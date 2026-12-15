import { defineConfig, devices } from '@playwright/test';

// The journeys run the real frontend against the dev-mock (Vite plugin) only: no backend, provider or TTS.
const port = Number(process.env.AMADEUS_JOURNEY_PORT ?? 1431);
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: './journeys',
  testMatch: '**/*.journey.ts',
  outputDir: './test-results/journeys',
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  // A journey that only passes on a retry is a failure: retries would hide exactly the flakes this suite exists to catch.
  retries: 0,
  // Two on CI's four cores: with three, the recorded browsers and Vite starve each other and journeys run 2-3x slower.
  workers: process.env.CI ? 2 : 4,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: process.env.CI
    ? [['list'], ['html', { open: 'never', outputFolder: './playwright-report' }], ['github']]
    : [['list'], ['html', { open: 'never', outputFolder: './playwright-report' }]],
  globalSetup: './journeys/support/global-setup.ts',
  use: {
    ...devices['Desktop Chrome'],
    baseURL,
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    reducedMotion: 'reduce',
    // Every journey is recorded; repeat runs (JOURNEY_VIDEO=retain-on-failure) keep only the failures' videos.
    video: { mode: process.env.JOURNEY_VIDEO === 'retain-on-failure' ? 'retain-on-failure' : 'on', size: { width: 1440, height: 900 } },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    // The voice journey speaks into Chromium's fake microphone (a steady tone), so the mic has sound to send.
    permissions: ['microphone'],
    launchOptions: { args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'] },
  },
  webServer: {
    command: `npx vite --port ${port} --strictPort`,
    url: baseURL,
    env: { AMADEUS_FRONTEND_PORT: String(port), AMADEUS_DEV_MOCK: '1' },
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
});
