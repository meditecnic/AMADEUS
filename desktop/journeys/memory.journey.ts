import type { Page } from '@playwright/test';
import { slot } from '../src/memory-space/slots';
import { expect, test } from './support/fixtures';

const space = (page: Page) => page.getByRole('region', { name: 'Memory Space' });
const leaf = (page: Page) => space(page).getByRole('main');
/** The line being read. */
const here = (page: Page) => leaf(page).locator('[aria-current="true"]');
const day = (page: Page) => page.getByTestId('memory-date');
const search = (page: Page) => space(page).getByRole('searchbox', { name: '搜索记忆内容' });
const found = (page: Page) => space(page).getByRole('listbox', { name: slot('results') });

/** The two months of made-up talks are your own, not OKABE's. */
const asSelf = (page: Page) => page.addInitScript(() => localStorage.setItem('amadeus_pc_identity_mode', 'self'));

async function openMemory(page: Page) {
  await page.getByRole('button', { name: 'MEMORY' }).click();
  await expect(space(page)).toBeVisible();
}

/** The band's key leaves from wherever the page is. */
async function leaveMemory(page: Page) {
  await space(page).getByRole('button', { name: '记忆', exact: true }).click();
  await expect(space(page)).toHaveCount(0);
}

async function openArchive(page: Page) {
  await space(page).getByRole('button', { name: '档案', exact: true }).click();
  return page.getByRole('region', { name: '记忆档案' });
}

test.describe('memory space', () => {
  test('memory-past: from a half-written line to one said weeks ago, and back to the draft as it was', async ({ page, app }) => {
    await asSelf(page);
    await app.enter('memory-past');
    await app.session('两张相纸').click();
    await expect(app.line('只洗一张就选甲。')).toBeVisible();
    const composer = app.composer();
    await composer.fill('今天又翻出那张照片\n第二行草稿');
    await page.getByRole('button', { name: '添加附件' }).click();
    const chooser = page.waitForEvent('filechooser');
    await page.getByRole('menuitem', { name: /^文件/ }).click();
    await (await chooser).setFiles({ name: '相纸.txt', mimeType: 'text/plain', buffer: Buffer.from('甲') });
    const tray = page.getByRole('list', { name: '附件', exact: true });
    await expect(tray).toContainText('相纸.txt');
    await composer.focus();
    await composer.evaluate((el: HTMLTextAreaElement) => el.setSelectionRange(2, 6));

    await openMemory(page);
    await expect(here(page)).toContainText('别大意。');
    await search(page).fill('左下角');
    await expect(found(page).getByRole('option').first()).toContainText('左下角');
    await page.keyboard.press('Enter');
    await expect(here(page)).toContainText('我会把左下角裁掉。');
    await expect(here(page)).toContainText('一枚だけなら甲。乙なら、左下は切るわね。');
    await expect(space(page).getByText('两张相纸', { exact: true })).toBeVisible();

    await leaveMemory(page);
    await expect(composer).toBeFocused();
    await expect(composer).toHaveValue('今天又翻出那张照片\n第二行草稿');
    expect(await composer.evaluate((el: HTMLTextAreaElement) => [el.selectionStart, el.selectionEnd])).toEqual([2, 6]);
    await expect(tray).toContainText('相纸.txt');
    await expect(app.line('只洗一张就选甲。')).toBeInViewport();
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
  });

  test('memory-past: opening the conversation a line is in goes to that line; the draft stays where it was written', async ({ page, app }) => {
    await asSelf(page);
    await app.enter('memory-past');
    await app.composer().fill('空白页上写到一半');
    await openMemory(page);
    await search(page).fill('左下角');
    await expect(found(page).getByRole('option').first()).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(here(page)).toContainText('我会把左下角裁掉。');
    await space(page).getByRole('button', { name: slot('goThere') }).click();
    await expect(space(page)).toHaveCount(0);
    await expect(app.line('我会把左下角裁掉。')).toBeInViewport();
    await expect(app.composer()).toHaveValue('');
    await page.getByRole('button', { name: /新建会话/ }).first().click();
    await expect(app.composer()).toHaveValue('空白页上写到一半');
  });

  test('memory-past: β keeps its own past; reading it from SG changes neither the worldline nor the conversation', async ({ page, app }) => {
    await asSelf(page);
    await app.enter('memory-past');
    await app.session('两张相纸').click();
    await expect(app.line('只洗一张就选甲。')).toBeVisible();
    await openMemory(page);
    await space(page).getByRole('button', { name: /^浏览范围/ }).click();
    await space(page).getByRole('option', { name: 'SELF β' }).click();
    await expect(space(page).getByRole('button', { name: '浏览范围 SELF · β' })).toBeVisible();
    await search(page).fill('左下角');
    await expect(found(page).getByRole('option').first()).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(space(page).getByText('两张相纸', { exact: true })).toBeVisible();
    await expect(space(page).getByRole('button', { name: slot('goThere') })).toHaveCount(0);
    await leaveMemory(page);
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
    await expect(app.line('只洗一张就选甲。')).toBeVisible();
    await openMemory(page);
    await expect(space(page).getByRole('button', { name: '浏览范围 SELF · SG' })).toBeVisible();
  });

  test('memory-past: the days turn one at a time, Back returns, and words of a title find their conversation', async ({ page, app }) => {
    await asSelf(page);
    await app.enter('memory-past');
    await openMemory(page);
    await expect(day(page)).toContainText('12/23');
    await page.getByTestId('memory-older').click();
    await expect(day(page)).toContainText('12/22');
    await expect(space(page).getByText('新邻居在练小提琴', { exact: true }).first()).toBeVisible();
    await page.getByTestId('memory-newer').click();
    await expect(day(page)).toContainText('12/23');
    await search(page).fill('小提琴');
    await expect(found(page).getByRole('option').first()).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(space(page).getByText('新邻居在练小提琴', { exact: true }).first()).toBeVisible();
    await search(page).fill('没有人说过的话');
    await expect(space(page).getByText('没有符合条件的记忆')).toBeVisible();
  });

  test('memory-mid: a talk whose lines have no time is on the day it was begun, with no hour made up for them', async ({ page, app }) => {
    await app.enter('memory-mid');
    await openMemory(page);
    await expect(here(page)).toContainText('记录很顺利。');
    await expect(day(page)).toContainText('10/17');
    await expect(leaf(page).getByText(/^\d{2}:\d{2}$/)).toHaveCount(0);
  });

  test('memory: the archive with its search, and back to the conversation', async ({ page, app }) => {
    await app.enter('memory');
    await openMemory(page);
    const archive = await openArchive(page);
    await expect(archive.getByRole('tab', { name: '认知（21）' })).toHaveAttribute('aria-selected', 'true');
    await expect(archive.getByText('共 21 条')).toBeVisible();
    const box = archive.getByRole('textbox', { name: '搜索档案' });
    await box.fill('小黑');
    const results = archive.getByRole('tabpanel').getByRole('listitem');
    await expect(results.first()).toContainText('小黑');
    await expect(archive.getByText('共 21 条')).toHaveCount(0);
    for (const item of await results.all()) await expect(item).toContainText('小黑');
    await box.fill('');
    await expect(archive.getByText('共 21 条')).toBeVisible();
    await leaveMemory(page);
    await expect(app.composer()).toBeVisible();
  });

  for (const [scenario, facts, fragments] of [['memory-new', 3, 0], ['memory-large', 270, 30], ['memory-huge', 1750, 250]] as const) {
    test(`${scenario}: the archive counts all ${facts + fragments} records`, async ({ page, app }) => {
      await app.enter(scenario);
      await openMemory(page);
      const archive = await openArchive(page);
      await expect(archive.getByRole('tab', { name: `认知（${facts}）` })).toBeVisible();
      await expect(archive.getByRole('tab', { name: `片段（${fragments}）` })).toBeVisible();
    });
  }

  test('memory: a reply\'s memory mark opens on what the line recorded, and leaving returns to the mark', async ({ page, app, console }) => {
    // The mock's records name talks it does not hold: the record stands alone then.
    console.allow(/status of 404/);
    await app.enter('memory');
    await app.send('记住小黑喜欢吃鱼');
    const recorded = page.getByRole('button', { name: '这句话记下了 2 条记忆，在图谱中看' });
    await expect(recorded).toBeVisible();
    await expect(page.getByRole('button', { name: '这一轮参照了 4 条记忆，展开列表' })).toBeVisible();
    await recorded.click();
    await expect(space(page)).toBeVisible();
    await expect(leaf(page).getByText('你分享的题目定为测量误差。')).toBeVisible();
    await expect(leaf(page).getByRole('button', { name: /^在档案中打开/ })).toBeVisible();
    await leaveMemory(page);
    await expect(recorded).toBeFocused();
  });

  test('at the smallest window the app allows, the days, the page and the figure keep to their own places', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await asSelf(page);
    await app.enter('memory-past');
    await openMemory(page);
    await expect(here(page)).toBeInViewport({ ratio: 1 });
    const line = (await here(page).boundingBox())!;
    const days = (await space(page).getByRole('slider').boundingBox())!;
    const figure = (await page.getByTestId('memory-plate').getByRole('img').or(page.getByTestId('memory-plate').locator('canvas')).first().boundingBox())!;
    expect(days.x + days.width).toBeLessThanOrEqual(line.x);
    expect(line.x + line.width).toBeLessThanOrEqual(figure.x + figure.width);
  });

  test('memory-loading: a chart held back does not hold back what was said', async ({ page, app }) => {
    await app.enter('memory-loading');
    await openMemory(page);
    // The chart is held for ten minutes on purpose.
    await expect(leaf(page).getByText('记录很顺利。')).toBeVisible();
  });

  test('memory-unavailable: when the figure\'s records cannot be read, what was said still reads, and nothing claims an empty memory', async ({ page, app, console }) => {
    console.allow(/status of 503/);
    await app.enter('memory-unavailable');
    await openMemory(page);
    await expect(leaf(page).getByText('记录很顺利。')).toBeVisible();
    await expect(page.getByTestId('memory-empty')).toHaveCount(0);
    await leaveMemory(page);
  });

  test('memory-error: a failed read of the records is said, not taken for an empty memory', async ({ page, app, console }) => {
    console.allow(/status of 500/);
    await app.enter('memory-error');
    await openMemory(page);
    await expect(leaf(page).getByText('记录很顺利。')).toBeVisible();
    await expect(page.getByTestId('memory-empty')).toHaveCount(0);
  });

  test('a line of hers can be kept: it is listed under 声音, plays, outlives its conversation, and is deleted only there or at the ribbon', async ({ page, app }) => {
    await page.addInitScript(() => localStorage.setItem('amadeus_pc_enable_tts', 'true'));
    await app.enter('rollback');
    await app.session('回滚忙态验证').click();
    const ribbon = (text: string) => app.line(text).getByRole('button', { name: '存下这句语音' });
    const kept = page.getByRole('list', { name: '存下的语音' }).getByRole('listitem');
    const openVoices = async () => {
      await openMemory(page);
      await page.getByRole('button', { name: '声音', exact: true }).click();
    };

    await openVoices();
    await expect(page.getByText('还没有存下的语音。')).toBeVisible();
    await leaveMemory(page);

    // Pressed again, the ribbon comes off; pressed once more it is back on, the same recording.
    const line = ribbon('最初的前提原样保留。');
    await line.click();
    await expect(line).toHaveAttribute('aria-pressed', 'true');
    await line.click();
    await expect(line).toHaveAttribute('aria-pressed', 'false');
    await line.click();
    await expect(line).toHaveAttribute('aria-pressed', 'true');

    await page.getByRole('button', { name: '会话操作 回滚忙态验证' }).click();
    await page.getByRole('menuitem', { name: '删除 回滚忙态验证' }).click();
    await page.getByRole('alertdialog', { name: '删除这段对话？' }).getByRole('button', { name: '删除会话' }).click();
    await expect(page.getByRole('button', { name: /回滚忙态验证/ })).toHaveCount(0);

    await openVoices();
    await expect(kept).toHaveCount(1);
    await expect(kept).toContainText('最初的前提原样保留。');
    await expect(kept).toContainText('回滚忙态验证');
    await kept.getByRole('button', { name: /^听「/ }).click();
    await expect(kept.getByRole('button', { name: '停止' })).toBeVisible();
    await kept.getByRole('button', { name: '停止' }).click();
    await expect(kept.getByRole('button', { name: /^听「/ })).toBeVisible();

    await kept.hover();
    await kept.getByRole('button', { name: '删掉这句语音' }).click();
    await kept.getByRole('button', { name: '留着' }).click();
    await kept.getByRole('button', { name: '删掉这句语音' }).click();
    await kept.getByRole('button', { name: '删掉', exact: true }).click();
    await expect(page.getByText('还没有存下的语音。')).toBeVisible();
  });
});
