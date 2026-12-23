import type { Page, Route } from '@playwright/test';
import { expect, test } from './support/fixtures';

const BUSY_QUEUED = '这段对话有消息在排队，请先撤回排队的消息再试。';
const BUSY_REPLYING = '她正在回复这一轮，请先停掉当前回复后再试。';
const LAST_REPLY = '别急着下结论，等下一次结果。';

/** Opens a transcript line's message menu and picks an action. */
async function messageAction(page: Page, text: string, action: string) {
  const line = page.getByRole('article').filter({ hasText: text }).filter({ hasNot: page.getByRole('button', { name: /^会话操作/ }) }).first();
  await line.hover();
  await line.getByRole('button', { name: '消息操作' }).click();
  await page.getByRole('menuitem', { name: action, exact: true }).click();
}

/** Puts one of your lines on the composer, changes it and sends it. */
async function editLine(page: Page, text: string, changed: string) {
  await messageAction(page, text, '改这句重发…');
  const composer = page.getByRole('textbox', { name: '输入消息' });
  await expect(page.getByRole('status').filter({ hasText: '正在改' })).toContainText(text);
  await expect(composer).toHaveValue(text);
  await composer.fill(changed);
  await composer.press('Enter');
}

/** The confirmation for "回到这里" / "改这句重发", checked against what the user is told before deleting turns. */
async function expectTruncateDialog(page: Page, mode: 'rollback' | 'edit', turns: number) {
  const dialog = page.getByRole('alertdialog', { name: mode === 'edit' ? '修改这句并重新发送？' : '回到这一轮？' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText(mode === 'edit'
    ? `将删除从这句起的 ${turns} 轮对话，再用修改后的内容重新发送。`
    : `将删除之后的 ${turns} 轮对话，只保留到这一轮为止。`);
  await expect(dialog).toContainText(`她会忘掉只在这 ${turns} 轮里说过的事，相关的手记与摘要也会同步清除。`);
  await expect(dialog).toContainText('你置顶、手动确认或手动修改过的记忆会保留。此操作无法撤销。');
  await expect(dialog).toContainText(`不可撤回${turns} 轮`);
  return dialog;
}

test.describe('rollback and edit-and-resend', () => {
  test('rollback: busy turns block it, then rollback, edit-and-resend, a failed resend and stop-before-delete', async ({ page, app }) => {
    // Two held replies run to the end inside this one journey.
    test.slow();
    const transcript = page.getByRole('article').filter({ hasNot: page.getByRole('button', { name: /^会话操作/ }) });
    const truncates: string[] = [];
    page.on('request', (request) => {
      if (request.method() === 'POST' && request.url().includes('/truncate')) truncates.push(request.url());
    });
    // What the app tells the server over the chat socket, in order.
    const sent: string[] = [];
    page.on('websocket', (socket) => socket.on('framesent', ({ payload }) => {
      try { sent.push(String(JSON.parse(String(payload)).type)); } catch { /* not a JSON frame */ }
    }));
    await app.enter('rollback');

    // A queued line in this conversation blocks rollback locally: nothing is sent and nothing is deleted.
    await app.session('回滚忙态验证').click();
    await expect(app.line('忙态第二轮：忙时不能被删。')).toBeVisible();
    await app.send('占位开启回复以触发排队忙态 [MOCK_SLOW]');
    await expect(app.conversation('回滚忙态验证').getByText('回复中', { exact: true })).toBeVisible();
    await app.session('回滚旅程主会话').click();
    await expect(app.line('第三轮：这条会被回滚删掉。')).toBeVisible();
    await expect(transcript).toHaveCount(6);
    await app.send('触发排队忙态');
    const withdraw = page.getByRole('button', { name: '撤回排队', exact: true });
    await expect(withdraw).toBeVisible();
    await messageAction(page, '第一轮观测已经记下了。', '回到这里…');
    let dialog = await expectTruncateDialog(page, 'rollback', 2);
    await dialog.getByRole('button', { name: '确认回到这里' }).click();
    await expect(dialog.getByRole('alert')).toHaveText(BUSY_QUEUED);
    expect(truncates).toHaveLength(0);
    await expect(transcript).toHaveCount(6);
    await dialog.getByRole('button', { name: '取消' }).click();
    await expect(dialog).toHaveCount(0);
    await withdraw.click();
    await expect(withdraw).toHaveCount(0);
    await app.composer().fill('');
    await expect(app.conversation('回滚忙态验证').getByText('回复中', { exact: true })).toHaveCount(0, { timeout: 30_000 });

    // A reply still running in the background blocks it too, at once, without waiting for the reply.
    await app.session('回滚忙态验证').click();
    await expect(app.line('忙态第二轮：忙时不能被删。')).toBeVisible();
    await app.send('后台续跑忙态验证 [MOCK_SLOW]');
    await expect(app.conversation('回滚忙态验证').getByText('回复中', { exact: true })).toBeVisible();
    await app.session('回滚旅程主会话').click();
    await expect(app.line('第三轮：这条会被回滚删掉。')).toBeVisible();
    await app.session('回滚忙态验证').click();
    await expect(page.getByText('她还在回复。', { exact: true })).toBeVisible();
    await messageAction(page, '最初的前提原样保留。', '回到这里…');
    dialog = page.getByRole('alertdialog', { name: '回到这一轮？' });
    await dialog.getByRole('button', { name: '确认回到这里' }).click();
    await expect(dialog.getByRole('alert')).toHaveText(BUSY_REPLYING, { timeout: 2000 });
    expect(truncates).toHaveLength(0);
    await expect(app.line('忙态第二轮：忙时不能被删。')).toBeVisible();
    await dialog.getByRole('button', { name: '取消' }).click();
    await expect(app.conversation('回滚忙态验证').getByText('回复中', { exact: true })).toHaveCount(0, { timeout: 30_000 });
    await expect(app.line('后台续跑忙态验证')).toBeVisible();
    await expect(transcript.last()).toContainText(LAST_REPLY);

    // Rollback deletes the turns after the chosen one.
    await app.session('回滚旅程主会话').click();
    await messageAction(page, '先把第二轮假设暂存下来。', '回到这里…');
    dialog = await expectTruncateDialog(page, 'rollback', 1);
    await dialog.getByRole('button', { name: '确认回到这里' }).click();
    await expect(dialog).toHaveCount(0);
    await expect(app.line('第三轮：这条会被回滚删掉。')).toHaveCount(0);
    await expect(app.line('第三轮结果属于待回滚内容。')).toHaveCount(0);
    await expect(app.line('第一轮：确认基准记录。')).toBeVisible();
    await expect(transcript).toHaveCount(4);

    // Edit-and-resend replaces the line and sends the new text; with nothing after it, there is nothing to ask.
    const reloaded = page.waitForResponse((response) => response.request().method() === 'GET'
      && response.url().includes('/api/conversations/rollback-main/messages') && response.ok());
    await editLine(page, '第二轮：这条稍后会被改写。', '改写后的第二轮问题');
    await expect(app.line('第二轮：这条稍后会被改写。')).toHaveCount(0);
    await expect(dialog).toHaveCount(0);
    await expect(app.line('改写后的第二轮问题')).toBeVisible();
    await expect(transcript.last()).toContainText(LAST_REPLY);
    await expect(app.composer()).toHaveValue('');
    await expect(transcript).toHaveCount(4);
    // The resent conversation is read back from the server, and reopening it shows the same.
    await reloaded;
    await app.session('回滚忙态验证').click();
    await expect(app.line('忙态第一轮：保持不动。')).toBeVisible();
    await app.session('回滚旅程主会话').click();
    await expect(app.line('改写后的第二轮问题')).toBeVisible();
    await expect(app.line('第二轮：这条稍后会被改写。')).toHaveCount(0);
    await expect(transcript.last()).toContainText(LAST_REPLY);
    await expect(transcript).toHaveCount(4);

    // When the resend itself fails, the edited text waits in the composer.
    await editLine(page, '改写后的第二轮问题', '发送失败保留稿 [MOCK_SEND_FAIL]');
    await expect(page.getByText(/改好的话已留在输入框里/)).toBeVisible();
    await expect(app.composer()).toHaveValue('发送失败保留稿 [MOCK_SEND_FAIL]');
    await expect(app.line('第一轮：确认基准记录。')).toBeVisible();
    await app.composer().fill('');

    // Rolling back while a reply is being replayed stops the voice before anything is deleted.
    await app.session('回滚忙态验证').click();
    await messageAction(page, '回复进行中可不能删掉。', '重播');
    const replay = page.getByRole('status').filter({ hasText: '正在重播' });
    await expect(replay).toBeVisible();
    const presence = page.getByRole('status').filter({ hasText: /^(说话中|聆听中)$/ });
    await expect(presence).toHaveText('说话中');
    let checkedBeforeDelete = false;
    let sentBeforeConfirm = 0;
    await page.route('**/api/conversations/rollback-busy/truncate*', async (route: Route) => {
      // The server is told to stop the voice before it is asked to delete.
      expect(sent.slice(sentBeforeConfirm)).toContain('voice.stop');
      await expect(replay).toHaveCount(0, { timeout: 2000 });
      await expect(presence).toHaveText('聆听中', { timeout: 2000 });
      await expect(app.line('忙态第二轮：忙时不能被删。')).toBeVisible();
      checkedBeforeDelete = true;
      await route.continue();
    }, { times: 1 });
    await messageAction(page, '最初的前提原样保留。', '回到这里…');
    dialog = page.getByRole('alertdialog', { name: '回到这一轮？' });
    await expect(replay).toBeVisible();
    sentBeforeConfirm = sent.length;
    await dialog.getByRole('button', { name: '确认回到这里' }).click();
    await expect(dialog).toHaveCount(0);
    expect(checkedBeforeDelete).toBe(true);
    await expect(app.line('忙态第二轮：忙时不能被删。')).toHaveCount(0);
    await expect(app.line('忙态第一轮：保持不动。')).toBeVisible();
  });

  // docs/engineering/cases/pr-104-windows-real-run-race.md: during playback the newest turn is on screen before its
  // message IDs are known; the confirm used the stale IDs, hit the backend's correct 409 and wiped the edited text.
  test('pr-104: edit-and-resend during playback, before the newest turn has its IDs, keeps and sends the edit', async ({ page, app }) => {
    await app.enter('rollback');
    await app.session('回滚旅程主会话').click();
    await expect(app.line('第三轮结果属于待回滚内容。')).toBeVisible();

    // Hold the ID refresh that follows the new turn: the turn is on screen, but its IDs have not arrived yet.
    let releaseIds!: () => void;
    const idsHeld = new Promise<void>((resolve) => { releaseIds = resolve; });
    let held = false;
    await page.route('**/api/conversations/rollback-main/messages*', async (route) => {
      if (!held) {
        held = true;
        await idsHeld;
      }
      await route.continue();
    });
    await app.send('第四轮：播放中改句');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText(LAST_REPLY);
    await expect.poll(() => held).toBe(true);

    await messageAction(page, '第三轮结果属于待回滚内容。', '重播');
    await expect(page.getByRole('status').filter({ hasText: '正在重播' })).toBeVisible();

    await editLine(page, '第二轮：这条稍后会被改写。', '播放中改好的第二轮');
    releaseIds();
    // Two later turns go with it.
    const dialog = await expectTruncateDialog(page, 'edit', 3);
    await dialog.getByRole('button', { name: '截断并重发' }).click();

    await expect(dialog).toHaveCount(0);
    await expect(page.getByText(/对话内容刚刚有更新/)).toHaveCount(0);
    await expect(app.line('播放中改好的第二轮')).toBeVisible();
    await expect(app.line('第二轮：这条稍后会被改写。')).toHaveCount(0);
    await expect(app.line('第三轮：这条会被回滚删掉。')).toHaveCount(0);
    await expect(app.line('第四轮：播放中改句')).toHaveCount(0);
    await expect(page.getByRole('status').filter({ hasText: '正在重播' })).toHaveCount(0);
    await expect(app.composer()).toHaveValue('');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText(LAST_REPLY);
  });
});

test('changing an earlier line keeps the unsent draft and deletes nothing until it is sent (U 12-23)', async ({ page, app }) => {
  const truncates: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().includes('/truncate')) truncates.push(request.url());
  });
  await app.enter('rollback');
  await app.session('回滚旅程主会话').click();
  const transcript = page.getByRole('article').filter({ hasNot: page.getByRole('button', { name: /^会话操作/ }) });
  await expect(transcript).toHaveCount(6);
  await app.composer().fill('还没发的草稿');

  await messageAction(page, '第一轮：确认基准记录。', '改这句重发…');
  await expect(app.composer()).toHaveValue('第一轮：确认基准记录。');
  await expect(app.composer()).toBeFocused();
  await expect(transcript).toHaveCount(6);
  await app.composer().press('Escape');
  await expect(app.composer()).toHaveValue('还没发的草稿');

  // Later turns go with this one, so it asks; taking that back leaves the line being changed.
  await editLine(page, '第一轮：确认基准记录。', '改过的第一句');
  const dialog = await expectTruncateDialog(page, 'edit', 3);
  await expect(dialog.getByRole('textbox')).toHaveCount(0);
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(app.composer()).toHaveValue('改过的第一句');
  expect(truncates).toHaveLength(0);

  await app.composer().press('Enter');
  await page.getByRole('alertdialog').getByRole('button', { name: '截断并重发' }).click();
  await expect(app.line('改过的第一句')).toBeVisible();
  await expect(app.line('第一轮：确认基准记录。')).toHaveCount(0);
  await expect(app.composer()).toHaveValue('还没发的草稿');
});

test('regenerate retains her last reply until its single replacement is saved', async ({ page, app }) => {
  await app.enter('rollback');
  await app.session('回滚旅程主会话').click();
  const old = '第三轮结果属于待回滚内容。';
  await expect(app.line(old)).toBeVisible();
  await messageAction(page, old, '重新生成');
  await expect(page.getByText('正在重新生成…', { exact: true })).toBeVisible();
  await expect(app.line(old)).toBeVisible();
  await expect(app.line(LAST_REPLY)).toBeVisible();
  await expect(app.line(old)).toHaveCount(0);
  await expect(app.line('第三轮：这条会被回滚删掉。')).toHaveCount(1);
});
