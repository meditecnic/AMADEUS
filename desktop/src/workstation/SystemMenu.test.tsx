import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useEffect, useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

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
