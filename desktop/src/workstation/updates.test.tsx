import { mockIPC } from '@tauri-apps/api/mocks';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const updaterCheck = vi.fn();
const updaterInstall = vi.fn();
const backendStopped = vi.fn();
const restartApp = vi.fn(async () => undefined);

vi.mock('./shell', () => ({
  CC_BY_NC_URL: 'https://example.invalid/cc',
  ISSUES_URL: 'https://example.invalid/issues',
  JINA_MODEL_URL: 'https://example.invalid/jina',
  NOTICES_URL: 'https://example.invalid/notices',
  inShell: true,
  licensesManifest: vi.fn(async () => null),
  openExternal: vi.fn(async () => undefined),
  restartApp: () => restartApp(),
  revealInFolder: vi.fn(async () => undefined),
  shellVersion: vi.fn(async () => '0.1.0'),
}));

beforeEach(() => {
  vi.stubGlobal('__TAURI_INTERNALS__', {});
  mockIPC((command) => {
    if (command === 'check_update') return updaterCheck();
    if (command === 'plugin:updater|download_and_install') return updaterInstall();
    if (command === 'backend_stopped_for_update') return backendStopped();
    throw new Error(`Unexpected IPC command: ${command}`);
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  updaterCheck.mockReset();
  updaterInstall.mockReset();
  backendStopped.mockReset();
  restartApp.mockClear();
  vi.resetModules();
});

describe('updates store (#5 silent check failure)', () => {
  it('does not pollute update state with failed when silent check fails (404/offline)', async () => {
    updaterCheck.mockRejectedValueOnce(new Error('404 Not Found'));
    const { checkAfterLogin, useUpdates } = await import('./updates');
    const { AboutPanel } = await import('./AboutPanel');

    let latestPhase = '';
    function Probe() {
      const state = useUpdates();
      latestPhase = state.phase;
      return <AboutPanel />;
    }

    render(<Probe />);
    checkAfterLogin();

    await waitFor(() => {
      expect(updaterCheck).toHaveBeenCalledTimes(1);
      expect(latestPhase).toBe('idle');
    });
    expect(screen.getByText('还没有检查')).toBeInTheDocument();
    expect(screen.queryByText('没能检查更新')).toBeNull();
    expect(screen.queryByText('连不上更新服务器')).toBeNull();
  });

  it('still reports failed state when manual checkForUpdate fails', async () => {
    updaterCheck.mockRejectedValueOnce(new Error('network offline'));
    const { checkForUpdate, useUpdates } = await import('./updates');
    const { AboutPanel } = await import('./AboutPanel');

    let latestPhase = '';
    function Probe() {
      const state = useUpdates();
      latestPhase = state.phase;
      return <AboutPanel />;
    }

    render(<Probe />);
    await checkForUpdate();

    await waitFor(() => {
      expect(latestPhase).toBe('failed');
    });
    expect(screen.getByText('没能检查更新')).toBeInTheDocument();
    expect(screen.getByText('连不上更新服务器')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  });

  it('preserves already discovered available state if a silent check later fails', async () => {
    updaterCheck
      .mockResolvedValueOnce({
        rid: 1,
        currentVersion: '0.1.0',
        version: '0.2.0',
        body: 'notes',
        date: '2026-11-18T00:00:00Z',
        rawJson: {},
      })
      .mockRejectedValueOnce(new Error('offline'));
    const { checkForUpdate, useUpdates } = await import('./updates');

    let latest: { phase: string } = { phase: '' };
    function Probe() {
      latest = useUpdates();
      return null;
    }

    render(<Probe />);
    await checkForUpdate();
    expect(latest.phase).toBe('available');

    await checkForUpdate({ silent: true });
    expect(latest.phase).toBe('available');
  });
});

const offer = {
  rid: 1,
  currentVersion: '0.1.0',
  version: '0.2.0',
  body: 'notes',
  date: '2026-11-18T00:00:00Z',
  rawJson: {},
};

describe('updates store (installer launch failure)', () => {
  it('tells the user to reopen the app when the installer did not start after the backend was stopped', async () => {
    updaterCheck.mockResolvedValueOnce(offer);
    // What the shell does on Windows: the hook stops the backend and its cleanup hides the window, then launching the
    // installer fails. Asked afterwards, the shell shows the window again and reports the stopped backend.
    const shell = { stopped: false, hidden: false };
    updaterInstall.mockImplementationOnce(async () => {
      Object.assign(shell, { stopped: true, hidden: true });
      throw new Error('ShellExecuteW failed with code 5');
    });
    backendStopped.mockImplementation(async () => {
      if (shell.stopped) shell.hidden = false;
      return shell.stopped;
    });
    const { checkForUpdate, updateWaiting, useUpdates } = await import('./updates');
    const { AboutPanel } = await import('./AboutPanel');

    let latest: ReturnType<typeof useUpdates> = { phase: 'idle' };
    function Probe() {
      latest = useUpdates();
      return <AboutPanel />;
    }

    render(<Probe />);
    await checkForUpdate();
    fireEvent.click(await screen.findByRole('button', { name: '下载并安装' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('安装程序没能启动，AMADEUS 的本地服务已经停了。请重开 AMADEUS');
    expect(shell.hidden).toBe(false);
    expect(latest).toMatchObject({ phase: 'failed', step: 'launch' });
    expect(updateWaiting(latest)).toBe(true);
    expect(screen.queryByText('下载没有完成。可以再试一次。')).toBeNull();
    // Downloading again cannot help without a backend; the one way on is reopening.
    expect(screen.queryByRole('button', { name: '重新下载' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '重开 AMADEUS' }));
    expect(restartApp).toHaveBeenCalledTimes(1);
  });

  it('still offers a retry when the download failed and the backend is running', async () => {
    updaterCheck.mockResolvedValueOnce(offer);
    updaterInstall.mockRejectedValueOnce(new Error('network offline'));
    backendStopped.mockResolvedValueOnce(false);
    const { checkForUpdate } = await import('./updates');
    const { AboutPanel } = await import('./AboutPanel');

    render(<AboutPanel />);
    await checkForUpdate();
    fireEvent.click(await screen.findByRole('button', { name: '下载并安装' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('下载没有完成。可以再试一次。');
    expect(screen.getByRole('button', { name: '重新下载' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重开 AMADEUS' })).toBeNull();
    expect(backendStopped).toHaveBeenCalledTimes(1);
  });
});
