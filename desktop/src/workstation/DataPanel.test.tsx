import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const shellMock = vi.hoisted(() => ({
  inShell: false,
  pickPath: vi.fn<(kind: 'directory' | 'zip') => Promise<string | null>>(async () => null),
  restartApp: vi.fn<() => Promise<void>>(async () => undefined),
  revealInFolder: vi.fn<(path: string) => Promise<boolean | void>>(async () => true),
  saveBlob: vi.fn<(blob: Blob, name: string) => void>(() => undefined),
  saveFile: vi.fn<(blob: Blob, name: string) => Promise<string | null>>(async () => null),
}));

vi.mock('./shell', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./shell')>();
  return {
    ...actual,
    get inShell() {
      return shellMock.inShell;
    },
    pickPath: shellMock.pickPath,
    restartApp: shellMock.restartApp,
    revealInFolder: shellMock.revealInFolder,
    saveBlob: shellMock.saveBlob,
    saveFile: shellMock.saveFile,
  };
});

import { AboutPanel } from './AboutPanel';
import { DataPanel, formatBackupDetail } from './DataPanel';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const BACKUPS = [
  { id: '20261108T224512000000Z-manual', time: '2026-11-08T22:45:12+00:00', reason: 'manual', size: 18_874_368, app_version: '0.1.0', can_restore: true, attachments: { count: 3, missing: 0 } as { count: number; missing: number } | null },
  { id: '20261024T030000000000Z-weekly', time: null, reason: 'weekly', size: 0, app_version: null, can_restore: false, detail: 'Backup validation failed', attachments: null },
];

type CallRecord = { url: string; method: string; body?: any; hasBody: boolean };

let calls: CallRecord[];
let locationHandler: ((url: string, method: string, body: any) => Promise<Response> | Response) | null;
let exportDisposition: string | null;
type ClearReply = { cleared: number; kept: { id: string; reason: string }[]; failed: { id: string; reason: string }[] };
let clearReply: (rows: typeof BACKUPS) => ClearReply;
let backupRows: typeof BACKUPS;
let filesBytes: number;

beforeEach(() => {
  calls = [];
  locationHandler = null;
  exportDisposition = 'attachment; filename="amadeus-20261118-conversations-all.zip"';
  clearReply = (rows) => ({
    cleared: rows.filter((row) => row.reason !== 'manual').length,
    kept: rows.filter((row) => row.reason === 'manual').map((row) => ({ id: row.id, reason: 'manual' })),
    failed: [],
  });
  shellMock.inShell = false;
  shellMock.pickPath.mockReset().mockResolvedValue(null);
  shellMock.restartApp.mockReset().mockResolvedValue(undefined);
  shellMock.revealInFolder.mockReset().mockResolvedValue(true);
  shellMock.saveBlob.mockReset();
  shellMock.saveFile.mockReset().mockResolvedValue(null);

  backupRows = BACKUPS;
  filesBytes = 0;
  let rows: typeof BACKUPS | null = null;
  let passcodeSet = false;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    rows ??= backupRows;
    const url = String(input);
    const method = init?.method ?? 'GET';
    const hasBody = init?.body !== undefined && init?.body !== null;
    const body = hasBody ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body, hasBody });
    if (url === '/api/auth/state') return json(200, { passcode_set: passcodeSet });
    if (url === '/api/auth/passcode' && method === 'PUT') { passcodeSet = body.new !== null; return json(200, { status: 'success' }); }
    if (url === '/api/data/status') return json(200, { status: 'ok', detail: null, backups: rows, backup_attachments_bytes: rows.some((row) => row.attachments) ? filesBytes : 0 });
    if (url.startsWith('/api/data/export?') && method === 'GET') {
      return new Response(new Uint8Array([0x50, 0x4b, 0x05, 0x06]), {
        status: 200,
        headers: {
          'Content-Type': 'application/zip',
          ...(exportDisposition ? { 'Content-Disposition': exportDisposition } : {}),
        },
      });
    }
    if (url === '/api/data/backups/clear-automatic' && method === 'POST') {
      const reply = clearReply(rows);
      rows = rows.filter((row) => row.reason === 'manual' || [...reply.kept, ...reply.failed].some((kept) => kept.id === row.id));
      return json(200, reply);
    }
    if (url.endsWith('/restore') && method === 'POST') return json(200, { restart_required: true });
    if (url.startsWith('/api/data/backups/') && method === 'DELETE') {
      rows = rows.filter((row) => !url.endsWith(row.id));
      return json(200, { status: 'success' });
    }
    if (url.startsWith('/api/data/location') && locationHandler) {
      return locationHandler(url, method, body);
    }
    // a backend before report 212: no location routes
    if (url === '/api/data/location' || url === '/api/data/disk') return json(404, { detail: 'Not Found' });
    throw new Error(`unexpected fetch: ${url}`);
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const mount = () => render(<div className="ws2"><DataPanel /></div>);

describe('DataPanel clearing automatic backups', () => {
  it('confirms first, says manual backups are untouched, clears only the automatic ones and says how many', async () => {
    mount();
    const list = await screen.findByRole('list', { name: '备份' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByText('每周、升级前、恢复前的 1 份；手动的不动')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清掉自动备份' }));
    const dialog = screen.getByRole('alertdialog', { name: '清掉自动备份？' });
    expect(dialog).toHaveTextContent('每周、升级前、恢复前自动做的备份会删掉，里面留着的旧对话、记忆、图片和文件也一起没了。');
    expect(dialog).toHaveTextContent('手动备份不受影响。');
    expect(dialog).toHaveTextContent('还原要用的会留着：已安排恢复的那份、升级没做完要用的那份、留着恢复前原始数据的那份。删不掉的会一份份列出来。');
    expect(calls.some((call) => call.url === '/api/data/backups/clear-automatic')).toBe(false);
    fireEvent.click(within(dialog).getByRole('button', { name: '清掉' }));
    expect(await screen.findByText('已清掉 1 份自动备份。')).toBeInTheDocument();
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
    expect(within(list).getByRole('listitem')).toHaveTextContent('手动');
    expect(screen.getByRole('button', { name: '清掉自动备份' })).toBeDisabled();
  });

  it('names what it kept for a restore and what it could not remove', async () => {
    clearReply = (rows) => ({
      cleared: 0,
      kept: [{ id: rows[0].id, reason: 'manual' }, { id: '20261101T030000000000Z-pre-restore', reason: 'pending_restore' }],
      failed: [{ id: rows[1].id, reason: 'in_use' }],
    });
    mount();
    await screen.findByRole('list', { name: '备份' });
    fireEvent.click(screen.getByRole('button', { name: '清掉自动备份' }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '清掉' }));
    const said = await screen.findByText(/^没有清掉自动备份。/);
    expect(said).toHaveTextContent(/留下 2026-1[01]-\d{2} \d{2}:\d{2}（已安排恢复）。/);
    expect(said).toHaveTextContent(/。2026-10-2\d \d{2}:\d{2} 没删掉（文件正被占用），稍后再试。$/);
    expect(said).not.toHaveTextContent('手动');
    expect(said).toHaveClass('is-bad');
  });
});

describe('DataPanel', () => {
  const backupSection = async () => {
    mount();
    await screen.findByRole('list', { name: '备份' });
    return screen.getByRole('region', { name: /^备份/ });
  };

  it('says the images and files are in the backups, and counts what they take once', async () => {
    filesBytes = 1_073_741_824;
    const section = await backupSection();
    expect(section).toHaveTextContent('2 份 · 一共 1.02 GB');
    expect(section).toHaveTextContent('聊天里的图片和文件也在备份里，几份备份共用一份，占 1.00 GB。');
    expect(section).toHaveTextContent('换电脑时，把数据目录里的 backups 文件夹整个拷到新电脑的数据目录，就能在那边恢复。');
    fireEvent.click(within(section).getByRole('button', { name: /^删除 2026-11-0/ }));
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '删除' }));
    await waitFor(() => expect(section).toHaveTextContent('1 份 · 一共 0 B'));
    expect(section).toHaveTextContent('聊天里的图片和文件也会一起备份。');
  });

  it('says so when the files in the backups are the ones in use', async () => {
    const section = await backupSection();
    expect(section).toHaveTextContent('2 份 · 一共 18.0 MB');
    expect(section).toHaveTextContent('聊天里的图片和文件也在备份里，和正在用的是同一份，不另占地方。');
  });

  it.each([
    [null, '不含图片和文件', '这份备份里没有图片和文件：电脑上还在的能打开，已经删掉的回不来。'],
    [{ count: 5, missing: 2 }, '缺 2 个图片或文件', '有 2 个图片或文件已经找不到了，恢复后打不开。'],
  ])('says on the row and before restoring what will not open afterwards: %o', async (attachments, onRow, onSlip) => {
    backupRows = [{ ...BACKUPS[0], attachments }];
    const section = await backupSection();
    expect(within(section).getByRole('listitem')).toHaveTextContent(onRow);
    fireEvent.click(within(section).getByRole('button', { name: /^恢复到/ }));
    expect(screen.getByRole('alertdialog')).toHaveTextContent(onSlip);
  });

  it('says in one line that remembered content goes to the chosen model provider (moved here from the archive floor)', async () => {
    mount();
    const note = await screen.findByTestId('data-memory-disclosure');
    expect(note).toHaveTextContent('记忆保存在本机；对话时，已记住的内容会发给当前所选的模型服务商。');
    expect(note.textContent).not.toMatch(/从不发送|仅在本地处理/);
  });

  it('asks for a new passcode twice, sends nothing on a mismatch, and says when it is set', async () => {
    const { container } = mount();
    // C30: when unset, shows 未启用 and hides the forgot-passcode reset note.
    expect(await screen.findByText('未启用')).toBeInTheDocument();
    expect(screen.queryByText(/auth\\passcode\.json/)).toBeNull();
    expect(screen.queryByRole('form', { name: '设口令' })).toBeNull();

    // T33: passcode form uses bidirectional .ws2-fold.
    fireEvent.click(screen.getByRole('button', { name: '设口令' }));
    const form = screen.getByRole('form', { name: '设口令' });
    expect(form.closest('.ws2-fold')).toHaveClass('is-open');
    fireEvent.change(within(form).getByLabelText('新口令'), { target: { value: 'lab-member' } });
    fireEvent.change(within(form).getByLabelText('再输一次'), { target: { value: 'lab-membr' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存口令' }));
    expect(await within(form).findByRole('alert')).toHaveTextContent('两次输入的不一样');
    expect(calls.some((call) => call.url === '/api/auth/passcode')).toBe(false);

    fireEvent.change(within(form).getByLabelText('再输一次'), { target: { value: 'lab-member' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存口令' }));
    expect(await screen.findByText('口令已设好，下次打开时会问。')).toBeInTheDocument();
    expect(calls.find((call) => call.url === '/api/auth/passcode')?.body).toEqual({ current: null, new: 'lab-member' });
    expect(screen.getByRole('button', { name: '改口令' })).toBeInTheDocument();
    // C30: once passcode is set, reset note is revealed; T33: fold stays mounted without .is-open.
    expect(screen.getByText(/auth\\passcode\.json/)).toBeInTheDocument();
    const closedFold = container.querySelector('.ws2-fold');
    expect(closedFold).not.toBeNull();
    expect(closedFold).not.toHaveClass('is-open');
    expect(closedFold).toHaveAttribute('aria-hidden', 'true');
  });

  it('translates broken backup validation details into plain Chinese in the list and helper', async () => {
    expect(formatBackupDetail('Backup validation failed: checksum mismatch: memory.sqlite3')).toBe(
      '备份文件校验未通过（内容损坏或不完整），不能用来恢复，可直接删除',
    );
    expect(formatBackupDetail('Backup validation failed: newer database schema: memory.sqlite3')).toBe(
      '该备份来自更高版本的 AMADEUS，当前版本无法恢复',
    );
    expect(formatBackupDetail('Backup validation failed: unreadable databases: conversation.sqlite3')).toBe(
      '备份时原数据库已损坏，含无法读取的数据文件，不能直接用来恢复',
    );
    expect(formatBackupDetail('Backup validation failed: missing manifest.json')).toBe(
      '备份清单缺失或损坏，不能用来恢复，可直接删除',
    );
    expect(formatBackupDetail('Backup validation failed')).toBe('备份校验未通过，不能用来恢复，可直接删除');

    mount();
    const list = await screen.findByRole('list', { name: '备份' });
    expect(list).toHaveTextContent('备份校验未通过，不能用来恢复，可直接删除');
    expect(list.textContent).not.toContain('Backup validation failed');
  });

  it('deletes a backup only through the stamped slip', async () => {
    mount();
    const list = await screen.findByRole('list', { name: '备份' });
    fireEvent.click(within(list).getAllByRole('button', { name: /^删除 .+ 的备份$/ })[1]);
    const dialog = screen.getByRole('alertdialog', { name: '删除这份备份？' });
    expect(dialog).toHaveTextContent('不可撤回');
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false);

    fireEvent.click(within(dialog).getByRole('button', { name: '删除' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(calls.find((call) => call.method === 'DELETE')?.url).toBe('/api/data/backups/20261024T030000000000Z-weekly');
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
  });

  it('schedules a restore for the next start and leaves out the location the backend cannot tell', async () => {
    mount();
    fireEvent.click(await screen.findByRole('button', { name: /^恢复到 .+ 的备份$/ }));
    fireEvent.click(within(screen.getByRole('alertdialog', { name: '恢复到这份备份？' })).getByRole('button', { name: '安排恢复' }));
    expect(await screen.findByText(/^已安排：下次打开 AMADEUS 时/)).toBeInTheDocument();
    expect(screen.getByText('待恢复')).toBeInTheDocument();
    expect(calls.find((call) => call.url.endsWith('/restore'))?.url).toBe('/api/data/backups/20261108T224512000000Z-manual/restore');
    expect(screen.queryByText('数据位置')).toBeNull();
  });

  it('checks target directory, renders errors and byte summary, and resets stale check results on input change', async () => {
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/home/lab/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, {
          ok: false,
          errors: [
            { code: 'target_not_empty', message: 'Target not empty' },
            { code: 'insufficient_space', message: 'Not enough space' },
          ],
          warnings: [],
          needed_bytes: 1_572_864,
          free_bytes: 524_288,
        });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    // T33 / C32: migration form starts folded; clicking 更改位置 expands .ws2-fold.
    const toggleBtn = await screen.findByRole('button', { name: '更改位置' });
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    const form = screen.getByTestId('location-relocation-form');
    expect(form.closest('.ws2-fold')).not.toHaveClass('is-open');
    expect(form.closest('.ws2-fold')).toHaveAttribute('aria-hidden', 'true');

    fireEvent.click(toggleBtn);
    expect(screen.getByRole('button', { name: '收起' })).toHaveAttribute('aria-expanded', 'true');
    expect(form.closest('.ws2-fold')).toHaveClass('is-open');
    expect(within(form).queryByRole('button', { name: '选择目录' })).toBeNull();
    const input = within(form).getByLabelText('目标数据目录');
    const checkBtn = within(form).getByRole('button', { name: '检查目标目录' });
    const moveBtn = within(form).getByRole('button', { name: '开始迁移并重启' });
    expect(checkBtn).toBeDisabled();
    expect(moveBtn).toBeDisabled();

    fireEvent.change(input, { target: { value: '  /mnt/existing  ' } });
    expect(checkBtn).toBeEnabled();
    expect(moveBtn).toBeDisabled();

    fireEvent.click(checkBtn);
    const result = await within(form).findByTestId('location-check-result');
    expect(calls.find((c) => c.url === '/api/data/location/check')?.body).toEqual({ path: '/mnt/existing' });
    const errorList = within(result).getByRole('alert', { name: '目标目录错误' });
    expect(errorList).toHaveTextContent('目标目录必须是空目录，或还不存在的新目录。');
    expect(errorList).toHaveTextContent('目标磁盘可用空间不足（需要至少为当前数据总量的 1.2 倍）。');
    const summary = within(result).getByTestId('location-space-summary');
    expect(summary).toHaveTextContent('预计需要空间：1.50 MB');
    expect(summary).toHaveTextContent('目标可用空间：512 KB');
    expect(moveBtn).toBeDisabled();

    fireEvent.change(input, { target: { value: '/mnt/clean-dir' } });
    expect(within(form).queryByTestId('location-check-result')).toBeNull();
  });

  it('requires warning checkbox acknowledgment and handles 409 / 422 move check rejections', async () => {
    let moveAttempt = 0;
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/home/lab/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, {
          ok: true,
          errors: [],
          warnings: [{ code: 'sync_directory', message: 'Sync directory detected' }],
          needed_bytes: 1_048_576,
          free_bytes: 20_971_520,
        });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        moveAttempt += 1;
        if (moveAttempt === 1) {
          return json(409, {
            detail: {
              code: 'warnings_not_acknowledged',
              ok: true,
              errors: [],
              warnings: [{ code: 'sync_directory', message: 'Sync directory detected' }],
              needed_bytes: 1_048_576,
              free_bytes: 20_971_520,
            },
          });
        }
        return json(422, {
          detail: {
            ok: false,
            errors: [{ code: 'insufficient_space', message: 'No space left' }],
            warnings: [],
            needed_bytes: 1_048_576,
            free_bytes: 512,
          },
        });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    fireEvent.click(await screen.findByRole('button', { name: '更改位置' }));
    const form = screen.getByTestId('location-relocation-form');
    fireEvent.change(within(form).getByLabelText('目标数据目录'), { target: { value: '/mnt/OneDrive/amadeus' } });
    fireEvent.click(within(form).getByRole('button', { name: '检查目标目录' }));

    const warningList = await within(form).findByRole('status', { name: '目标目录风险提示' });
    expect(warningList).toHaveTextContent('目标位置在同步盘（如 OneDrive / Dropbox）内，同步软件并发写入可能损坏数据库。');
    const moveBtn = within(form).getByRole('button', { name: '开始迁移并重启' });
    expect(moveBtn).toBeDisabled();

    const ackCheckbox = within(form).getByRole('checkbox', { name: '我已了解以上提示，仍要继续迁移' });
    fireEvent.click(ackCheckbox);
    expect(moveBtn).toBeEnabled();

    fireEvent.click(moveBtn);
    await waitFor(() => expect(calls.filter((c) => c.url === '/api/data/location/move')).toHaveLength(1));
    expect(calls.find((c) => c.url === '/api/data/location/move')?.body).toEqual({
      path: '/mnt/OneDrive/amadeus',
      acknowledge_warnings: true,
    });
    await waitFor(() => expect(within(form).getByRole('checkbox', { name: '我已了解以上提示，仍要继续迁移' })).not.toBeChecked());
    expect(moveBtn).toBeDisabled();

    fireEvent.click(within(form).getByRole('checkbox', { name: '我已了解以上提示，仍要继续迁移' }));
    fireEvent.click(moveBtn);
    const errorList = await within(form).findByRole('alert', { name: '目标目录错误' });
    expect(errorList).toHaveTextContent('目标磁盘可用空间不足（需要至少为当前数据总量的 1.2 倍）。');
    expect(moveBtn).toBeDisabled();
  });

  it('picks directory in shell, locks actions during move, triggers restartApp, and recovers when restart fails', async () => {
    shellMock.inShell = true;
    shellMock.pickPath.mockResolvedValueOnce('/Volumes/LabSSD/amadeus-data');
    shellMock.restartApp.mockRejectedValueOnce(new Error('restart failed')).mockResolvedValueOnce(undefined);

    let resolveMove!: (res: Response) => void;
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: '/Users/okabe/.amadeus-legacy',
          previous_exists: true,
        });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, {
          ok: true,
          errors: [],
          warnings: [],
          needed_bytes: 1_048_576,
          free_bytes: 104_857_600,
        });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        return new Promise<Response>((resolve) => {
          resolveMove = resolve;
        });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    // C32: in shell, shows 打开目录 alongside 更改位置 before expanding.
    expect(await screen.findByRole('button', { name: '打开目录' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '更改位置' }));
    const form = screen.getByTestId('location-relocation-form');
    fireEvent.click(within(form).getByRole('button', { name: '选择目录' }));
    expect(shellMock.pickPath).toHaveBeenCalledWith('directory');
    await waitFor(() => expect(within(form).getByLabelText('目标数据目录')).toHaveValue('/Volumes/LabSSD/amadeus-data'));

    fireEvent.click(within(form).getByRole('button', { name: '检查目标目录' }));
    const moveBtn = within(form).getByRole('button', { name: '开始迁移并重启' });
    await waitFor(() => expect(moveBtn).toBeEnabled());

    fireEvent.click(moveBtn);
    expect(await screen.findByTestId('location-moving-notice')).toBeInTheDocument();
    expect(within(form).getByRole('button', { name: '迁移中…' })).toBeDisabled();
    expect(within(form).getByLabelText('目标数据目录')).toBeDisabled();
    expect(screen.getByRole('button', { name: '删除旧目录' })).toBeDisabled();

    resolveMove(json(200, { restart_required: true, path: '/Volumes/LabSSD/amadeus-data' }));

    const restartNotice = await screen.findByTestId('location-restart-required');
    expect(restartNotice).toHaveTextContent('/Volumes/LabSSD/amadeus-data');
    expect(restartNotice).toHaveTextContent('需要重启 AMADEUS 才能生效（相关操作已锁定）');
    await waitFor(() => expect(shellMock.restartApp).toHaveBeenCalledTimes(1));
    expect(await within(restartNotice).findByText(/自动重启失败/)).toBeInTheDocument();

    // Actions stay locked after move completes
    expect(within(form).getByLabelText('目标数据目录')).toBeDisabled();
    expect(within(form).getByRole('button', { name: '检查目标目录' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '删除旧目录' })).toBeDisabled();

    fireEvent.click(within(restartNotice).getByRole('button', { name: '立即重启' }));
    await waitFor(() => expect(shellMock.restartApp).toHaveBeenCalledTimes(2));
  });

  it('shows manual restart instructions after move when outside desktop shell', async () => {
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/home/lab/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, { ok: true, errors: [], warnings: [], needed_bytes: 1024, free_bytes: 102_400 });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        return json(200, { restart_required: true, path: '/mnt/amadeus-next' });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    fireEvent.click(await screen.findByRole('button', { name: '更改位置' }));
    const form = screen.getByTestId('location-relocation-form');
    fireEvent.change(within(form).getByLabelText('目标数据目录'), { target: { value: '/mnt/amadeus-next' } });
    fireEvent.click(within(form).getByRole('button', { name: '检查目标目录' }));
    const moveBtn = within(form).getByRole('button', { name: '开始迁移并重启' });
    await waitFor(() => expect(moveBtn).toBeEnabled());

    fireEvent.click(moveBtn);
    const restartNotice = await screen.findByTestId('location-restart-required');
    expect(restartNotice).toHaveTextContent('当前不在桌面端外壳中，无法自动重启；请手动重启本地服务并刷新页面以切换到新目录。');
    expect(shellMock.restartApp).not.toHaveBeenCalled();
  });

  it('renders non-movable status and disables relocation when AMADEUS_DATA_DIR is set', async () => {
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/env/custom/amadeus',
          source: 'env',
          movable: false,
          previous_path: null,
          previous_exists: false,
        });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    const notice = await screen.findByTestId('location-non-movable');
    expect(screen.getByText('/env/custom/amadeus')).toBeInTheDocument();
    expect(notice).toHaveTextContent('当前由环境变量 AMADEUS_DATA_DIR 指定位置，应用内迁移已禁用。');
    expect(within(notice).getByRole('button', { name: '开始迁移并重启' })).toBeDisabled();
    expect(screen.queryByTestId('location-relocation-form')).toBeNull();
    expect(screen.queryByLabelText('目标数据目录')).toBeNull();
    expect(screen.queryByRole('button', { name: '检查目标目录' })).toBeNull();
  });

  it('reveals previous directory in shell, deletes it via stamped ConfirmDialog with no query or body, shows toast, and refreshes', async () => {
    shellMock.inShell = true;
    let previousExists = true;
    let previousPath: string | null = '/Users/okabe/.amadeus-old';

    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Volumes/LabSSD/amadeus',
          source: 'custom',
          movable: true,
          previous_path: previousPath,
          previous_exists: previousExists,
        });
      }
      if (url === '/api/data/location/previous' && method === 'DELETE') {
        previousExists = false;
        previousPath = null;
        return json(200, { status: 'success' });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    const prevBlock = await screen.findByTestId('location-previous-dir');
    expect(prevBlock).toHaveTextContent('/Users/okabe/.amadeus-old');

    fireEvent.click(within(prevBlock).getByRole('button', { name: '打开旧目录' }));
    expect(shellMock.revealInFolder).toHaveBeenCalledWith('/Users/okabe/.amadeus-old');

    fireEvent.click(within(prevBlock).getByRole('button', { name: '删除旧目录' }));
    const dialog = screen.getByRole('alertdialog', { name: '删除旧数据目录？' });
    expect(dialog).toHaveTextContent('不可撤回');
    expect(dialog).toHaveTextContent('/Users/okabe/.amadeus-old');
    expect(calls.some((c) => c.url.includes('/api/data/location/previous'))).toBe(false);

    fireEvent.click(within(dialog).getByRole('button', { name: '删除旧目录' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());

    const deleteCall = calls.find((c) => c.method === 'DELETE' && c.url.startsWith('/api/data/location/previous'));
    expect(deleteCall).toBeDefined();
    expect(deleteCall?.url).toBe('/api/data/location/previous');
    expect(deleteCall?.hasBody).toBe(false);

    const toast = await screen.findByTestId('location-cleanup-toast');
    expect(toast).toHaveAttribute('role', 'status');
    expect(toast).toHaveTextContent('已删除旧数据目录（/Users/okabe/.amadeus-old）。');
    await waitFor(() => expect(screen.queryByTestId('location-previous-dir')).toBeNull());

    // Dismiss cleanup toast -> plays exit presence (T32).
    fireEvent.click(within(toast).getByRole('button', { name: '知道了' }));
    expect(screen.queryByTestId('location-cleanup-toast')).toBeNull();
    const leavingToast = document.querySelector('.ws2-loc-toast.am-toast.leaving');
    expect(leavingToast).not.toBeNull();
    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        leavingToast!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'amadeus-toast-out' }));
      }
    });
    expect(document.querySelector('.ws2-loc-toast')).toBeNull();
  });

  it('T31: plays exit presence when cancelling delete-backup ConfirmDialog', async () => {
    const { container } = mount();
    const deleteBtns = await screen.findAllByRole('button', { name: /删除 .* 的备份/ });
    fireEvent.click(deleteBtns[0]);
    const dialog = screen.getByRole('alertdialog', { name: '删除这份备份？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '取消' }));

    expect(screen.queryByRole('alertdialog')).toBeNull();
    const scrim = container.querySelector('.ws2-dialog-scrim.leaving');
    expect(scrim).not.toBeNull();
    expect(scrim).toHaveAttribute('data-presence', 'leaving');
    expect(scrim).toHaveAttribute('inert');

    act(() => {
      for (const type of ['animationend', 'webkitAnimationEnd']) {
        scrim!.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { animationName: 'ws2-dialog-out' }));
      }
    });
    expect(container.querySelector('.ws2-dialog-scrim')).toBeNull();
  });

  it('keeps ConfirmDialog open and shows error feedback when previous directory deletion fails', async () => {
    locationHandler = (url, method) => {
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Volumes/LabSSD/amadeus',
          source: 'custom',
          movable: true,
          previous_path: '/Users/okabe/.amadeus-old',
          previous_exists: true,
        });
      }
      if (url === '/api/data/location/previous' && method === 'DELETE') {
        return json(409, { detail: { code: 'previous_not_found' } });
      }
      throw new Error(`unexpected location call: ${method} ${url}`);
    };

    mount();
    const prevBlock = await screen.findByTestId('location-previous-dir');
    expect(within(prevBlock).queryByRole('button', { name: '打开旧目录' })).toBeNull();

    fireEvent.click(within(prevBlock).getByRole('button', { name: '删除旧目录' }));
    const dialog = screen.getByRole('alertdialog', { name: '删除旧数据目录？' });
    fireEvent.click(within(dialog).getByRole('button', { name: '删除旧目录' }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert).toHaveTextContent('旧数据目录已不存在或未记录。');
    expect(screen.getByRole('alertdialog', { name: '删除旧数据目录？' })).toBeInTheDocument();
  });

  it('saves export via native shell dialog, shows revealInFolder button, and surfaces reveal errors', async () => {
    shellMock.inShell = true;
    shellMock.saveFile.mockResolvedValueOnce('D:\\Exports\\amadeus-20261118-conversations-all.zip');
    shellMock.revealInFolder
      .mockResolvedValueOnce(true)
      .mockRejectedValueOnce(new Error('reveal failed'));

    mount();
    const exportSec = screen.getByRole('region', { name: '导出' });
    fireEvent.click(within(exportSec).getByRole('button', { name: '导出' }));

    const savedRow = await within(exportSec).findByTestId('export-saved-path');
    expect(shellMock.saveFile).toHaveBeenCalledTimes(1);
    const [savedBlob, savedName] = shellMock.saveFile.mock.calls[0];
    expect(savedName).toBe('amadeus-20261118-conversations-all.zip');
    expect(savedBlob.size).toBe(4);
    expect(typeof savedBlob.arrayBuffer).toBe('function');
    expect(Array.from(new Uint8Array(await savedBlob.arrayBuffer()))).toEqual([0x50, 0x4b, 0x05, 0x06]);
    expect(shellMock.saveBlob).not.toHaveBeenCalled();
    expect(savedRow).toHaveTextContent('D:\\Exports\\amadeus-20261118-conversations-all.zip');
    expect(within(exportSec).getByText('已导出 amadeus-20261118-conversations-all.zip')).toBeInTheDocument();

    const revealBtn = within(savedRow).getByRole('button', { name: '在文件夹中显示' });
    fireEvent.click(revealBtn);
    await waitFor(() => expect(shellMock.revealInFolder).toHaveBeenCalledWith('D:\\Exports\\amadeus-20261118-conversations-all.zip'));
    expect(within(savedRow).queryByRole('alert')).toBeNull();

    fireEvent.click(revealBtn);
    expect(await within(savedRow).findByRole('alert')).toHaveTextContent('没能打开这个文件夹。');
  });

  it('stays silent without errors or saved path when user cancels native Save As dialog in shell', async () => {
    shellMock.inShell = true;
    shellMock.saveFile.mockResolvedValueOnce(null);

    mount();
    const exportSec = screen.getByRole('region', { name: '导出' });
    fireEvent.click(within(exportSec).getByRole('button', { name: '导出' }));

    await waitFor(() => expect(shellMock.saveFile).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(within(exportSec).getByRole('button', { name: '导出' })).toBeEnabled());
    expect(shellMock.saveBlob).not.toHaveBeenCalled();
    expect(within(exportSec).queryByTestId('export-saved-path')).toBeNull();
    expect(within(exportSec).queryByRole('button', { name: '在文件夹中显示' })).toBeNull();
    expect(within(exportSec).queryByRole('alert')).toBeNull();
    expect(within(exportSec).queryByText(/没有导出来|已导出/)).toBeNull();
    expect(within(exportSec).getByText('导出为一个 zip 文件，对话按世界线归档。')).toBeInTheDocument();
  });

  it('gives the native save dialog a worldline and local-time second when the filename header is unavailable', async () => {
    exportDisposition = null;
    shellMock.inShell = true;
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-11-29T09:35:08Z'));
    // Force local time components (EST 04:35:08) to differ from UTC (09:35:08Z) even on UTC CI runners.
    vi.spyOn(Date.prototype, 'getFullYear').mockReturnValue(2026);
    vi.spyOn(Date.prototype, 'getMonth').mockReturnValue(10);
    vi.spyOn(Date.prototype, 'getDate').mockReturnValue(29);
    vi.spyOn(Date.prototype, 'getHours').mockReturnValue(4);
    vi.spyOn(Date.prototype, 'getMinutes').mockReturnValue(35);
    const secSpy = vi.spyOn(Date.prototype, 'getSeconds').mockReturnValue(8);

    mount();
    const exportSec = within(screen.getByRole('region', { name: '导出' }));
    const save = exportSec.getByRole('button', { name: '导出' });
    const download = async (worldline: string, filename: string) => {
      fireEvent.click(exportSec.getByRole('radio', { name: worldline }));
      fireEvent.click(save);
      await waitFor(() => expect(save).toBeEnabled());
      expect(shellMock.saveFile).toHaveBeenLastCalledWith(
        expect.objectContaining({ size: 4, type: 'application/zip' }),
        filename,
      );
    };
    await download('SG 线', 'amadeus-sg-conversations-20261129-043508.zip');
    await download('β 线', 'amadeus-beta-conversations-20261129-043508.zip');
    secSpy.mockReturnValue(9);
    await download('SG 线', 'amadeus-sg-conversations-20261129-043509.zip');
    vi.restoreAllMocks();
  });

  it('falls back to saveBlob download outside desktop shell without rendering revealInFolder', async () => {
    shellMock.inShell = false;

    mount();
    const exportSec = screen.getByRole('region', { name: '导出' });
    fireEvent.click(within(exportSec).getByRole('button', { name: '导出' }));

    expect(await within(exportSec).findByText('已导出 amadeus-20261118-conversations-all.zip')).toBeInTheDocument();
    expect(shellMock.saveBlob).toHaveBeenCalledTimes(1);
    const [savedBlob, savedName] = shellMock.saveBlob.mock.calls[0];
    expect(savedName).toBe('amadeus-20261118-conversations-all.zip');
    expect(savedBlob.size).toBe(4);
    expect(typeof savedBlob.arrayBuffer).toBe('function');
    expect(Array.from(new Uint8Array(await savedBlob.arrayBuffer()))).toEqual([0x50, 0x4b, 0x05, 0x06]);
    expect(shellMock.saveFile).not.toHaveBeenCalled();
    expect(within(exportSec).queryByTestId('export-saved-path')).toBeNull();
    expect(within(exportSec).queryByRole('button', { name: '在文件夹中显示' })).toBeNull();
  });

  it('hides source-directory backups and disk usage after relocation and opens the displayed target path', async () => {
    shellMock.inShell = true;
    shellMock.revealInFolder.mockResolvedValue(true);
    shellMock.restartApp.mockRejectedValueOnce(new Error('manual restart'));

    const baseFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url === '/api/data/location' && method === 'GET') {
        return json(200, {
          path: '/Users/okabe/.amadeus',
          default_path: '/Users/okabe/.amadeus',
          source: 'default',
          movable: true,
          previous_path: null,
          previous_exists: false,
        });
      }
      if (url === '/api/data/disk' && method === 'GET') {
        return json(200, { categories: { conversations_memory: 2048 }, total_bytes: 2048 });
      }
      if (url === '/api/data/location/check' && method === 'POST') {
        return json(200, { ok: true, errors: [], warnings: [], needed_bytes: 2048, free_bytes: 10_000_000 });
      }
      if (url === '/api/data/location/move' && method === 'POST') {
        return json(200, { restart_required: true, path: '/mnt/amadeus-next' });
      }
      return baseFetch(input, init);
    }));

    mount();
    const backupsSec = screen.getByRole('region', { name: '备份' });
    const locationSec = await screen.findByRole('region', { name: '数据位置' });

    // Source directory data is loaded first.
    await waitFor(() => expect(within(backupsSec).getByRole('list', { name: '备份' })).toBeInTheDocument());
    expect(within(locationSec).getByRole('list', { name: '占用' })).toBeInTheDocument();
    expect(within(locationSec).getByText('/Users/okabe/.amadeus')).toBeInTheDocument();

    // Relocate to a new directory.
    fireEvent.click(within(locationSec).getByRole('button', { name: '更改位置' }));
    fireEvent.change(within(locationSec).getByLabelText('目标数据目录'), { target: { value: '/mnt/amadeus-next' } });
    fireEvent.click(within(locationSec).getByRole('button', { name: '检查目标目录' }));
    await within(locationSec).findByTestId('location-check-result');
    fireEvent.click(within(locationSec).getByRole('button', { name: '开始迁移并重启' }));

    await waitFor(() => expect(within(locationSec).getByTestId('location-restart-required')).toBeInTheDocument());
    expect(within(locationSec.querySelector('.ws2-m-path') as HTMLElement).getByText('/mnt/amadeus-next')).toBeInTheDocument();

    // Source directory backups and disk breakdown must no longer be rendered alongside the new path.
    expect(within(backupsSec).queryByRole('list', { name: '备份' })).toBeNull();
    expect(within(backupsSec).getByText('数据已迁移，重启 AMADEUS 后可查看与操作备份。')).toBeInTheDocument();
    expect(within(locationSec).queryByRole('list', { name: '占用' })).toBeNull();
    expect(within(locationSec).getByText('重启 AMADEUS 后再统计新位置占用。')).toBeInTheDocument();

    // The desktop "打开目录" action next to the displayed new path must open the new path, not the old one.
    fireEvent.click(within(locationSec).getByRole('button', { name: '打开目录' }));
    await waitFor(() => expect(shellMock.revealInFolder).toHaveBeenCalledWith('/mnt/amadeus-next'));
  });
});

describe('DataPanel controlled relocation & AboutPanel lock', () => {
  it('skips mount fetches and suppresses duplicate inline banner when controlled with an active relocation', async () => {
    const onRelocationChange = vi.fn();
    render(
      <div className="ws2">
        <DataPanel relocation={{ path: '/mnt/new-amadeus' }} onRelocationChange={onRelocationChange} />
      </div>,
    );

    await Promise.resolve();
    await Promise.resolve();

    expect(calls).toHaveLength(0);
    expect(screen.queryByTestId('location-restart-required')).toBeNull();
    expect(screen.getByText('/mnt/new-amadeus')).toBeInTheDocument();
    expect(screen.getByLabelText('目标数据目录')).toBeDisabled();
    expect(screen.getByRole('button', { name: '检查目标目录' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '开始迁移并重启' })).toBeDisabled();
    expect(screen.getByText('数据已迁移，重启 AMADEUS 后可查看或修改。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '设口令' })).toBeNull();
    expect(screen.getByRole('button', { name: '立即备份' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '导出' })).toBeDisabled();
  });

  it('locks AboutPanel diagnostic bundle generation during relocation and flags 503 data_relocating', async () => {
    const onRelocating = vi.fn();
    const { rerender } = render(<div className="ws2"><AboutPanel relocating onRelocating={onRelocating} /></div>);

    expect(screen.getByTestId('about-relocating-note')).toHaveTextContent('数据已迁移至新位置，重启后才能生成反馈包。');
    expect(screen.getByRole('button', { name: '生成反馈包' })).toBeDisabled();

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/api/diagnostics/bundle') {
        return json(503, { detail: { code: 'data_relocating', message: 'relocating' } });
      }
      throw new Error(`unexpected fetch: ${url}`);
    }));

    rerender(<div className="ws2"><AboutPanel relocating={false} onRelocating={onRelocating} /></div>);
    fireEvent.click(screen.getByRole('button', { name: '生成反馈包' }));

    await waitFor(() => expect(onRelocating).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole('alert')).toHaveTextContent('数据已迁移至新位置，需立即重启 AMADEUS 完成切换。');
  });

  it('shell.saveFile falls back to anchor download and returns null outside Tauri', async () => {
    const actualShell = await vi.importActual<typeof import('./shell')>('./shell');
    const createObjectUrl = vi.fn(() => 'blob:mock-export-url');
    const revokeObjectUrl = vi.fn();
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    URL.createObjectURL = createObjectUrl;
    URL.revokeObjectURL = revokeObjectUrl;
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
      const result = await actualShell.saveFile(new Blob(['zip-bytes']), 'amadeus-browser.zip');
      expect(result).toBeNull();
      expect(createObjectUrl).toHaveBeenCalledTimes(1);
      expect(clickSpy).toHaveBeenCalledTimes(1);
    } finally {
      clickSpy.mockRestore();
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
    }
  });
});
