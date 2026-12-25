import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

/*
 * [732] A question you and she both guess at, on a working sheet, in the `together` scenario: from a blank page, through
 * an argument over one figure, to the day after.
 */

const desk = (page: Page) => page.getByRole('complementary', { name: /^图纸 01：/ });
const figure = (page: Page, name: string) => desk(page).getByRole('button', { name: new RegExp(`^${name}，.*改$`) });

async function ask(page: Page, question: string) {
  await page.getByRole('button', { name: /^图纸/ }).click();
  await page.getByRole('menuitem', { name: '出一道题，一起估' }).click();
  await page.getByRole('textbox', { name: '想估什么' }).fill(question);
  await page.keyboard.press('Enter');
}

test.describe('together', () => {
  test('a question of your own: guess face down, fill in, pull a figure, let her see it, argue, undo', async ({ page, app }) => {
    await app.enter('together');
    await ask(page, '我一年喝掉多少咖啡豆');
    // By keyboard from here: every number that is wanted takes the focus.
    const guess = desk(page).getByRole('textbox', { name: '你猜多少' });
    await expect(guess).toBeFocused();
    await expect(desk(page).getByText('她的已经扣着了')).toBeVisible();
    await expect(desk(page)).not.toContainText('每杯用豆');
    await page.keyboard.type('一堆');
    await page.keyboard.press('Enter');
    await expect(guess).toHaveAttribute('aria-invalid', 'true');
    await guess.fill('12');
    await page.keyboard.press('Enter');
    const cups = desk(page).getByRole('textbox', { name: '每天几杯' });
    await expect(cups).toBeFocused();
    await expect(desk(page).getByText('「每天几杯」还空着')).toBeVisible();
    await page.keyboard.type('2');
    await page.keyboard.press('Enter');
    await expect(desk(page).getByRole('img', { name: '你猜 12公斤；她猜 7公斤；算出来 6公斤' })).toBeVisible();
    await expect(desk(page).getByText('她更近', { exact: true })).toBeVisible();

    // Pulled sideways, the answer goes along; both figures stay.
    const beans = figure(page, '每杯用豆');
    const box = (await beans.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 + 77, box.y + box.height / 2, { steps: 6 });
    await expect(desk(page).getByText('听你的，你更近；听她的，她更近')).toBeVisible();
    await page.mouse.up();
    await expect(desk(page).getByRole('button', { name: '每杯用豆，听她的 10' })).toBeVisible();

    await expect(page.getByRole('list', { name: '随这句带给她看' })).toContainText('动了 3 处');
    await desk(page).getByRole('button', { name: '让她看' }).click();
    await expect(page.getByText('「每杯用豆」，你当真这么觉得？')).toBeInViewport();
    await expect(page.getByRole('list', { name: '随这句带给她看' })).toHaveCount(0);
    await expect(desk(page).getByRole('button', { name: '让她看' })).toHaveCount(0);

    await app.send('你错了。');
    await expect(desk(page).getByText('你更近', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: '图纸 01：她在「每杯用豆」上让了' })).toBeInViewport();
    await desk(page).getByRole('button', { name: /^改动/ }).click();
    await expect(desk(page).getByRole('list', { name: '改动' }).getByRole('listitem').first()).toContainText('她在「每杯用豆」上让了');
    await desk(page).getByRole('button', { name: /^改动/ }).click();
    await desk(page).getByRole('button', { name: '撤销' }).click();
    await expect(figure(page, '每杯用豆')).toHaveText('10');
  });

  test('asked in the talk, left half way, and taken up again in another conversation', async ({ page, app }) => {
    await app.enter('together');
    await app.send('来估一估，我一年喝掉多少豆子');
    const slip = page.getByRole('region', { name: /^图纸 01：/ });
    await slip.getByRole('textbox', { name: '你猜多少' }).fill('12');
    await slip.getByRole('button', { name: '扣下' }).click();
    await expect(desk(page).getByText('「每天几杯」还空着')).toBeVisible();

    // What you did can stay out of the next line.
    await page.getByRole('button', { name: '这句不带图纸 01' }).click();
    await app.send('先不管它。');
    await expect(desk(page).getByRole('button', { name: '让她看' })).toBeEnabled();

    await page.getByRole('button', { name: '新建会话' }).click();
    await expect(desk(page)).toHaveCount(0);
    await page.getByRole('button', { name: '图纸', exact: true }).click();
    await page.getByRole('menuitem', { name: '拿来：你一年喝掉多少咖啡豆' }).click();
    await expect(desk(page).getByText('「每天几杯」还空着')).toBeVisible();
    await desk(page).getByRole('textbox', { name: '每天几杯' }).fill('5');
    await page.keyboard.press('Enter');
    await expect(desk(page).getByText('你更近', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: '图纸 1 张' })).toBeVisible();
    await page.getByRole('button', { name: '图纸 1 张' }).click();
    await expect(page.getByRole('menuitem', { name: /出一道题/ })).toContainText('你 1 : 0 她');
  });

  test('too narrow for a window, it is worked at in the log', async ({ page, app }) => {
    await page.setViewportSize({ width: 1100, height: 760 });
    await app.enter('together');
    await app.send('来估一估，我一年喝掉多少豆子');
    const slip = page.getByRole('region', { name: /^图纸 01：/ });
    await slip.getByRole('textbox', { name: '你猜多少' }).fill('12');
    await page.keyboard.press('Enter');
    await slip.getByRole('textbox', { name: '每天几杯' }).fill('2');
    await page.keyboard.press('Enter');
    await expect(slip.getByText('她更近', { exact: true })).toBeVisible();
  });
});
