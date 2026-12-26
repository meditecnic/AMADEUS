import { expect, test } from './support/fixtures';

test.describe('the complete trial copy', () => {
  test('trial: each switch stays where it was put, and without her pace a reply is there at once', async ({ page, app }) => {
    await app.enter('trial');
    await app.openSystemPage('角色与对话');
    const switches = page.getByRole('region', { name: '试用开关' });
    const [persona, oldTalk, pace] = ['启用新人格', '启用接上旧事', '启用说话节奏'].map((name) => switches.getByRole('button', { name }));
    for (const each of [persona, oldTalk, pace]) await expect(each).toHaveAttribute('aria-pressed', 'true');
    await pace.click();
    await persona.click();
    await expect(pace).toHaveAttribute('aria-pressed', 'false');
    await expect(oldTalk).toHaveAttribute('aria-pressed', 'true');

    await app.enter('trial');
    await app.openSystemPage('角色与对话');
    await expect(persona).toHaveAttribute('aria-pressed', 'false');
    await expect(pace).toHaveAttribute('aria-pressed', 'false');
    await page.keyboard.press('Escape');

    await app.cutIn('一口气说完 [MOCK_BURST]');
    const reply = page.getByRole('article').filter({ hasText: 'KURISU' }).first();
    await expect(reply).toContainText('接続は安定しているわ。');
    await expect(reply).toContainText('まず、観測したことを一つずつ記録しましょう。', { timeout: 400 });
  });
});
