import { expect, test } from './support/fixtures';

const REPLY_JA = '接続は安定しているわ。まず、観測したことを一つずつ記録しましょう。結論を急がずに、次の結果を待つの。';
const REPLY_ZH = '连接很稳定。先把观测到的事情逐一记下来吧。别急着下结论，等下一次结果。';

test.describe('chat', () => {
  test('streaming: a draft message gets a sentence-by-sentence bilingual reply and becomes a session', async ({ page, app }) => {
    // Every state the reply passes through is noted in the page as it renders, so a busy machine that polls late
    // still sees the in-between states a person would have seen.
    await page.addInitScript(() => {
      const seen: { reply: string; stop: boolean }[] = [];
      (window as unknown as { __reply: typeof seen }).__reply = seen;
      new MutationObserver(() => {
        const reply = [...document.querySelectorAll('article')].filter((item) => item.textContent?.includes('KURISU')).at(-1);
        if (!reply) return;
        const state = { reply: reply.textContent ?? '', stop: Boolean(document.querySelector('button[aria-label="停止回复（Esc）"]')) };
        if (seen.at(-1)?.reply !== state.reply || seen.at(-1)?.stop !== state.stop) seen.push(state);
      }).observe(document, { subtree: true, childList: true, characterData: true, attributes: true });
    });
    await app.enter('streaming');
    await expect(page.getByRole('heading', { name: '要聊点什么？' })).toBeVisible();
    await app.send('记录本次视觉走查');
    await expect(app.line('记录本次视觉走查')).toBeVisible();
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText(REPLY_ZH);
    // The first sentence pair arrived before the rest, with the send key offering to stop: the reply visibly grew.
    const states = await page.evaluate(() => (window as unknown as { __reply: { reply: string; stop: boolean }[] }).__reply);
    expect(states.some((state) => state.stop && state.reply.includes('连接很稳定。') && !state.reply.includes('别急着下结论'))).toBe(true);
    await expect(reply.getByText(REPLY_JA)).toHaveAttribute('lang', 'ja');
    await expect(page.getByRole('button', { name: '发送' })).toBeVisible();
    await expect(app.composer()).toHaveValue('');
  });

  test('slice: the thinking pause shows before a four-sentence reply', async ({ page, app }) => {
    await app.enter('slice');
    await app.send('继续');
    const presence = page.getByRole('status').filter({ hasText: /^(思考中|聆听中)$/ });
    await expect(presence).toHaveText('思考中');
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).last();
    await expect(reply).toContainText('……空调又停了？');
    await expect(reply).toContainText('感冒了我也不会照顾你。');
    await expect(presence).toHaveText('聆听中');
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
    await expect(page.getByRole('alert').first()).toHaveText(/模拟通道离线。/);
    await expect(app.composer()).toBeDisabled();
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
});
