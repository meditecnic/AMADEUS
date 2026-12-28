import type { Locator, Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

/**
 * Submits a wrong passcode and records where the PASSWORD field sits on every frame, from just before the refusal until
 * it has stood still for half a second after the alert came up, so the journeys can say how it moved (and that it did
 * not jump).
 */
async function refuseAndTrack(page: Page, app: { submitLogin: (p?: string) => Promise<void> }, field: Locator) {
  await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
  const el = await field.elementHandle();
  await page.evaluate((input) => {
    type Track = { at: { x: number; y: number }[]; done: boolean };
    const w = window as unknown as { __track: Track };
    const track: Track = { at: [], done: false };
    w.__track = track;
    const t0 = performance.now();
    let still = 0;
    const step = () => {
      const r = (input as HTMLElement).getBoundingClientRect();
      const prev = track.at[track.at.length - 1];
      track.at.push({ x: r.x, y: r.y });
      const refused = !!document.querySelector('[role="alert"]');
      still = refused && prev && prev.x === r.x && prev.y === r.y ? still + 1 : 0;
      if (still >= 30 || performance.now() - t0 > 6000) track.done = true;
      else requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }, el);
  await app.submitLogin('不是这个');
  await expect(page.getByRole('alert')).toHaveText('口令错误');
  await page.waitForFunction(() => (window as unknown as { __track: { done: boolean } }).__track.done);
  return page.evaluate(() => (window as unknown as { __track: { at: { x: number; y: number }[] } }).__track.at);
}

test.describe('login', () => {
  test('SG: the saved worldline opens on the SG workstation with its own sessions', async ({ page, app }) => {
    await app.enter('streaming', { worldline: 'steins_gate' });
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
    await expect(page.getByRole('status').filter({ hasText: 'ONLINE' })).toBeVisible();
    await expect(app.session('实验记录')).toBeVisible();
    await expect(app.session('观测笔记')).toHaveCount(0);
  });

  test('β: the saved worldline opens on the β workstation with its own sessions', async ({ page, app }) => {
    await app.enter('streaming', { worldline: 'beta' });
    await expect(page.getByRole('button', { name: /^世界线 β/ })).toBeVisible();
    await expect(app.session('观测笔记')).toBeVisible();
    await expect(app.session('实验记录')).toHaveCount(0);
  });

  for (const [worldline, layout] of [['steins_gate', 'an open drawing'], ['beta', 'an open sheet on the wall']] as const) {
    test(`${worldline}: the login sheet is ${layout}, the wordmark and the form at its centre`, async ({ page, app }) => {
      await app.open('login-passcode', { worldline });
      await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
      const width = page.viewportSize()!.width;
      const word = (await page.getByRole('heading', { name: 'AMADEUS' }).boundingBox())!;
      const field = (await page.getByRole('textbox', { name: 'PASSWORD' }).boundingBox())!;
      const middle = (b: { x: number; width: number }) => b.x + b.width / 2;
      expect(Math.abs(middle(word) - width / 2)).toBeLessThan(width * 0.02);
      expect(Math.abs(middle(field) - width / 2)).toBeLessThan(width * 0.02);
      // The six lines stay in the lower right on both sheets.
      const verse = (await page.getByText('There is no end though there is a start in space.\u2014Infinity.', { exact: true }).boundingBox())!;
      expect(verse.x).toBeGreaterThan(width * 0.5);
    });
  }

  test.describe('with full motion', () => {
    test.use({ reducedMotion: 'no-preference' });

    for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}: a refused passcode shakes the field sideways where it stands; it never moves up or down`, async ({ page, app, console }) => {
      console.allow(/status of 401/);
      await app.open('login-passcode', { worldline });
      const field = page.getByRole('textbox', { name: 'PASSWORD' });
      const before = (await field.boundingBox())!;
      const track = await refuseAndTrack(page, app, field);
      // (how far it swings sideways depends on how many frames the browser had to spare; only the vertical is pinned)
      expect(Math.max(...track.map((p) => Math.abs(p.y - before.y)))).toBeLessThan(0.5);
      expect(Math.max(...track.map((p) => Math.abs(p.x - before.x)))).toBeLessThan(12);
      // and it settles back exactly where it was, the message and its hint hanging below
      const after = (await field.boundingBox())!;
      expect(Math.abs(after.x - before.x)).toBeLessThan(0.5);
      expect(Math.abs(after.y - before.y)).toBeLessThan(0.5);
    });
    test('the login button plays the entrance and hands focus to the composer; logging out returns to the sheet', async ({ page, app }) => {
      await app.open('login-success');
      await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
      await app.passcodeKnown();
      await page.getByRole('button', { name: '连接并进入' }).click();
      await expect(app.composer()).toBeFocused();
      await expect(app.composer()).toBeEnabled();
      await page.getByRole('button', { name: '断开连接' }).click();
      const confirm = page.getByRole('alertdialog');
      if (await confirm.count()) await confirm.getByRole('button', { name: /断开/ }).click();
      await expect(page.getByRole('button', { name: '连接并进入' })).toBeVisible();
      await expect(app.composer()).toHaveCount(0);
    });
  });

  test('login-failure: the backend refuses even the right passcode, and the sheet stays', async ({ page, app, console }) => {
    console.allow(/status of 401/);
    await app.open('login-failure');
    await app.submitLogin('Gott würfelt nicht');
    await expect(page.getByRole('alert')).toBeVisible();
    await expect(page.getByText(/删除数据目录里的 auth\\passcode\.json/)).toBeVisible();
    await expect(app.composer()).toHaveCount(0);
  });

  test('login-passcode: a wrong passcode is refused with focus back on PASSWORD; the right one enters', async ({ page, app, console }) => {
    console.allow(/status of 401/);
    await app.open('login-passcode');
    await app.submitLogin('不是这个');
    await expect(page.getByRole('alert')).toHaveText('口令错误');
    await expect(page.getByRole('textbox', { name: 'PASSWORD' })).toBeFocused();
    await app.submitLogin('Gott würfelt nicht');
    await expect(app.composer()).toBeFocused();
  });

  for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}, reduced motion: a refused passcode only changes colour; the field does not move at all`, async ({ page, app, console }) => {
    console.allow(/status of 401/);
    await app.open('login-passcode', { worldline });
    const field = page.getByRole('textbox', { name: 'PASSWORD' });
    const before = (await field.boundingBox())!;
    const track = await refuseAndTrack(page, app, field);
    expect(Math.max(...track.map((p) => Math.abs(p.y - before.y) + Math.abs(p.x - before.x)))).toBeLessThan(0.5);
  });

  test('login-passcode-unreadable: the sheet says the passcode file was skipped and lets you in', async ({ page, app }) => {
    await app.open('login-passcode-unreadable');
    await expect(page.getByText('口令文件读取异常，本次跳过验证')).toBeVisible();
    await app.submitLogin();
    await expect(app.composer()).toBeFocused();
  });

  test('data-corrupt: a failed database check stops at the fault page, offering backups instead of the login', async ({ page, app, console }) => {
    console.allow(/status of 503/);
    await app.open('data-corrupt');
    const fault = page.getByRole('article', { name: '数据异常' });
    await expect(fault.getByRole('heading', { name: '数据异常' })).toBeVisible();
    await expect(fault.getByRole('list', { name: '能用来恢复的备份' }).getByRole('listitem')).toHaveCount(4);
    await expect(page.getByRole('button', { name: '连接并进入' })).toHaveCount(0);
  });

  test('data-restore-failed: after login a notice says the restore was rolled back and links to the backups', async ({ page, app }) => {
    await app.enter('data-restore-failed');
    const notice = page.getByRole('status').filter({ hasText: '上次的恢复没有做完' });
    await expect(notice).toBeVisible();
    await notice.getByRole('button', { name: '查看备份' }).click();
    await expect(page.getByRole('heading', { name: '数据', level: 2 })).toBeVisible();
    await expect(page.getByRole('list', { name: '备份' })).toBeVisible();
  });

  for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}, data-restore-failed: the notice and the choice of who is speaking stand clear of each other`, async ({ page, app }) => {
    await app.enter('data-restore-failed', { worldline });
    const notice = page.getByRole('status').filter({ hasText: '上次的恢复没有做完' });
    const dismiss = (await notice.getByRole('button', { name: '知道了' }).boundingBox())!;
    const speaker = (await page.getByRole('radiogroup', { name: '以谁的身份说话' }).boundingBox())!;
    expect(dismiss.x + dismiss.width <= speaker.x || dismiss.y + dismiss.height <= speaker.y).toBe(true);
  });

  test('password visibility toggle is skipped when empty, reachable by Tab when non-empty, and toggled via Space, Enter, and Alt+F8', async ({ page, app }) => {
    await app.open('login-passcode');
    const user = page.getByRole('textbox', { name: 'USER ID' });
    const pwd = page.getByRole('textbox', { name: 'PASSWORD' });
    const submit = page.getByRole('button', { name: '连接并进入' });
    await expect(user).toHaveValue('Salieri');
    await expect(pwd).toBeFocused();

    // Empty password: Tab skips the hidden/disabled toggle and goes straight to submit.
    await page.keyboard.press('Tab');
    await expect(submit).toBeFocused();

    // Non-empty password: Tab order is USER ID -> PASSWORD -> toggle -> submit.
    await pwd.fill('secret');
    await user.focus();
    await page.keyboard.press('Tab');
    await expect(pwd).toBeFocused();
    await page.keyboard.press('Tab');
    const toggle = page.getByRole('button', { name: '显示口令' });
    await expect(toggle).toBeFocused();
    await expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await expect(pwd).toHaveAttribute('type', 'password');

    // Space reveals password and keeps focus on the toggle button.
    await page.keyboard.press('Space');
    const hideToggle = page.getByRole('button', { name: '隐藏口令' });
    await expect(hideToggle).toBeFocused();
    await expect(hideToggle).toHaveAttribute('aria-pressed', 'true');
    await expect(pwd).toHaveAttribute('type', 'text');

    // Enter hides password again and keeps focus on the toggle button.
    await page.keyboard.press('Enter');
    await expect(toggle).toBeFocused();
    await expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await expect(pwd).toHaveAttribute('type', 'password');

    // Next Tab moves to the submit button.
    await page.keyboard.press('Tab');
    await expect(submit).toBeFocused();

    // Alt+F8 shortcut on PASSWORD continues to work.
    await pwd.focus();
    await page.keyboard.press('Alt+F8');
    await expect(pwd).toHaveAttribute('type', 'text');
    await page.keyboard.press('Alt+F8');
    await expect(pwd).toHaveAttribute('type', 'password');
  });
});

// These two sheets open before the workstation has ever loaded, so they cannot borrow styles from it.
async function standsInTheMiddle(page: Page, button: Locator) {
  await expect(button).toBeInViewport({ ratio: 1 });
  const box = await button.boundingBox();
  expect(box!.x, 'without its styles the sheet falls into the corner, under the backdrop').toBeGreaterThan(page.viewportSize()!.width / 4);
}

test('data that failed its check opens on a readable recovery sheet', async ({ app, page, console }) => {
  console.allow(/status of 503/);
  await app.open('data-corrupt');
  await expect(page.getByText('数据异常')).toBeInViewport();
  await standsInTheMiddle(page, page.getByRole('button', { name: '生成反馈包' }));
});

test('a local service that cannot be reached opens on a readable fault sheet', async ({ app, page, console }) => {
  console.allow(/status of 500/);
  await page.route('**/__amadeus/bootstrap*', (route) => route.fulfill({ status: 500 }));
  await app.open('login-success');
  await expect(page.getByText('无法连接本地服务').first()).toBeInViewport();
  await standsInTheMiddle(page, page.getByRole('button', { name: '重试' }));
});
