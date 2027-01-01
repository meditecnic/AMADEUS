import type { Locator, Page, Route } from '@playwright/test';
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
/** Tip.tsx opens after 560 ms; a pointer still resting on a key is given longer than that. */
const PAST_TIP_OPEN_DELAY_MS = 900;

/** How many pixels differ visibly between two screenshots of the page (decoded and compared in the page itself). */
const changedPixels = (page: Page, a: Buffer, b: Buffer) => page.evaluate(async ([x, y]) => {
  const read = async (png: string) => {
    const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
    const g = canvas.getContext('2d')!;
    g.drawImage(bitmap, 0, 0);
    return g.getImageData(0, 0, bitmap.width, bitmap.height).data;
  };
  const [p, q] = await Promise.all([read(x), read(y)]);
  let changed = 0;
  for (let i = 0; i < p.length; i += 4) {
    if (Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2])) > 8) changed++;
  }
  return changed;
}, [a.toString('base64'), b.toString('base64')] as const);

/**
 * The login sheet once drawn, and again after `ms` of the page's own time has passed (its timers and frames run
 * through in a moment). The page starts on its own clock; time is only moved on once the sheet is up.
 */
async function loginOverTime(page: Page, app: { open: (s: string, o?: { worldline?: 'steins_gate' | 'beta' }) => Promise<void> }, worldline: 'steins_gate' | 'beta', ms: number) {
  await page.clock.install();
  await app.open('login-passcode', { worldline });
  await expect(page.getByRole('textbox', { name: 'USER ID' })).toHaveValue('Salieri');
  await expect(page.getByRole('textbox', { name: 'PASSWORD' })).toBeFocused();
  const before = await page.screenshot();
  await page.clock.runFor(ms);
  return changedPixels(page, before, await page.screenshot());
}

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
const MENU = ['01世界线', '02连接', '03声音', '04角色与对话', '05数据', '06用量', '07关于', '返回对话ESC'];

test.describe('look and motion in the real browser', () => {
  for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}, reduced motion: nothing moves in space; every change is an opacity fade of at most 120 ms`, async ({ page, app }) => {
    const motion = await recordMotion(page);
    await app.enter('streaming', { worldline });
    const session = worldline === 'beta' ? '观测笔记' : '实验记录';
    await motion.take();
    const seen: Motion[] = [];

    await app.openSystemPage('连接');
    await page.getByRole('button', { name: /^Mock DeepSeek/ }).click();
    await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: '数据' }).click();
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

  for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}, reduced motion: the login sheet is a still picture`, async ({ page, app }) => {
    // Nothing turns, drifts, flickers or runs: the satellite, gears and lamp (SG), the rain of bits, the turning
    // instruments and the butterflies' scans (β) are drawn once, finished.
    expect(await loginOverTime(page, app, worldline, 6000)).toBeLessThan(40);
  });

  test('a slow start under reduced motion: the waiting copy shows over a still dot', async ({ page, app }) => {
    const motion = await recordMotion(page);
    await slowStart(page);
    await app.open('streaming');
    await expect(page.getByRole('status').filter({ hasText: '正在读取本地状态…' })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'PASSWORD' })).toBeVisible();
    expect((await motion.take()).filter((m) => /breathe/.test(m.name))).toEqual([]);
  });

  test('reduced motion: login exit fades in at most 120 ms and sent user messages do not fly in', async ({ page, app }) => {
    const motion = await recordMotion(page);
    await page.addInitScript(() => {
      const transforms: Array<{ transform: string; text: string }> = [];
      (window as unknown as { __transforms: typeof transforms }).__transforms = transforms;
      const start = () => {
        new MutationObserver((records) => {
          for (const rec of records) {
            const el = rec.target as HTMLElement;
            const transform = el.style?.transform ?? '';
            if (transform && transform !== 'none') {
              transforms.push({ transform, text: (el.textContent ?? '').trim().slice(0, 40) });
            }
          }
        }).observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ['style'] });
      };
      if (document.documentElement) start();
      else document.addEventListener('DOMContentLoaded', start, { once: true });
    });

    await app.enter('streaming');
    const loginTransitions = (await motion.take()).filter((m) => m.kind === 'transition' && m.name === 'opacity');
    expect(loginTransitions.length).toBeGreaterThan(0);
    expect(loginTransitions.filter((m) => m.duration > 120), 'login fade-out longer than 120 ms under reduced motion').toEqual([]);

    await page.evaluate(() => { (window as unknown as { __transforms: unknown[] }).__transforms.length = 0; });
    await app.send('减少动态发送测试');
    await expect(page.getByRole('article').filter({ hasText: '减少动态发送测试' })).toBeVisible();
    const sentTransforms = await page.evaluate(() => (window as unknown as { __transforms: Array<{ transform: string; text: string }> }).__transforms);
    const spatial = sentTransforms.filter((entry) => entry.text.includes('减少动态发送测试'));
    expect(spatial, 'sent user message animated in space under reduced motion').toEqual([]);
  });

  test.describe('with full motion', () => {
    test.use({ reducedMotion: 'no-preference' });

    for (const worldline of ['steins_gate', 'beta'] as const) test(`${worldline}: the login sheet is alive (the still check above can see motion)`, async ({ page, app }) => {
      expect(await loginOverTime(page, app, worldline, 6000)).toBeGreaterThan(400);
    });

    test('Steins;Gate: on a fast screen the clock moves sixty times a second and still tells the time', async ({ page, app }) => {
      await app.enter('streaming', { worldline: 'steins_gate' });
      const sweep = () => page.evaluate(() => {
        const hand = document.querySelector('.ds-part path.sec')!.closest<HTMLElement>('.ds-part')!;
        const { a, b } = new DOMMatrix(getComputedStyle(hand).transform);
        const angle = (Math.atan2(b, a) * 180) / Math.PI + parseFloat(hand.style.getPropertyValue('--a0'));
        const now = new Date();
        const behind = (now.getSeconds() + now.getMilliseconds() / 1000) - angle / 6;
        return { pace: String(hand.getAnimations()[0].effect!.getTiming().easing), behind: ((behind % 60) + 90) % 60 - 30 };
      });
      expect((await sweep()).pace).toBe('linear');
      // The screen passes for a 300 Hz one, and the window comes back to it.
      await page.evaluate(() => {
        const ask = window.requestAnimationFrame.bind(window);
        let seen = 0, refresh = 0;
        window.requestAnimationFrame = (frame) => ask((now) => {
          if (now !== seen) { seen = now; refresh += 1; }
          frame((refresh * 1000) / 300);
        });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await expect.poll(async () => (await sweep()).pace).toBe('steps(3600)');
      for (let i = 0; i < 3; i++) {
        expect(Math.abs((await sweep()).behind)).toBeLessThan(1);
        await page.waitForTimeout(700);
      }
    });

    test('β: the points on the attractor move beside the settings, stand still under Memory, and go on from there', async ({ page, app }) => {
      const head = page.locator('.ds-pair circle').first();
      const at = async () => [Number(await head.getAttribute('cx')), Number(await head.getAttribute('cy'))];
      const travelled = async (ms: number) => { const [x, y] = await at(); await page.waitForTimeout(ms); const [u, v] = await at(); return Math.hypot(u - x, v - y); };
      await app.enter('streaming', { worldline: 'beta' });
      await app.openSystemPage('连接');
      await expect.poll(() => travelled(200)).toBeGreaterThan(0);
      await page.keyboard.press('Escape');

      await page.getByRole('button', { name: 'MEMORY' }).click();
      await expect.poll(() => travelled(400)).toBe(0);
      const [x, y] = await at();
      await page.waitForTimeout(1500);
      expect(await at()).toEqual([x, y]);
      await page.getByRole('navigation', { name: '记忆空间' }).getByRole('button', { name: '回到对话' }).click();
      await expect.poll(() => travelled(200)).toBeGreaterThan(0);
      await expect(page.locator('.ds-pair g')).not.toHaveCSS('opacity', '0');
    });

    test('β: the attractor\'s points give way to her portrait only when there is a picture to see', async ({ page, app, console }) => {
      let picture = true;
      const dot = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64');
      await page.route('**/api/asset-pack/**', (route) => {
        if (route.request().url().includes('manifest.json')) return route.fulfill({ json: { installed: true, files: ['normal1', 'normal2', 'normal3', 'eyes_closed1'].map((name) => `assets/images/kurisu_${name}.png`) } });
        return picture ? route.fulfill({ contentType: 'image/png', body: dot }) : route.fulfill({ status: 404 });
      });
      console.allow(/Failed to load resource/);
      await app.enter('streaming', { worldline: 'beta' });
      await expect(page.getByAltText('Kurisu Calm')).toBeVisible();
      await expect(page.locator('.ds-pair')).toBeHidden();
      await page.waitForTimeout(600);
      expect(await page.locator('.ds-pair polyline').first().getAttribute('points')).toBeNull();

      picture = false;
      await page.reload();
      await app.submitLogin();
      await expect(page.locator('.ds-pair')).toBeVisible();
      await expect(page.getByAltText('Kurisu Calm')).toHaveCount(0);
      await expect(page.locator('.ds-pair polyline').first()).toHaveAttribute('points', / /);
    });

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
        const item = page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: '世界线' });
        await expect(item).toBeVisible();
        // The eight menu entries ("01世界线" … "返回对话ESC") each fade in; collect them as they start.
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
      await expect.poll(collect, { timeout: 30_000 }).toContain('ws2-notice-in 200 cubic-bezier(0.16, 1, 0.3, 1)');
      await expect.poll(collect, { timeout: 30_000 }).toContain('ws2-notice-out 120 cubic-bezier(0.4, 0, 1, 1)');
    });
  });

  test('worldline accents: the session list label is colourless on SG and turns red on β after the shift', async ({ page, app }) => {
    await app.enter('streaming');
    const label = page.getByRole('navigation', { name: '会话' }).getByText('CONVERSATIONS', { exact: true });
    // How far red stands above blue: near nothing for silver, plenty for ember red.
    const redness = () => label.evaluate((node) => {
      const [red, , blue] = getComputedStyle(node).color.match(/[\d.]+/g)!.map(Number);
      return red - blue;
    });
    expect(Math.abs(await redness())).toBeLessThan(30);
    await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
    await page.getByRole('button', { name: '跃迁至 β' }).click();
    await expect(page.getByRole('button', { name: /^世界线 β/ })).toBeVisible();
    await expect.poll(redness).toBeGreaterThan(100);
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

  test('a notice stands clear of the header, whose title keeps its room, and a settings page starts under it', async ({ page, app, console }) => {
    console.allow(/status of 500/);
    console.allow(/Conversation pin update failed/);
    await page.route('**/api/conversations/lab-notes?*', (route) => (route.request().method() === 'PATCH' ? route.fulfill({ status: 500, json: { detail: { code: 'mock_failure' } } }) : route.fallback()));
    await app.enter('streaming');
    await app.session('实验记录').click();
    const title = page.locator('header').getByText('实验记录', { exact: true });
    const whole = await box(title);
    await page.getByRole('button', { name: '会话操作 实验记录' }).click();
    await page.getByRole('menuitem', { name: '置顶' }).click();
    const close = page.getByRole('button', { name: '关闭提示' });
    const notice = page.getByRole('alert').filter({ has: close });
    await expect(notice).toBeVisible();
    const key = await box(page.getByRole('button', { name: /^系统设置/ }));
    expect((await box(notice)).y).toBeGreaterThan(Math.max(whole.y + whole.height, key.y + key.height));
    expect((await box(title)).width).toBe(whole.width);
    await page.getByRole('button', { name: /^系统设置/ }).click();
    const heading = page.getByRole('heading', { name: '世界线', exact: true });
    await expect(heading).toBeVisible();
    await expect.poll(async () => { const [h, n] = [await box(heading), await box(notice)]; return h.y >= n.y + n.height; }).toBe(true);
    await close.click();
    await expect(notice).toBeHidden();
  });

  const SECTIONS = ['世界线', '连接', '声音', '角色与对话', '数据', '用量', '关于'];
  const pageName = (page: Page) => page.locator('[data-surface="page-name"] svg').filter({ has: page.locator('path') });
  for (const [width, height] of [[1080, 640], [1440, 900]]) {
    test(`each system page's name keeps clear of the page above it and of her caption at ${width}×${height}`, async ({ page, app }) => {
      await page.setViewportSize({ width, height });
      await app.enter('streaming');
      await page.getByRole('button', { name: /^系统设置/ }).click();
      const list = page.getByRole('navigation', { name: '系统菜单' });
      const caption = await box(page.getByText('牧瀬紅莉栖', { exact: true }));
      for (const section of SECTIONS) {
        await list.getByRole('button', { name: new RegExp(`^${section}`) }).click();
        const heading = page.getByRole('heading', { name: section, exact: true });
        await expect(heading).toBeVisible();
        await expect(pageName(page)).toHaveCount(1);
        const [name, form] = [await box(pageName(page).locator('path').first()), await box(page.locator('section').filter({ has: heading }))];
        expect(form.y + form.height, section).toBeLessThanOrEqual(name.y);
        expect(name.x + name.width, section).toBeLessThan(caption.x - 40);
        expect(name.y + name.height, section).toBeLessThanOrEqual(height);
      }
    });
  }

  for (const worldline of ['steins_gate', 'beta'] as const) {
    test(`going through the system pages quickly leaves one name, and closing them none (${worldline})`, async ({ page, app }) => {
      await app.enter('streaming', { worldline });
      await page.getByRole('button', { name: /^系统设置/ }).click();
      await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^世界线/ }).focus();
      for (let i = 0; i < 5; i += 1) await page.keyboard.press('ArrowDown');
      await expect(page.getByRole('heading', { name: '用量', exact: true })).toBeVisible();
      await expect(pageName(page)).toHaveCount(1);
      await page.keyboard.press('Escape');
      await expect(pageName(page)).toHaveCount(0);
      // Nothing of the last one goes on drifting over the conversation.
      await expect(page.locator('[data-surface="page-name"] canvas')).toHaveCount(0);
    });

    test(`the system pages turn where the system sets the colours (${worldline})`, async ({ page, app }) => {
      await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'no-preference' });
      await app.enter('streaming', { worldline });
      // β's backdrop of digits is not text to read.
      await expect(page.getByText(/^\/[01]{18}/)).not.toBeVisible();
      await page.getByRole('button', { name: /^系统设置/ }).click();
      await page.getByRole('navigation', { name: '系统菜单' }).getByRole('button', { name: /^数据/ }).click();
      await expect(page.getByRole('heading', { name: '数据', exact: true })).toBeVisible();
    });
  }

  test('a system page is not dimmed when its window is narrowed with the session list open', async ({ page, app }) => {
    await page.setViewportSize({ width: 1300, height: 800 });
    await app.enter('streaming');
    await page.getByRole('button', { name: /^系统设置/ }).click();
    const heading = page.getByRole('heading', { name: '世界线', exact: true });
    const brightest = async () => page.evaluate(async (png) => {
      const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
      const g = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d')!;
      g.drawImage(bitmap, 0, 0);
      return g.getImageData(0, 0, bitmap.width, bitmap.height).data.reduce((most, value, i) => (i % 4 === 1 ? Math.max(most, value) : most), 0);
    }, (await heading.screenshot()).toString('base64'));
    await expect.poll(brightest).toBeGreaterThan(200);
    await page.setViewportSize({ width: 1180, height: 800 });
    await page.waitForTimeout(400);
    expect(await brightest()).toBeGreaterThan(200);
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

    test('the whole header fits: the system key and the switch are not cut off at the right', async ({ page, app }) => {
      await app.enter('streaming');
      for (const name of [/^系统设置/, '断开连接']) {
        const key = await box(page.getByRole('button', { name }));
        expect(key.x + key.width).toBeLessThanOrEqual(1240);
      }
    });

    test('a toast keeps its close button at its top right end', async ({ page, app, console }) => {
      const toast = await failedSwitch(page, app, console);
      const [t, close] = [await box(toast), await box(toast.getByRole('button', { name: '关闭提示' }))];
      expect(t.x + t.width - (close.x + close.width)).toBeLessThan(24);
      expect(close.y).toBeLessThan(t.y + 24);
    });

    test('a toast is at least as wide as a sentence', async ({ page, app, console }) => {
      const toast = await failedSwitch(page, app, console);
      await expect(toast).toHaveCount(1);
      const sentence = toast.getByText('没能打开这段对话，请稍后重试。', { exact: true });
      await expect(sentence).toHaveCount(1);
      await expect(sentence).toBeVisible();
      const measured = await sentence.boundingBox();
      expect(measured).not.toBeNull();
      expect(measured!.width).toBeGreaterThan(0);
      expect(measured!.height).toBeLessThan(30);
    });
  });

  // Low enough that four notices outgrow the room above the composer.
  test.describe('at 1440×420', () => {
    test.use({ viewport: { width: 1440, height: 420 } });

    test('four notices at once stack above the composer, and the stack scrolls past that', async ({ page, app, console }) => {
      console.allow(/status of 500/, /Conversation switch failed/, /Conversation creation failed/, /pin/i);
      const fail = (route: Route) => route.fulfill({ status: 500, json: { detail: { code: 'mock_failure' } } });
      await app.enter('shift-failure');
      const sidebar = page.getByRole('navigation', { name: '会话' });

      // A refused worldline shift.
      await page.getByRole('button', { name: /^世界线 STEINS;GATE/ }).click();
      await page.getByRole('button', { name: '跃迁至 β' }).click();
      const shift = page.getByRole('status').filter({ hasText: '世界线切换失败，已留在原来的世界线。' });
      await expect(shift).toBeVisible();
      await expect(app.session('实验记录')).toBeVisible();
      // A conversation that cannot be created: a first line with a file asks for one.
      await page.route((url) => url.pathname === '/api/conversations', (route) => (route.request().method() === 'POST' ? fail(route) : route.fallback()));
      await sidebar.getByRole('button', { name: '新建会话' }).click();
      await page.locator('form.ws2-composer input[type="file"]').first().setInputFiles({ name: '记录.txt', mimeType: 'text/plain', buffer: Buffer.from('第三组') });
      await expect(page.getByRole('list', { name: '附件' })).toContainText('记录.txt');
      await app.send('看看这个');
      const create = page.getByRole('alert').filter({ hasText: '没能新建对话，请稍后再试。' });
      await expect(create).toBeVisible();
      // A conversation that cannot be opened.
      await page.route('**/api/conversations/lab-notes/messages*', fail);
      await app.session('实验记录').click();
      const open = page.getByRole('status').filter({ hasText: '没能打开这段对话，请稍后重试。' });
      await expect(open).toBeVisible();
      // A pin that does not hold.
      await page.route((url) => url.pathname === '/api/conversations/lab-notes', (route) => (route.request().method() === 'PATCH' ? fail(route) : route.fallback()));
      await sidebar.getByRole('button', { name: '会话操作 实验记录' }).click();
      await page.getByRole('menuitem', { name: '置顶 实验记录' }).click();
      const pin = page.getByRole('alert').filter({ hasText: '置顶「实验记录」失败，已恢复原状态，请稍后重试。' });
      await expect(pin).toBeVisible();
      await expect(shift).toBeVisible();
      await expect(create).toBeVisible();
      await expect(open).toBeVisible();

      const composerTop = (await box(app.composer())).y;
      const notices = [shift, open, create, pin];
      // The newest notice is below the stack's bottom edge: cut off, not laid over the composer.
      await expect(shift).toBeInViewport({ ratio: 1 });
      await expect(pin).not.toBeInViewport({ ratio: 1 });
      for (const notice of notices) {
        const b = await box(notice);
        if (b.y + b.height > composerTop) await expect(notice).not.toBeInViewport({ ratio: 1 });
      }
      // Scrolling the stack brings it up, still above the composer.
      await shift.hover();
      await page.mouse.wheel(0, 600);
      await expect(pin).toBeInViewport({ ratio: 1 });
      const last = await box(pin);
      expect(last.y + last.height).toBeLessThanOrEqual(composerTop);
    });
  });

  test('the composer row holds still: the level sits right of the name, and moving between levels with the slip open moves nothing', async ({ page, app }) => {
    await app.enter('workstation-long');
    const picker = page.getByRole('button', { name: '模型', exact: true });
    const voice = page.getByRole('button', { name: '语音输入' });
    const fixed = async () => ({
      input: await box(app.composer()), send: await box(page.getByRole('button', { name: '发送' })), voice: await box(voice),
    });
    const choose = async (name: string) => {
      await picker.click();
      await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name, exact: true }).click();
      await expect(picker).toContainText(name);
    };
    const before = await fixed();
    await choose('观测模型 5');
    const thinking = page.getByRole('button', { name: '思考', exact: true });
    await expect(thinking).toContainText('思考：medium');
    expect(await fixed()).toEqual(before);
    const [name, level] = [await box(picker), await box(thinking)];
    expect(level.x - (name.x + name.width)).toBeGreaterThanOrEqual(0);
    expect(level.x - (name.x + name.width)).toBeLessThanOrEqual(6);
    expect(Math.abs(level.y + level.height / 2 - (name.y + name.height / 2))).toBeLessThanOrEqual(1);

    await thinking.click();
    const pickerAt = await box(picker);
    const thinkingAt = await box(thinking);
    await page.getByRole('option', { name: 'high' }).click();
    await expect(thinking).toContainText('思考：high');
    expect(await box(thinking)).toEqual(thinkingAt);
    expect(await box(picker)).toEqual(pickerAt);
    expect(await fixed()).toEqual(before);

    // The slider is out over the model's name; it goes back before another model is chosen.
    await page.keyboard.press('Escape');
    await expect(page.getByRole('listbox', { name: '思考' })).toHaveCount(0);
    await choose('本地观测模型 1 · 双语推理与长上下文预览');
    await expect(thinking).toHaveCount(0);
    expect(await fixed()).toEqual(before);
  });

  test('a search switch on 连接 saves without the abilities above it blanking or the page jumping (U 12-21)', async ({ page, app }) => {
    await app.enter('workstation-long');
    await app.openSystemPage(/^连接/);
    const abilities = page.getByRole('list', { name: '能力' }).getByRole('listitem');
    await expect(abilities.filter({ hasText: /^看图/ })).toHaveCount(1);
    const all = await abilities.count();
    const keyless = page.getByRole('button', { name: '没有密钥时用 Tavily 免密钥搜索' });
    await keyless.scrollIntoViewIfNeeded();
    const was = await keyless.getAttribute('aria-pressed');
    const at = await box(keyless);
    let release = () => {};
    const held = new Promise<void>((done) => { release = done; });
    await page.route((url) => url.pathname === '/api/capabilities', async (route) => { await held; await route.fallback(); });

    await keyless.click();
    await expect(keyless).toHaveAttribute('aria-pressed', was === 'true' ? 'false' : 'true');
    await expect(abilities).toHaveCount(all);
    expect(await box(keyless)).toEqual(at);
    release();
  });

  test('in a narrow window a long model name is cut short before the voice and send keys', async ({ page, app }) => {
    await page.setViewportSize({ width: 860, height: 640 });
    await app.enter('workstation-long');
    const picker = page.getByRole('button', { name: '模型', exact: true });
    await picker.click();
    await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name: '本地观测模型 1 · 双语推理与长上下文预览', exact: true }).click();
    await expect(picker).toContainText('本地观测模型 1');
    const [name, voice, send, field] = [
      await box(picker), await box(page.getByRole('button', { name: '语音输入' })), await box(page.getByRole('button', { name: '发送' })), await box(app.composer()),
    ];
    expect(name.x).toBeGreaterThanOrEqual(field.x);
    expect(name.x + name.width).toBeLessThanOrEqual(voice.x);
    expect(voice.x + voice.width).toBeLessThanOrEqual(send.x);
  });

  test('the model deck and the level slip close from their own key, Esc, or a click outside, with no tip flashing up', async ({ page, app }) => {
    await app.enter('workstation-long');
    const picker = page.getByRole('button', { name: '模型', exact: true });
    const deck = page.getByRole('listbox', { name: '模型' });
    await picker.click();
    await expect(deck).toBeVisible();
    await picker.click();
    await expect(deck).toHaveCount(0);
    await expect(picker).toHaveAttribute('aria-expanded', 'false');
    await page.waitForTimeout(PAST_TIP_OPEN_DELAY_MS);
    await expect(page.getByRole('tooltip')).toHaveCount(0);

    await picker.click();
    await page.keyboard.press('Escape');
    await expect(deck).toHaveCount(0);
    await expect(picker).toBeFocused();
    await picker.click();
    await page.mouse.click(10, 300);
    await expect(deck).toHaveCount(0);

    await picker.click();
    await page.getByRole('listbox', { name: '模型' }).getByRole('option', { name: '观测模型 5', exact: true }).click();
    const thinking = page.getByRole('button', { name: '思考', exact: true });
    const slider = page.getByRole('listbox', { name: '思考' });
    await thinking.click();
    await expect(slider).toBeVisible();
    await thinking.click();
    await expect(slider).toHaveCount(0);
    await thinking.click();
    await page.keyboard.press('Escape');
    await expect(slider).toHaveCount(0);
    await expect(thinking).toBeFocused();
  });

  test('the pointer takes the model it was aimed at, however many rows it crosses on the way there', async ({ page, app }) => {
    await app.enter('workstation-long');
    await page.getByRole('navigation', { name: '会话' }).getByRole('button', { name: /^No\./ }).first().click();
    const picker = page.getByRole('button', { name: '模型', exact: true });
    await picker.click();
    const aim = page.getByRole('listbox', { name: '模型' }).getByRole('option', { name: '观测模型 5', exact: true });
    await expect(aim).toBeInViewport({ ratio: 1 });
    const [from, to] = [await box(picker), await box(aim)];
    await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
    await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 24 });
    await page.mouse.down();
    await page.mouse.up();
    await expect(picker).toContainText('观测模型 5');
  });

  test('the models stand whole inside a 768 px window, and the arrow keys never take the marked one out of sight', async ({ page, app }) => {
    await page.setViewportSize({ width: 768, height: 900 });
    await app.enter('workstation-long');
    await page.getByRole('button', { name: '模型', exact: true }).click();
    const rows = page.getByRole('listbox', { name: '模型' }).getByRole('option');
    // It opens on the one in use, wherever that stands in the list.
    await expect(page.getByRole('option', { selected: true })).toBeInViewport({ ratio: 1 });
    const count = await rows.count();
    for (let i = 0; i < count; i++) await page.keyboard.press('ArrowUp');
    await expect(rows.first()).toBeInViewport({ ratio: 1 });
    for (const part of [page.getByRole('group', { name: '连接' }), page.getByRole('textbox', { name: '搜索模型' }), rows.first()]) {
      const at = await box(part);
      expect(at.x).toBeGreaterThanOrEqual(0);
      expect(at.x + at.width).toBeLessThanOrEqual(768);
    }
    for (let i = 1; i < count; i++) { await page.keyboard.press('ArrowDown'); await expect(rows.nth(i)).toBeInViewport({ ratio: 1 }); }
    for (let i = count - 2; i >= 0; i--) { await page.keyboard.press('ArrowUp'); await expect(rows.nth(i)).toBeInViewport({ ratio: 1 }); }
    await page.keyboard.type('观测模型 11');
    await expect(rows).toHaveCount(1);
    await expect(rows).toBeInViewport({ ratio: 1 });
  });

  test('refreshing the models leaves them open, with the search ready to type in', async ({ page, app }) => {
    await app.enter('workstation-long');
    await page.getByRole('button', { name: '模型', exact: true }).click();
    const refreshed = page.waitForResponse((response) => /\/api\/providers\/[^/]+\/models/.test(response.url()));
    await page.getByRole('button', { name: '刷新模型列表' }).click();
    await refreshed;
    await expect(page.getByRole('button', { name: '刷新模型列表' })).toBeEnabled();
    await expect(page.getByRole('listbox', { name: '模型' }).getByRole('option').first()).toBeVisible();
    await expect(page.getByRole('textbox', { name: '搜索模型' })).toBeFocused();
  });

  test('nothing opened from the foot of the composer covers the line being written in it', async ({ page, app }) => {
    await app.enter('drafting');
    const line = app.composer();
    await line.fill('写到一半的一行');
    const written = await box(line);
    const clear = (at: { y: number; height: number }) => at.y + at.height <= written.y || at.y >= written.y + written.height;
    for (const [key, opened] of [
      ['模型', page.getByRole('listbox', { name: '模型' })],
      ['思考', page.getByRole('listbox', { name: '思考' })],
      ['添加附件', page.getByRole('menu')],
    ] as const) {
      await page.getByRole('button', { name: key, exact: true }).click();
      await expect(opened).toBeVisible();
      expect(clear(await box(opened)), key).toBe(true);
      await page.keyboard.press('Escape');
      await expect(opened).toHaveCount(0);
      await expect(line).toHaveValue('写到一半的一行');
    }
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

  test.describe('at 1080×1040', () => {
    test.use({ viewport: { width: 1080, height: 1040 } });
    for (const worldline of ['steins_gate', 'beta'] as const) {
      test(`${worldline}: top-right controls stay inside the viewport with no horizontal overflow and the conversation column keeps its 440 px minimum`, async ({ page, app }) => {
        await app.enter('streaming', { worldline });
        const sys = await box(page.getByRole('button', { name: /^系统设置/ }));
        const disc = await box(page.getByRole('button', { name: '断开连接' }));
        const talk = await box(page.locator('.ws2-talk'));
        expect(sys.x).toBeGreaterThanOrEqual(0);
        expect(sys.x + sys.width).toBeLessThanOrEqual(1080);
        expect(disc.x).toBeGreaterThanOrEqual(0);
        expect(disc.x + disc.width).toBeLessThanOrEqual(1080);
        expect(talk.width).toBeGreaterThanOrEqual(440);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      });
    }
  });

  test('at the smallest window the app allows, the header still shows a short conversation title whole', async ({ page, app }) => {
    await page.setViewportSize({ width: 1080, height: 640 });
    await app.enter('drafting');
    await page.getByRole('button', { name: '展开会话列表' }).first().click();
    await app.session('图纸样张').click();
    await expect(page.getByRole('button', { name: '图纸 2 张' })).toBeVisible();
    const title = page.getByText('图纸样张', { exact: true });
    // The list names it too until it has folded away.
    await expect(title).toHaveCount(1);
    await expect(title).toBeVisible();
    expect(await title.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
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

for (const worldline of ['steins_gate', 'beta'] as const) {
  test(`workstation-long: what cannot be undone stays red under the pointer and the keys (${worldline})`, async ({ page, app }) => {
    await app.enter('workstation-long', { worldline });
    await page.getByRole('navigation', { name: '会话' }).getByRole('article').first().click({ button: 'right' });
    const act = page.getByRole('menuitem', { name: /^删除 / });
    const ink = () => act.evaluate((el) => getComputedStyle(el).color);
    const rest = await ink();
    await page.keyboard.press('End');
    await expect(act).toBeFocused();
    expect(await ink()).toBe(rest);
    await page.getByRole('menuitem', { name: /^重命名 / }).hover();
    await act.hover();
    await expect(act).toBeFocused();
    expect(await ink()).toBe(rest);
  });

  test(`empty: the line pencilled under the meter keeps clear of the drawing's caption (${worldline})`, async ({ page, app }) => {
    await app.open('empty', { worldline });
    await app.submitLogin('Gott würfelt nicht');
    const note = page.locator('.ws2-egg-note');
    const caption = page.getByText(/^FIG\. 4 — /);
    await expect(note).toBeVisible();
    const [above, below] = [await box(note), await box(caption)];
    // The note is tilted, so its box is a few pixels taller than its letters.
    expect(above.y + above.height - 5).toBeLessThan(below.y);
  });
}
