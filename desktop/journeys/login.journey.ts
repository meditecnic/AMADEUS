import { expect, test } from './support/fixtures';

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

  test.describe('with full motion', () => {
    test.use({ reducedMotion: 'no-preference' });
    test('the login button plays the entrance and hands focus to the composer; logging out returns to the sheet', async ({ page, app }) => {
      await app.open('login-success');
      await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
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
});
