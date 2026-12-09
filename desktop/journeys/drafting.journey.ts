import { writeFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

/*
 * [511] The v0.2 prototype in the `drafting` scenario: the composer's console (C2) and the drafting sheets (S3).
 * Casual lines leave the log bare; code, a table or sources come back as a folded sheet under her line, which lays
 * onto the desk and goes back again. Sheets, attachments and look-ups travel on the dev-mock's side channel.
 */

const PNG_1PX = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=',
  'base64',
);

async function attach(page: Page, item: RegExp, file: string | { name: string; mimeType: string; buffer: Buffer }) {
  await page.getByRole('button', { name: '添加附件' }).click();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('menuitem', { name: item }).click();
  await (await chooser).setFiles(file);
}

test.describe('drafting', () => {
  test('a casual line leaves the log bare; asking for code brings a sheet that lays on the desk and goes back', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    // The sample conversation already carries two sheets, listed by number beside its title.
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await expect(page.getByRole('button', { name: '图纸 2 张' })).toBeVisible();

    await app.send('今天有点累。');
    await expect(page.getByText('那么，今天想确认什么？')).toBeVisible();
    await expect(page.getByRole('region', { name: /^图纸 03：/ })).toHaveCount(0);

    await app.send('帮我写个脚本，找出读数跳变的时刻。');
    const slip = page.getByRole('region', { name: /^图纸 03：/ });
    await expect(slip).toBeVisible();
    await expect(page.getByRole('button', { name: '图纸 3 张' })).toBeVisible();

    const lay = slip.getByRole('button', { name: '图纸 03 铺到右侧' });
    await lay.click();
    const desk = page.getByRole('complementary', { name: /^图纸 03：/ });
    await expect(desk).toBeVisible();
    await expect(lay).toHaveAttribute('aria-pressed', 'true');
    // The desk keeps her there: her state, and the way back.
    await expect(desk.getByRole('status')).toBeVisible();
    await expect(desk.getByRole('heading', { name: /^图纸 03：/ })).toBeFocused();
    // Code reads across by default; 换行 folds long lines on request.
    const wrap = desk.getByRole('button', { name: '自动换行' });
    await expect(wrap).toHaveAttribute('aria-pressed', 'false');
    await wrap.click();
    await expect(wrap).toHaveAttribute('aria-pressed', 'true');
    await desk.getByRole('navigation', { name: '这段对话的图纸' }).getByRole('button', { name: /^图纸 01：/ }).click();
    await expect(page.getByRole('complementary', { name: /^图纸 01：/ })).toBeVisible();

    await page.getByRole('button', { name: '回舞台' }).click();
    await expect(page.getByRole('complementary', { name: /^图纸/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '图纸 01 铺到右侧' })).toBeFocused();
  });

  test('Esc puts the sheet back, F6 steps between log, desk and composer, and the index jumps to a slip', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await page.getByRole('button', { name: '图纸 02 铺到右侧' }).click();
    const desk = page.getByRole('complementary', { name: /^图纸 02：/ });
    await expect(desk).toBeVisible();

    await expect(desk.getByRole('heading', { name: /^图纸 02：/ })).toBeFocused();
    await page.keyboard.press('F6');
    await expect(app.composer()).toBeFocused();
    await page.keyboard.press('Shift+F6');
    // Back on the desk: Esc there puts the sheet back and returns to its slip.
    await page.keyboard.press('Escape');
    await expect(desk).toHaveCount(0);
    await expect(page.getByRole('button', { name: '图纸 02 铺到右侧' })).toBeFocused();

    // Esc while writing puts it back too, and leaves the focus in the composer.
    await page.getByRole('button', { name: '图纸 02 铺到右侧' }).click();
    await expect(desk).toBeVisible();
    await app.composer().click();
    await page.keyboard.press('Escape');
    await expect(desk).toHaveCount(0);
    await expect(app.composer()).toBeFocused();

    await page.getByRole('button', { name: '图纸 2 张' }).click();
    await page.getByRole('menuitem', { name: /^跳到图纸 01：/ }).click();
    await expect(page.getByRole('heading', { name: /^图纸 01：/ })).toBeFocused();
    await page.getByRole('button', { name: '展开图纸 01' }).click();
    await expect(page.getByRole('button', { name: '收起图纸 01' })).toHaveAttribute('aria-expanded', 'true');
  });

  test('β: with a search service set up she looks things up herself and footnotes her sources', async ({ page, app }) => {
    await app.enter('drafting', { worldline: 'beta' });
    await app.session('β 图纸样张').click();
    // U 12-09: no web switch on the composer.
    await expect(page.getByRole('switch', { name: '联网' })).toHaveCount(0);

    await app.send('查一下最近关于时间晶体的报道。');
    await expect(page.getByText('正在搜索网页')).toBeVisible();
    // The seeded first turn carries one already; the new reply's is the last.
    const note = page.getByRole('button', { name: /^查了 \d+ 个来源/ }).last();
    await expect(note).toBeVisible();
    await expect(note).toHaveAttribute('aria-expanded', 'false');
    await note.click();
    const sources = page.getByRole('list', { name: /^查到的来源：/ }).last();
    await expect(sources.getByRole('link').first()).toBeVisible();
    // A look-up is hers, not a sheet for the desk, and not something your line claims.
    await expect(page.getByRole('region', { name: /检索：/ })).toHaveCount(0);
    await expect(app.line(/查一下最近关于时间晶体的报道/).getByRole('list', { name: '随这句发出' })).toHaveCount(0);
  });

  test('an image the model cannot see holds the line, with the switch to a model that can, one step away', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await app.composer().fill('看看这块板子');
    await attach(page, /^文件/, { name: 'bench.png', mimeType: 'image/png', buffer: PNG_1PX });
    const tray = page.getByRole('list', { name: '附件' });
    await expect(tray.getByRole('button', { name: '移除 bench.png' })).toBeVisible();
    await expect(page.getByText('「Mock Chat」看不到图片，这条发不出去。')).toBeVisible();
    await expect(page.getByRole('button', { name: '发送' })).toBeDisabled();

    await page.getByRole('button', { name: '换成 Mock Vision' }).click();
    await expect(page.getByRole('button', { name: '模型', exact: true })).toContainText('Mock Vision');
    await expect(page.getByRole('button', { name: '发送' })).toBeEnabled();
    await page.getByRole('button', { name: '发送' }).click();
    await expect(app.line('看看这块板子').getByRole('list', { name: '随这句发出' })).toContainText('bench.png');
    await expect(tray).toHaveCount(0);
    await expect(page.getByText('图我看过了。')).toBeVisible();
  });

  test('a file goes in the tray once, comes out again, and a table comes back for it', async ({ page, app }, testInfo) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    // A real file on disk, so picking it twice offers the very same file.
    const csv = testInfo.outputPath('readings.csv');
    writeFileSync(csv, 'time,value\n23:30,1.02\n');
    await attach(page, /^文件/, csv);
    await attach(page, /^文件/, csv);
    await expect(page.getByRole('list', { name: '附件' }).getByRole('listitem')).toHaveCount(1);
    await page.getByRole('button', { name: '移除 readings.csv' }).click();
    await expect(page.getByRole('list', { name: '附件' })).toHaveCount(0);

    await attach(page, /^文件/, csv);
    await page.getByRole('button', { name: '发送' }).click();
    const sheet = page.getByRole('region', { name: /^图纸 03：/ });
    await expect(sheet.getByRole('table')).toBeVisible();
    await expect(app.line('「readings.csv」').getByRole('list', { name: '随这句发出' })).toContainText('readings.csv');
  });

  test('narrowed below 1240, the desk gives the stage back and a sheet opens in place instead', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await page.getByRole('button', { name: '图纸 01 铺到右侧' }).click();
    await expect(page.getByRole('complementary', { name: /^图纸 01：/ })).toBeVisible();

    await page.setViewportSize({ width: 1180, height: 820 });
    await expect(page.getByRole('complementary', { name: /^图纸/ })).toHaveCount(0);
    const slip = page.getByRole('region', { name: /^图纸 01：/ });
    await expect(slip.getByRole('button', { name: /铺到右侧/ })).toHaveCount(0);
    await slip.getByRole('button', { name: '展开图纸 01' }).click();
    await expect(slip.getByRole('button', { name: '收起图纸 01' })).toHaveAttribute('aria-expanded', 'true');
  });
});
