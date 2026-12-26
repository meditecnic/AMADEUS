import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

const space = (page: Page) => page.getByRole('region', { name: '记忆', exact: true });
const leaf = (page: Page) => space(page).getByRole('article');

/** Esc steps back one layer at a time; the band's key leaves from wherever the page is. */
async function leaveMemory(page: Page) {
  await space(page).getByRole('button', { name: '回到对话' }).click();
  await expect(space(page)).toHaveCount(0);
}

async function openMemory(page: Page) {
  await page.getByRole('button', { name: 'MEMORY' }).click();
  await expect(space(page)).toBeVisible();
}

async function find(page: Page, words: string) {
  const box = space(page).getByRole('searchbox', { name: '找一句话' });
  await box.fill(words);
  return space(page).getByRole('region', { name: '找到的句子' });
}

async function openArchive(page: Page) {
  await space(page).getByRole('tab', { name: '档案' }).click();
  return page.getByRole('region', { name: '记忆档案' });
}

test.describe('memory', () => {
  test('memory-past: from a conversation to a line said weeks ago, where it was said, and back to the draft as it was', async ({ page, app }) => {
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
    await expect(space(page).getByRole('button', { name: /^浏览范围：自己 · SG/ })).toBeVisible();
    // It opens on the newest thing said in this scope, her words and yours, not on a figure to decode first.
    await expect(leaf(page)).toHaveAccessibleName(/「感冒了，嗓子疼」$/);
    await expect(leaf(page).getByRole('listitem').first()).toBeVisible();

    await page.keyboard.press('/');
    await expect(space(page).getByRole('searchbox', { name: '找一句话' })).toBeFocused();
    await page.keyboard.type('左下角');
    const results = space(page).getByRole('region', { name: '找到的句子' });
    await expect(results).toContainText('1 句');
    await expect(results.getByRole('button')).toContainText('「两张相纸」');
    await page.keyboard.press('Enter');
    await expect(leaf(page)).toHaveAccessibleName(/「两张相纸」$/);
    const said = leaf(page).getByRole('listitem').filter({ hasText: '我会把左下角裁掉。' });
    await expect(said).toHaveAttribute('aria-current', 'true');
    await expect(said).toContainText('一枚だけなら甲。乙なら、左下は切るわね。');

    // Where it was said: the whole conversation, read-only, opened on that line.
    await said.getByRole('button', { name: /^看原处：她/ }).click();
    const source = space(page).getByRole('region', { name: '「两张相纸」' });
    await expect(source).toContainText('只读');
    await expect(source.getByRole('listitem').filter({ hasText: '我会把左下角裁掉。' })).toHaveAttribute('aria-current', 'true');
    await expect(source.getByRole('textbox')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(source).toHaveCount(0);
    await expect(said.getByRole('button', { name: /^看原处：她/ })).toBeFocused();
    await expect(space(page).getByRole('searchbox', { name: '找一句话' })).toHaveValue('左下角');

    // Esc once more leaves for the conversation, which is just as it was.
    await page.keyboard.press('Escape');
    await expect(space(page)).toHaveCount(0);
    await expect(composer).toBeFocused();
    await expect(composer).toHaveValue('今天又翻出那张照片\n第二行草稿');
    expect(await composer.evaluate((el: HTMLTextAreaElement) => [el.selectionStart, el.selectionEnd])).toEqual([2, 6]);
    await expect(tray).toContainText('相纸.txt');
    await expect(app.line('只洗一张就选甲。')).toBeInViewport();
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
  });

  test('memory-past: β keeps its own past; browsing it from SG changes neither the worldline nor who you are', async ({ page, app }) => {
    await app.enter('memory-past');
    await app.session('两张相纸').click();
    await openMemory(page);
    await space(page).getByRole('button', { name: /^浏览范围/ }).click();
    await space(page).getByRole('option', { name: '自己 · β' }).click();
    await expect(space(page).getByRole('button', { name: /^浏览范围：自己 · β/ })).toBeVisible();
    const results = await find(page, '左下角');
    await expect(results).toContainText('1 句');
    await results.getByRole('button').first().click();
    await expect(leaf(page)).toHaveAccessibleName(/「两张相纸」$/);
    await expect(leaf(page).getByRole('listitem').filter({ hasText: '我会把左下角裁掉。' })).toHaveAttribute('aria-current', 'true');
    await leaveMemory(page);
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
    await expect(app.line('只洗一张就选甲。')).toBeVisible();
    // Opened again, it is the conversation's own scope again.
    await openMemory(page);
    await expect(space(page).getByRole('button', { name: /^浏览范围：自己 · SG/ })).toBeVisible();
  });

  test('memory-past: the days turn back one at a time, and words from a title find their conversation', async ({ page, app }) => {
    await app.enter('memory-past');
    await app.session('两张相纸').click();
    await openMemory(page);
    await expect(leaf(page)).toHaveAccessibleName(/「感冒了，嗓子疼」$/);
    await leaf(page).getByRole('button', { name: /^更早的一段/ }).click();
    await expect(leaf(page)).toHaveAccessibleName(/「新邻居在练小提琴」$/);
    await page.keyboard.press('ArrowRight');
    await expect(leaf(page)).toHaveAccessibleName(/「感冒了，嗓子疼」$/);
    const results = await find(page, '小提琴');
    await expect(results).toContainText('段标题');
    await results.getByRole('button', { name: /小提琴/ }).first().click();
    await expect(leaf(page)).toHaveAccessibleName(/「新邻居在练小提琴」$/);
    const nothing = await find(page, '没有人说过的话');
    await expect(nothing).toContainText('没有找到这几个字');
  });

  test('memory: the archive with its search, and back to the conversation', async ({ page, app }) => {
    await app.enter('memory');
    await openMemory(page);
    await expect(leaf(page)).toHaveAccessibleName(/「实验记录」$/);
    const archive = await openArchive(page);
    await expect(archive.getByRole('tab', { name: '认知（21）' })).toHaveAttribute('aria-selected', 'true');
    await expect(archive.getByText('共 21 条')).toBeVisible();
    const search = archive.getByRole('textbox', { name: '搜索档案' });
    await search.fill('小黑');
    const results = archive.getByRole('tabpanel').getByRole('listitem');
    await expect(results.first()).toContainText('小黑');
    await expect(archive.getByText('共 21 条')).toHaveCount(0);
    for (const item of await results.all()) await expect(item).toContainText('小黑');
    await search.fill('');
    await expect(archive.getByText('共 21 条')).toBeVisible();

    await space(page).getByRole('tab', { name: '原话' }).click();
    await expect(leaf(page)).toBeVisible();
    await leaveMemory(page);
    await expect(app.composer()).toBeVisible();
  });

  test('memory: a reply\'s memory mark opens the archive on what the line recorded, and closing returns to the mark', async ({ page, app }) => {
    await app.enter('memory');
    await app.send('记住小黑喜欢吃鱼');
    const recorded = page.getByRole('button', { name: '这句话记下了 2 条记忆，在档案中看' });
    await expect(recorded).toBeVisible();
    await expect(page.getByRole('button', { name: '这一轮参照了 4 条记忆，展开列表' })).toBeVisible();
    await recorded.click();
    await expect(space(page)).toBeVisible();
    await expect(space(page).getByRole('tab', { name: '档案' })).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByRole('region', { name: '记忆档案' })).toContainText('只看：这句话记下的 · 2 条');
    await leaveMemory(page);
    await expect(recorded).toBeFocused();
  });

  for (const [scenario, facts, fragments] of [['memory-new', 3, 0], ['memory-mid', 123, 17], ['memory-large', 270, 30], ['memory-huge', 1750, 250]] as const) {
    test(`${scenario}: the archive reads all ${facts + fragments} records, a page at a time`, async ({ page, app }) => {
      await app.enter(scenario);
      await openMemory(page);
      const archive = await openArchive(page);
      await expect(archive.getByRole('tab', { name: `认知（${facts}）` })).toHaveAttribute('aria-selected', 'true');
      await expect(archive.getByRole('tab', { name: `片段（${fragments}）` })).toBeVisible();
      await expect(archive.getByText(`共 ${facts} 条`)).toBeVisible();
      await expect(archive.getByRole('tabpanel').getByRole('listitem').first()).toBeVisible();
    });
  }

  test('at the smallest window the app allows, the days, the page and the figure all stay, and a line still reads', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await app.enter('memory-past');
    await openMemory(page);
    await expect(leaf(page).getByRole('listitem').first()).toBeVisible();
    const days = (await space(page).getByRole('navigation', { name: '说过话的日子' }).boundingBox())!;
    const read = (await leaf(page).boundingBox())!;
    const figure = (await space(page).getByRole('figure', { name: '时间的形状' }).boundingBox())!;
    expect(days.x + days.width).toBeLessThanOrEqual(read.x);
    expect(read.x + read.width).toBeLessThanOrEqual(figure.x);
    expect(read.width).toBeGreaterThanOrEqual(420);
    expect(figure.width).toBeGreaterThanOrEqual(280);
  });

  test('memory-loading: while the archive is still being read, what was said already reads', async ({ page, app }) => {
    await app.enter('memory-loading');
    await openMemory(page);
    await expect(leaf(page).getByRole('listitem').first()).toBeVisible();
    // The record list is held for ten minutes on purpose; the reading state is the destination.
    const archive = await openArchive(page);
    await expect(archive.getByText('正在读取认知…')).toBeVisible();
    await expect(archive.getByRole('tab', { name: /^认知$/ })).toBeVisible();
  });

  test('memory-unavailable: unavailable memory storage says so in the archive, never as zero, and the words still read', async ({ page, app, console }) => {
    console.allow(/status of 503/);
    await app.enter('memory-unavailable');
    await openMemory(page);
    const archive = await openArchive(page);
    await expect(archive.getByRole('alert')).toHaveText('认知列表暂时不可用。');
    await expect(archive.getByRole('tab', { name: /^认知$/ })).toBeVisible();
    await expect(archive.getByText('共 0 条')).toHaveCount(0);
    await space(page).getByRole('tab', { name: '原话' }).click();
    await expect(leaf(page).getByRole('listitem').first()).toBeVisible();
    await leaveMemory(page);
  });

  test('memory-error: a failed read of the fragments leaves them unknown, not empty, and the rest still reads', async ({ page, app, console }) => {
    console.allow(/status of 500/);
    await app.enter('memory-error');
    await openMemory(page);
    const archive = await openArchive(page);
    await expect(archive.getByRole('tab', { name: '认知（21）' })).toBeVisible();
    await archive.getByRole('tab', { name: /^片段/ }).click();
    await expect(archive.getByRole('alert')).toHaveText('片段列表暂时不可用。');
    await expect(archive.getByRole('tab', { name: /^片段$/ })).toBeVisible();
    await expect(archive.getByText('此范围内没有可显示的片段。')).toHaveCount(0);
  });

  test('a line of hers can be kept: it is listed under 声音, plays, outlives its conversation, and is deleted only there or at the ribbon', async ({ page, app }) => {
    await page.addInitScript(() => localStorage.setItem('amadeus_pc_enable_tts', 'true'));
    await app.enter('rollback');
    await app.session('回滚忙态验证').click();
    const ribbon = (text: string) => app.line(text).getByRole('button', { name: '存下这句语音' });
    const kept = page.getByRole('list', { name: '存下的语音' }).getByRole('listitem');
    const openVoices = async () => {
      await openMemory(page);
      await space(page).getByRole('tab', { name: '声音' }).click();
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
