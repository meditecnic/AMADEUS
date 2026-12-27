import type { Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

const REPLY_JA = '接続は安定しているわ。まず、観測したことを一つずつ記録しましょう。結論を急がずに、次の結果を待つの。';
const REPLY_ZH = '连接很稳定。先把观测到的事情逐一记下来吧。别急着下结论，等下一次结果。';
const SECOND_ZH = '先把观测到的事情逐一记下来吧。';

test.describe('chat', () => {
  test('streaming: a draft reply grows sentence by sentence, Stop ends it there, and the next line gets a full bilingual reply', async ({ page, app }) => {
    await app.enter('streaming');
    await expect(page.getByRole('heading', { name: '要聊点什么？' })).toBeVisible();
    // [MOCK_PAUSE] holds the reply after its first sentence, so the half-way state stays on screen.
    await app.send('记录本次视觉走查 [MOCK_PAUSE]');
    await expect(app.line('记录本次视觉走查')).toBeVisible();
    const stopped = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(stopped.getByText('连接很稳定。', { exact: true })).toBeVisible();
    await expect(stopped).not.toContainText(SECOND_ZH);
    const stop = page.getByRole('button', { name: '停止回复（Esc）' });
    await expect(stop).toBeVisible();
    await expect(stop).toBeEnabled();
    await stop.click();
    await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
    // The draft became a session of its own.
    await expect(app.session('新会话')).toBeVisible();
    // What she had said stays, and the end of it says that you stopped it.
    await expect(stopped).toContainText('连接很稳定。');
    await expect(stopped.getByRole('note')).toHaveText('没说完：你按了停止。');

    // The next line is answered only after the stopped reply would have gone on: had Stop not ended it, its
    // remaining sentences would arrive first, in the reply above.
    await app.send('停下之后再问一句');
    await expect(app.line('停下之后再问一句')).toBeVisible();
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText(REPLY_ZH, { timeout: 30_000 });
    await expect(reply.getByText(REPLY_JA)).toHaveAttribute('lang', 'ja');
    await expect(app.line(SECOND_ZH)).toHaveCount(1);
    await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
    await expect(app.composer()).toHaveValue('');
  });

  test('streaming: her sentence is there before its Chinese and keeps its place when that comes; after Stop none comes', async ({ page, app }) => {
    await app.enter('streaming');
    // One sentence, a long pause, and Chinese that takes its time.
    await app.send('第一句 [MOCK_PAUSE] [MOCK_LATE_ZH]');
    const words = page.getByText('接続は安定しているわ。', { exact: true });
    await expect(words).toBeVisible();
    await expect(page.getByText('连接很稳定。', { exact: true })).toHaveCount(0);
    // The line settles in once; from there on nothing moves it.
    await page.waitForTimeout(1_000);
    const before = await words.boundingBox();
    await expect(page.getByText('连接很稳定。', { exact: true })).toBeVisible();
    expect(await words.boundingBox()).toEqual(before);
    await page.keyboard.press('Escape');

    await app.send('第二句 [MOCK_PAUSE] [MOCK_LATE_ZH]');
    await expect(words).toHaveCount(2);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('note')).toHaveCount(2);
    await page.waitForTimeout(4_500);
    await expect(page.getByText('连接很稳定。', { exact: true })).toHaveCount(1);
    await expect(page.getByText('未译')).toHaveCount(0);
  });

  test('streaming: a reply cut off at the length limit says so, still does after a restart, and goes on when asked', async ({ page, app }) => {
    await app.enter('streaming');
    await app.send('讲得长一点 [MOCK_LIMIT]');
    const cut = page.getByRole('article').filter({ hasText: '没说完：到了单次回复的长度上限。' });
    await expect(cut).toContainText('连接很稳定。');

    await app.enter('streaming');
    await app.session('新会话').click();
    await expect(cut).toContainText('连接很稳定。');
    await cut.getByRole('button', { name: '接着说' }).click();
    await expect(app.line('接着说')).toBeVisible();
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText(REPLY_ZH);
    await expect(cut).toHaveCount(1);
    await expect(page.getByRole('button', { name: '接着说' })).toHaveCount(0);
  });

  test('streaming: a question without a reply keeps the reason and the ways out when you leave and come back', async ({ page, app }) => {
    await app.enter('streaming');
    await app.send('在吗 [MOCK_BALANCE]');
    const reason = page.getByRole('note').filter({ hasText: '没有回复：服务商账户余额不足' });
    await expect(reason).toBeVisible();
    await expect(page.getByText('KURISU', { exact: true })).toHaveCount(0);

    await app.session('实验记录').click();
    await expect(reason).toHaveCount(0);
    await app.session('新会话').click();
    await expect(reason).toBeVisible();
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route((url) => url.pathname.endsWith('/regenerate'), async (route) => {
      await held;
      await route.fallback();
    }, { times: 1 });
    try {
      await page.getByRole('button', { name: '再试一次' }).click();
      await expect(page.getByText('正在重新生成…', { exact: true })).toBeVisible();
    } finally {
      release();
    }
    await expect(page.getByRole('button', { name: '再试一次' })).toBeVisible();
    await expect(reason).toHaveCount(1);
    await page.getByRole('button', { name: '打开连接' }).click();
    await expect(page.getByRole('navigation', { name: '系统菜单' })).toBeVisible();
  });

  test('slice: the thinking pause shows before a four-sentence reply', async ({ page, app }) => {
    await app.enter('slice');
    await app.send('继续');
    const thinking = page.getByRole('status').filter({ hasText: /^思考中$/ });
    await expect(thinking).toHaveCount(1);
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText('……空调又停了？');
    await expect(reply).toContainText('感冒了我也不会照顾你。');
    await expect(thinking).toHaveCount(0);
  });

  test('empty: an empty library still sends from the draft and lists the new session', async ({ page, app }) => {
    await app.enter('empty');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    await expect(sidebar.getByRole('article')).toHaveCount(0);
    await app.send('第一句');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText(REPLY_ZH);
    await expect(sidebar.getByRole('article')).toHaveCount(1);
  });

  test('workstation-long: long session titles, a long model list and a long history stay usable', async ({ page, app }) => {
    await app.enter('workstation-long');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    await expect(sidebar.getByRole('article')).toHaveCount(16);
    await page.getByRole('button', { name: '模型', exact: true }).click();
    const models = page.getByRole('listbox', { name: '模型' });
    await expect(models.getByRole('option')).toHaveCount(13);
    await expect(models.getByRole('option', { name: '本地观测模型 11 · 双语推理与长上下文预览' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(models).toHaveCount(0);
    await app.session('steins_gate · 长标题观测档案：多次实验条件、双语记录与下一轮模型核对').click();
    await expect(app.line('记录 1：请核对这一次的观测与实验条件。')).toBeVisible();
    await expect(page.getByRole('button', { name: '模型', exact: true })).toContainText('本地观测模型 3 · 双语推理与长上下文预览');
    await app.send('长回复验收');
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(page.getByRole('button', { name: '发送' })).toBeVisible({ timeout: 30_000 });
    await expect(reply).toBeVisible();
    await expect(app.composer()).toBeEnabled();
  });

  test('ready-delay: the composer waits for the session to be ready', async ({ page, app }) => {
    await app.open('ready-delay');
    await app.submitLogin();
    await expect(page.getByRole('heading', { name: '正在接通' })).toBeVisible();
    await expect(app.composer()).toBeDisabled();
    await expect(page.getByRole('status').filter({ hasText: /^连接中$/ })).toBeVisible();
    await expect(page.getByRole('heading', { name: '要聊点什么？' })).toBeVisible();
    await expect(app.composer()).toBeEnabled();
  });

  test('workstation-long: the wheel scrolls the conversation from the empty space on either side of it', async ({ page, app }) => {
    await page.setViewportSize({ width: 1720, height: 460 });
    await app.enter('workstation-long');
    await app.session('steins_gate · 长标题观测档案：多次实验条件、双语记录与下一轮模型核对').click();
    await expect(app.line('记录 1：请核对这一次的观测与实验条件。')).toBeAttached();
    const last = page.getByRole('article').last();
    await expect(last).toBeInViewport();
    const column = (await app.composer().boundingBox())!;
    const sidebar = (await page.getByRole('navigation', { name: '会话' }).boundingBox())!;
    const left = (sidebar.x + sidebar.width + column.x) / 2;
    // Between the reading column and her stage.
    const right = column.x + column.width + 40;
    for (const x of [left, right]) {
      await page.mouse.move(x, 180);
      await page.mouse.wheel(0, -3000);
      await expect(last).not.toBeInViewport();
      await page.mouse.wheel(0, 6000);
      await expect(last).toBeInViewport();
    }
  });

  test('transport-close: a dropped connection says it is reconnecting and comes back', async ({ page, app }) => {
    await app.enter('transport-close');
    await expect(page.getByText(/连接中断，正在自动重连（1\/5）/)).toBeVisible();
    await expect(app.composer()).toBeDisabled();
    await expect(page.getByRole('heading', { name: '要聊点什么？' })).toBeVisible();
    await expect(app.composer()).toBeEnabled();
  });

  test('offline: a rejected session says so and keeps the composer closed', async ({ page, app }) => {
    await app.open('offline');
    await app.submitLogin();
    await expect(page.getByRole('status').filter({ hasText: '未连接 · 会话被拒绝' })).toBeVisible();
    // Trying again meets the same failure: it is still said once, and the ways out stand under it.
    const failure = page.getByRole('alert').filter({ hasText: '模拟通道离线。' });
    await expect(failure).toHaveCount(1);
    await page.getByRole('button', { name: '重新连接' }).click();
    await expect(page.getByRole('status').filter({ hasText: '未连接 · 会话被拒绝' })).toBeVisible();
    await expect(failure).toHaveCount(1);
    await expect(app.composer()).toBeDisabled();
    await page.getByRole('button', { name: '打开连接' }).click();
    await expect(page.getByRole('heading', { name: '连接' })).toBeVisible();
  });

  test('streaming: a line sent into her reply ends it where she was, and she answers the line', async ({ page, app }) => {
    await app.enter('streaming');
    await app.send('第一句 [MOCK_PAUSE]');
    const first = page.getByRole('article').filter({ hasText: 'KURISU' }).first();
    await expect(first).toContainText('连接很稳定。');
    await app.cutIn('第二句');
    await expect(app.composer()).toHaveValue('');
    await expect(app.line('第二句')).toHaveCount(1);
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText(REPLY_ZH, { timeout: 5_000 });
    // Nothing of the first reply comes after all, and nothing calls it unfinished: the person's line says why.
    await expect(first).not.toContainText(SECOND_ZH);
    await expect(page.getByRole('note')).toHaveCount(0);

    // It is the same after a restart.
    await app.enter('streaming');
    await app.session('新会话').click();
    await expect(first).toContainText('连接很稳定。');
    await expect(first).not.toContainText(SECOND_ZH);
    await expect(app.line('第二句')).toHaveCount(1);
    await expect(page.getByRole('note')).toHaveCount(0);
  });

  test('streaming: a line sent before she has said a word leaves no empty reply behind', async ({ page, app }) => {
    await app.enter('streaming');
    await app.send('第一句 [MOCK_SLOW]');
    await expect(page.getByRole('button', { name: '停止回复（Esc）' })).toBeVisible();
    await app.cutIn('第二句');
    await expect(page.getByRole('article').filter({ hasText: REPLY_ZH })).toHaveCount(1);
    await expect(app.line('第一句')).toHaveCount(1);
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' })).toHaveCount(1);
  });

  async function listen(page: Page) {
    await page.addInitScript(() => {
      localStorage.setItem('amadeus_pc_enable_tts', 'true');
      // Every segment of her voice, by how long it is and when it was left off.
      const heard: Array<{ seconds: number; from: number; to?: number }> = [];
      Object.assign(window, { heard });
      const start = AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start = function play(...args) {
        const seconds = this.buffer?.duration ?? 0;
        if (seconds > 0.5) {
          const part = { seconds, from: performance.now(), to: undefined as number | undefined };
          heard.push(part);
          this.addEventListener('ended', () => { part.to = performance.now(); });
        }
        return start.apply(this, args);
      };
    });
    const heard = () => page.evaluate(() => (window as unknown as { heard: Array<{ seconds: number; from: number; to?: number }> }).heard);
    const until = (count: number) => page.waitForFunction((n) => (window as unknown as { heard: unknown[] }).heard.length >= n, count, { timeout: 12000 });

    return { heard, until };
  }

  test('spoken-aloud: returning from Memory and another chat follows the voice once', async ({ page, app }) => {
    const { heard, until } = await listen(page);
    await app.enter('spoken-aloud');
    await app.send('听完整段');
    await until(1);
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText('连接很稳定。');
    await page.getByRole('button', { name: 'MEMORY' }).click();
    await expect(page.getByRole('region', { name: 'Memory Space' })).toBeVisible();
    await page.getByRole('button', { name: '回到对话' }).click();
    await until(2);
    await expect(reply).toContainText(SECOND_ZH);
    await app.session('实验记录').click();
    await expect(app.line('记录很顺利。')).toBeVisible();
    await expect(app.line(SECOND_ZH)).toHaveCount(0);
    await app.session('新会话').click();
    await expect(reply).toContainText(SECOND_ZH);
    const during = await reply.innerText();
    const count = (await heard()).length;
    await until(3);
    await expect(reply).toContainText(REPLY_ZH);
    await expect.poll(async () => (await heard())[2].to).toBeTruthy();
    expect(count).toBe(2);
    expect(during).not.toContain('别急着下结论');
    expect(await heard()).toHaveLength(3);
    await expect(app.line('听完整段')).toHaveCount(1);
  });

  test('spoken-aloud: left by New and come back to, she is not read ahead of what she has said', async ({ page, app }) => {
    const { heard, until } = await listen(page);
    await app.enter('spoken-aloud');
    await app.send('听完整段');
    await until(2);
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText(SECOND_ZH);
    await page.getByRole('navigation', { name: '会话' }).getByRole('button', { name: '新建会话' }).click();
    await expect(app.line(SECOND_ZH)).toHaveCount(0);
    await app.session('新会话').click();
    await expect(reply).toContainText(SECOND_ZH);
    const during = await reply.innerText();
    const count = (await heard()).length;
    await until(3);
    await expect(reply).toContainText(REPLY_ZH);
    await expect.poll(async () => (await heard())[2].to).toBeTruthy();
    expect(count).toBe(2);
    expect(during).not.toContain('别急着下结论');
    expect(await heard()).toHaveLength(3);
    await expect(app.line('听完整段')).toHaveCount(1);
  });

  const SENTENCES = [
    ['接続は安定しているわ。', '连接很稳定。'],
    ['まず、観測したことを一つずつ記録しましょう。', SECOND_ZH],
    ['結論を急がずに、次の結果を待つの。', '别急着下结论，等下一次结果。'],
  ];
  const LEFT = {
    'as her first sentence begins': { line: '听完整段', before: 1, after: 2 },
    // [MOCK_PAUSE] keeps the second sentence back until long after the first has been heard.
    'between her first sentence and the second': { line: '听完整段 [MOCK_PAUSE]', before: 1, after: 1 },
  };
  for (const [when, { line, before, after }] of Object.entries(LEFT)) for (const way of ['New', 'the list']) {
    test(`spoken-aloud: left ${when}, by ${way}: what she has said is there, once, and the rest comes as she says it`, async ({ page, app }) => {
      const { heard, until } = await listen(page);
      const over = (clip: number) => expect.poll(async () => (await heard())[clip].to, { timeout: 9_000 }).toBeTruthy();
      const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
      /** How many times each sentence stands in her reply, in Japanese and in Chinese. */
      const read = async () => {
        const text = await reply.innerText();
        return SENTENCES.map((sentence) => sentence.map((words) => text.split(words).length - 1));
      };
      const said = (count: number) => SENTENCES.map((_, i) => (i < count ? [1, 1] : [0, 0]));
      const leave = async () => {
        if (way === 'New') await page.getByRole('navigation', { name: '会话' }).getByRole('button', { name: '新建会话' }).click();
        else await app.session('实验记录').click();
        await expect(app.line(SENTENCES[0][0])).toHaveCount(0);
      };
      await app.enter('spoken-aloud');
      await app.send(line);
      await until(before);
      if (after === before) await over(0);
      await leave();
      await until(after);
      await app.session('新会话').click();
      await expect.poll(read).toEqual(said(after));
      expect(await heard()).toHaveLength(after);

      // In front of you she goes on, a sentence at a time.
      await until(after + 1);
      await expect.poll(read).toEqual(said(after + 1));
      expect(await heard()).toHaveLength(after + 1);

      // Left again and come back to when she is through, nothing is said twice.
      await leave();
      await until(3);
      await over(2);
      await app.session('新会话').click();
      await expect.poll(read).toEqual(said(3));
      await page.waitForTimeout(600);
      expect(await heard()).toHaveLength(3);
      await expect(app.line('听完整段')).toHaveCount(1);
      await expect(app.conversation('新会话')).not.toContainText('说话中');
    });
  }

  test('spoken-aloud: she ends the sentence she is saying, and the rest of it is never heard', async ({ page, app }) => {
    const { heard, until } = await listen(page);
    await app.enter('spoken-aloud');
    await app.send('第一句');
    await until(1);
    await app.cutIn('第二句');
    await until(2);
    const [first, second] = await heard();
    // Played to its end, and what follows it is the first sentence of the new reply, not the second of the old one.
    expect(first.to! - first.from).toBeGreaterThan(first.seconds * 1000 - 150);
    expect(second.seconds).toBeCloseTo(first.seconds, 1);

    // Esc is at once, also when only her voice is left.
    await until(4);
    await expect(page.getByRole('article').filter({ hasText: REPLY_ZH })).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('button', { name: '停止回复（Esc）' })).toHaveCount(0);
    await expect.poll(async () => (await heard())[3].to).toBeTruthy();
    const last = (await heard())[3];
    expect(last.to! - last.from).toBeLessThan(last.seconds * 1000 - 300);
  });

  test('error: a failed session list offers a retry, and a failed send shows a recoverable error', async ({ page, app, console }) => {
    console.allow(/status of 503/, /Conversation synchronization failed/);
    await app.enter('error');
    const failure = page.getByRole('navigation', { name: '会话' }).getByRole('status');
    await expect(failure).toHaveText(/会话列表加载失败/);
    await failure.getByRole('button', { name: '重试' }).click();
    await expect(failure).toHaveText(/会话列表加载失败/);
    await app.send('你好');
    await expect(page.getByRole('alert')).toHaveText(/实验通道暂时不可用，请稍后重试。/);
    await expect(app.composer()).toBeEnabled();
  });

  test('her voice line: a drag sets the volume, a click mutes, and reaching for it again lets her speak', async ({ page, app }) => {
    await app.enter('streaming');
    const line = page.getByRole('slider', { name: '角色语音音量' });
    const box = (await line.boundingBox())!;
    const at = (share: number) => [box.x + box.width * share, box.y + box.height / 2] as const;
    const drag = async (from: number, to: number) => {
      await page.mouse.move(...at(from));
      await page.mouse.down();
      await page.mouse.move(...at(to), { steps: 5 });
      await page.mouse.up();
    };
    await drag(0.9, 0.4);
    await expect(line).toHaveAttribute('aria-valuetext', '40%');
    await page.mouse.click(...at(0.8));
    await expect(line).toHaveAttribute('aria-valuetext', '静音（40%）');
    await drag(0.4, 0.7);
    await expect(line).toHaveAttribute('aria-valuetext', '70%');
  });

  test('she goes on speaking when you leave: the list and her corner say where, one press goes back, another stops her', async ({ page, app }) => {
    await app.enter('rollback');
    await app.session('回滚忙态验证').click();
    await app.line('最初的前提原样保留。').hover();
    await app.line('最初的前提原样保留。').getByRole('button', { name: '消息操作' }).click();
    await page.getByRole('menuitem', { name: '重播' }).click();
    const presence = page.getByRole('status').filter({ hasText: '说话中' });
    await expect(presence).toBeVisible();

    const back = page.getByRole('button', { name: '在「回滚忙态验证」里说话' });
    await app.session('回滚旅程主会话').click();
    await expect(back).toBeVisible();
    await expect(app.conversation('回滚忙态验证')).toContainText('说话中');
    await back.click();
    await expect(app.line('最初的前提原样保留。')).toBeVisible();
    await expect(back).toHaveCount(0);
    await expect(presence).toBeVisible();

    await app.session('回滚旅程主会话').click();
    await expect(back).toBeVisible();
    await page.getByRole('button', { name: '停止本句' }).click();
    await expect(back).toHaveCount(0);
    await expect(app.conversation('回滚忙态验证')).not.toContainText('说话中');
  });
});
