import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

const stars = (page: Page) => page.getByRole('group', { name: '记忆星点（方向键切换，Enter 打开）' }).getByRole('button');
const space = (page: Page) => page.getByRole('region', { name: 'Memory Space' });

/** "SINCE … RECORDS 21 + 4 DATE …": cognitions plus fragments on the plate. */
async function records(page: Page) {
  const match = (await space(page).innerText()).match(/RECORDS\s*(\d+)\s*\+\s*(\d+)/);
  return match ? Number(match[1]) + Number(match[2]) : null;
}

/** The space's back control unwinds a reading, then a topic, before it leaves for the conversation. */
async function leaveMemory(page: Page) {
  const nav = page.getByRole('navigation', { name: '记忆空间' });
  for (let step = 0; step < 4 && await nav.getByRole('button', { name: '回退' }).isVisible(); step += 1) {
    await nav.getByRole('button', { name: '回退' }).click();
  }
  await nav.getByRole('button', { name: '回到对话' }).click();
  await expect(space(page)).toHaveCount(0);
}

async function openMemory(page: Page) {
  await page.getByRole('button', { name: 'MEMORY' }).click();
  await expect(space(page)).toBeVisible();
}

test.describe('memory space', () => {
  test('memory: the plate, a record\'s reading, the archive with search, and back to the conversation', async ({ page, app }) => {
    await app.enter('memory');
    await openMemory(page);
    await expect(stars(page)).toHaveCount(25);
    await expect.poll(() => records(page)).toBe(25);
    await expect(space(page).getByRole('button', { name: '实验与观测，5 条' })).toBeVisible();

    await stars(page).filter({ hasText: '' }).first().click();
    const reading = page.getByRole('complementary', { name: '阅读面' });
    await expect(reading).toContainText('你习惯在讨论前整理实验记录。');
    await expect(reading).toContainText('我一般讨论之前都会先把实验记录整理一遍，不然会乱。');
    // Closing a record steps back to its topic; closing the topic leaves the plate.
    await reading.getByRole('button', { name: '关闭阅读' }).click();
    await expect(reading).toContainText('实验与观测');
    await expect(reading).toContainText('5 条');
    await reading.getByRole('button', { name: '关闭阅读' }).click();
    await expect(reading).toHaveCount(0);

    await page.getByRole('tab', { name: '档案 INDEX' }).click();
    const archive = page.getByRole('region', { name: '记忆档案' });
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

    await page.getByRole('tab', { name: '图谱 CHART' }).click();
    await leaveMemory(page);
    await expect(app.composer()).toBeVisible();
  });

  test('memory: a reply\'s memory marks link into the space, and closing it returns to the mark', async ({ page, app }) => {
    await app.enter('memory');
    await app.send('记住小黑喜欢吃鱼');
    const recorded = page.getByRole('button', { name: '这句话记下了 2 条记忆，在图谱中看' });
    await expect(recorded).toBeVisible();
    await expect(page.getByRole('button', { name: '这一轮参照了 4 条记忆，展开列表' })).toBeVisible();
    await recorded.click();
    await expect(space(page)).toBeVisible();
    // The space opens on what the line recorded, in the 工作 topic.
    await expect(page.getByRole('complementary', { name: '阅读面' })).toContainText('工作');
    await leaveMemory(page);
    await expect(recorded).toBeFocused();
  });

  test('memory-new: a new user\'s three records and the hint about topics', async ({ page, app }) => {
    await app.enter('memory-new');
    await openMemory(page);
    await expect(stars(page)).toHaveCount(3);
    await expect(space(page).getByText('已记下 3 条，积累多了会自动归为主题。')).toBeVisible();
  });

  test('memory-mid: 140 records sit just under the collapse line, so every one is drawn', async ({ page, app }) => {
    await app.enter('memory-mid');
    await openMemory(page);
    await expect(stars(page)).toHaveCount(140);
    await expect.poll(() => records(page)).toBe(140);
  });

  test('memory-large: 300 records collapse into topics that open on request', async ({ page, app }) => {
    await app.enter('memory-large');
    await openMemory(page);
    await expect.poll(() => records(page)).toBe(300);
    const drawn = await stars(page).count();
    expect(drawn).toBeGreaterThan(0);
    expect(drawn).toBeLessThan(300);
    await expect(space(page).getByRole('button', { name: /，收起$/ }).first()).toBeVisible();
  });

  test('at the smallest window the app allows, no topic name runs into the legend or the reduced-motion note', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await app.enter('memory-large');
    await openMemory(page);
    await expect.poll(() => records(page)).toBe(300);
    const topics = space(page).getByRole('button', { name: /，\d+ 条$/ });
    await expect(topics.first()).toBeVisible();
    const boxes = [await page.getByTestId('plate-legend').boundingBox(), await page.getByTestId('memory-fallback').boundingBox()];
    const touching: string[] = [];
    for (const topic of await topics.all()) {
      const a = (await topic.boundingBox())!;
      for (const b of boxes) {
        if (a.x < b!.x + b!.width && b!.x < a.x + a.width && a.y < b!.y + b!.height && b!.y < a.y + a.height) {
          touching.push((await topic.getAttribute('aria-label'))!);
        }
      }
    }
    expect(touching).toEqual([]);
  });

  test('at the smallest window the app allows, the innermost record still takes a click', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await app.enter('memory');
    await openMemory(page);
    await stars(page).first().click();
    await expect(page.getByRole('complementary', { name: '阅读面' })).toContainText('你习惯在讨论前整理实验记录。');
  });

  test('memory-huge: 2000 records still open as a collapsed plate', async ({ page, app }) => {
    await app.enter('memory-huge');
    await openMemory(page);
    await expect.poll(() => records(page)).toBe(2000);
    const drawn = await stars(page).count();
    expect(drawn).toBeGreaterThan(0);
    expect(drawn).toBeLessThan(200);
  });

  test('memory-loading: a held chart shows the reading state', async ({ page, app }) => {
    await app.enter('memory-loading');
    await openMemory(page);
    // The chart is held for ten minutes on purpose; the reading state is the destination.
    await expect(space(page).getByText('正在读取记忆…')).toBeVisible();
    await expect(stars(page)).toHaveCount(0);
  });

  test('memory-unavailable: unavailable storage says so and can go back', async ({ page, app, console }) => {
    console.allow(/status of 503/);
    await app.enter('memory-unavailable');
    await openMemory(page);
    const alert = space(page).getByRole('alert');
    await expect(alert.getByRole('heading', { name: '记忆存储暂时不可用' })).toBeVisible();
    await alert.getByRole('button', { name: '返回对话' }).click();
    await expect(space(page)).toHaveCount(0);
  });

  test('memory-error: a failed read says the memory is untouched, and retrying keeps saying so', async ({ page, app, console }) => {
    console.allow(/status of 500/);
    await app.enter('memory-error');
    await openMemory(page);
    const alert = space(page).getByRole('alert');
    await expect(alert.getByRole('heading', { name: '无法读取记忆。' })).toBeVisible();
    await expect(alert).toContainText('记忆本身没有改动。');
    await alert.getByRole('button', { name: '重试' }).click();
    await expect(alert.getByRole('heading', { name: '无法读取记忆。' })).toBeVisible();
  });

  test('a line of hers can be kept: it is listed under 声音, plays, outlives its conversation, and is deleted only there or at the ribbon', async ({ page, app }) => {
    await page.addInitScript(() => localStorage.setItem('amadeus_pc_enable_tts', 'true'));
    await app.enter('rollback');
    await app.session('回滚忙态验证').click();
    const ribbon = (text: string) => app.line(text).getByRole('button', { name: '存下这句语音' });
    const kept = page.getByRole('list', { name: '存下的语音' }).getByRole('listitem');
    const openVoices = async () => {
      await openMemory(page);
      await page.getByRole('tab', { name: '声音 VOICE' }).click();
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
