import { writeFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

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

test.describe('composer', () => {
  test('mixed history keeps messages, attachments, memory access and a working board', async ({ page, app }) => {
    await page.route('**/api/conversations/composer-sg/messages*', async (route) => {
      const response = await route.fetch();
      const rows = await response.json();
      rows.at(-1).sheets = [
        { kind: 'text', id: 'old', no: 1, title: '旧记录标题', content: '旧记录内容' },
        { kind: 'unknown' },
        { kind: 'board', id: 'bad-plan', no: 2, title: '坏条件', plan: { kind: 'load', unit: 'g', limit: 8000 } },
        { kind: 'sources', id: 'bad-sources', no: 2, title: '坏来源', query: '坏', untrusted: true, items: [{}] },
        {
          kind: 'board', id: 'board-1', no: 1, title: '条件',
          plan: {
            kind: 'time', start: 1293, deadline: 1310, event: '末班车',
            steps: [{ id: 'queue', name: '排队', minutes: 10 }],
          },
        },
      ];
      await route.fulfill({ response, json: rows });
    });
    await app.enter('composer');
    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
    await expect(page.getByText('明白。有事再叫我。')).toBeVisible();
    await expect(page.getByRole('img', { name: 'log-screenshot.png' })).toBeVisible();
    await expect(page.getByText(/旧记录/)).toHaveCount(0);
    const slider = page.getByRole('slider', { name: '排队' });
    await expect(slider).toBeVisible();
    await slider.press('ArrowRight');
    await expect(page.getByText(/21:44 到，还剩 6 分钟/)).toBeVisible();
    await page.getByRole('button', { name: 'MEMORY' }).click();
    await expect(page.getByRole('region', { name: 'Memory Space' })).toBeVisible();
    await page.getByRole('navigation', { name: '记忆空间' }).getByRole('button', { name: '回到对话' }).click();
    await expect(slider).toBeVisible();
  });

  test('a history picture the model never confirmed is flagged, and one from before the upgrade stays quiet', async ({ page, app }) => {
    await app.enter('composer');
    await app.session('实验日志').click();
    const unconfirmed = page.getByRole('img', { name: 'log-screenshot.png' });
    await expect(unconfirmed).toBeVisible();
    await expect(unconfirmed).toHaveAccessibleDescription('图片未确认送达');
    const legacy = page.getByRole('img', { name: 'monitors.png' });
    await expect(legacy).toBeVisible();
    await expect(legacy).not.toHaveAccessibleDescription(/送达/);
    await expect(page.getByText('送达状态未知')).toHaveCount(0);
  });

  test('β: with a search service set up she looks things up herself and footnotes her sources', async ({ page, app }) => {
    await app.enter('composer', { worldline: 'beta' });
    await app.session('β 实验日志').click();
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
    await expect(app.line(/查一下最近关于时间晶体的报道/).getByRole('list', { name: '随这句发出' })).toHaveCount(0);
  });

  test('the search services are tried in the order you set; a look-up spends from the service that ran it', async ({ page, app }) => {
    await app.enter('composer');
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
    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
    await app.send('查一下最近关于时间晶体的报道。');
    await expect(page.getByRole('button', { name: /^查了 \d+ 个来源.*经 Firecrawl/ }).last()).toBeVisible();
    await app.openSystemPage(/^连接/);
    await expect(firecrawl).toHaveAttribute('aria-valuenow', String(left - 2));
  });

  test('02 连接 lays out what the model in use can do in one row, and follows a model switch; the composer carries no marks', async ({ page, app }) => {
    await app.enter('composer');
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
    await app.enter('composer');
    await app.session('实验日志').click();
    // Typing before the conversation has opened would leave the words in the draft it left.
    await expect(app.line('好，先这样。')).toBeVisible();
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
    await app.enter('composer');
    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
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
    await app.enter('composer');
    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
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

  test('a file goes in the tray once, comes out again, and travels with the line', async ({ page, app }, testInfo) => {
    await app.enter('composer');
    await app.session('实验日志').click();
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
    await expect(page.getByText(/二十三点半跳了一次/)).toBeVisible();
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
    await app.enter('composer');
    await app.composer().fill('这份读数有没有跳变');
    await attach(page, /^文件/, { name: 'readings.csv', mimeType: 'text/csv', buffer: Buffer.from('time,value\n23:30,1.02\n') });
    await page.getByRole('button', { name: '发送' }).click();
    await expect(app.composer()).toHaveValue('');
    await expect(page.getByRole('list', { name: '附件', exact: true })).toHaveCount(0);
    await expect(page.getByText('正在发送…')).toBeVisible();

    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
    await expect(page.getByText('正在发送…')).toHaveCount(0);
    release();

    await app.session('新会话').click();
    await expect(app.line('这份读数有没有跳变')).toHaveCount(1);
    await expect(page.getByText(/二十三点半跳了一次/)).toBeVisible();
    await expect(page.getByText('正在发送…')).toHaveCount(0);
  });

  test('voice: the mic sets recognition up once, then a spoken line lands in the field, is changed by one character and sent', async ({ page, app }) => {
    await app.enter('composer');
    await app.session('实验日志').click();
    // Changing conversation lets the mic go, so speak only once this one is open.
    await expect(app.line('好，先这样。')).toBeVisible();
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
    await app.enter('composer');
    await app.session('实验日志').click();
    await expect(app.line('好，先这样。')).toBeVisible();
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
});
