import { expect, test } from './support/fixtures';

test.describe('worldline shift', () => {
  test('streaming: shifting to β confirms, then shows β\'s own sessions', async ({ page, app }) => {
    await app.enter('streaming');
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    const beta = page.getByRole('article', { name: 'β 世界线' });
    await expect(page.getByRole('article', { name: 'STEINS;GATE 世界线（当前）' })).toContainText('当前所在');
    await beta.getByRole('button', { name: '跃迁至 β' }).click();
    await expect(page.getByRole('button', { name: /^世界线 β/ })).toBeVisible();
    await expect(app.session('观测笔记')).toBeVisible();
    await expect(app.session('实验记录')).toHaveCount(0);
    await expect(app.composer()).toBeEnabled();
  });

  test('shift-failure: a refused shift keeps the source worldline and says so', async ({ page, app }) => {
    await app.enter('shift-failure');
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    await page.getByRole('button', { name: '跃迁至 β' }).click();
    await expect(page.getByRole('status', { name: '世界线跃迁：β' })).toBeVisible();
    const notice = page.getByRole('status').filter({ hasText: '世界线切换失败，已留在原来的世界线。请稍后再试。' });
    await expect(notice).toBeVisible();
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
    await expect(app.session('实验记录')).toBeVisible();
    await notice.getByRole('button', { name: '知道了' }).click();
    await expect(notice).toHaveCount(0);
    await expect(app.composer()).toBeEnabled();
  });

  test('shift-slow: the shift waits for the target to confirm, with the composer closed', async ({ page, app }) => {
    await app.enter('shift-slow');
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    await page.getByRole('button', { name: '跃迁至 β' }).click();
    const shift = page.getByRole('status', { name: '世界线跃迁：β' });
    // The confirmation is held for 20 s on purpose; the waiting gate is the destination.
    await expect(shift).toContainText('SYNC · 等待目标世界线确认');
    await expect(shift).toContainText('WORLDLINE · STEINS;GATE → β');
    await expect(app.composer()).toBeDisabled();
    await expect(page.getByRole('button', { name: '模型', exact: true })).toBeDisabled();
    await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
  });

  test('streaming: with reduced motion the shift cuts straight over, with nothing moving on either side', async ({ page, app }) => {
    await app.enter('streaming');
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    const beta = page.getByRole('button', { name: '跃迁至 β' });
    await expect(beta).toBeVisible();
    await page.evaluate(() => {
      const seen = new Set<string>();
      const known = new Set(document.getAnimations());
      const look = () => {
        for (const a of document.getAnimations()) {
          if (known.has(a)) continue;
          known.add(a);
          const effect = a.effect as KeyframeEffect;
          const props = [...new Set(effect.getKeyframes().flatMap((frame) => Object.keys(frame)))]
            .filter((prop) => ['transform', 'translate', 'scale', 'rotate', 'clipPath', 'filter', 'backdropFilter', 'opacity'].includes(prop));
          // Colours may ease; of the rest, reduced motion keeps only a plain fade of at most 120 ms.
          const ms = Number(effect.getComputedTiming().endTime);
          if (props.some((prop) => prop !== 'opacity') || (props.length && ms > 120)) seen.add(`${effect.target?.getAttribute('class')} ${props.join()} ${ms}`);
        }
        requestAnimationFrame(look);
      };
      look();
      (window as unknown as { __moved: Set<string> }).__moved = seen;
    });
    await beta.click();
    await expect(page.getByRole('button', { name: /^世界线 β/ })).toBeVisible();
    await expect(page.getByRole('status', { name: '世界线跃迁：β' })).toHaveCount(0);
    // As long as the landing would play with motion on.
    await page.waitForTimeout(1700);
    expect(await page.evaluate(() => [...(window as unknown as { __moved: Set<string> }).__moved])).toEqual([]);
  });

  test.describe('with motion', () => {
    test.use({ reducedMotion: 'no-preference' });
    // Chromium's note on a software GPU being read back for the recording.
    test.beforeEach(({ console }) => console.allow(/GL Driver Message .*GPU stall due to ReadPixels/));

    for (const { from, key, to, target, session } of [
      { from: 'steins_gate', key: '跃迁至 β', to: 'β', target: '世界线 β', session: '观测笔记' },
      { from: 'beta', key: '跃迁至 SG', to: 'STEINS;GATE', target: '世界线 STEINS;GATE', session: '实验记录' },
    ] as const) {
      test(`streaming: the shift to ${to} lands, and the composer takes text at once`, async ({ page, app }) => {
        await app.enter('streaming', { worldline: from });
        await page.getByRole('button', { name: /^世界线 / }).click();
        await page.getByRole('button', { name: key }).click();
        const shift = page.getByRole('status', { name: `世界线跃迁：${to}` });
        await expect(shift).toBeVisible();
        // Whatever is still settling neither covers the composer nor holds it back. Read in the page the moment the
        // shift leaves: how long a click takes from out here says more about the machine than about the page.
        const composerAtLanding = await page.evaluate(() => new Promise((resolve) => {
          const look = () => {
            if (document.querySelector('[role="status"][aria-label^="世界线跃迁"]')) return;
            watch.disconnect();
            const composer = document.querySelector<HTMLTextAreaElement>('textarea[aria-label="输入消息"]')!;
            const box = composer.getBoundingClientRect();
            resolve({
              onTop: document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === composer,
              enabled: !composer.disabled,
            });
          };
          const watch = new MutationObserver(look);
          watch.observe(document.body, { childList: true, subtree: true });
          look();
        }));
        expect(composerAtLanding).toEqual({ onTop: true, enabled: true });
        await app.composer().click();
        await page.keyboard.type('到了');
        await expect(app.composer()).toHaveValue('到了');
        await expect(page.getByRole('button', { name: new RegExp(`^${target}`) })).toBeVisible();
        await expect(app.session(session)).toBeVisible();
      });
    }

    test('shift-failure: a refused shift comes back to the source worldline', async ({ page, app }) => {
      await app.enter('shift-failure');
      await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
      await page.getByRole('button', { name: '跃迁至 β' }).click();
      const shift = page.getByRole('status', { name: '世界线跃迁：β' });
      await expect(shift).toBeVisible();
      await expect(shift).toHaveCount(0, { timeout: 40_000 });
      await expect(page.getByRole('status').filter({ hasText: '世界线切换失败，已留在原来的世界线。请稍后再试。' })).toBeVisible();
      await expect(page.getByRole('button', { name: /^世界线 STEINS;GATE/ })).toBeVisible();
      await expect(app.session('实验记录')).toBeVisible();
      await expect(app.composer()).toBeEnabled();
    });
  });
});

test.describe('system pages', () => {
  test('update-available: the header flags the update, and About downloads and installs it', async ({ page, app }) => {
    await app.enter('update-available');
    await expect(page.getByRole('button', { name: '系统设置（有新版本）' })).toBeVisible();
    await app.openSystemPage(/^关于/);
    const update = page.getByRole('region', { name: '更新' });
    await expect(update).toContainText('新版本 0.2.0');
    await expect(update.getByRole('listitem')).toHaveCount(3);
    await update.getByRole('button', { name: '下载并安装' }).click();
    await expect(update.getByRole('status')).toHaveText('正在安装。AMADEUS 马上会关闭，装好后再打开即可。');
  });

  test('update-broken: a download that breaks says so and offers to try again', async ({ page, app }) => {
    await app.enter('update-broken');
    await app.openSystemPage(/^关于/);
    const update = page.getByRole('region', { name: '更新' });
    await update.getByRole('button', { name: '下载并安装' }).click();
    await expect(update.getByRole('alert')).toHaveText('下载没有完成。可以再试一次。');
    await expect(update.getByRole('button', { name: '重新下载' })).toBeEnabled();
  });

  test('05 data: backups, a new manual backup, export choices and where the data lives', async ({ page, app }) => {
    await app.enter('streaming');
    await app.openSystemPage(/^数据/);
    await expect(page.getByRole('heading', { name: '数据', level: 2 })).toBeVisible();
    const backups = page.getByRole('list', { name: '备份' }).getByRole('listitem');
    await expect(backups).toHaveCount(5);
    await expect(page.getByText('聊天里的图片和文件也在备份里，几份备份共用一份，占 6.00 MB。')).toBeVisible();
    await expect(backups.nth(1)).toContainText('缺 2 个图片或文件');
    await expect(backups.last()).toContainText('不能用来恢复，可直接删除');
    await page.getByRole('button', { name: '立即备份' }).click();
    await expect(backups).toHaveCount(6);
    await expect(backups.first()).toContainText('手动');
    await page.getByRole('button', { name: '清掉自动备份' }).click();
    const slip = page.getByRole('alertdialog', { name: '清掉自动备份？' });
    await expect(slip).toContainText('手动备份不受影响。');
    await slip.getByRole('button', { name: '清掉' }).click();
    await expect(page.getByText('已清掉 4 份自动备份。')).toBeVisible();
    await expect(backups).toHaveCount(2);
    for (const row of await backups.all()) await expect(row).toContainText('手动');
    await expect(page.getByRole('button', { name: '清掉自动备份' })).toBeDisabled();
    const kind = page.getByRole('radiogroup', { name: '导出内容' });
    await kind.getByRole('radio', { name: '记忆' }).check();
    await expect(kind.getByRole('radio', { name: '记忆' })).toBeChecked();
    const line = page.getByRole('radiogroup', { name: '导出哪条世界线' });
    await line.getByRole('radio', { name: 'β 线' }).check();
    await expect(line.getByRole('radio', { name: 'β 线' })).toBeChecked();
    await expect(page.getByRole('list', { name: '占用' }).getByRole('listitem').filter({ hasText: '合计' })).toContainText('1.80 GB');
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^返回对话/ }).click();
    await expect(page.getByRole('navigation', { name: '系统菜单' })).toHaveCount(0);
  });

  test('03 sound: a voice folder is imported and a line is played, and each miss says what to do next', async ({ page, app, console }) => {
    console.allow(/status of 409/, /status of 422/);
    await app.enter('streaming');
    await app.openSystemPage(/^声音/);
    const voice = page.getByRole('region', { name: '语音合成' });
    await expect(voice).toContainText('还没有');
    await voice.getByRole('button', { name: '听一句' }).click();
    await expect(voice).toContainText('还没有参考录音，先导入文件夹。');
    await voice.getByRole('textbox', { name: '文件夹' }).fill('D:\\missing');
    await voice.getByRole('button', { name: '导入' }).click();
    await expect(voice).toContainText('找不到这个文件夹。');
    await voice.getByRole('textbox', { name: '文件夹' }).fill('D:\\kurisu-voice');
    await voice.getByRole('button', { name: '导入' }).click();
    await expect(voice).toContainText('导入了 9 段录音。记下了声音模型。');
    await expect(voice).toContainText('9 / 9 种语气');
    await voice.getByRole('button', { name: '听一句' }).click();
    await expect(voice).toContainText('打开上面的「角色语音」');
  });

  test('model settings: the composer\'s model picker switches the model, and Connections lists the providers', async ({ page, app }) => {
    await app.enter('streaming');
    const picker = page.getByRole('button', { name: '模型', exact: true });
    await expect(picker).toContainText('deepseek-flash');
    await picker.click();
    const models = page.getByRole('listbox', { name: '模型' });
    await expect(models).toBeVisible();
    await models.getByRole('option', { name: 'Mock Chat' }).click();
    await expect(models).toHaveCount(0);
    await expect(picker).toContainText('Mock Chat');
    await app.send('换了模型以后');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText('别急着下结论，等下一次结果。');
    await expect(picker).toContainText('Mock Chat');

    await app.openSystemPage(/^连接/);
    const connected = page.getByRole('region', { name: /^已接入/ });
    await expect(connected.getByRole('listitem')).toHaveCount(1);
    await expect(connected).toContainText('当前');
    await expect(page.getByRole('region', { name: '添加' }).getByRole('button', { name: /^智谱 GLM/ })).toBeVisible();
    // Search is the pool of services in the order they are tried, none with a key yet; the model's own search is not open.
    const pool = page.getByRole('list', { name: '搜索服务（按顺序使用）' });
    await expect(pool.getByRole('listitem')).toHaveCount(4);
    await expect(pool.getByRole('button', { name: '填写密钥' })).toHaveCount(4);
    await expect(page.getByRole('button', { name: '免费额度用完后用 DeepSeek 搜索（按次计费）' })).toHaveAttribute('aria-pressed', 'false');
    await expect(page.getByRole('button', { name: '免费额度用完后用模型自带搜索（按次计费）' })).toHaveCount(0);
  });
  test('clearing a key asks once which model its conversations get, and they go on with that one', async ({ page, app }) => {
    await app.enter('streaming');
    await app.openSystemPage(/^连接/);
    await page.getByRole('region', { name: '添加' }).getByRole('button', { name: /^智谱 GLM/ }).click();
    const sheet = page.getByRole('dialog', { name: /接入 智谱 GLM/ });
    await sheet.getByRole('textbox', { name: /密钥/ }).fill('mock-key');
    await sheet.getByRole('button', { name: '下一步' }).click();
    await sheet.getByRole('button', { name: '试一下并接入' }).click();
    await sheet.getByRole('button', { name: '现在就用它' }).click();
    const picker = page.getByRole('button', { name: '模型', exact: true });
    const connected = page.getByRole('region', { name: /^已接入/ });
    await expect(connected.getByRole('button', { name: /^GLM/ })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(picker).toContainText('glm-5.3');
    await app.send('先用这个聊一句');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText('别急着下结论，等下一次结果。');

    await app.openSystemPage(/^连接/);
    await connected.getByRole('button', { name: /^GLM/ }).click();
    await connected.getByRole('button', { name: '清除', exact: true }).click();
    const dialog = page.getByRole('alertdialog', { name: '清除 GLM 的密钥？' });
    await dialog.getByRole('button', { name: '这些对话以后改用' }).click();
    await page.getByRole('option', { name: /^Mock DeepSeek/ }).click();
    await expect(dialog.getByText(/之前的内容会发给「Mock DeepSeek/)).toBeVisible();
    await dialog.getByRole('button', { name: '清除密钥' }).click();
    await expect(connected.getByRole('listitem')).toHaveCount(1);

    await page.keyboard.press('Escape');
    await expect(picker).toContainText('Mock Chat');
    await expect(page.getByText(/还没有.*密钥/)).toHaveCount(0);
    await app.send('换了模型以后');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText('别急着下结论，等下一次结果。');
  });

  test('signing in with ChatGPT: the browser asks, the plan answers, and signing out leaves the other connection', async ({ page, app, console }) => {
    console.allow(/409/); // The composer asks for the models once more while the account is leaving.
    await app.enter('streaming');
    await app.openSystemPage(/^连接/);
    await page.getByRole('region', { name: '添加' }).getByRole('button', { name: /^ChatGPT/ }).click();
    const sheet = page.getByRole('dialog', { name: 'ChatGPT' });
    await expect(sheet.getByText(/背后要多发几次请求/)).toBeVisible();
    await sheet.getByRole('button', { name: '用 ChatGPT 登录' }).click();
    await expect(sheet.getByRole('status')).toHaveText('在浏览器里登录并同意，然后回到这里。');
    await sheet.getByRole('button', { name: '取消登录' }).click();
    await sheet.getByRole('button', { name: '用 ChatGPT 登录' }).click();
    await expect(sheet.getByRole('status')).toHaveText('已登录 mock@example.invalid。');
    await sheet.getByRole('button', { name: '现在就用它' }).click();
    const connected = page.getByRole('region', { name: /^已接入/ });
    const row = connected.getByRole('listitem').filter({ hasText: 'ChatGPT' }).first();
    await expect(row).toContainText('当前');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('button', { name: '模型', exact: true })).toContainText('gpt-6.2-sol');
    await app.send('用套餐聊一句');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText('别急着下结论，等下一次结果。');

    await app.openSystemPage(/^连接/);
    await connected.getByRole('button', { name: /^ChatGPT/ }).click();
    await expect(row).toContainText('mock@example.invalid');
    await connected.getByRole('button', { name: '退出登录' }).click();
    const leaving = page.getByRole('alertdialog', { name: '退出 ChatGPT？' });
    await leaving.getByRole('button', { name: '退出登录' }).click();
    await expect(row).toContainText('没登录');
    await expect(connected.getByRole('button', { name: /^Mock DeepSeek/ })).toBeVisible();
    await connected.getByRole('button', { name: '登录', exact: true }).click();
    await expect(sheet.getByRole('button', { name: '用 mock@example.invalid 登录' })).toBeVisible();
    await expect(sheet.getByRole('button', { name: '换一个账号' })).toBeVisible();
  });

  test('an explicit lookup: without a source the reply offers one to turn on; with a key it footnotes its sources, links only http(s)', async ({ page, app }) => {
    await app.enter('streaming');
    await app.send('帮我搜一下今天的新闻');
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply.getByRole('note')).toContainText('这次没能联网：没有能用的搜索服务。');
    await expect(reply.getByRole('button', { name: '开启 DeepSeek 搜索' })).toBeVisible();
    await reply.getByRole('button', { name: '开启 Tavily 免密钥搜索' }).click();
    await expect(reply.getByRole('note')).toHaveText('已经开启，再问她一次就会去查。');
    await app.send('那再搜一下');
    await expect(page.getByRole('button', { name: /^查了 2 个来源.*经 Tavily/ })).toBeVisible();

    await app.openSystemPage(/^连接/);
    const pool = page.getByRole('list', { name: '搜索服务（按顺序使用）' });
    await pool.getByRole('listitem').filter({ hasText: 'Exa' }).getByRole('button', { name: '填写密钥' }).click();
    await page.getByLabel('Exa 密钥').fill('exa-journey-key');
    await page.getByRole('button', { name: '保存' }).click();
    await expect(pool.locator('[aria-current="true"]')).toContainText('Exa');
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^返回对话/ }).click();

    await app.send('再搜一下今天的新闻');
    const note = page.getByRole('button', { name: /^查了 2 个来源.*经 Exa/ });
    await expect(note).toBeVisible();
    await note.click();
    const sources = page.getByRole('list', { name: /^查到的来源：/ }).last();
    await expect(sources.getByRole('link')).toHaveCount(1);
    await expect(sources.getByRole('link')).toHaveText('示例来源：公开资料一则');
    await expect(sources.getByText('只给文字的来源')).toBeVisible();
  });

  test('keyboard focus: SystemMenu moves and restores focus, and modal dialogs trap Tab and Shift+Tab', async ({ page, app }) => {
    await app.enter('streaming');

    const systemButton = page.getByRole('button', { name: /^系统设置/ });
    await systemButton.click();
    const menuNav = page.getByRole('navigation', { name: '系统菜单' });
    await expect(menuNav).toBeVisible();
    await expect(menuNav.locator('[aria-current="page"]')).toBeFocused();

    await page.keyboard.press('Escape');
    await expect(menuNav).toHaveCount(0);
    await expect(systemButton).toBeFocused();

    await app.openSystemPage(/^数据/);
    await page.getByRole('button', { name: '清掉自动备份' }).click();
    const alertDialog = page.getByRole('alertdialog', { name: '清掉自动备份？' });
    await expect(alertDialog).toBeVisible();
    const cancelBtn = alertDialog.getByRole('button', { name: '取消' });
    const confirmBtn = alertDialog.getByRole('button', { name: '清掉' });
    await expect(cancelBtn).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(confirmBtn).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(cancelBtn).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(alertDialog).toHaveCount(0);

    await menuNav.getByRole('button', { name: /^连接/ }).click();
    await page.getByRole('region', { name: '添加' }).getByRole('button', { name: /^智谱 GLM/ }).click();
    const sheet = page.getByRole('dialog', { name: /接入 智谱 GLM/ });
    await expect(sheet).toBeVisible();
    const sheetClose = sheet.getByRole('button', { name: '关闭' });
    const sheetCancel = sheet.getByRole('button', { name: '取消' });
    await sheetClose.focus();
    await page.keyboard.press('Shift+Tab');
    await expect(sheetCancel).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(sheetClose).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(sheet).toHaveCount(0);
  });

  test('voice input: with DeepSeek listening, the model on this machine can still be fetched and takes over', async ({ page, app }) => {
    await app.enter('streaming');
    await app.openSystemPage(/^连接/);
    const voice = page.getByRole('region', { name: '语音输入' });
    const inUse = voice.locator('[aria-current="true"]');
    await voice.getByRole('button', { name: '本机识别用不了时用 DeepSeek 转写（按秒计费）' }).click();
    await expect(inUse).toContainText('DeepSeek 转写');

    await voice.getByRole('button', { name: '下载模型' }).click();
    await expect(voice.getByRole('status')).toContainText('下载中');
    await expect(inUse).toContainText('本机识别');
    await expect(inUse).toContainText('录音不出这台电脑');
  });

  test('checking an asset pack shows its pictures at a size you can make out, each with its name', async ({ page, app }) => {
    await app.enter('streaming');
    await app.openSystemPage(/^角色与对话/);
    const pack = page.getByRole('region', { name: '原版素材包' });
    await pack.getByRole('button', { name: '手动输入路径' }).click();
    await pack.getByRole('textbox').fill('D:\\pack.zip');
    await pack.getByRole('button', { name: '检查素材' }).click();
    const picture = pack.getByRole('img', { name: '开心' });
    await picture.scrollIntoViewIfNeeded();
    expect((await picture.boundingBox())!.width).toBeGreaterThan(60);
    const name = pack.getByText('开心', { exact: true });
    expect(await name.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  });

  test('a wide window keeps the search fallbacks in rows: name and price on one line, what it sends below', async ({ page, app }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await app.enter('streaming');
    await app.openSystemPage(/^连接/);
    const search = page.getByRole('region', { name: '联网搜索' });
    const box = async (text: string | RegExp) => (await search.getByText(text, { exact: true }).boundingBox())!;
    const [name, price, sends] = [await box('DeepSeek 搜索'), await box('按次计费'), await box(/^搜索词和要读的网址会发给 DeepSeek/)];
    expect(price.width).toBeGreaterThan(price.height);
    expect(price.x).toBeGreaterThan(name.x + name.width);
    expect(sends.y).toBeGreaterThanOrEqual(price.y + price.height);
    expect(sends.x).toBeCloseTo(name.x, 0);
  });

  test('the provider list scrolls under its search and filters, down to its last entry', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await app.enter('streaming');
    await app.openSystemPage(/^连接/);
    await page.getByRole('button', { name: /^全部服务商/ }).click();
    const list = page.getByRole('dialog', { name: '全部服务商' });
    const search = list.getByRole('searchbox', { name: '搜索服务商' });
    const before = (await search.boundingBox())!;
    const last = list.getByRole('button', { name: /^其他 OpenAI 兼容服务/ });
    await expect(last).not.toBeInViewport();
    await list.getByRole('button', { name: /^DeepSeek/ }).hover();
    await page.mouse.wheel(0, 6000);
    await expect(last).toBeInViewport({ ratio: 1 });
    expect((await search.boundingBox())!.y).toBe(before.y);
    await list.getByRole('radio', { name: '本机' }).click();
    await expect(list.getByRole('radio', { name: '本机' })).toBeChecked();
    await expect(list.getByRole('button', { name: /^Ollama/ })).toBeInViewport();
  });
});
