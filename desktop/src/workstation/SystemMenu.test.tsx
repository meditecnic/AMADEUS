import fs from 'node:fs';
import path from 'node:path';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect, useRef, useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { AssetPackGroup } from './AssetPackGroup';
import { ConnectionsPanel } from './ConnectionsPanel';
import { DataPanel } from './DataPanel';
import { SoundChannel, SystemMenu, type MenuSection } from './SystemMenu';
import { UsagePanel } from './UsagePanel';
import { WorldlinePanel } from './WorldlinePanel';

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('SystemMenu (T27 / T28 keep-alive & title drafting)', () => {
  it('keeps visited DataPanel and UsagePanel mounted across section switches without refetching or flashing ellipsis', async () => {
    let dataMounts = 0;
    let usageMounts = 0;
    let dataStatusFetches = 0;
    let usageFetches = 0;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') {
        dataStatusFetches += 1;
        return json(200, {
          status: 'ok',
          detail: null,
          backups: [
            {
              id: '20261129T040000000000Z-manual',
              time: '2026-11-29T04:00:00+00:00',
              reason: 'manual',
              size: 2_048,
              app_version: '0.1.1',
              can_restore: true,
            },
          ],
        });
      }
      if (url === '/api/data/location') return json(404, { detail: 'Not Found' });
      if (url === '/api/data/disk') return json(404, { detail: 'Not Found' });
      if (url.startsWith('/api/data/usage?')) {
        usageFetches += 1;
        return json(200, {
          estimate: true,
          range: 'month',
          tz: -300,
          groups: [
            {
              provider_id: 'deepseek',
              model_id: 'deepseek-chat',
              calls: 12,
              input_tokens: 1000,
              output_tokens: 500,
              cached_tokens: 0,
              unreported_calls: 0,
              unestimated_calls: 0,
              pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
              estimated_cost: 0.42,
            },
          ],
          totals_by_currency: { CNY: 0.42 },
          unreported_calls: 0,
          unpriced_models: [],
        });
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    function Probe({ onMount }: { onMount: () => void }) {
      useEffect(() => {
        onMount();
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, []);
      return null;
    }

    function Harness({ initialOpen = true }: { initialOpen?: boolean }) {
      const [open, setOpen] = useState(initialOpen);
      const [section, setSection] = useState<MenuSection>('worldline');
      return (
        <div className="ws2">
          <button type="button" onClick={() => setOpen((v) => !v)}>toggle-menu</button>
          <SystemMenu open={open} section={section} onSection={setSection} onClose={() => setOpen(false)}>
            <SystemMenu.Pane section="worldline">
              <WorldlinePanel worldline="steins_gate" busy={false} onShift={vi.fn()} />
            </SystemMenu.Pane>
            <SystemMenu.Pane section="data">
              <Probe onMount={() => { dataMounts += 1; }} />
              <DataPanel />
            </SystemMenu.Pane>
            <SystemMenu.Pane section="usage">
              <Probe onMount={() => { usageMounts += 1; }} />
              <UsagePanel conversationId="conv-1" providerName={() => 'DeepSeek'} />
            </SystemMenu.Pane>
          </SystemMenu>
        </div>
      );
    }

    const { container } = render(<Harness />);
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    const body = container.querySelector('.ws2-sys-body')!;
    const content = container.querySelector('.ws2-sys-content')!;

    // On initial open, DraftWord renders once and Data/Usage are lazily not mounted yet.
    expect(body.querySelector('header h2 .draft')).not.toBeNull();
    expect(dataMounts).toBe(0);
    expect(usageMounts).toBe(0);
    // C23: WorldlinePanel concise copy
    expect(screen.getByText('两条世界线的会话与记忆各自独立。')).toBeInTheDocument();

    const phaseOnOpen = content.getAttribute('data-anim-phase');

    // Switch to 05 数据: mounts once, loads backups, DraftWord does NOT replay on section switch.
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    expect(await screen.findByText('未启用')).toBeInTheDocument();
    expect(dataMounts).toBe(1);
    expect(dataStatusFetches).toBe(1);
    expect(body.querySelector('header h2 .draft')).toBeNull();
    expect(body.querySelector('header h2')).toHaveTextContent('数据');
    expect(content.getAttribute('data-anim-phase')).not.toBe(phaseOnOpen);
    expect(container.querySelector('.ws2-sys-body')).toBe(body);

    const dataNode = container.querySelector('.ws2-data');
    expect(dataNode).not.toBeNull();

    // Switch to 06 用量: mounts once, loads report, C33 concise copy, DataPanel stays mounted (hidden).
    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    await waitFor(() => expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥0.42'));
    expect(screen.getByText('按模型参考价估算，以服务商账单为准。')).toBeInTheDocument();
    expect(usageMounts).toBe(1);
    expect(usageFetches).toBe(1);
    expect(container.querySelector('.ws2-data')).toBe(dataNode);
    expect(container.querySelector('.ws2-sys-pane[data-section="data"]')).toHaveAttribute('hidden');

    const usageNode = container.querySelector('.ws2-usage');
    expect(usageNode).not.toBeNull();

    // Switch back to 05 数据 and back to 06 用量: ZERO remounts, ZERO refetches, ZERO `…` flash!
    fireEvent.click(within(nav).getByRole('button', { name: /数据/ }));
    expect(container.querySelector('.ws2-data')).toBe(dataNode);
    expect(dataMounts).toBe(1);
    expect(dataStatusFetches).toBe(1);

    fireEvent.click(within(nav).getByRole('button', { name: /用量/ }));
    expect(container.querySelector('.ws2-usage')).toBe(usageNode);
    expect(usageMounts).toBe(1);
    expect(usageFetches).toBe(1);
    expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥0.42');
    expect(within(usageNode as HTMLElement).queryByText('…')).toBeNull();

    // Close and reopen menu: DraftWord plays once on reopen, and UsagePanel quietly refreshes without flashing `…`.
    fireEvent.click(screen.getByRole('button', { name: 'toggle-menu' }));
    fireEvent.click(screen.getByRole('button', { name: 'toggle-menu' }));
    expect(body.querySelector('header h2 .draft')).not.toBeNull();
    await waitFor(() => expect(usageFetches).toBe(2));
    expect(usageMounts).toBe(1);
    expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥0.42');
  });
});

describe('SoundChannel (B01 / C25 positive polarity)', () => {
  it('ticks/lights the toggle when enabled and disables slider when toggled off', () => {
    const onEnabled = vi.fn();
    const { container, rerender } = render(
      <div className="ws2">
        <SoundChannel name="角色语音" hint="红莉栖的日语语音" volume={0.8} onVolume={vi.fn()} enabled={true} onEnabled={onEnabled} />
      </div>,
    );

    const toggle = screen.getByRole('button', { name: '启用角色语音' });
    expect(toggle).toHaveTextContent('开启');
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(toggle).toHaveClass('on');
    expect(screen.getByRole('slider', { name: '角色语音音量' })).toBeEnabled();
    expect(container.querySelector('.ws2-channel')).not.toHaveClass('muted');

    fireEvent.click(toggle);
    expect(onEnabled).toHaveBeenCalledWith(false);

    rerender(
      <div className="ws2">
        <SoundChannel name="角色语音" hint="红莉栖的日语语音" volume={0.8} onVolume={vi.fn()} enabled={false} onEnabled={onEnabled} />
      </div>,
    );
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(toggle).not.toHaveClass('on');
    expect(screen.getByRole('slider', { name: '角色语音音量' })).toBeDisabled();
    expect(container.querySelector('.ws2-channel')).toHaveClass('muted');

    fireEvent.click(toggle);
    expect(onEnabled).toHaveBeenCalledWith(true);
  });
});

describe('UsagePanel keep-alive invalidation (rework 1 #1)', () => {
  it('drops stale conversation usage and falls back to month without 422 when conversationId clears after a shift', async () => {
    const requestedUrls: string[] = [];
    let failMonth = false;

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (!url.startsWith('/api/data/usage?')) throw new Error(`unexpected fetch: ${url}`);
      requestedUrls.push(url);
      const parsed = new URL(url, 'http://localhost');
      const range = parsed.searchParams.get('range');
      const convId = parsed.searchParams.get('conversation_id');
      if (range === 'conversation' && !convId) {
        return json(422, { detail: { code: 'conversation_id_required' } });
      }
      if (range === 'month' && failMonth) {
        return json(500, { detail: { code: 'unreachable' } });
      }
      if (range === 'conversation' && convId === 'conv-sg') {
        return json(200, {
          estimate: true,
          range: 'conversation',
          tz: -300,
          groups: [
            {
              provider_id: 'deepseek',
              model_id: 'sg-only-model',
              calls: 7,
              input_tokens: 700,
              output_tokens: 300,
              cached_tokens: 0,
              unreported_calls: 0,
              unestimated_calls: 0,
              pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
              estimated_cost: 9.87,
            },
          ],
          totals_by_currency: { CNY: 9.87 },
          unreported_calls: 0,
          unpriced_models: [],
        });
      }
      if (range === 'conversation' && convId === 'conv-other') {
        return json(500, { detail: { code: 'unreachable' } });
      }
      return json(200, {
        estimate: true,
        range: 'month',
        tz: -300,
        groups: [
          {
            provider_id: 'deepseek',
            model_id: 'monthly-model',
            calls: 2,
            input_tokens: 200,
            output_tokens: 100,
            cached_tokens: 0,
            unreported_calls: 0,
            unestimated_calls: 0,
            pricing: { currency: 'CNY', input: 2, output: 8, cached_input: 0.5 },
            estimated_cost: 1.11,
          },
        ],
        totals_by_currency: { CNY: 1.11 },
        unreported_calls: 0,
        unpriced_models: [],
      });
    }));

    function Harness() {
      const [open, setOpen] = useState(true);
      const [section, setSection] = useState<MenuSection>('usage');
      const [conversationId, setConversationId] = useState<string | null>('conv-sg');
      return (
        <div className="ws2">
          <button type="button" onClick={() => setConversationId('conv-other')}>switch-conv-other</button>
          <button type="button" onClick={() => { setOpen(false); setConversationId(null); }}>shift-to-beta</button>
          <button type="button" onClick={() => { setSection('usage'); setOpen(true); }}>reopen-usage</button>
          <SystemMenu open={open} section={section} onSection={setSection} onClose={() => setOpen(false)}>
            <SystemMenu.Pane section="usage">
              <UsagePanel conversationId={conversationId} providerName={() => 'DeepSeek'} />
            </SystemMenu.Pane>
          </SystemMenu>
        </div>
      );
    }

    const { container } = render(<Harness />);
    await waitFor(() => expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥1.11'));

    // Select "这个会话" for SG conversation and wait for its table.
    fireEvent.click(screen.getByRole('radio', { name: '这个会话' }));
    await waitFor(() => expect(screen.getByText('sg-only-model')).toBeInTheDocument());
    expect(container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥9.87');

    // Switching to another conversation whose request fails must not keep rendering conv-sg's table.
    fireEvent.click(screen.getByRole('button', { name: 'switch-conv-other' }));
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
    expect(screen.queryByText('sg-only-model')).toBeNull();
    expect(container.querySelector('.ws2-usage-table')).toBeNull();

    // Reload conv-sg, then shift to β while month fetch fails first: old conv-sg table must disappear
    // and "这个会话" must fall back to "本月" without sending any 422 request missing conversation_id.
    cleanup();
    requestedUrls.length = 0;
    failMonth = false;
    const view = render(<Harness />);
    await waitFor(() => expect(view.container.querySelector('.ws2-usage-sum .amt')).toHaveTextContent('¥1.11'));
    fireEvent.click(screen.getByRole('radio', { name: '这个会话' }));
    await waitFor(() => expect(screen.getByText('sg-only-model')).toBeInTheDocument());

    failMonth = true;
    fireEvent.click(screen.getByRole('button', { name: 'shift-to-beta' }));
    fireEvent.click(screen.getByRole('button', { name: 'reopen-usage' }));

    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
    expect(screen.queryByText('sg-only-model')).toBeNull();
    expect(view.container.querySelector('.ws2-usage-table')).toBeNull();
    expect(screen.getByRole('radio', { name: '本月' })).toHaveAttribute('aria-checked', 'true');
    const convRadio = screen.getByRole('radio', { name: '这个会话' });
    expect(convRadio).toBeDisabled();
    expect(convRadio).toHaveAttribute('aria-checked', 'false');

    const badConvRequests = requestedUrls.filter((u) => {
      const parsed = new URL(u, 'http://localhost');
      return parsed.searchParams.get('range') === 'conversation' && !parsed.searchParams.get('conversation_id');
    });
    expect(badConvRequests).toEqual([]);
  });
});

describe('SystemMenu closed-state inert boundary and data-page fold toggles', () => {
  it('toggles passcode, location, and asset-pack folds and marks the closed menu aria-hidden and inert', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') return json(200, { status: 'ok', detail: null, backups: [] });
      if (url === '/api/data/location') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          default_path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/disk') return json(200, { categories: {}, total_bytes: 0 });
      if (url === '/api/data/asset-pack') {
        return json(200, {
          installed: false,
          complete: false,
          movable: true,
          path: '/tmp/amadeus-data/asset-pack',
          source: 'data_dir',
          name: null,
          version: null,
          size_bytes: 0,
          required_count: 34,
          present_count: 0,
          missing_files: [],
        });
      }
      return json(200, {});
    }));

    const { container, rerender } = render(
      <div className="ws2" data-wl="sg">
        <SystemMenu open={true} section="data" onSection={vi.fn()} onClose={vi.fn()}>
          <DataPanel />
          <AssetPackGroup />
        </SystemMenu>
      </div>,
    );

    const passcodeBtn = await screen.findByRole('button', { name: '设口令' });
    const passcodeFold = document.getElementById(passcodeBtn.getAttribute('aria-controls')!)!;
    expect(passcodeFold).toHaveAttribute('aria-hidden', 'true');
    expect(passcodeFold).toHaveAttribute('inert');
    fireEvent.click(passcodeBtn);
    expect(passcodeFold).toHaveAttribute('aria-hidden', 'false');
    expect(passcodeFold).not.toHaveAttribute('inert');
    fireEvent.click(within(passcodeFold).getByRole('button', { name: '取消' }));
    expect(passcodeFold).toHaveAttribute('aria-hidden', 'true');
    expect(passcodeFold).toHaveAttribute('inert');

    const moveBtn = await screen.findByRole('button', { name: '更改位置' });
    const moveFold = document.getElementById(moveBtn.getAttribute('aria-controls')!)!;
    expect(moveBtn).toHaveAttribute('aria-expanded', 'false');
    expect(moveFold).toHaveAttribute('aria-hidden', 'true');
    fireEvent.click(moveBtn);
    expect(moveBtn).toHaveAttribute('aria-expanded', 'true');
    expect(moveFold).toHaveAttribute('aria-hidden', 'false');
    fireEvent.click(moveBtn);
    expect(moveBtn).toHaveAttribute('aria-expanded', 'false');
    expect(moveFold).toHaveAttribute('aria-hidden', 'true');

    const manualPackBtn = await screen.findByRole('button', { name: /手动输入路径/ });
    const packFold = document.getElementById(manualPackBtn.getAttribute('aria-controls')!)!;
    expect(manualPackBtn).toHaveAttribute('aria-expanded', 'false');
    expect(packFold).toHaveAttribute('aria-hidden', 'true');
    fireEvent.click(manualPackBtn);
    expect(manualPackBtn).toHaveAttribute('aria-expanded', 'true');
    expect(packFold).toHaveAttribute('aria-hidden', 'false');
    fireEvent.click(manualPackBtn);
    expect(manualPackBtn).toHaveAttribute('aria-expanded', 'false');
    expect(packFold).toHaveAttribute('aria-hidden', 'true');

    // Closing SystemMenu keeps it aria-hidden and inert so descendant controls cannot be reached.
    rerender(
      <div className="ws2" data-wl="sg">
        <SystemMenu open={false} section="data" onSection={vi.fn()} onClose={vi.fn()}>
          <DataPanel />
          <AssetPackGroup />
        </SystemMenu>
      </div>,
    );
    const menuEl = container.querySelector('.ws2-sysmenu')!;
    expect(menuEl).toHaveAttribute('aria-hidden', 'true');
    expect(menuEl).toHaveAttribute('inert');
    expect(screen.queryByRole('navigation', { name: '系统菜单' })).toBeNull();
  });

  it('moves focus into the active menu item on open and returns focus to returnFocusRef on Escape, back button, or controlled close', () => {
    function Harness() {
      const [open, setOpen] = useState(false);
      const [section, setSection] = useState<MenuSection>('connections');
      const triggerRef = useRef<HTMLButtonElement>(null);
      return (
        <div className="ws2">
          <button ref={triggerRef} type="button" onClick={() => setOpen(true)}>系统设置</button>
          <button type="button" onClick={() => setOpen(false)}>外部关闭</button>
          <SystemMenu
            open={open}
            section={section}
            onSection={setSection}
            onClose={() => setOpen(false)}
            returnFocusRef={triggerRef}
          >
            <SystemMenu.Pane section="connections">
              <button type="button">内容按钮</button>
            </SystemMenu.Pane>
          </SystemMenu>
        </div>
      );
    }

    render(<Harness />);
    const trigger = screen.getByRole('button', { name: '系统设置' });
    trigger.focus();

    fireEvent.click(trigger);
    const nav = screen.getByRole('navigation', { name: '系统菜单' });
    const connectionsBtn = within(nav).getByRole('button', { name: /连接/ });
    expect(document.activeElement).toBe(connectionsBtn);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(document.activeElement).toBe(trigger);

    fireEvent.click(trigger);
    expect(document.activeElement).toBe(within(screen.getByRole('navigation', { name: '系统菜单' })).getByRole('button', { name: /连接/ }));

    fireEvent.click(within(screen.getByRole('navigation', { name: '系统菜单' })).getByRole('button', { name: /返回对话/ }));
    expect(document.activeElement).toBe(trigger);

    fireEvent.click(trigger);
    const innerBtn = screen.getByRole('button', { name: '内容按钮' });
    innerBtn.focus();
    fireEvent.click(screen.getByRole('button', { name: '外部关闭' }));
    expect(document.activeElement).toBe(trigger);
  });
});

function extractReducedMotionRules(css: string): string {
  const marker = '@media (prefers-reduced-motion: reduce)';
  const chunks: string[] = [];
  let pos = 0;
  while (true) {
    const start = css.indexOf(marker, pos);
    if (start === -1) break;
    const openBrace = css.indexOf('{', start + marker.length);
    if (openBrace === -1) break;
    let depth = 1;
    let i = openBrace + 1;
    while (i < css.length && depth > 0) {
      if (css[i] === '{') depth += 1;
      else if (css[i] === '}') depth -= 1;
      i += 1;
    }
    // jsdom drops an entire comma-separated selector list if any branch contains a pseudo-element.
    // Stripping `::before`/`::after` branches preserves the exact element-matching selector (`.ws2 *:not([data-reduced-fade])`).
    chunks.push(css.slice(openBrace + 1, i - 1).replace(/,\s*[^,{]*::(?:before|after)/g, ''));
    pos = i;
  }
  return chunks.join('\n');
}

// Temporary guard: remove once `look.journey.ts` covers SystemMenu folds (Passcode, Location,
// AssetPack) and closed-state transitions under `prefers-reduced-motion: reduce` ([494]).
describe('Reduced-motion fade exemptions for SystemMenu and .ws2-fold (rework 1 #4)', () => {
  it('keeps 120ms opacity transitions without transform under prefers-reduced-motion while zeroing child transitions', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/auth/state') return json(200, { passcode_set: false });
      if (url === '/api/data/status') return json(200, { status: 'ok', detail: null, backups: [] });
      if (url === '/api/data/location') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          default_path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/disk') return json(200, { categories: {}, total_bytes: 0 });
      if (url === '/api/data/asset-pack') {
        return json(200, {
          installed: false,
          complete: false,
          movable: true,
          path: '/tmp/amadeus-data/asset-pack',
          source: 'data_dir',
          name: null,
          version: null,
          size_bytes: 0,
          required_count: 34,
          present_count: 0,
          missing_files: [],
        });
      }
      return json(200, {});
    }));

    const cssFiles = [
      path.resolve(__dirname, '../design-system/motion.css'),
      path.resolve(__dirname, './workstation.css'),
      path.resolve(__dirname, './topbar.css'),
      path.resolve(__dirname, './glyphs.css'),
      path.resolve(__dirname, './sessions.css'),
      path.resolve(__dirname, './entrance.css'),
      path.resolve(__dirname, './conversation.css'),
      path.resolve(__dirname, './stage.css'),
      path.resolve(__dirname, './notices.css'),
      path.resolve(__dirname, './pages.css'),
      path.resolve(__dirname, './system.css'),
    ];
    const styles: HTMLStyleElement[] = [];
    for (const file of cssFiles) {
      const raw = fs.readFileSync(file, 'utf8');
      const baseStyle = document.createElement('style');
      baseStyle.textContent = raw;
      document.head.appendChild(baseStyle);
      styles.push(baseStyle);

      const reducedStyle = document.createElement('style');
      reducedStyle.textContent = extractReducedMotionRules(raw);
      document.head.appendChild(reducedStyle);
      styles.push(reducedStyle);
    }

    try {
      const { container, rerender } = render(
        <div className="ws2" data-wl="sg">
          <SystemMenu open={true} section="connections" onSection={vi.fn()} onClose={vi.fn()}>
            <ConnectionsPanel
              providers={[{
                id: 'deepseek',
                display_name: 'DeepSeek',
                default_model: 'deepseek-chat',
                configured: true,
                credential_required: true,
                model_discovery: false,
                enabled: true,
              }]}
              activeProviderId="deepseek"
              activeModelId="deepseek-chat"
              locked={false}
              checkFor={() => undefined}
              onCheck={vi.fn(async () => null)}
              onUse={vi.fn()}
              onAdmit={vi.fn(async () => {})}
              onReload={vi.fn(async () => {})}
              onConfigChanged={vi.fn()}
              search={{
                active: 'tavily',
                providers: { tavily: { label: 'Tavily', configured: false } },
                onSelect: vi.fn(async () => {}),
                onSaveKey: vi.fn(async () => {}),
                onClear: vi.fn(async () => {}),
              }}
            />
            <DataPanel />
            <AssetPackGroup />
          </SystemMenu>
        </div>,
      );

      await waitFor(() => expect(container.querySelectorAll('.ws2-fold')).toHaveLength(4));

      const sysMenu = container.querySelector('.ws2-sysmenu') as HTMLElement;
      const sysItems = Array.from(container.querySelectorAll<HTMLElement>('.ws2-sys-item'));
      const sysBody = container.querySelector('.ws2-sys-body') as HTMLElement;
      const folds = Array.from(container.querySelectorAll<HTMLElement>('.ws2-fold'));

      expect(sysItems).toHaveLength(8); // 7 sections + back button
      expect(folds).toHaveLength(4); // ConnectedRow, PasscodeGroup, LocationGroup, AssetPackGroup

      for (const item of sysItems) {
        const cs = getComputedStyle(item);
        expect(cs.transition).not.toBe('none');
        expect(cs.transition).toContain('opacity');
        expect(cs.transition).not.toContain('transform');
        expect(cs.transform).toBe('none');
        expect(cs.animationName === '' || cs.animationName === 'none').toBe(true);
      }
      const openBodyCs = getComputedStyle(sysBody);
      expect(openBodyCs.transition).not.toBe('none');
      expect(openBodyCs.transition).toContain('opacity');
      expect(openBodyCs.transition).not.toContain('transform');
      expect(openBodyCs.animationName === '' || openBodyCs.animationName === 'none').toBe(true);

      for (const fold of folds) {
        const closedCs = getComputedStyle(fold);
        expect(closedCs.transition).not.toBe('none');
        expect(closedCs.transition).toContain('opacity');
        expect(closedCs.transition).not.toContain('transform');
        expect(closedCs.transition).not.toContain('grid-template-rows');
        expect(closedCs.animationName === '' || closedCs.animationName === 'none').toBe(true);

        fold.classList.add('is-open');
        const openCs = getComputedStyle(fold);
        expect(openCs.transition).not.toBe('none');
        expect(openCs.transition).toContain('opacity');
        expect(openCs.transition).not.toContain('transform');
        expect(openCs.transition).not.toContain('grid-template-rows');
        expect(openCs.animationName === '' || openCs.animationName === 'none').toBe(true);
        fold.classList.remove('is-open');
      }

      for (const el of [sysMenu, ...sysItems, sysBody, ...folds]) {
        const attr = el.getAttribute('data-reduced-fade');
        expect(attr).toBeTruthy();
        expect(attr).not.toBe('in');
        expect(attr).not.toBe('out');
      }

      const itemLabel = container.querySelector('.ws2-sys-item .zh') as HTMLElement;
      expect(getComputedStyle(itemLabel).transition).toBe('none');
      const foldInner = container.querySelector('.ws2-fold-inner') as HTMLElement;
      expect(getComputedStyle(foldInner).transition).toBe('none');

      rerender(
        <div className="ws2" data-wl="sg">
          <SystemMenu open={false} section="connections" onSection={vi.fn()} onClose={vi.fn()}>
            <div />
          </SystemMenu>
        </div>,
      );
      const closedMenuCs = getComputedStyle(container.querySelector('.ws2-sysmenu') as HTMLElement);
      expect(closedMenuCs.transition).not.toBe('none');
      expect(closedMenuCs.transition).toContain('visibility');
      expect(closedMenuCs.transition).not.toContain('transform');

      const closedItemCs = getComputedStyle(container.querySelector('.ws2-sys-item') as HTMLElement);
      expect(closedItemCs.transition).not.toBe('none');
      expect(closedItemCs.transition).toContain('opacity');
      expect(closedItemCs.transition).not.toContain('transform');
      expect(closedItemCs.transform).toBe('none');

      const closedBodyCs = getComputedStyle(container.querySelector('.ws2-sys-body') as HTMLElement);
      expect(closedBodyCs.transition).not.toBe('none');
      expect(closedBodyCs.transition).toContain('opacity');
      expect(closedBodyCs.transition).not.toContain('transform');
    } finally {
      for (const s of styles) s.remove();
    }
  });
});
