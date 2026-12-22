import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  DEFAULT_IDENTITY_MODE,
  IDENTITY_MODE_STORAGE_KEY,
  RESERVED_OKABE_NAME_HINT,
  SELF_NAME_INVALID_CHARS_HINT,
  SELF_NAME_MAX_CODEPOINTS,
  SELF_NAME_STORAGE_KEY,
  SELF_NAME_TOO_LONG_HINT,
  identityModeNewConversationConfirm,
  isReservedOkabeName,
  loadStoredIdentityMode,
  loadStoredSelfName,
  normalizeIdentityMode,
  persistIdentityMode,
  persistSelfName,
  validateSelfName,
  SettingsModal,
} from './SettingsModal';

const baseProps = {
  isOpen: true,
  onClose: vi.fn(),
  worldline: 'steins_gate' as const,
  apiKey: '',
  credentialConfigured: true,
  webSearchConfigured: true,
  systemPrompt: '',
  enableBgm: true,
  bgmVolume: 0.15,
  enableSfx: true,
  sfxVolume: 1,
  providerDisplayName: 'DeepSeek',
  providerBaseUrl: null,
  baseUrlConfigurable: false,
  modelOptions: [],
  reasoningEffort: 'high' as const,
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  try {
    window.localStorage.removeItem(IDENTITY_MODE_STORAGE_KEY);
    window.localStorage.removeItem(SELF_NAME_STORAGE_KEY);
  } catch {
    /* ignore */
  }
});

function openConnectionsTab() {
  fireEvent.click(screen.getByRole('button', { name: 'CONNECTIONS' }));
}

describe('connection default model', () => {
  it('shows the connection’s own default model, not the session model, and an untouched field is not a change', async () => {
    const onSaveSettings = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        {...baseProps}
        providerDisplayName="Local"
        providerBaseUrl="http://127.0.0.1:1234/v1"
        providerDefaultModel="local-model"
        baseUrlConfigurable
        onSaveSettings={onSaveSettings}
      />,
    );
    openConnectionsTab();
    expect(screen.getByPlaceholderText('local-model')).toHaveValue('local-model');
    fireEvent.click(screen.getByRole('button', { name: '保存连接设置' }));
    await waitFor(() => expect(onSaveSettings).toHaveBeenCalled());
    expect(onSaveSettings.mock.calls[0][0].model).toBe('');
  });
});

describe('embedded settings save as they change', () => {
  const embeddedProps = {
    ...baseProps,
    variant: 'embedded' as const,
    providerDisplayName: 'Old Local',
    providerBaseUrl: 'http://127.0.0.1:1111/v1',
    providerDefaultModel: 'old-model',
    baseUrlConfigurable: true,
    webSearchActiveProvider: 'tavily' as const,
    selfName: 'Alice',
  };
  const ownedKeys = ['systemPrompt', 'identityMode', 'selfName'];
  const expectOwnedOnly = (save: ReturnType<typeof vi.fn>) => {
    for (const [payload] of save.mock.calls) {
      for (const key of Object.keys(payload)) expect(ownedKeys).toContain(key);
    }
  };

  it('has no manual save button and saves a discrete change at once, without connection or search fields', async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<SettingsModal {...embeddedProps} tab="basic" onSaveSettings={save} />);
    expect(screen.queryByRole('button', { name: /^保存/ })).toBeNull();
    // The connection is switched elsewhere while the panel stays mounted.
    rerender(<SettingsModal {...embeddedProps} tab="basic" providerBaseUrl="http://127.0.0.1:2222/v1" providerDefaultModel="new-model" onSaveSettings={save} />);
    expect(screen.queryByRole('slider', { name: '回复随机性' })).toBeNull();
    expect(screen.queryByTestId('temperature-hint')).toBeNull();
    fireEvent.click(screen.getByTestId('identity-mode-self'));
    expect(save).toHaveBeenLastCalledWith({ identityMode: 'self' });
    expect(save).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已保存'));
    expectOwnedOnly(save);
  });

  it('saves text on blur, Enter, switching section or closing, and never an unchanged value', () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<SettingsModal {...embeddedProps} tab="basic" onSaveSettings={save} />);
    const name = screen.getByTestId('self-name-input');
    fireEvent.blur(name);
    expect(save).not.toHaveBeenCalled();
    fireEvent.change(name, { target: { value: '  Bob ' } });
    fireEvent.blur(name);
    expect(save).toHaveBeenLastCalledWith({ selfName: 'Bob' });

    rerender(<SettingsModal {...embeddedProps} selfName="Bob" tab="basic" onSaveSettings={save} />);
    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: 'Carol' } });
    rerender(<SettingsModal {...embeddedProps} selfName="Bob" tab="connections" onSaveSettings={save} />);
    expect(save).toHaveBeenLastCalledWith({ selfName: 'Carol' });

    rerender(<SettingsModal {...embeddedProps} selfName="Carol" tab="basic" onSaveSettings={save} />);
    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: 'Dana' } });
    fireEvent.keyDown(screen.getByTestId('self-name-input'), { key: 'Enter' });
    expect(save).toHaveBeenLastCalledWith({ selfName: 'Dana' });

    rerender(<SettingsModal {...embeddedProps} selfName="Dana" tab="basic" onSaveSettings={save} />);
    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: 'Erin' } });
    rerender(<SettingsModal {...embeddedProps} selfName="Dana" tab="basic" active={false} onSaveSettings={save} />);
    expect(save).toHaveBeenLastCalledWith({ selfName: 'Erin' });
    const calls = save.mock.calls.length;
    rerender(<SettingsModal {...embeddedProps} selfName="Erin" tab="basic" active={false} isOpen={false} onSaveSettings={save} />);
    expect(save).toHaveBeenCalledTimes(calls);
    expectOwnedOnly(save);
  });

  it('saves pending text when the panel unmounts', () => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { unmount } = render(<SettingsModal {...embeddedProps} tab="basic" onSaveSettings={save} />);
    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: 'Bob' } });
    unmount();
    expect(save).toHaveBeenCalledExactlyOnceWith({ selfName: 'Bob' });
  });

  it.each(['', '   '])('lets a self-mode name be cleared back to unset (%j)', (value) => {
    const save = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<SettingsModal {...embeddedProps} identityMode="self" tab="basic" onSaveSettings={save} />);
    const name = screen.getByTestId('self-name-input');
    fireEvent.change(name, { target: { value } });
    fireEvent.blur(name);
    expect(save).toHaveBeenCalledExactlyOnceWith({ selfName: '' });
    expect(screen.queryByRole('alert')).toBeNull();

    // Already unset: a blank field is not a change.
    rerender(<SettingsModal {...embeddedProps} identityMode="self" selfName="" tab="basic" onSaveSettings={save} />);
    fireEvent.change(name, { target: { value: '  ' } });
    fireEvent.blur(name);
    expect(save).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['too long', 'x'.repeat(SELF_NAME_MAX_CODEPOINTS + 1), SELF_NAME_TOO_LONG_HINT],
    ['reserved', '岡部倫太郎', RESERVED_OKABE_NAME_HINT],
    ['disallowed characters', 'Ali<ce>', SELF_NAME_INVALID_CHARS_HINT],
  ])('keeps the hint and the saved name when a self-mode name is %s', (_case, value, hint) => {
    const save = vi.fn().mockResolvedValue(undefined);
    render(<SettingsModal {...embeddedProps} identityMode="self" tab="basic" onSaveSettings={save} />);
    const name = screen.getByTestId('self-name-input');
    fireEvent.change(name, { target: { value } });
    fireEvent.keyDown(name, { key: 'Enter' });
    expect(screen.getByRole('alert')).toHaveTextContent(hint);
    fireEvent.blur(name);
    expect(save).not.toHaveBeenCalled();
  });
});

describe('SYSTEM CONFIG information architecture', () => {
  it('clips the modal shell so only tab-panels is the scrollport host', () => {
    render(<SettingsModal {...baseProps} onSaveSettings={vi.fn()} />);
    const shell = screen.getByTestId('settings-modal-shell');
    const inner = screen.getByTestId('settings-modal-inner');
    expect(shell.querySelector('.config-ring-clip')).toBeTruthy();
    expect(shell.querySelector('.config-ring-bg')?.parentElement).toHaveClass('config-ring-clip');
    expect(inner.querySelector('.tab-panels')).toBeTruthy();
    // Layout contract: ring is not a sibling that can inflate modal overflow.
    expect(shell.contains(inner)).toBe(true);
  });

  it('defaults to BASIC without credentials, search, or custom management', () => {
    render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        onCreateCustomProfile={vi.fn()}
        customProfiles={[
          {
            id: 'custom:a',
            display_name: 'Local A',
            default_model: 'm',
            enabled: true,
          },
        ]}
      />,
    );
    expect(screen.getByRole('button', { name: 'BASIC' }).className).toContain('active');
    expect(screen.queryByTestId('personality-control')).toBeNull();
    expect(screen.getByTestId('identity-settings')).toBeInTheDocument();
    expect(screen.queryByTestId('credential-input')).toBeNull();
    expect(screen.queryByTestId('web-search-provider-grid')).toBeNull();
    expect(screen.queryByTestId('custom-profile-manager')).toBeNull();
    expect(screen.getByRole('button', { name: '保存基本设置' })).toBeInTheDocument();
  });

  it('keeps session defaults off CONNECTIONS and connection controls off BASIC', () => {
    render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        onCreateCustomProfile={vi.fn()}
        customProfiles={[]}
      />,
    );
    openConnectionsTab();
    expect(screen.getByTestId('credential-input')).toBeInTheDocument();
    expect(screen.getByTestId('web-search-provider-grid')).toBeInTheDocument();
    expect(screen.getByTestId('custom-profile-manager')).toBeInTheDocument();
    expect(screen.queryByTestId('personality-control')).toBeNull();
    expect(screen.queryByTestId('identity-settings')).toBeNull();
    expect(screen.queryByTestId('self-name-input')).toBeNull();
    expect(screen.queryByLabelText('当前世界线')).toBeNull();
    expect(screen.getByRole('button', { name: '保存连接设置' })).toBeInTheDocument();
  });

  it('exposes two tabs and no Settings Memory Ledger path', () => {
    render(<SettingsModal {...baseProps} sessionId="s1" onSaveSettings={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'BASIC' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'CONNECTIONS' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'MEMORY' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'CONNECTIONS' }));
    expect(screen.getByRole('button', { name: '保存连接设置' })).toBeInTheDocument();
  });

  it('keeps create form collapsed until expanded, and cancel does not create', async () => {
    const onCreate = vi.fn();
    render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        onCreateCustomProfile={onCreate}
      />,
    );
    openConnectionsTab();
    expect(screen.getByRole('button', { name: '新建连接' })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('显示名称')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: '新建连接' }));
    expect(screen.getByPlaceholderText('显示名称')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('显示名称'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('cancel-create-profile'));
    expect(screen.queryByPlaceholderText('显示名称')).toBeNull();
    expect(onCreate).not.toHaveBeenCalled();
  });

  it('hides clean soft-deletes, keeps pending cleanup folded, and reveals UUID only after details expand', () => {
    render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        onDisableCustomProfile={vi.fn()}
        customProfiles={[
          {
            id: 'custom:11111111-1111-1111-1111-111111111111',
            display_name: 'Active Link',
            default_model: 'a',
            base_url: 'http://127.0.0.1:1/v1',
            enabled: true,
          },
          {
            id: 'custom:22222222-2222-2222-2222-222222222222',
            display_name: 'Dead Link',
            default_model: 'b',
            base_url: 'http://127.0.0.1:2/v1',
            enabled: false,
            configured: false,
          },
          {
            id: 'custom:33333333-3333-3333-3333-333333333333',
            display_name: 'Pending Link',
            default_model: 'c',
            base_url: 'http://127.0.0.1:3/v1',
            enabled: false,
            configured: true,
          },
        ]}
      />,
    );
    openConnectionsTab();
    expect(screen.getByText('Active Link')).toBeInTheDocument();
    // Fully cleaned soft-deletes leave the Settings list entirely.
    expect(screen.queryByText('Dead Link')).toBeNull();
    expect(screen.queryByText('Pending Link')).toBeNull();
    expect(screen.getByTestId('disabled-profiles-toggle')).toHaveTextContent('凭据待清理（1）');
    expect(screen.queryByText('custom:11111111-1111-1111-1111-111111111111')).toBeNull();

    fireEvent.click(screen.getByTestId('disabled-profiles-toggle'));
    expect(screen.getByText('Pending Link')).toBeInTheDocument();
    expect(screen.queryByText('Dead Link')).toBeNull();

    fireEvent.click(screen.getAllByRole('button', { name: '详细信息' })[0]);
    expect(screen.getByText('custom:11111111-1111-1111-1111-111111111111')).toBeInTheDocument();
  });

  it('deletes a custom connection from the UI when delete succeeds', async () => {
    const onDisable = vi.fn().mockResolvedValue(undefined);
    let profiles = [
      {
        id: 'custom:to-delete',
        display_name: 'Remove Me',
        default_model: 'local',
        base_url: 'http://127.0.0.1:9/v1',
        enabled: true,
        configured: true,
      },
    ];
    const { rerender } = render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={profiles}
        onDisableCustomProfile={async (id) => {
          await onDisable(id);
          profiles = [];
        }}
      />,
    );
    openConnectionsTab();
    expect(screen.getByText('Remove Me')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('profile-delete-custom:to-delete'));
    await waitFor(() => expect(onDisable).toHaveBeenCalledWith('custom:to-delete'));
    // Optimistic removal before parent snapshot arrives.
    await waitFor(() => expect(screen.queryByText('Remove Me')).toBeNull());

    rerender(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={profiles}
        onDisableCustomProfile={onDisable}
      />,
    );
    expect(screen.queryByText('Remove Me')).toBeNull();
    expect(screen.queryByTestId('profile-delete-custom:to-delete')).toBeNull();
  });

  it('keeps the connection visible when delete fails', async () => {
    const onDisable = vi.fn().mockRejectedValue(new Error('profile_disable_failed'));
    render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={[
          {
            id: 'custom:keep-on-fail',
            display_name: 'Stay Put',
            default_model: 'local',
            base_url: 'http://127.0.0.1:8/v1',
            enabled: true,
          },
        ]}
        onDisableCustomProfile={onDisable}
      />,
    );
    openConnectionsTab();
    fireEvent.click(screen.getByTestId('profile-delete-custom:keep-on-fail'));
    await waitFor(() => expect(onDisable).toHaveBeenCalled());
    expect(await screen.findByText(/删除失败/)).toBeInTheDocument();
    expect(screen.getByText('Stay Put')).toBeInTheDocument();
    expect(screen.getByTestId('profile-delete-custom:keep-on-fail')).toBeInTheDocument();
  });

  it('keeps CONNECTIONS tab and draft UI when parent props update while open', async () => {
    const onSelectWebSearchProvider = vi.fn().mockResolvedValue(undefined);
    const profiles = [
      {
        id: 'custom:active-keep',
        display_name: 'Keep Active',
        default_model: 'a',
        base_url: 'http://127.0.0.1:1/v1',
        enabled: true,
      },
      {
        id: 'custom:disabled-keep',
        display_name: 'Keep Pending',
        default_model: 'b',
        base_url: 'http://127.0.0.1:2/v1',
        enabled: false,
        configured: true,
      },
    ];
    const { rerender } = render(
      <SettingsModal
        {...baseProps}
        apiKey=""
        webSearchActiveProvider="tavily"
        webSearchProviders={{
          tavily: { id: 'tavily', label: 'Tavily', configured: true },
          firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: true },
        }}
        customProfiles={profiles}
        onCreateCustomProfile={vi.fn()}
        onSaveSettings={vi.fn()}
        onSelectWebSearchProvider={onSelectWebSearchProvider}
      />,
    );

    openConnectionsTab();
    expect(screen.getByTestId('settings-panel-connections')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('credential-input'), {
      target: { value: 'sk-draft-unsaved' },
    });
    fireEvent.click(screen.getByRole('button', { name: '新建连接' }));
    expect(screen.getByPlaceholderText('显示名称')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('显示名称'), {
      target: { value: 'Draft Name' },
    });
    fireEvent.click(screen.getByTestId('disabled-profiles-toggle'));
    expect(screen.getByText('Keep Pending')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: '详细信息' })[0]);
    expect(screen.getByText('custom:active-keep')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('web-search-provider-firecrawl'));
    await waitFor(() => expect(onSelectWebSearchProvider).toHaveBeenCalledWith('firecrawl'));

    // Parent pushes the new active search provider (and other snapshots) while modal stays open.
    rerender(
      <SettingsModal
        {...baseProps}
        apiKey=""
        webSearchActiveProvider="firecrawl"
        webSearchProviders={{
          tavily: { id: 'tavily', label: 'Tavily', configured: true },
          firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: true },
        }}
        customProfiles={profiles}
        onCreateCustomProfile={vi.fn()}
        onSaveSettings={vi.fn()}
        onSelectWebSearchProvider={onSelectWebSearchProvider}
      />,
    );

    expect(screen.getByRole('button', { name: 'CONNECTIONS' }).className).toContain('active');
    expect(screen.getByTestId('settings-panel-connections')).toBeInTheDocument();
    expect(screen.queryByTestId('settings-panel-basic')).toBeNull();
    expect(screen.getByTestId('credential-input')).toHaveValue('sk-draft-unsaved');
    expect(screen.getByPlaceholderText('显示名称')).toHaveValue('Draft Name');
    expect(screen.getByTestId('disabled-profiles-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Keep Pending')).toBeInTheDocument();
    expect(screen.getByText('custom:active-keep')).toBeInTheDocument();
    expect(screen.getByTestId('web-search-provider-firecrawl')).toHaveAttribute('aria-checked', 'true');
  });

  it('resets to BASIC and latest props only on close → open edge', () => {
    const profiles = [
      {
        id: 'custom:edge-pending',
        display_name: 'Edge Pending',
        default_model: 'b',
        base_url: 'http://127.0.0.1:9/v1',
        enabled: false,
        configured: true,
      },
    ];
    const { rerender } = render(
      <SettingsModal
        {...baseProps}
        isOpen
        apiKey=""
        selfName="Alice"
        webSearchActiveProvider="tavily"
        customProfiles={profiles}
        onCreateCustomProfile={vi.fn()}
        onSaveSettings={vi.fn()}
      />,
    );

    openConnectionsTab();
    fireEvent.change(screen.getByTestId('credential-input'), {
      target: { value: 'sk-should-reset' },
    });
    fireEvent.click(screen.getByRole('button', { name: '新建连接' }));
    fireEvent.click(screen.getByTestId('disabled-profiles-toggle'));
    expect(screen.getByText('Edge Pending')).toBeInTheDocument();

    rerender(
      <SettingsModal
        {...baseProps}
        isOpen={false}
        apiKey=""
        selfName="Alice"
        webSearchActiveProvider="tavily"
        customProfiles={profiles}
        onCreateCustomProfile={vi.fn()}
        onSaveSettings={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('settings-panel-connections')).toBeNull();

    rerender(
      <SettingsModal
        {...baseProps}
        isOpen
        apiKey=""
        selfName="Bob"
        webSearchActiveProvider="firecrawl"
        customProfiles={profiles}
        onCreateCustomProfile={vi.fn()}
        onSaveSettings={vi.fn()}
      />,
    );

    expect(screen.getByRole('button', { name: 'BASIC' }).className).toContain('active');
    expect(screen.getByTestId('settings-panel-basic')).toBeInTheDocument();
    expect(screen.queryByTestId('settings-panel-connections')).toBeNull();
    expect(screen.getByTestId('self-name-input')).toHaveValue('Bob');

    openConnectionsTab();
    expect(screen.getByTestId('credential-input')).toHaveValue('');
    expect(screen.queryByPlaceholderText('显示名称')).toBeNull();
    expect(screen.getByRole('button', { name: '新建连接' })).toBeInTheDocument();
    expect(screen.getByTestId('disabled-profiles-toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Edge Pending')).toBeNull();
    expect(screen.getByTestId('web-search-provider-firecrawl')).toHaveAttribute('aria-checked', 'true');
  });
});

describe('custom profile credential cleanup UX', () => {
  it('shows pending credential cleanup and retries DELETE until configured=false', async () => {
    const onDisable = vi.fn()
      .mockRejectedValueOnce(new Error('credential_cleanup_pending'))
      .mockResolvedValueOnce(undefined);
    let profiles = [
      {
        id: 'custom:pending',
        display_name: 'Pending Clean',
        default_model: 'local',
        base_url: 'http://127.0.0.1:1/v1',
        enabled: false,
        configured: true,
      },
    ];

    const { rerender } = render(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={profiles}
        onDisableCustomProfile={async (id) => {
          await onDisable(id);
          profiles = profiles.map((row) => (
            row.id === id ? { ...row, configured: false } : row
          ));
        }}
      />,
    );
    const expandDisabled = () => {
      const fold = screen.getByTestId('disabled-profiles-toggle');
      if (fold.getAttribute('aria-expanded') !== 'true') {
        fireEvent.click(fold);
      }
    };

    openConnectionsTab();
    expandDisabled();
    expect(screen.getByTestId('profile-credential-pending-custom:pending')).toHaveTextContent(
      '已停用 · 凭据待清理',
    );
    const retry = screen.getByTestId('profile-credential-retry-custom:pending');
    expect(retry).toHaveTextContent('重试清理');

    fireEvent.click(retry);
    await waitFor(() => expect(onDisable).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(/sk-/i)).toBeNull();

    rerender(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={profiles}
        onDisableCustomProfile={async (id) => {
          await onDisable(id);
          profiles = profiles.map((row) => (
            row.id === id ? { ...row, configured: false } : row
          ));
        }}
      />,
    );
    openConnectionsTab();
    expandDisabled();
    fireEvent.click(screen.getByTestId('profile-credential-retry-custom:pending'));
    await waitFor(() => expect(onDisable).toHaveBeenCalledTimes(2));

    rerender(
      <SettingsModal
        {...baseProps}
        onSaveSettings={vi.fn()}
        customProfiles={[
          {
            id: 'custom:pending',
            display_name: 'Pending Clean',
            default_model: 'local',
            base_url: 'http://127.0.0.1:1/v1',
            enabled: false,
            configured: false,
          },
        ]}
        onDisableCustomProfile={onDisable}
      />,
    );
    openConnectionsTab();
    // Fully cleaned soft-delete is removed from Settings UI (not kept as a zombie row).
    expect(screen.queryByText('Pending Clean')).toBeNull();
    expect(screen.queryByTestId('disabled-profiles-toggle')).toBeNull();
    expect(screen.queryByTestId('profile-credential-pending-custom:pending')).toBeNull();
    expect(screen.queryByTestId('profile-credential-retry-custom:pending')).toBeNull();
    expect(screen.queryByText(/sk-/i)).toBeNull();
  });
});

describe('identity mode helpers (Phase-2 S9)', () => {
  it('defaults to okabe and never treats nicknames as mode signals', () => {
    expect(DEFAULT_IDENTITY_MODE).toBe('okabe');
    expect(normalizeIdentityMode(undefined)).toBe('okabe');
    expect(normalizeIdentityMode('Christina')).toBe('okabe');
    expect(normalizeIdentityMode('助手')).toBe('okabe');
    expect(normalizeIdentityMode('self')).toBe('self');
    expect(loadStoredIdentityMode()).toBe('okabe');
    persistIdentityMode('self');
    expect(window.localStorage.getItem(IDENTITY_MODE_STORAGE_KEY)).toBe('self');
    expect(loadStoredIdentityMode()).toBe('self');
    expect(identityModeNewConversationConfirm('self')).toMatch(/不会合并/);
    expect(identityModeNewConversationConfirm('okabe')).toMatch(/不会合并/);
  });
});

describe('self name helpers (Slice B)', () => {
  it('trims, keeps normal names, and treats empty as valid unset', () => {
    expect(validateSelfName('  阿伟  ')).toEqual({ ok: true, value: '阿伟' });
    expect(validateSelfName('Salieri')).toEqual({ ok: true, value: 'Salieri' });
    expect(validateSelfName("O'Brien")).toEqual({ ok: true, value: "O'Brien" });
    expect(validateSelfName('クリス・マキセ')).toEqual({ ok: true, value: 'クリス・マキセ' });
    expect(validateSelfName('阿·伟')).toEqual({ ok: true, value: '阿·伟' });
    expect(validateSelfName('Jean-Luc')).toEqual({ ok: true, value: 'Jean-Luc' });
    expect(validateSelfName('Dr. Rin')).toEqual({ ok: true, value: 'Dr. Rin' });
    expect(validateSelfName('R2D2')).toEqual({ ok: true, value: 'R2D2' });
    expect(validateSelfName('')).toEqual({ ok: true, value: '' });
    expect(validateSelfName('   ')).toEqual({ ok: true, value: '' });
  });

  it('caps at 40 code points (fail with hint, not silent truncate)', () => {
    const max = '伟'.repeat(SELF_NAME_MAX_CODEPOINTS);
    expect(validateSelfName(max)).toEqual({ ok: true, value: max });
    expect(validateSelfName(max + '伟')).toEqual({ ok: false, error: SELF_NAME_TOO_LONG_HINT });
    // Astral LETTERS count once per code point (not UTF-16 units); emoji are
    // rejected by the allowlist, so use a CJK Ext-B letter here.
    const astral = '𠀀'.repeat(SELF_NAME_MAX_CODEPOINTS);
    expect(validateSelfName(astral)).toEqual({ ok: true, value: astral });
    expect(validateSelfName(astral + '𠀀')).toEqual({ ok: false, error: SELF_NAME_TOO_LONG_HINT });
  });

  it('rejects dangerous characters whole-name with an explicit hint (no silent repair)', () => {
    for (const name of [
      '阿\n伟',              // interior control char
      '阿\u0000伟',          // NUL
      '阿\u2028伟',          // line separator
      '阿\u2029伟',          // paragraph separator
      '阿\u200b伟',          // zero-width space (format char)
      '「阿伟」',            // Japanese quotes
      '阿"伟',              // ASCII quote
      'SYSTEM: 阿伟',        // colon / fake header
      '阿(伟)',              // brackets
      '阿（伟）',            // fullwidth brackets
      'a/b', 'a\\b', 'a_b',  // slash, backslash, underscore
      '🙂', '阿🙂伟',         // emoji
      '阿！伟',              // fullwidth punctuation
    ]) {
      expect(validateSelfName(name), JSON.stringify(name)).toEqual({
        ok: false,
        error: SELF_NAME_INVALID_CHARS_HINT,
      });
    }
  });

  it('edge-trims plain space U+0020 only; other edge whitespace rejects whole-name', () => {
    expect(validateSelfName('  阿伟  ')).toEqual({ ok: true, value: '阿伟' });
    for (const name of [
      '\n阿伟', '阿伟\n',          // edge newlines
      '\t阿伟', '阿伟\t',          // edge tabs
      '\u00a0阿伟', '阿伟\u00a0',  // edge NBSP
      '\ufeff阿伟',                // edge BOM (format char)
    ]) {
      expect(validateSelfName(name), JSON.stringify(name)).toEqual({
        ok: false,
        error: SELF_NAME_INVALID_CHARS_HINT,
      });
    }
  });

  it('rejects reserved Okabe identities in all common variants with the exact hint', () => {
    for (const name of [
      '岡部', '岡部倫太郎', '冈部', '冈部伦太郎',
      '鳳凰院凶真', '凤凰院凶真',
      'Okabe', 'OKABE', 'ＯＫＡＢＥ', 'okabe',
      'Rintaro Okabe', 'rintaro-okabe', 'Okabe Rintaro',
      'Hououin Kyouma', 'hououin_kyouma', '鳳凰院・凶真', '凤凰院 凶真', '岡 部',
    ]) {
      expect(isReservedOkabeName(name), name).toBe(true);
      expect(validateSelfName(name)).toEqual({ ok: false, error: RESERVED_OKABE_NAME_HINT });
    }
    expect(RESERVED_OKABE_NAME_HINT).toBe('如需使用冈部身份，请切换到「冈部」模式。');
  });

  it('uses cleaned Chinese copy for C26 and C27', () => {
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={vi.fn()} />);
    expect(screen.getByLabelText('「自己」模式下的称呼')).toBeInTheDocument();
    expect(screen.queryByText('self 模式称呼')).toBeNull();
    expect(screen.getByTestId('identity-memory-scope-hint')).toHaveTextContent(
      '两种身份的记忆相互独立，更改仅对新建会话生效。',
    );
  });

  it('does not flag normal names as reserved', () => {
    for (const name of ['阿伟', 'Salieri', 'クリス', '小冈']) {
      expect(isReservedOkabeName(name), name).toBe(false);
    }
  });

  it('persists, restores, and clears via localStorage', () => {
    expect(loadStoredSelfName()).toBe('');
    persistSelfName('阿伟');
    expect(window.localStorage.getItem(SELF_NAME_STORAGE_KEY)).toBe('阿伟');
    expect(loadStoredSelfName()).toBe('阿伟');
    persistSelfName('');
    expect(loadStoredSelfName()).toBe('');
  });

  it('returns empty for illegal, overlong, or reserved values found in localStorage', () => {
    for (const bad of ['「阿伟」', 'SYSTEM: 阿伟', '🙂', '伟'.repeat(SELF_NAME_MAX_CODEPOINTS + 1), '冈部', 'Okabe Rintaro', '\n阿伟', '阿伟\t', '\u00a0阿伟', '\ufeff阿伟']) {
      window.localStorage.setItem(SELF_NAME_STORAGE_KEY, bad);
      expect(loadStoredSelfName(), JSON.stringify(bad)).toBe('');
    }
  });
});

describe('SettingsModal self name field (Slice B)', () => {
  it('renders the field with the current value and saves the trimmed name', async () => {
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} selfName="阿伟" onSaveSettings={onSaveSettings} />);

    const input = screen.getByTestId('self-name-input') as HTMLInputElement;
    expect(input.value).toBe('阿伟');
    fireEvent.change(input, { target: { value: '  新名字  ' } });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => expect(onSaveSettings).toHaveBeenCalled());
    expect(onSaveSettings.mock.calls[0][0].selfName).toBe('新名字');
  });

  it('clears the name when the field is emptied', async () => {
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} selfName="阿伟" onSaveSettings={onSaveSettings} />);

    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: '' } });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => expect(onSaveSettings).toHaveBeenCalled());
    expect(onSaveSettings.mock.calls[0][0].selfName).toBe('');
  });

  it('blocks saving a reserved Okabe name and shows the exact hint', async () => {
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} onSaveSettings={onSaveSettings} />);

    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: '凤凰院凶真' } });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(RESERVED_OKABE_NAME_HINT);
    });
    expect(onSaveSettings).not.toHaveBeenCalled();
  });

  it('blocks saving an overlong name', async () => {
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} onSaveSettings={onSaveSettings} />);

    fireEvent.change(screen.getByTestId('self-name-input'), {
      target: { value: '伟'.repeat(SELF_NAME_MAX_CODEPOINTS + 1) },
    });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(SELF_NAME_TOO_LONG_HINT);
    });
    expect(onSaveSettings).not.toHaveBeenCalled();
  });

  it('blocks saving a name with disallowed characters and shows the allowlist hint', async () => {
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} onSaveSettings={onSaveSettings} />);

    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: '「阿伟」' } });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(SELF_NAME_INVALID_CHARS_HINT);
    });
    expect(onSaveSettings).not.toHaveBeenCalled();
  });

  it('blocks saving a name with edge NBSP and shows the allowlist hint', async () => {
    // Single-line <input> strips \r\n per HTML spec, so an edge newline can
    // never even enter the field (validateSelfName still rejects it — covered
    // by the helper tests). NBSP survives the input, so it proves the UI path.
    const onSaveSettings = vi.fn();
    render(<SettingsModal {...baseProps} onSaveSettings={onSaveSettings} />);

    fireEvent.change(screen.getByTestId('self-name-input'), { target: { value: '\u00a0阿伟' } });
    fireEvent.click(screen.getByText('保存基本设置'));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(SELF_NAME_INVALID_CHARS_HINT);
    });
    expect(onSaveSettings).not.toHaveBeenCalled();
  });
});

describe('SettingsModal UX contracts', () => {
  it.each(['modal', 'embedded'] as const)('omits user-adjustable temperature slider and hints (%s)', (variant) => {
    render(<SettingsModal {...baseProps} variant={variant} onSaveSettings={vi.fn()} />);
    expect(screen.queryByRole('slider', { name: '回复随机性' })).toBeNull();
    expect(screen.queryByTestId('personality-control')).toBeNull();
    expect(screen.queryByTestId('personality-range')).toBeNull();
    expect(screen.queryByTestId('temperature-hint')).toBeNull();
    expect(screen.queryByTestId('temperature-migration-notice')).toBeNull();
    expect(screen.queryByTestId('temperature-warning')).toBeNull();
  });

  it('renders Identity settings with plain labels only (okabe default; no lore/about notes)', () => {
    render(<SettingsModal {...baseProps} onSaveSettings={vi.fn()} />);
    expect(screen.getByTestId('identity-settings')).toBeTruthy();
    expect(screen.getByTestId('identity-mode-okabe')).toBeChecked();
    expect(screen.getByTestId('identity-mode-self')).not.toBeChecked();
    expect(screen.getByText('冈部（默认）')).toBeTruthy();
    expect(screen.getByText('自己')).toBeTruthy();
    expect(screen.queryByTestId('identity-boundary-note')).toBeNull();
    expect(screen.queryByTestId('identity-no-about')).toBeNull();
    expect(screen.queryByText(/非生身本尊/)).toBeNull();
    expect(screen.queryByText(/About this Amadeus/)).toBeNull();
    // No in-session mode switch control — only default for *new* conversations
    expect(screen.queryByTestId('identity-mode-switch-active')).toBeNull();
    expect(screen.queryByLabelText(/当前会话身份/)).toBeNull();
  });

  it('explains separate memory scope and new-conversation-only effect under identity settings', () => {
    render(<SettingsModal {...baseProps} onSaveSettings={vi.fn()} />);
    const container = screen.getByTestId('identity-settings');
    const hint = within(container).getByTestId('identity-memory-scope-hint');
    expect(hint).toHaveClass('setting-field-hint');
    expect(hint).toHaveTextContent('两种身份的记忆相互独立，更改仅对新建会话生效。');
    expect(screen.queryByLabelText(/当前会话身份/)).toBeNull();
  });

  it('saves the selected default identity_mode (self) without nickname inference UI or temperature', async () => {
    const onSaveSettings = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        {...baseProps}
        identityMode="okabe"
        onSaveSettings={onSaveSettings}
      />,
    );
    fireEvent.click(screen.getByTestId('identity-mode-self'));
    fireEvent.click(screen.getByRole('button', { name: '保存基本设置' }));
    await waitFor(() =>
      expect(onSaveSettings).toHaveBeenCalledWith(
        expect.objectContaining({ identityMode: 'self' }),
      ),
    );
    expect(onSaveSettings.mock.calls[0][0]).not.toHaveProperty('temperature');
    expect(screen.queryByText(/Christina/)).toBeNull();
  });

  it('keeps configured credentials empty and shows a masked placeholder', () => {
    render(<SettingsModal {...baseProps} credentialStatus="configured" onSaveSettings={vi.fn()} />);
    openConnectionsTab();

    const input = screen.getByTestId('credential-input') as HTMLInputElement;
    expect(input.value).toBe('');
    expect(input).toHaveAttribute('placeholder', '密钥已保存 · 粘贴新密钥以更换');
    expect(screen.getByTestId('credential-status')).toHaveTextContent('密钥已保存');
    expect(screen.getByTestId('credential-badge')).toHaveTextContent('已保存');
  });

  it('shows saving while the save request is pending and preserves a blank key', async () => {
    let resolveSave!: () => void;
    const onSaveSettings = vi.fn(() => new Promise<void>((resolve) => { resolveSave = resolve; }));
    render(<SettingsModal {...baseProps} onSaveSettings={onSaveSettings} />);
    openConnectionsTab();

    fireEvent.click(screen.getByRole('button', { name: '保存连接设置' }));
    expect(screen.getByTestId('credential-status')).toHaveTextContent('保存中');
    expect(screen.getByRole('button', { name: /保存中/ })).toBeDisabled();
    expect(onSaveSettings).toHaveBeenCalledWith(expect.objectContaining({ apiKey: '' }));

    resolveSave();
    await waitFor(() => expect(baseProps.onClose).toHaveBeenCalled());
  });

  it('exposes an explicit credential error state without rendering a secret', () => {
    render(
      <SettingsModal
        {...baseProps}
        credentialStatus="error"
        onSaveSettings={vi.fn()}
      />,
    );
    openConnectionsTab();

    expect(screen.getByTestId('credential-status')).toHaveTextContent('保存失败');
    expect(screen.getByTestId('credential-input')).toHaveValue('');
  });

  it('renders dual search providers and only shows key input when not connected', () => {
    render(
      <SettingsModal
        {...baseProps}
        webSearchConfigured={false}
        webSearchStatus="not_configured"
        webSearchActiveProvider="tavily"
        webSearchProviders={{
          tavily: { id: 'tavily', label: 'Tavily', configured: false },
          firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: false },
        }}
        onSaveSettings={vi.fn()}
      />,
    );
    openConnectionsTab();

    expect(screen.getByTestId('web-search-provider-tavily')).toBeTruthy();
    expect(screen.getByTestId('web-search-provider-firecrawl')).toBeTruthy();
    const input = screen.getByTestId('web-search-credential-input') as HTMLInputElement;
    expect(input.type).toBe('password');
    expect(input.value).toBe('');
    expect(screen.getByTestId('web-search-badge')).toHaveTextContent('未配置');
  });

  it('hides the key field when connected and exposes replace/clear actions', async () => {
    const onClearWebSearchCredential = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        {...baseProps}
        webSearchConfigured
        webSearchStatus="configured"
        webSearchActiveProvider="tavily"
        webSearchProviders={{
          tavily: { id: 'tavily', label: 'Tavily', configured: true },
          firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: false },
        }}
        onSaveSettings={vi.fn()}
        onClearWebSearchCredential={onClearWebSearchCredential}
      />,
    );
    openConnectionsTab();

    expect(screen.queryByTestId('web-search-credential-input')).toBeNull();
    expect(screen.getByTestId('web-search-badge')).toHaveTextContent('已连接');
    fireEvent.click(screen.getByTestId('clear-web-search-credential'));
    await waitFor(() => expect(onClearWebSearchCredential).toHaveBeenCalledWith('tavily'));
  });

  it('saves a Web Search key with the selected provider and never stores it in localStorage', async () => {
    let resolveSave!: () => void;
    const onSaveSettings = vi.fn(() => new Promise<void>((resolve) => { resolveSave = resolve; }));
    render(
      <SettingsModal
        {...baseProps}
        webSearchConfigured={false}
        webSearchStatus="not_configured"
        webSearchActiveProvider="firecrawl"
        onSaveSettings={onSaveSettings}
      />,
    );
    openConnectionsTab();

    fireEvent.change(screen.getByTestId('web-search-credential-input'), { target: { value: 'fc-secret' } });
    fireEvent.click(screen.getByRole('button', { name: '保存连接设置' }));

    expect(screen.getByTestId('web-search-credential-status')).toHaveTextContent('正在保存');
    expect(onSaveSettings).toHaveBeenCalledWith(expect.objectContaining({
      webSearchApiKey: 'fc-secret',
      webSearchProvider: 'firecrawl',
    }));
    expect(window.localStorage.getItem('fc-secret')).toBeNull();

    resolveSave();
    await waitFor(() => expect(baseProps.onClose).toHaveBeenCalled());
  });

  it('switches active search provider through the dedicated callback', async () => {
    const onSelectWebSearchProvider = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        {...baseProps}
        webSearchActiveProvider="tavily"
        webSearchProviders={{
          tavily: { id: 'tavily', label: 'Tavily', configured: true },
          firecrawl: { id: 'firecrawl', label: 'Firecrawl', configured: true },
        }}
        onSaveSettings={vi.fn()}
        onSelectWebSearchProvider={onSelectWebSearchProvider}
      />,
    );
    openConnectionsTab();

    fireEvent.click(screen.getByTestId('web-search-provider-firecrawl'));
    await waitFor(() => expect(onSelectWebSearchProvider).toHaveBeenCalledWith('firecrawl'));
  });
});

describe('Memory Ledger tab (Gate 7A) retired by G60', () => {
  it('does not expose a Settings Memory Ledger product path', () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    try {
      render(<SettingsModal {...baseProps} sessionId="s-okabe" onSaveSettings={vi.fn()} />);
      expect(screen.queryByRole('button', { name: 'MEMORY' })).toBeNull();
      expect(screen.queryByTestId('local-fact-5')).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('SettingsModal modal keyboard accessibility and embedded isolation', () => {
  it('exposes dialog semantics, moves focus in, traps Tab/Shift+Tab, handles Escape, and restores focus on close', () => {
    const onClose = vi.fn();
    const { rerender } = render(
      <div>
        <button type="button">打开设置</button>
        <SettingsModal {...baseProps} isOpen={false} onClose={onClose} onSaveSettings={vi.fn()} />
      </div>,
    );
    const opener = screen.getByRole('button', { name: '打开设置' });
    opener.focus();

    rerender(
      <div>
        <button type="button">打开设置</button>
        <SettingsModal {...baseProps} isOpen={true} onClose={onClose} onSaveSettings={vi.fn()} />
      </div>,
    );

    const dialog = screen.getByRole('dialog', { name: 'SYSTEM CONFIG' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog.contains(document.activeElement)).toBe(true);

    const closeBtn = within(dialog).getByRole('button', { name: '关闭' });
    const saveBtn = within(dialog).getByRole('button', { name: '保存基本设置' });

    closeBtn.focus();
    const shiftTab = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true });
    closeBtn.dispatchEvent(shiftTab);
    expect(shiftTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(saveBtn);

    const forwardTab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    saveBtn.dispatchEvent(forwardTab);
    expect(forwardTab.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.click(within(dialog).getByRole('button', { name: '当前世界线' }));
    expect(screen.getByRole('listbox', { name: '当前世界线' })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('listbox', { name: '当前世界线' })).toBeNull();
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    rerender(
      <div>
        <button type="button">打开设置</button>
        <SettingsModal {...baseProps} isOpen={false} onClose={onClose} onSaveSettings={vi.fn()} />
      </div>,
    );
    expect(document.activeElement).toBe(opener);
  });

  it('keeps embedded variant free of dialog semantics, Escape close, and focus stealing', () => {
    const onClose = vi.fn();
    render(
      <div>
        <button type="button">外部焦点</button>
        <SettingsModal {...baseProps} variant="embedded" tab="basic" isOpen={true} onClose={onClose} onSaveSettings={vi.fn()} />
      </div>,
    );
    expect(screen.queryByRole('dialog')).toBeNull();
    const outside = screen.getByRole('button', { name: '外部焦点' });
    outside.focus();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(outside);
  });

  it('exposes accessible names for the close button and all connection form inputs', () => {
    render(
      <SettingsModal
        {...baseProps}
        isOpen={true}
        onClose={vi.fn()}
        onSaveSettings={vi.fn()}
        onCreateCustomProfile={vi.fn()}
        baseUrlConfigurable={true}
        webSearchConfigured={false}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: 'SYSTEM CONFIG' });
    expect(within(dialog).getByRole('button', { name: '关闭' })).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: 'CONNECTIONS' }));

    const providerCard = screen.getByTestId('connections-provider-credentials');
    expect(within(providerCard).getByLabelText('DEEPSEEK API 密钥')).toBe(
      screen.getByTestId('credential-input'),
    );
    expect(within(providerCard).getByLabelText('Base URL')).toHaveAttribute('type', 'url');
    expect(within(providerCard).getByLabelText('默认模型')).toHaveAttribute('type', 'text');

    fireEvent.click(within(dialog).getByRole('button', { name: '新建连接' }));
    const createWrap = dialog.querySelector<HTMLElement>('.custom-profile-create')!;
    expect(within(createWrap).getByLabelText('显示名称')).toHaveAttribute('type', 'text');
    expect(within(createWrap).getByLabelText('Base URL')).toHaveAttribute('type', 'url');
    expect(within(createWrap).getByLabelText('默认模型')).toHaveAttribute('type', 'text');

    const webSearch = screen.getByTestId('connections-web-search');
    expect(within(webSearch).getByLabelText(/API 密钥/)).toBe(
      screen.getByTestId('web-search-credential-input'),
    );
  });
});
