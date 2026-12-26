import { writeFileSync } from 'node:fs';
import type { Locator, Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

/*
 * [511] The composer's console (C2) and the drafting sheets (S3), in the `drafting` scenario.
 * Casual lines leave the log bare; code or a table grows on a sheet under her line as she writes it, which pops out into
 * a window of its own and goes back again.
 */

const PNG_1PX = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=',
  'base64',
);

/**
 * Keeps a list of the acts she announces (what a screen reader hears) from now on, in the order they appear. An act
 * can last a second or two: under load a test that polls for it may look too late, so it is written down as it
 * appears and checked once the reply is done.
 */
async function recordActs(page: Page, words: string[]) {
  await page.evaluate((words) => {
    const seen: string[] = [];
    (window as unknown as { __acts: string[] }).__acts = seen;
    new MutationObserver((records) => {
      for (const record of records) {
        const nodes = record.type === 'characterData' ? [record.target] : [...record.addedNodes];
        for (const node of nodes) {
          const text = node.textContent ?? '';
          for (const word of words) if (text.includes(word) && seen[seen.length - 1] !== word) seen.push(word);
        }
      }
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  }, words);
  return () => page.evaluate(() => (window as unknown as { __acts: string[] }).__acts);
}

type Upload = { name: string; mimeType: string; buffer: Buffer };

async function attach(page: Page, item: RegExp, file: string | Upload | Upload[]) {
  await page.getByRole('button', { name: '添加附件' }).click();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('menuitem', { name: item }).click();
  await (await chooser).setFiles(file);
}

test.describe('drafting', () => {
  test('a casual line leaves the log bare; asking for code brings a sheet that pops out into its own window and goes back', async ({ page, app }) => {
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
    // It is there while she is still writing it, and cannot be copied half done.
    await expect(slip).toHaveAttribute('aria-busy', 'true');
    await expect(slip.getByRole('button', { name: '复制图纸 03' })).toBeDisabled();
    await expect(slip.getByRole('button', { name: '复制图纸 03' })).toBeEnabled();
    await expect(slip.getByRole('button', { name: '收起图纸 03' })).toBeVisible();
    await expect(page.getByRole('button', { name: '图纸 3 张' })).toBeVisible();

    const pop = slip.getByRole('button', { name: '弹出图纸 03' });
    await pop.click();
    const desk = page.getByRole('complementary', { name: /^图纸 03：/ });
    await expect(desk).toBeVisible();
    await expect(pop).toHaveAttribute('aria-pressed', 'true');
    await expect(desk.getByRole('heading', { name: /^图纸 03：/ })).toBeFocused();
    // U 12-09: a window over the conversation, not over her; and the conversation stays in use under it.
    const voice = page.getByRole('slider', { name: '角色语音音量' });
    const clear = async () => {
      const [w, her] = await Promise.all([desk.boundingBox(), voice.boundingBox()]);
      expect(w!.x + w!.width).toBeLessThanOrEqual(her!.x);
    };
    await clear();
    await app.composer().click();
    await expect(app.composer()).toBeFocused();
    await expect(desk).toBeVisible();
    // 放大 lays it over the two left columns, still short of her; 还原 puts it back.
    await desk.getByRole('button', { name: '放大图纸' }).click();
    await clear();
    await desk.getByRole('button', { name: '还原图纸' }).click();
    await expect(desk.getByRole('button', { name: '放大图纸' })).toBeVisible();
    // Code reads across by default; 换行 folds long lines on request.
    const wrap = desk.getByRole('button', { name: '自动换行' });
    await expect(wrap).toHaveAttribute('aria-pressed', 'false');
    await wrap.click();
    await expect(wrap).toHaveAttribute('aria-pressed', 'true');
    await desk.getByRole('navigation', { name: '这段对话的图纸' }).getByRole('button', { name: /^图纸 01：/ }).click();
    // Another sheet opens in the same window.
    const first = page.getByRole('complementary', { name: /^图纸 01：/ });
    await expect(first).toBeVisible();
    await expect(page.getByRole('complementary', { name: /^图纸/ })).toHaveCount(1);

    await first.getByRole('button', { name: '关闭图纸' }).click();
    await expect(page.getByRole('complementary', { name: /^图纸/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: '弹出图纸 01' })).toBeFocused();
  });

  test('a history picture the model never confirmed is flagged, and one from before the upgrade stays quiet', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    const unconfirmed = page.getByRole('img', { name: 'log-screenshot.png' });
    await expect(unconfirmed).toBeVisible();
    await expect(unconfirmed).toHaveAccessibleDescription('图片未确认送达');
    const legacy = page.getByRole('img', { name: 'monitors.png' });
    await expect(legacy).toBeVisible();
    await expect(legacy).not.toHaveAccessibleDescription(/送达/);
    await expect(page.getByText('送达状态未知')).toHaveCount(0);
  });

  test('Esc puts the sheet back, F6 steps between log, window and composer, and the index jumps to a slip', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await page.getByRole('button', { name: '弹出图纸 02' }).click();
    const desk = page.getByRole('complementary', { name: /^图纸 02：/ });
    await expect(desk).toBeVisible();

    await expect(desk.getByRole('heading', { name: /^图纸 02：/ })).toBeFocused();
    await page.keyboard.press('F6');
    await expect(app.composer()).toBeFocused();
    await page.keyboard.press('Shift+F6');
    // Back in the window: Esc there puts the sheet back and returns to its slip.
    await page.keyboard.press('Escape');
    await expect(desk).toHaveCount(0);
    await expect(page.getByRole('button', { name: '弹出图纸 02' })).toBeFocused();

    // Esc while writing puts it back too, and leaves the focus in the composer.
    await page.getByRole('button', { name: '弹出图纸 02' }).click();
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

    // The seeded first turn carries a sources note already; the new reply's comes last, once she is done.
    const notes = page.getByRole('button', { name: /^查了 \d+ 个来源/ });
    await expect(notes.first()).toBeVisible();
    const seeded = await notes.count();
    const acts = await recordActs(page, ['正在搜索网页', '正在阅读']);
    await app.send('查一下最近关于时间晶体的报道。');
    await expect(notes).toHaveCount(seeded + 1);
    const note = notes.last();
    // On the way she said what she was doing: searching the web first, then reading what it found.
    expect(await acts()).toEqual(['正在搜索网页', '正在阅读']);
    await expect(note).toHaveAttribute('aria-expanded', 'false');
    await note.click();
    const sources = page.getByRole('list', { name: /^查到的来源：/ }).last();
    await expect(sources.getByRole('link').first()).toBeVisible();
    // A look-up is hers, not a sheet for the sheet window, and not something your line claims.
    await expect(page.getByRole('region', { name: /检索：/ })).toHaveCount(0);
    await expect(app.line(/查一下最近关于时间晶体的报道/).getByRole('list', { name: '随这句发出' })).toHaveCount(0);
  });

  test('the search services are tried in the order you set; a look-up spends from the service that ran it', async ({ page, app }) => {
    await app.enter('drafting');
    await app.openSystemPage(/^连接/);
    const pool = page.getByRole('list', { name: '搜索服务（按顺序使用）' });
    const order = () => pool.getByRole('button', { name: /^调整顺序：/ }).evaluateAll((grips) => grips.map((grip) => grip.getAttribute('aria-label')));
    await expect(pool.getByRole('listitem')).toHaveCount(4);
    // The next look-up's service is marked; a spent one says when it renews; one without a key asks for it.
    await expect(pool.locator('[aria-current="true"]')).toContainText('TinyFish');
    await expect(pool.getByRole('meter', { name: 'Exa 本月剩余免费次数' })).toHaveAttribute('aria-valuetext', /^剩 0 次/);
    await expect(pool.getByRole('button', { name: '填写密钥' })).toBeVisible();

    const grip = pool.getByRole('button', { name: /^调整顺序：Firecrawl/ });
    await grip.focus();
    await page.keyboard.press('Home');
    await expect(pool.getByRole('button', { name: '调整顺序：Firecrawl，第 1 位' })).toBeFocused();
    await expect(pool.locator('[aria-current="true"]')).toContainText('Firecrawl');

    // The order is kept: away and back, it is still yours.
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^世界线/ }).click();
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^连接/ }).click();
    expect((await order())[0]).toBe('调整顺序：Firecrawl，第 1 位');
    const firecrawl = pool.getByRole('meter', { name: 'Firecrawl 本月剩余免费次数' });
    const left = Number((await firecrawl.getAttribute('aria-valuenow')) ?? 'NaN');

    // The next look-up goes to the service now first; Firecrawl charges two credits for one.
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^返回对话/ }).click();
    await app.session('图纸样张').click();
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await app.send('查一下最近关于时间晶体的报道。');
    await expect(page.getByRole('button', { name: /^查了 \d+ 个来源.*经 Firecrawl/ }).last()).toBeVisible();
    await app.openSystemPage(/^连接/);
    await expect(firecrawl).toHaveAttribute('aria-valuenow', String(left - 2));
  });

  test('02 连接 lays out what the model in use can do in one row, and follows a model switch; the composer carries no marks', async ({ page, app }) => {
    await app.enter('drafting');
    await expect(page.getByRole('toolbar', { name: '输入工具' }).getByRole('button', { name: '能力' })).toHaveCount(0);
    const region = page.getByRole('region', { name: /^当前模型能做什么/ });
    const ability = (name: string) => region.getByRole('list', { name: '能力' }).getByRole('listitem').filter({ hasText: new RegExp(`^${name}`) });
    await app.openSystemPage(/^连接/);
    await expect(region).toHaveAccessibleName(/Mock Chat/);
    await expect(ability('看图')).toContainText('这个模型只读文字');
    await expect(ability('联网搜索')).toContainText('能用 · 发往 TinyFish、Exa、Firecrawl');
    const tops = await region.getByRole('listitem').evaluateAll((items) => items.map((item) => Math.round(item.getBoundingClientRect().top)));
    expect(tops.length).toBeGreaterThan(1);
    expect(new Set(tops).size).toBe(1);
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^返回对话/ }).click();

    await page.getByRole('button', { name: '模型', exact: true }).click();
    await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name: 'Mock Vision' }).click();
    await expect(page.getByRole('button', { name: '模型', exact: true })).toContainText('Mock Vision');
    await app.openSystemPage(/^连接/);
    await expect(region).toHaveAccessibleName(/Mock Vision/);
    await expect(ability('看图')).toContainText('能用');
  });

  test('an image the model cannot see holds the line, with the switch to a model that can, one step away', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    // Typing before the conversation has opened would leave the words in the draft it left.
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await app.composer().fill('看看这块板子');
    await attach(page, /^文件/, { name: 'bench.png', mimeType: 'image/png', buffer: PNG_1PX });
    const tray = page.getByRole('list', { name: '附件', exact: true });
    await expect(tray.getByRole('button', { name: '移除 bench.png' })).toBeVisible();
    await expect(page.getByText('「Mock Chat」看不到图片，这条发不出去。')).toBeVisible();
    await expect(page.getByRole('button', { name: '发送' })).toBeDisabled();

    await page.getByRole('button', { name: '换成 Mock Vision' }).click();
    await expect(page.getByRole('button', { name: '模型', exact: true })).toContainText('Mock Vision');
    await expect(page.getByRole('button', { name: '发送' })).toBeEnabled();
    await page.getByRole('button', { name: '发送' }).click();
    // The picture goes up with the line as itself, not as its filename (U 12-09), and opens whole on a light table.
    const shot = app.line('看看这块板子').getByRole('list', { name: '随这句发出' }).getByRole('img', { name: 'bench.png' });
    await expect(shot).toBeVisible();
    await expect(tray).toHaveCount(0);
    await expect(page.getByText('图我看过了。')).toBeVisible();
    const look = page.getByRole('button', { name: '查看 bench.png' });
    await look.click();
    const table = page.getByRole('dialog', { name: 'bench.png' });
    await expect(table.getByRole('img', { name: 'bench.png' })).toBeVisible();
    await expect(table.getByRole('button', { name: '关闭' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(table).toHaveCount(0);
    await expect(look).toBeFocused();
  });

  test('a file left out is said on the composer until you close it or go on (U 12-23)', async ({ page, app, console }) => {
    console.allow(/status of 413/);
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await attach(page, /^文件/, { name: 'DSC_8981.png', mimeType: 'image/png', buffer: Buffer.alloc(21 * 1024 * 1024) });
    const tooLarge = page.getByText('DSC_8981.png：文件太大，超过了上传上限。');
    await expect(tooLarge).toBeVisible();
    await page.getByRole('button', { name: '关闭提示' }).click();
    await expect(tooLarge).toHaveCount(0);

    const nine = Array.from({ length: 9 }, (_, i) => ({ name: `n${i + 1}.txt`, mimeType: 'text/plain', buffer: Buffer.from(`${i}`) }));
    await attach(page, /^文件/, nine);
    await expect(page.getByRole('list', { name: '附件', exact: true }).getByRole('listitem')).toHaveCount(8);
    await expect(page.getByText('最多附 8 个，n9.txt 没有附上。').first()).toBeVisible();
    await page.getByRole('button', { name: '关闭提示' }).click();
    await expect(page.getByRole('button', { name: '关闭提示' })).toHaveCount(0);
  });

  test('a sent picture is mounted at its own shape, however wide or tall (U 12-23)', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await page.getByRole('button', { name: '模型', exact: true }).click();
    await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name: 'Mock Vision' }).click();
    for (const [name, width, height] of [['wide.png', 2000, 400], ['tall.png', 400, 1200]] as const) {
      const data = await page.evaluate(([w, h]) => {
        const canvas = Object.assign(document.createElement('canvas'), { width: w, height: h });
        canvas.getContext('2d')!.fillRect(0, 0, w, h);
        return canvas.toDataURL('image/png').split(',')[1];
      }, [width, height] as const);
      await attach(page, /^文件/, { name, mimeType: 'image/png', buffer: Buffer.from(data, 'base64') });
      await page.getByRole('button', { name: '发送' }).click();
      const mount = page.getByRole('button', { name: `查看 ${name}` });
      const picture = mount.getByRole('img', { name });
      await expect(picture).toBeVisible();
      const [outer, inner] = [(await mount.boundingBox())!, (await picture.boundingBox())!];
      expect(inner.width / inner.height).toBeCloseTo(width / height, 0);
      // The same thin margin on every side.
      expect(Math.abs((outer.width - inner.width) - (outer.height - inner.height))).toBeLessThanOrEqual(1);
      await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
    }
  });

  test('a file goes in the tray once, comes out again, and a table comes back for it', async ({ page, app }, testInfo) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    // A real file on disk, so picking it twice offers the very same file.
    const csv = testInfo.outputPath('readings.csv');
    writeFileSync(csv, 'time,value\n23:30,1.02\n');
    await attach(page, /^文件/, csv);
    await attach(page, /^文件/, csv);
    await expect(page.getByRole('list', { name: '附件', exact: true }).getByRole('listitem')).toHaveCount(1);
    await page.getByRole('button', { name: '移除 readings.csv' }).click();
    await expect(page.getByRole('list', { name: '附件', exact: true })).toHaveCount(0);

    await attach(page, /^文件/, csv);
    await page.getByRole('button', { name: '发送' }).click();
    const sheet = page.getByRole('region', { name: /^图纸 03：/ });
    await expect(sheet.getByRole('table')).toBeVisible();
    // A line that is only a file shows the file, not stand-in words.
    await expect(page.getByRole('list', { name: '随这句发出' }).last()).toContainText('readings.csv');
    await expect(page.getByText('「readings.csv」')).toHaveCount(0);
  });

  test('a line sent with a file still goes to its own conversation when you walk away before the file is up', async ({ page, app }) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route('**/api/conversations/*/attachments?*', async (route) => {
      if (route.request().method() === 'POST') await held;
      await route.continue();
    });
    await app.enter('drafting');
    await app.composer().fill('这份读数有没有跳变');
    await attach(page, /^文件/, { name: 'readings.csv', mimeType: 'text/csv', buffer: Buffer.from('time,value\n23:30,1.02\n') });
    await page.getByRole('button', { name: '发送' }).click();
    await expect(app.composer()).toHaveValue('');
    await expect(page.getByRole('list', { name: '附件', exact: true })).toHaveCount(0);
    await expect(page.getByText('正在发送…')).toBeVisible();

    await app.session('图纸样张').click();
    await expect(page.getByRole('region', { name: /^图纸 02：/ })).toBeVisible();
    await expect(page.getByText('正在发送…')).toHaveCount(0);
    release();

    await app.session('新会话').click();
    await expect(app.line('这份读数有没有跳变')).toHaveCount(1);
    await expect(page.getByRole('region', { name: /^图纸 01：/ }).getByRole('table')).toBeVisible();
    await expect(page.getByText('正在发送…')).toHaveCount(0);
  });

  test('formulas come back set as mathematics, and a flowchart is drawn in the sheet window', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await expect(page.getByRole('region', { name: /^图纸 01：/ })).toBeVisible();
    await app.send('把跳变的判据写成公式。');
    const formulas = page.getByRole('region', { name: /^图纸 03：/ });
    await expect(formulas.getByRole('group', { name: '图纸内容：读数跳变的判据' }).getByRole('math')).toHaveCount(3);

    await app.send('再画个流程图。');
    await page.getByRole('region', { name: /^图纸 04：/ }).getByRole('button', { name: '弹出图纸 04' }).click();
    const desk = page.getByRole('complementary', { name: /^图纸 04：/ });
    await expect(desk.getByLabel('流程图', { exact: true }).locator('svg')).toBeVisible();
    await expect(desk.getByText('记下时刻和前后读数')).toBeVisible();
  });

  test('narrowed below 1240, the window goes and a sheet opens in place instead', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await page.getByRole('button', { name: '弹出图纸 01' }).click();
    await expect(page.getByRole('complementary', { name: /^图纸 01：/ })).toBeVisible();

    // In the window when it goes, you land on its slip's title in the log, not nowhere (Sol on #178).
    await expect(page.getByRole('complementary', { name: /^图纸 01：/ }).getByRole('heading', { name: /^图纸 01：/ })).toBeFocused();
    await page.setViewportSize({ width: 1180, height: 820 });
    await expect(page.getByRole('complementary', { name: /^图纸/ })).toHaveCount(0);
    const slip = page.getByRole('region', { name: /^图纸 01：/ });
    await expect(slip.getByRole('heading', { name: /^图纸 01：/ })).toBeFocused();
    await expect(slip.getByRole('button', { name: /^弹出/ })).toHaveCount(0);
    await slip.getByRole('button', { name: '展开图纸 01' }).click();
    await expect(slip.getByRole('button', { name: '收起图纸 01' })).toHaveAttribute('aria-expanded', 'true');
  });

  test('voice: the mic sets recognition up once, then a spoken line lands in the field, is changed by one character and sent', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    // Changing conversation lets the mic go, so speak only once this one is open.
    await expect(app.line('整理成对比表了。只说结论的话，B 就够了。')).toBeVisible();
    const mic = page.getByRole('button', { name: '语音输入' });

    await mic.click();
    const setup = page.getByRole('dialog', { name: '语音识别设置' });
    await expect(setup.getByText('语音识别还没准备好。')).toBeVisible();
    await expect(setup.getByText('打开后，录音会发给 DeepSeek 转成文字。')).toBeVisible();
    await setup.getByRole('button', { name: '下载模型' }).click();
    await expect(setup.getByText('语音识别可以用了，再按一下麦克风就能说。')).toBeVisible();
    await setup.getByRole('button', { name: '关闭' }).click();

    await mic.click();
    await expect(mic).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByRole('status').filter({ hasText: '正在听' })).toHaveCount(1);
    const listening = page.getByRole('status').filter({ hasText: /^聆听中$/ });
    await expect(listening).toHaveCount(1);
    await expect(page.getByText('帮我查一下', { exact: true })).toBeVisible();
    await mic.click();
    await expect(mic).toHaveAttribute('aria-pressed', 'false');
    await expect(listening).toHaveCount(0);
    const field = app.composer();
    await expect(field).toHaveValue('帮我查一下最近关于时间晶体的报道');
    await expect(field).toBeFocused();
    await expect(app.line('帮我查一下最近关于时间晶体的报道')).toHaveCount(0);

    await field.press('End');
    await field.press('Backspace');
    await field.pressSequentially('导');
    await expect(field).toHaveValue('帮我查一下最近关于时间晶体的报导');
    await expect(page.getByRole('button', { name: '发送', exact: true })).toBeEnabled();
    await field.press('Enter');
    // Her reply shows the same words as the search she is running, so look for the line that was sent.
    await expect(app.line(/^OKABE帮我查一下最近关于时间晶体的报导/)).toBeVisible();
    await expect(field).toHaveValue('');
  });

  test('voice: a line spoken after a long draft stays inside the composer, its newest words in view (U 12-21)', async ({ page, app }) => {
    await app.enter('drafting');
    await app.session('图纸样张').click();
    await expect(app.line('整理成对比表了。只说结论的话，B 就够了。')).toBeVisible();
    const field = app.composer();
    await expect(field).toBeEnabled();
    const draft = Array.from({ length: 12 }, (_, i) => `第${i + 1}段草稿，写得长一点，好让输入框先长到它最高的样子。`).join('\n');
    await field.fill(draft);
    const mic = page.getByRole('button', { name: '语音输入' });
    await mic.click();
    const setup = page.getByRole('dialog', { name: '语音识别设置' });
    await setup.getByRole('button', { name: '下载模型' }).click();
    await expect(setup.getByText('语音识别可以用了，再按一下麦克风就能说。')).toBeVisible();
    await setup.getByRole('button', { name: '关闭' }).click();

    const send = page.getByRole('button', { name: '发送' });
    const before = await send.boundingBox();
    await mic.click();
    const heard = page.getByText('帮我查一下', { exact: true });
    await expect(heard).toBeVisible();
    await expect(heard).toBeInViewport();
    const word = (await heard.boundingBox())!;
    expect(word.y + word.height).toBeLessThanOrEqual(before!.y);
    expect((await send.boundingBox())!.y).toBeCloseTo(before!.y, 0);

    await mic.click();
    await expect(field).toHaveValue(`${draft}帮我查一下最近关于时间晶体的报道`);
    expect(await field.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThanOrEqual(1);
  });

  test('at 1920 wide on 150% scaling a sheet\'s table keeps headings and figures on one line and scrolls to the rest', async ({ page, app }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await app.enter('drafting');
    await app.session('图纸样张').click();
    const table = page.getByRole('table', { name: '四台候选显示器对比' });
    const lines = (cell: Locator) => cell.evaluate((el) => {
      const text = document.createRange();
      text.selectNodeContents(el);
      return new Set([...text.getClientRects()].map((r) => Math.round(r.top))).size;
    });
    for (const name of ['刷新率', '功耗（实测）', '参考价']) expect(await lines(table.getByRole('columnheader', { name }))).toBe(1);
    expect(await lines(table.getByRole('cell', { name: '170 Hz' }))).toBe(1);
    const last = table.getByRole('columnheader', { name: '参考价' });
    await last.scrollIntoViewIfNeeded();
    // a scrolled cell can land a fraction of a pixel past the edge
    await expect(last).toBeInViewport({ ratio: 0.98 });
  });
});
