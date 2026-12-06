import type { Locator, Page } from '@playwright/test';
import { expect, test } from './support/fixtures';

type Motion = { kind: 'animation' | 'transition'; name: string; props: string[]; duration: number; easing: string; text: string };

/** Records every CSS animation and transition as it starts, with what it moves, for how long, and on which text. */
async function recordMotion(page: Page) {
  await page.addInitScript(() => {
    const seen: Motion[] = [];
    (window as unknown as { __motion: Motion[] }).__motion = seen;
    const note = (event: AnimationEvent | TransitionEvent) => {
      const target = event.target as Element;
      const name = 'animationName' in event ? event.animationName : event.propertyName;
      const animation = target.getAnimations?.().find((a) => ('animationName' in a ? (a as CSSAnimation).animationName : (a as CSSTransition).transitionProperty) === name);
      if (!animation) return;
      const effect = animation.effect as KeyframeEffect;
      const timing = effect.getTiming();
      const frames = effect.getKeyframes();
      const props = [...new Set(frames.flatMap((frame) => Object.keys(frame)))]
        .filter((prop) => !['offset', 'easing', 'composite', 'computedOffset'].includes(prop));
      const isAnimation = 'animationName' in event;
      seen.push({
        kind: isAnimation ? 'animation' : 'transition', name, props, duration: Number(timing.duration),
        // A CSS animation carries its timing function on its keyframes; a transition on the effect itself.
        easing: String(isAnimation ? frames[0]?.easing ?? timing.easing : timing.easing),
        text: (target.textContent ?? '').trim().slice(0, 40),
      });
    };
    document.addEventListener('animationstart', note, true);
    document.addEventListener('transitionrun', note, true);
  });
  return {
    take: () => page.evaluate(() => (window as unknown as { __motion: Motion[] }).__motion.splice(0)),
  };
}

const box = async (locator: Locator) => (await locator.boundingBox())!;

/** Holds the startup data check long enough for the waiting dot (after 300 ms) and its copy (after 500 ms) to show. */
const slowStart = (page: Page) => page.route('**/api/data/status', async (route) => {
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await route.continue();
});
const VERSE = [
  'There is no end though there is a start in space.\u2014Infinity.',
  'It has own power, it ruins, and it goes though there is a start also in the star.\u2014Finite.',
  'Only the person who has wisdom can read the most foolish one from the history.',
  'The fish that lives in the sea doesn\'t know the world in the land.It also ruins and goes if they have wisdom.',
  'It is funnier that exceeds the speed of light than fish start living in the land.',
  'It can be said that this is an final ultimatum from the god to the people who can fight.',
];
const MENU = ['01世界线WORLDLINE', '02连接CONNECTIONS', '03声音SOUND', '04角色与对话CHARACTER', '05数据DATA', '06用量USAGE', '07关于ABOUT', '返回对话ESC'];

test.describe('look and motion in the real browser', () => {
  for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}, reduced motion: nothing moves in space; every change is an opacity fade of at most 120 ms`, async ({ page, app }) => {
    const motion = await recordMotion(page);
    await app.enter('streaming', { worldline });
    const session = worldline === 'beta' ? '观测笔记' : '实验记录';
    await motion.take();
    const seen: Motion[] = [];

    await app.openSystemPage('连接 CONNECTIONS');
    await page.getByRole('button', { name: /^Mock DeepSeek/ }).click();
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: '数据 DATA' }).click();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('navigation', { name: '系统菜单' })).toHaveCount(0);
    await page.getByRole('button', { name: `会话操作 ${session}` }).click();
    await page.getByRole('menuitem', { name: `删除 ${session}` }).click();
    await page.getByRole('alertdialog').getByRole('button', { name: '取消' }).click();
    await expect(page.getByRole('alertdialog')).toHaveCount(0);
    await app.send('减少动态验收');
    await expect(page.getByRole('article').filter({ hasText: 'KURISU' }).last()).toContainText('别急着下结论，等下一次结果。');
    await page.getByRole('button', { name: 'MEMORY' }).click();
    await page.getByRole('navigation', { name: '记忆空间' }).getByRole('button', { name: '回到对话' }).click();
    seen.push(...await motion.take());

    // The checks are only worth something if the journey saw the fades happen.
    expect(seen.filter((item) => item.props.includes('opacity')).length).toBeGreaterThan(5);
    const spatial = seen.filter((item) => item.props.some((prop) => !['opacity', 'visibility'].includes(prop)));
    expect(spatial, 'motion other than opacity under reduced motion').toEqual([]);
    const long = seen.filter((item) => item.duration > 120);
    expect(long, 'fades longer than 120 ms under reduced motion').toEqual([]);
  });

  test('a slow start under reduced motion: the waiting copy shows over a still dot', async ({ page, app }) => {
    const motion = await recordMotion(page);
    await slowStart(page);
    await app.open('streaming');
    await expect(page.getByRole('status').filter({ hasText: '正在读取本地状态…' })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'PASSWORD' })).toBeVisible();
    expect((await motion.take()).filter((m) => /breathe/.test(m.name))).toEqual([]);
  });

  test.describe('with full motion', () => {
    test.use({ reducedMotion: 'no-preference' });

    test('a slow start: the waiting dot only breathes in opacity, then the login takes over', async ({ page, app }) => {
      const motion = await recordMotion(page);
      await slowStart(page);
      await app.open('streaming');
      await expect(page.getByRole('status').filter({ hasText: '正在读取本地状态…' })).toBeVisible();
      await expect(page.getByRole('textbox', { name: 'PASSWORD' })).toBeVisible();
      const breathing = (await motion.take()).filter((m) => m.kind === 'animation' && /breathe/.test(m.name));
      expect(breathing.length).toBeGreaterThan(0);
      expect(breathing.filter((m) => m.props.some((prop) => prop !== 'opacity'))).toEqual([]);
    });

    for (const [worldline, duration, easing] of [
      ['steins_gate', 200, 'cubic-bezier(0.16, 1, 0.3, 1)'],
      ['beta', 260, 'cubic-bezier(0.22, 1, 0.36, 1.06)'],
    ] as const) {
      test(`${worldline}: the system menu enters on the base tier (${duration} ms) with this line's entering curve`, async ({ page, app }) => {
        const motion = await recordMotion(page);
        await app.enter('streaming', { worldline });
        await motion.take();
        await page.getByRole('button', { name: /^系统设置/ }).click();
        const item = page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: '世界线 WORLDLINE' });
        await expect(item).toBeVisible();
        // The eight menu entries ("01世界线WORLDLINE" … "返回对话ESC") each fade in; collect them as they start.
        const entries: Motion[] = [];
        await expect.poll(async () => {
          entries.push(...(await motion.take()).filter((m) => m.name === 'opacity' && MENU.includes(m.text)));
          return entries.length;
        }, { timeout: 5000 }).toBe(8);
        expect(new Set(entries.map((m) => `${m.duration} ${m.easing}`))).toEqual(new Set([`${duration} ${easing}`]));
      });
    }

    test('transport-close: the notice over the composer enters on the base tier and leaves on the quick one', async ({ page, app }) => {
      const motion = await recordMotion(page);
      await app.open('transport-close');
      await app.submitLogin();
      // With a conversation on screen the drop is said in the one notice line over the composer.
      await app.session('实验记录').click();
      await expect(app.line('记录很顺利。')).toBeVisible();
      const seen: Motion[] = [];
      const collect = async () => {
        seen.push(...(await motion.take()).filter((m) => m.kind === 'animation' && m.text.includes('连接中断')));
        return seen.map((m) => `${m.name} ${m.duration} ${m.easing}`);
      };
      // Enters on the entering curve, leaves on the leaving one.
      await expect.poll(collect, { timeout: 15_000 }).toContain('ws2-notice-in 200 cubic-bezier(0.16, 1, 0.3, 1)');
      await expect.poll(collect, { timeout: 15_000 }).toContain('ws2-notice-out 120 cubic-bezier(0.4, 0, 1, 1)');
    });
  });

  test('worldline accents: the session list label is SG blue on SG and turns β orange after the shift', async ({ page, app }) => {
    await app.enter('streaming');
    const label = page.getByRole('navigation', { name: '会话' }).getByText('CONVERSATIONS', { exact: true });
    await expect(label).toHaveCSS('color', 'rgb(143, 220, 255)');
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    await page.getByRole('button', { name: '跃迁至 β' }).click();
    await expect(page.getByRole('button', { name: /^世界线 β/ })).toBeVisible();
    await expect(label).toHaveCSS('color', 'rgb(233, 138, 79)');
  });

  test('fonts: the self-hosted faces load', async ({ page, app }) => {
    const fonts: number[] = [];
    page.on('response', (response) => { if (response.url().includes('/assets/fonts/')) fonts.push(response.status()); });
    await app.enter('streaming');
    const loaded = await page.evaluate(async () => {
      await document.fonts.ready;
      return [...new Set([...document.fonts].filter((face) => face.status === 'loaded').map((face) => face.family.replace(/"/g, '')))];
    });
    expect(loaded).toEqual(expect.arrayContaining(['IBM Plex Mono', 'Noto Sans SC']));
    expect(fonts.length).toBeGreaterThan(0);
    expect(fonts.filter((status) => status >= 400)).toEqual([]);
  });

  test('long unbroken text wraps inside its line instead of running off the page', async ({ page, app }) => {
    const unbroken = 'あ'.repeat(4) + 'X'.repeat(400);
    await page.route('**/api/conversations/lab-notes/messages*', async (route) => {
      const response = await route.fetch();
      const rows = await response.json();
      rows.push(
        { id: 900, role: 'user', content: `长串${'Y'.repeat(400)}` },
        { id: 901, role: 'assistant', content: unbroken, translation: `译文${'Z'.repeat(400)}` },
      );
      await route.fulfill({ response, json: rows });
    });
    await app.enter('streaming');
    await app.session('实验记录').click();
    for (const text of [/^长串Y+$/, /^あ+X+$/, /^译文Z+$/]) {
      const paragraph = page.getByText(text);
      await expect(paragraph).toBeVisible();
      const line = page.getByRole('article').filter({ has: paragraph });
      const [p, a] = [await box(paragraph), await box(line)];
      expect(p.x + p.width).toBeLessThanOrEqual(a.x + a.width + 1);
      expect(p.height).toBeGreaterThan(40);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });

  test.describe('at 1240×1008', () => {
    test.use({ viewport: { width: 1240, height: 1008 } });
    const failedSwitch = async (page: Page, app: { enter: (scenario: string) => Promise<void>; session: (title: string) => Locator }, console: { allow: (pattern: RegExp) => void }) => {
      console.allow(/status of 500/);
      console.allow(/Conversation switch failed/);
      await page.route('**/api/conversations/lab-notes/messages*', (route) => route.fulfill({ status: 500, json: { detail: { code: 'mock_failure' } } }));
      await app.enter('streaming');
      await app.session('实验记录').click();
      const toast = page.getByRole('status').filter({ has: page.getByRole('button', { name: '关闭提示' }) });
      await expect(toast).toBeVisible();
      return toast;
    };

    test('a toast keeps its close button at its top right end', async ({ page, app, console }) => {
      const toast = await failedSwitch(page, app, console);
      const [t, close] = [await box(toast), await box(toast.getByRole('button', { name: '关闭提示' }))];
      expect(t.x + t.width - (close.x + close.width)).toBeLessThan(24);
      expect(close.y).toBeLessThan(t.y + 24);
    });

    test('a toast is at least as wide as a sentence', async ({ page, app, console }) => {
      // Known defect this journey found: the toast column is 300 px, but the toast shrinks to about 240 px and breaks
      // its one sentence over two lines. Remove this line once the layout is fixed.
      test.fail(true, 'toast wraps a one-line sentence at 1240×1008');
      const toast = await failedSwitch(page, app, console);
      expect((await box(toast.getByText('没能打开这段对话，请稍后重试。'))).height).toBeLessThan(30);
    });
  });

  test('the composer row holds still: switching models or thinking levels moves nothing else', async ({ page, app }) => {
    await app.enter('workstation-long');
    const picker = page.getByRole('button', { name: '模型', exact: true });
    // The model key hugs its name but stays anchored at the row's right end.
    const fixed = async () => {
      const key = await box(picker);
      return { input: await box(app.composer()), send: await box(page.getByRole('button', { name: '发送' })), keyEnd: Math.round(key.x + key.width), keyY: key.y };
    };
    const choose = async (name: string) => {
      await picker.click();
      await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name, exact: true }).click();
      await expect(picker).toContainText(name);
    };
    const before = await fixed();
    await choose('观测模型 5');
    const thinking = page.getByRole('button', { name: '思考', exact: true });
    await expect(thinking).toContainText('思考：中');
    expect(await fixed()).toEqual(before);
    // The model's name and its ▾ sit together, a few pixels apart.
    const [name, caret] = [await box(picker.getByText('观测模型 5')), await box(picker.getByText('▾'))];
    expect(caret.x - (name.x + name.width)).toBeGreaterThanOrEqual(0);
    expect(caret.x - (name.x + name.width)).toBeLessThanOrEqual(8);

    const thinkingAt = await box(thinking);
    await thinking.click();
    await page.getByRole('option', { name: /高|HIGH/ }).click();
    await expect(thinking).toContainText('思考：高');
    expect(await box(thinking)).toEqual(thinkingAt);
    expect(await fixed()).toEqual(before);

    await choose('本地观测模型 1 · 双语推理与长上下文预览');
    await expect(thinking).toHaveCount(0);
    expect(await fixed()).toEqual(before);
  });

  test('the session list opens at 256 px, follows a drag, is remembered, and leaves the header where it is', async ({ page, app }) => {
    await app.enter('streaming');
    const list = page.getByRole('navigation', { name: '会话' });
    const grip = page.getByRole('separator', { name: '调整会话栏宽度' });
    const header = page.getByRole('button', { name: 'MEMORY' });
    const stage = page.getByRole('slider', { name: '角色语音音量' });
    expect((await box(list)).width).toBe(256);
    const [headerAt, stageAt] = [await box(header), await box(stage)];

    const g = await box(grip);
    await page.mouse.move(g.x + g.width / 2, g.y + g.height / 2);
    await page.mouse.down();
    await page.mouse.move(g.x + g.width / 2 + 40, g.y + g.height / 2, { steps: 4 });
    await page.mouse.move(g.x + g.width / 2 + 77, g.y + g.height / 2, { steps: 4 });
    await page.mouse.up();
    await expect.poll(async () => Math.round((await box(list)).width)).toBe(333);
    expect(await box(header)).toEqual(headerAt);
    expect(await box(stage)).toEqual(stageAt);
    await expect(grip).toHaveAttribute('aria-valuenow', '333');

    await page.reload();
    await app.submitLogin();
    await expect(app.composer()).toBeFocused();
    await expect.poll(async () => Math.round((await box(list)).width)).toBe(333);

    await grip.dblclick();
    await expect.poll(async () => Math.round((await box(list)).width)).toBe(256);
  });

  test.describe('below 1240 px', () => {
    test.use({ viewport: { width: 1200, height: 800 } });
    test('the session list is a fixed drawer with no width grip', async ({ page, app }) => {
      await app.enter('streaming');
      await expect(page.getByRole('separator', { name: '调整会话栏宽度' })).toBeHidden();
    });
  });

  for (const [width, height, shown] of [[1440, 900, true], [1366, 768, true], [1039, 700, false], [1200, 619, false]] as const) {
    test(`login at ${width}×${height}: the verse lines are ${shown ? 'shown' : 'hidden'}`, async ({ page, app }) => {
      await page.setViewportSize({ width, height });
      await app.open('login-passcode');
      await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
      const verse = VERSE.map((line) => page.getByText(line, { exact: true }));
      for (const line of verse) {
        if (shown) await expect(line).toBeVisible();
        else await expect(line).toBeHidden();
      }
    });
  }
});
