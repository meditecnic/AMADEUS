import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test as base, type Page, type TestInfo } from '@playwright/test';

export { expect };

export type Worldline = 'steins_gate' | 'beta';

/** Console lines every journey tolerates: they are documented in desktop/validation/README.md. */
const BENIGN_CONSOLE = [
  // motion's notice when the browser asks for reduced motion
  /You have Reduced Motion enabled/,
  // React's development build advertising its devtools
  /Download the React DevTools/,
  // StrictMode mounts the socket hook twice in development; the first handshake is cancelled and the second one is used.
  /WebSocket connection to '.*\/ws\/chat\?.*' failed: WebSocket is closed before the connection is established/,
];

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

export const SCENARIO_LOG_DIR = join(import.meta.dirname, '..', '..', 'test-results', 'journey-scenarios');

function recordScenario(testInfo: TestInfo, scenario: string) {
  mkdirSync(SCENARIO_LOG_DIR, { recursive: true });
  const file = join(SCENARIO_LOG_DIR, `${testInfo.testId}-${testInfo.repeatEachIndex}-${scenario}.json`);
  writeFileSync(file, JSON.stringify({ scenario, title: testInfo.titlePath.join(' › ') }));
}

type Console = {
  /** Lets this journey see console lines or failed responses that match, such as an intentional 401 or 503. */
  allow: (...patterns: RegExp[]) => void;
  lines: string[];
};

type App = {
  /** Opens the app on a dev-mock scenario with the given worldline saved, as a returning user would. */
  open: (scenario: string, options?: { worldline?: Worldline }) => Promise<void>;
  /** Waits until the login sheet has been told whether a passcode is set: before that it assumes one, and an empty submit is turned away. */
  passcodeKnown: () => Promise<void>;
  /** The login sheet: waits for USER ID to finish typing, fills the passcode if given, and presses Enter in PASSWORD. */
  submitLogin: (passcode?: string) => Promise<void>;
  /** Login with no passcode, then waits until the composer takes input. The focus hand-off itself is the login journey's to check. */
  enter: (scenario: string, options?: { worldline?: Worldline }) => Promise<void>;
  composer: () => ReturnType<Page['getByRole']>;
  send: (text: string) => Promise<void>;
  /** Sends a line at once, also into a reply that is still running. */
  cutIn: (text: string) => Promise<void>;
  /** The transcript line (user or assistant) that shows the text. */
  line: (text: string | RegExp) => ReturnType<Page['getByRole']>;
  /** A conversation's row in the sidebar, by its title. */
  conversation: (title: string) => ReturnType<Page['getByRole']>;
  /** The button that opens a conversation from the sidebar ("No.01 OKABE 10/17 <title>"). */
  session: (title: string) => ReturnType<Page['getByRole']>;
  openSystemPage: (name: RegExp | string) => Promise<void>;
};

export const test = base.extend<{ console: Console; app: App }>({
  console: [async ({ page }, use, testInfo) => {
    const allowed: RegExp[] = [...BENIGN_CONSOLE];
    const lines: string[] = [];
    const unexpected: string[] = [];
    const check = (line: string) => {
      lines.push(line);
      if (!allowed.some((pattern) => pattern.test(line))) unexpected.push(line);
    };
    page.on('pageerror', (error) => { lines.push(`pageerror: ${error.message}`); unexpected.push(`pageerror: ${error.message}`); });
    page.on('console', (message) => {
      if (message.type() === 'error' || message.type() === 'warning') check(`console.${message.type()}: ${message.text()}`);
    });
    await use({ allow: (...patterns) => allowed.push(...patterns), lines });
    if (lines.length) await testInfo.attach('console', { body: lines.join('\n'), contentType: 'text/plain' });
    expect(unexpected, 'unexpected console errors, warnings or page errors').toEqual([]);
  }, { auto: true }],

  app: async ({ page }, use, testInfo) => {
    const composer = () => page.getByRole('textbox', { name: '输入消息' });
    // StrictMode asks twice and only the second answer is used, so the sheet knows once every ask has come back.
    const authState = { asked: 0, answered: 0 };
    const isAuthState = (url: string) => new URL(url).pathname === '/api/auth/state';
    page.on('request', (request) => { if (isAuthState(request.url())) authState.asked += 1; });
    page.on('requestfinished', (request) => { if (isAuthState(request.url())) authState.answered += 1; });
    page.on('requestfailed', (request) => { if (isAuthState(request.url())) authState.answered += 1; });
    const passcodeKnown: App['passcodeKnown'] = async () => {
      await expect.poll(() => authState.asked > 0 && authState.answered === authState.asked, { message: 'the login sheet asked whether a passcode is set' }).toBe(true);
      // The answer reaches the page's own fetch a beat after the network layer reports it.
      await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    };
    const open: App['open'] = async (scenario, { worldline = 'steins_gate' } = {}) => {
      recordScenario(testInfo, scenario);
      await page.addInitScript((wl) => {
        // Only on the first visit: a reload keeps what the app saved since.
        if (sessionStorage.getItem('journey_seeded')) return;
        sessionStorage.setItem('journey_seeded', '1');
        localStorage.setItem('amadeus_pc_worldline', wl);
        localStorage.setItem('amadeus_pc_history_collapsed', 'false');
      }, worldline);
      await page.goto(`/?scenario=${encodeURIComponent(scenario)}`);
    };
    const submitLogin: App['submitLogin'] = async (passcode) => {
      // The login sheet types USER ID itself; submitting before it finishes reads as a wrong USER ID.
      await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
      await passcodeKnown();
      const password = page.getByRole('textbox', { name: 'PASSWORD' });
      await password.fill(passcode ?? '');
      await password.press('Enter');
    };
    const enter: App['enter'] = async (scenario, options) => {
      await open(scenario, options);
      await submitLogin();
      await expect(composer()).toBeEnabled();
    };
    const send: App['send'] = async (text) => {
      // A reply whose text is all in can still be running. This line waits for the end of it; `cutIn` does not.
      await expect(page.getByRole('button', { name: '停止回复（Esc）' })).toHaveCount(0);
      await cutIn(text);
    };
    const cutIn: App['cutIn'] = async (text) => {
      await composer().fill(text);
      await expect(page.getByRole('button', { name: '发送', exact: true })).toBeEnabled();
      await composer().press('Enter');
    };
    const sidebar = page.getByRole('navigation', { name: '会话' });
    // "No.01 OKABE 10/17 [已置顶 ]<title>[ NEW][ 回复中 | 排队 | 回复中 · 排队 | 说话中]"
    const sessionName = (title: string) => new RegExp(`^No\\.\\d+ \\S+ \\S+ (已置顶 )?${escape(title)}( NEW)?( (回复中|排队|回复中 · 排队|说话中))?$`);
    const session: App['session'] = (title) => sidebar.getByRole('button', { name: sessionName(title) });
    // A `has` locator is resolved inside each row, so it must not start from the sidebar again.
    const conversation: App['conversation'] = (title) => sidebar.getByRole('article')
      .filter({ has: page.getByRole('button', { name: sessionName(title) }) });
    // Transcript lines are articles too; the sidebar's rows are not part of the transcript.
    const line: App['line'] = (text) => page.getByRole('article').filter({ hasText: text })
      .filter({ hasNot: page.getByRole('button', { name: /^会话操作/ }) });
    const openSystemPage: App['openSystemPage'] = async (name) => {
      await page.getByRole('button', { name: /^系统设置/ }).click();
      await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name }).click();
    };
    await use({ open, passcodeKnown, submitLogin, enter, composer, send, cutIn, line, conversation, session, openSystemPage });
  },
});
