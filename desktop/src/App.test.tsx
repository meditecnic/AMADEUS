import { useEffect } from 'react';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { DataStatus } from './workstation/dataApi';

const dataStatusMock = vi.hoisted(() => vi.fn<() => Promise<DataStatus>>());
const workstationCleanupMock = vi.hoisted(() => vi.fn());

vi.mock('./assetPack', () => ({ loadAssetPack: vi.fn(async () => false) }));
vi.mock('./components/SalieriLogin', () => ({
  SalieriLogin: ({ onLoginSuccess }: { onLoginSuccess?: () => void }) => (
    <div data-testid="salieri-login">
      <button type="button" onClick={() => onLoginSuccess?.()}>mock-login</button>
    </div>
  ),
}));
vi.mock('./components/Workstation', () => ({
  Workstation: ({ onLogout }: { onLogout?: () => void }) => {
    useEffect(() => () => { workstationCleanupMock(); }, []);
    return (
      <div data-testid="workstation">
        <span className="ws-frame-marker">frozen-frame</span>
        <button type="button" onClick={() => onLogout?.()}>mock-logout</button>
      </div>
    );
  },
}));
vi.mock('./workstation/dataApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./workstation/dataApi')>();
  return {
    ...actual,
    dataStatus: dataStatusMock,
  };
});

import App from './App';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  localStorage.clear();
  dataStatusMock.mockReset();
  workstationCleanupMock.mockReset();
});

describe('App data availability routing', () => {
  it('routes restore_failed with available: false into DataRecovery with interrupted-restore guidance', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'restore_failed',
      available: false,
      detail: 'rollback failed',
      backups: [],
    });

    render(<App />);

    expect(await screen.findByRole('heading', { name: '上次恢复未完成' })).toBeInTheDocument();
    expect(screen.getByText('上次恢复未完成且未能自动还原，请重新选择有效备份恢复，或打开数据目录处理。')).toBeInTheDocument();
    expect(screen.queryByTestId('salieri-login')).toBeNull();
  });

  it('allows restore_failed with available: true to proceed to login and workstation', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'restore_failed',
      available: true,
      detail: 'rolled back cleanly',
      backups: [],
    });

    render(<App />);

    expect(await screen.findByTestId('salieri-login')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '上次恢复未完成' })).toBeNull();
    expect(screen.queryByRole('heading', { name: '数据异常' })).toBeNull();
  });

  it('allows restore_failed when available is omitted (dev-mock compatibility)', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'restore_failed',
      detail: 'rolled back cleanly',
      backups: [],
    });

    render(<App />);

    expect(await screen.findByTestId('salieri-login')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '上次恢复未完成' })).toBeNull();
  });

  it('routes corrupt database into DataRecovery with corrupt fault heading', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'corrupt',
      available: false,
      detail: 'database disk image is malformed',
      backups: [],
    });

    render(<App />);

    expect(await screen.findByRole('heading', { name: '数据异常' })).toBeInTheDocument();
    expect(screen.queryByTestId('salieri-login')).toBeNull();
  });

  it('T02: fades in login/recovery on ready and reflects stored worldline on app container', async () => {
    localStorage.setItem('amadeus_pc_worldline', 'beta');
    dataStatusMock.mockResolvedValue({
      status: 'ok',
      available: true,
      detail: '',
      backups: [],
    });

    const { container } = render(<App />);

    expect(container.querySelector('.app-main-container')).toHaveAttribute('data-wl', 'beta');
    expect(await screen.findByTestId('salieri-login')).toBeInTheDocument();
    const loginLayer = container.querySelector('.app-login-layer');
    expect(loginLayer).toHaveClass('app-view-enter');
    expect(loginLayer).toHaveAttribute('data-reduced-fade', 'in');
  });

  it('T02: probe stage stays silent under 300ms, shows breathing dot at 300ms, and fades in copy at 500ms without remounting the dot', async () => {
    vi.useFakeTimers();
    let resolveStatus!: (status: DataStatus) => void;
    dataStatusMock.mockImplementation(() => new Promise<DataStatus>((resolve) => { resolveStatus = resolve; }));

    const { container } = render(<App />);

    const probeLayer = screen.getByTestId('app-probe-layer');
    expect(probeLayer).toHaveAttribute('data-loading-stage', 'silent');
    expect(container.querySelector('.app-probe-dot')).toBeNull();
    expect(screen.queryByText('正在读取本地状态…')).toBeNull();

    act(() => { vi.advanceTimersByTime(299); });
    expect(container.querySelector('.app-probe-dot')).toBeNull();

    act(() => { vi.advanceTimersByTime(1); });
    expect(probeLayer).toHaveAttribute('data-loading-stage', 'indicator');
    const dot = container.querySelector('.app-probe-dot');
    expect(dot).not.toBeNull();
    expect(screen.queryByText('正在读取本地状态…')).toBeNull();

    act(() => { vi.advanceTimersByTime(200); });
    expect(probeLayer).toHaveAttribute('data-loading-stage', 'copy');
    expect(container.querySelector('.app-probe-dot')).toBe(dot);
    const copy = screen.getByText('正在读取本地状态…');
    expect(copy).toHaveClass('app-probe-copy');
    expect(copy).toHaveAttribute('data-reduced-fade', 'in');

    await act(async () => {
      resolveStatus({ status: 'ok', available: true, detail: '', backups: [] });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
  });

  it('T04: logout unmounts Workstation immediately on confirm while fading out an inert frozen snapshot before login fades in', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'ok',
      available: true,
      detail: '',
      backups: [],
    });

    const { container } = render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'mock-login' }));
    expect(screen.getByTestId('workstation')).toBeInTheDocument();
    expect(workstationCleanupMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'mock-logout' }));

    // Live Workstation unmounts immediately when logout is confirmed so side effects stop at once.
    expect(workstationCleanupMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('workstation')).toBeNull();

    // An inert leaving layer keeps the frozen visual snapshot during the exit fade.
    const wsLayer = container.querySelector('.app-workstation-layer.is-leaving');
    expect(wsLayer).not.toBeNull();
    expect(wsLayer).toHaveAttribute('data-presence', 'leaving');
    expect(wsLayer).toHaveAttribute('data-reduced-fade', 'out');
    expect(wsLayer).toHaveAttribute('inert');
    expect(wsLayer).toHaveAttribute('aria-hidden', 'true');
    expect(wsLayer?.textContent).toContain('frozen-frame');

    // Finish logout animation -> snapshot clears and login fades in.
    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        wsLayer!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'app-logout-out' }));
      }
    });

    expect(container.querySelector('.app-workstation-layer.is-leaving')).toBeNull();
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(container.querySelector('.app-login-layer')).toHaveClass('app-view-enter');
  });
});
