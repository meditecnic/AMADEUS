import { rmSync } from 'node:fs';
import { chromium, type FullConfig } from '@playwright/test';
import { SCENARIO_LOG_DIR } from './fixtures';

/** Clears the scenario log and loads the app once, so Vite has optimised its dependencies before any journey runs. */
export default async function globalSetup(config: FullConfig) {
  rmSync(SCENARIO_LOG_DIR, { recursive: true, force: true });
  const baseURL = config.projects[0].use.baseURL!;
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    for (const path of ['/?scenario=memory', '/__mock/status']) {
      await page.goto(baseURL + path);
      await page.waitForLoadState('networkidle');
    }
  } finally {
    await browser.close();
  }
}
