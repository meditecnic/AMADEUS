import { expect, test } from './support/fixtures';

const FULL_REPLY = '接続は安定しているわ。まず、観測したことを一つずつ記録しましょう。結論を急がずに、次の結果を待つの。';

test.describe('session list', () => {
  test('session-list: create, open, rename, pin, search, clear and delete sessions', async ({ page, app }) => {
    await app.enter('session-list');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    const rows = sidebar.getByRole('article');
    await expect(rows).toHaveCount(1);

    const create = sidebar.getByRole('button', { name: '新建会话' });
    await create.hover();
    await expect(create).toContainText('No.02');
    await create.click();
    // A blank page is no conversation: nothing joins the list, and the number stays for the one it will be.
    await expect(create).toHaveAttribute('aria-current', 'page');
    await expect(app.composer()).toBeFocused();
    await expect(rows).toHaveCount(1);

    await app.session('实验记录').click();
    await expect(create).not.toHaveAttribute('aria-current', 'page');
    await expect(app.line('今天的实验进展如何？')).toBeVisible();
    await expect(app.line('记录很顺利。')).toBeVisible();

    await sidebar.getByRole('button', { name: '会话操作 实验记录' }).click();
    await page.getByRole('menuitem', { name: '重命名 实验记录' }).click();
    const title = sidebar.getByRole('textbox', { name: '会话标题' });
    await expect(title).toHaveValue('实验记录');
    await title.fill('第二次实验记录');
    await title.press('Enter');
    await expect(app.session('第二次实验记录')).toBeVisible();

    await sidebar.getByRole('button', { name: '会话操作 第二次实验记录' }).click();
    await page.getByRole('menuitem', { name: '置顶 第二次实验记录' }).click();
    await expect(sidebar.getByRole('button', { name: /已置顶 第二次实验记录$/ })).toBeVisible();

    const search = sidebar.getByRole('textbox', { name: '搜索会话' });
    await search.fill('第二次');
    await expect(rows).toHaveCount(1);
    await search.fill('不存在的会话');
    await expect(sidebar.getByText('没有匹配的会话')).toBeVisible();
    await sidebar.getByRole('button', { name: '清除搜索' }).click();
    await expect(search).toHaveValue('');
    await expect(rows).toHaveCount(1);

    await sidebar.getByRole('button', { name: '会话操作 第二次实验记录' }).click();
    await page.getByRole('menuitem', { name: '清空 第二次实验记录' }).click();
    const clear = page.getByRole('alertdialog', { name: '清空聊天记录？' });
    await expect(clear).toContainText('「第二次实验记录」的聊天记录会清空。');
    await clear.getByRole('button', { name: '清空会话内容' }).click();
    await expect(clear).toHaveCount(0);
    await expect(app.line('今天的实验进展如何？')).toHaveCount(0);
    await expect(app.session('第二次实验记录')).toBeVisible();

    await sidebar.getByRole('button', { name: '会话操作 第二次实验记录' }).click();
    await page.getByRole('menuitem', { name: '删除 第二次实验记录' }).click();
    const remove = page.getByRole('alertdialog', { name: '删除这段对话？' });
    await remove.getByRole('button', { name: '取消' }).click();
    await expect(app.session('第二次实验记录')).toBeVisible();
    await sidebar.getByRole('button', { name: '会话操作 第二次实验记录' }).click();
    await page.getByRole('menuitem', { name: '删除 第二次实验记录' }).click();
    await remove.getByRole('button', { name: '删除会话' }).click();
    await expect(app.session('第二次实验记录')).toHaveCount(0);
    await expect(rows).toHaveCount(0);
  });

  test('who speaks is seen and changed before the first line, which begins the conversation, and coming back opens what was left', async ({ page, app }) => {
    await app.enter('session-list');
    const as = (name: string) => page.getByRole('radiogroup', { name: '以谁的身份说话' }).getByRole('radio', { name });
    const sidebar = page.getByRole('navigation', { name: '会话' });
    const rows = sidebar.getByRole('article');
    await expect(as('OKABE')).toBeChecked();
    await app.composer().fill('今天买到一把很顺手的伞');
    await as('SELF').check();
    await expect(app.composer()).toHaveValue('今天买到一把很顺手的伞');
    await expect(rows).toHaveCount(1);
    await app.composer().press('Enter');
    await expect(app.line('今天买到一把很顺手的伞')).toBeVisible();
    // From here on the line says who spoke, and the conversation keeps it.
    await expect(page.getByRole('radiogroup', { name: '以谁的身份说话' })).toHaveCount(0);
    await expect(rows).toHaveCount(2);
    await expect(rows.first()).toContainText('SELF');
    await expect(app.line(/結論を急がずに/)).toBeVisible();

    await rows.filter({ hasText: '实验记录' }).getByRole('button').first().click();
    await expect(app.line('记录很顺利。')).toBeVisible();
    await rows.filter({ hasText: 'SELF' }).getByRole('button').first().click();
    await expect(app.line('今天买到一把很顺手的伞')).toBeVisible();
    await app.enter('session-list');
    await expect(app.line('今天买到一把很顺手的伞')).toBeVisible();
  });

  for (const worldline of ['steins_gate', 'beta'] as const) {
    // U 12-26: changing hands on a blank page threw the list about and stamped NEW on empty conversations.
    test(`${worldline}: twenty changes of identity on a blank page leave the list where it was`, async ({ page, app }) => {
      await app.enter('workstation-long', { worldline });
      const sidebar = page.getByRole('navigation', { name: '会话' });
      const rows = sidebar.getByRole('article');
      await expect(rows).toHaveCount(16);
      await sidebar.getByRole('button', { name: '新建会话' }).click();
      await expect(sidebar.getByRole('button', { name: '新建会话' })).toHaveAttribute('aria-current', 'page');
      await rows.nth(12).scrollIntoViewIfNeeded();
      // Every frame from here on: where each row is, how far the list is scrolled, and anything called NEW.
      await page.evaluate(() => {
        const list = document.querySelector('.history-session-list')!;
        const seen = new Set<string>();
        const look = () => {
          seen.add(JSON.stringify([
            list.scrollTop,
            ...[...list.querySelectorAll('[data-conversation-id]')].map((row) => [row.getAttribute('data-conversation-id'), Math.round(row.getBoundingClientRect().top)]),
            list.textContent!.includes('NEW'),
            list.querySelectorAll('.conversation-active-plate').length,
          ]));
          requestAnimationFrame(look);
        };
        look();
        Object.assign(window, { seenLists: seen });
      });
      await app.composer().fill('写到一半');
      for (let i = 0; i < 20; i += 1) {
        const radio = page.getByRole('radio', { name: i % 2 ? 'OKABE' : 'SELF' });
        await radio.check();
        await expect(radio).toBeChecked();
      }
      await page.waitForTimeout(400);
      const lists = await page.evaluate(() => [...(window as unknown as { seenLists: Set<string> }).seenLists]);
      expect(lists).toHaveLength(1);
      expect(lists[0]).toMatch(/,false,0\]$/);
      await expect(app.composer()).toHaveValue('写到一半');
      await expect(rows).toHaveCount(16);
    });
  }

  test('pinning takes the conversation to the top at once, unpinning puts it back in its place', async ({ page, app }) => {
    await app.enter('workstation-long');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    const rows = sidebar.getByRole('article');
    const title = 'steins_gate · 观测档案 4';
    await expect(rows.nth(3)).toContainText(title);

    await sidebar.getByRole('button', { name: `会话操作 ${title}` }).click();
    await page.getByRole('menuitem', { name: `置顶 ${title}` }).click();
    await expect(rows.nth(0)).toContainText(title);
    await expect(rows.nth(3)).toContainText('steins_gate · 观测档案 3');

    await sidebar.getByRole('button', { name: `会话操作 ${title}` }).click();
    await page.getByRole('menuitem', { name: `取消置顶 ${title}` }).click();
    await expect(rows.nth(3)).toContainText(title);
  });

  test('erasure-stuck: deleting a conversation whose erasure cannot finish yet stops its reply and keeps it out of the list', async ({ page, app, console }) => {
    console.allow(/status of 409/);
    await app.enter('erasure-stuck');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    await app.session('实验记录').click();
    await expect(app.line('记录很顺利。')).toBeVisible();
    await app.send('删除前的回复 [MOCK_SLOW]');
    await expect(app.conversation('实验记录').getByText('回复中', { exact: true })).toBeVisible();

    await sidebar.getByRole('button', { name: '会话操作 实验记录' }).click();
    await page.getByRole('menuitem', { name: '删除 实验记录' }).click();
    await page.getByRole('alertdialog', { name: '删除这段对话？' }).getByRole('button', { name: '删除会话' }).click();
    await expect(page.getByRole('status').filter({ hasText: '正在删除，稍后完成。' })).toBeVisible();
    await expect(app.session('实验记录')).toHaveCount(0);
    await expect(app.line('删除前的回复')).toHaveCount(0);
    await expect(app.line('记录很顺利。')).toHaveCount(0);
    await expect(app.composer()).toBeEnabled();
  });

  test('streaming: a reply keeps going in the background, a queued line can be withdrawn, and unread replies are marked', async ({ page, app }) => {
    await app.enter('streaming');
    const sidebar = page.getByRole('navigation', { name: '会话' });
    await app.send('第二段对话');
    await expect(app.line(/結論を急がずに/)).toBeVisible();
    await app.session('实验记录').click();
    await expect(app.line('记录很顺利。')).toBeVisible();
    await app.send('后台回复验收 [MOCK_SLOW]');
    await expect(app.conversation('实验记录').getByText('回复中', { exact: true })).toBeVisible();

    // The other session queues behind the running reply: the line waits beside the composer, not in the transcript.
    // Type only once the switch has landed: until then the composer is still the running conversation's, and a line
    // typed there stays behind as that conversation's draft.
    await app.session('新会话').click();
    await expect(app.line('第二段对话')).toBeVisible();
    await expect(app.composer()).toBeEnabled();
    await app.send('撤回验收');
    const withdraw = page.getByRole('button', { name: '撤回排队', exact: true });
    await expect(withdraw).toBeVisible();
    await expect(app.conversation('新会话').getByText('排队', { exact: true })).toBeVisible();
    await withdraw.click();
    await expect(withdraw).toHaveCount(0);
    await expect(app.composer()).toHaveValue('撤回验收');
    await expect(app.line('撤回验收')).toHaveCount(0);

    // Back in the conversation whose reply is still running out of sight, she is said to be replying.
    await app.session('实验记录').click();
    await expect(page.getByRole('status').filter({ hasText: /^她还在回复。$/ })).toBeVisible();
    await expect(page.getByText(FULL_REPLY, { exact: true })).toHaveCount(1, { timeout: 30_000 });
    await expect(page.getByRole('status').filter({ hasText: /^她还在回复。$/ })).toHaveCount(0);
    await expect(app.line('后台回复验收')).toHaveCount(1);

    // Left for a blank page this time: her reply goes on, and only its end marks the row.
    await app.send('未读回复验收 [MOCK_SLOW]');
    await sidebar.getByRole('button', { name: '新建会话' }).click();
    await expect(page.getByRole('heading', { name: '要聊点什么？' })).toBeVisible();
    await expect(app.conversation('实验记录').getByText('回复中', { exact: true })).toBeVisible();
    await expect(app.conversation('实验记录').getByText('NEW', { exact: true })).toBeVisible({ timeout: 30_000 });
    await app.session('实验记录').click();
    await expect(app.conversation('实验记录').getByText('NEW', { exact: true })).toHaveCount(0);
    await expect(app.line('未读回复验收')).toHaveCount(1);
  });

  // U 12-23: words typed right after a click were left in the conversation just left, or lost while the next one opened.
  test('what you type right after picking a conversation belongs to that one, even while it is still opening', async ({ page, app }) => {
    await app.enter('rollback');
    await app.session('回滚旅程主会话').click();
    await expect(app.line('第三轮结果属于待回滚内容。')).toBeVisible();
    await app.composer().fill('留在主会话里的草稿');

    let open!: () => void;
    const opened = new Promise<void>((resolve) => { open = resolve; });
    await page.route('**/api/conversations/rollback-busy/messages*', async (route) => { await opened; await route.continue(); });
    await app.session('回滚忙态验证').click();
    await page.keyboard.type('写给第二段');
    await expect(app.composer()).toHaveValue('写给第二段');
    await page.keyboard.press('Enter');
    await expect(page.getByText('这段对话还在打开，稍等再按一次。')).toBeVisible();
    open();
    await expect(app.line('最初的前提原样保留。')).toBeVisible();
    await expect(app.composer()).toHaveValue('写给第二段');
    await expect(app.composer()).toBeFocused();

    await app.session('回滚旅程主会话').click();
    await expect(app.line('第三轮结果属于待回滚内容。')).toBeVisible();
    await expect(app.composer()).toHaveValue('留在主会话里的草稿');
  });
});
