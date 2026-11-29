import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { DataStatus } from './workstation/dataApi';

const dataStatusMock = vi.hoisted(() => vi.fn<() => Promise<DataStatus>>());

vi.mock('./assetPack', () => ({ loadAssetPack: vi.fn(async () => false) }));
vi.mock('./components/SalieriLogin', () => ({
  SalieriLogin: ({ onLoginSuccess }: { onLoginSuccess?: () => void }) => (
    <div data-testid="salieri-login">
      <button type="button" onClick={() => onLoginSuccess?.()}>mock-login</button>
    </div>
  ),
}));
vi.mock('./components/Workstation', () => ({
  Workstation: ({ onLogout }: { onLogout?: () => void }) => (
    <div data-testid="workstation">
      <button type="button" onClick={() => onLogout?.()}>mock-logout</button>
    </div>
  ),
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

  it('T04: logout fades out workstation before unmounting it and fading login back in', async () => {
    dataStatusMock.mockResolvedValue({
      status: 'ok',
      available: true,
      detail: '',
      backups: [],
    });

    const { container } = render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'mock-login' }));
    expect(screen.getByTestId('workstation')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'mock-logout' }));

    const wsLayer = container.querySelector('.app-workstation-layer.is-leaving');
    expect(wsLayer).not.toBeNull();
    expect(wsLayer).toHaveAttribute('data-presence', 'leaving');
    expect(wsLayer).toHaveAttribute('data-reduced-fade', 'out');
    expect(wsLayer).toHaveAttribute('inert');
    expect(wsLayer).toHaveAttribute('aria-hidden', 'true');

    // Finish logout animation -> workstation unmounts and login fades in.
    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        wsLayer!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'app-logout-out' }));
      }
    });

    expect(screen.queryByTestId('workstation')).toBeNull();
    expect(screen.getByTestId('salieri-login')).toBeInTheDocument();
    expect(container.querySelector('.app-login-layer')).toHaveClass('app-view-enter');
  });
});
