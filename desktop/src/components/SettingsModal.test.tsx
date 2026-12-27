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
    expect(RESERVED_OKABE_NAME_HINT).toBe('这是 OKABE 的名字，请直接选 OKABE。');
  });

  it('uses cleaned Chinese copy for C26 and C27', () => {
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={vi.fn()} />);
    expect(screen.getByLabelText('SELF 的称呼')).toBeInTheDocument();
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
    const onSaveSettings = vi.fn().mockResolvedValue(undefined);
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" selfName="阿伟" onSaveSettings={onSaveSettings} />);

    const input = screen.getByTestId('self-name-input') as HTMLInputElement;
    expect(input.value).toBe('阿伟');
    fireEvent.change(input, { target: { value: '  新名字  ' } });
    fireEvent.blur(input);

    await waitFor(() => expect(onSaveSettings).toHaveBeenCalled());
    expect(onSaveSettings.mock.calls[0][0].selfName).toBe('新名字');
  });

  it('blocks saving a name with edge NBSP and shows the allowlist hint', async () => {
    // Single-line <input> strips \r\n per HTML spec, so an edge newline can
    // never even enter the field (validateSelfName still rejects it — covered
    // by the helper tests). NBSP survives the input, so it proves the UI path.
    const onSaveSettings = vi.fn().mockResolvedValue(undefined);
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={onSaveSettings} />);

    const input = screen.getByTestId('self-name-input');
    fireEvent.change(input, { target: { value: '\u00a0阿伟' } });
    fireEvent.blur(input);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(SELF_NAME_INVALID_CHARS_HINT);
    });
    expect(onSaveSettings).not.toHaveBeenCalled();
  });
});

describe('SettingsModal UX contracts', () => {
  it('omits user-adjustable temperature slider and hints', () => {
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={vi.fn()} />);
    expect(screen.queryByRole('slider', { name: '回复随机性' })).toBeNull();
    expect(screen.queryByTestId('personality-control')).toBeNull();
    expect(screen.queryByTestId('personality-range')).toBeNull();
    expect(screen.queryByTestId('temperature-hint')).toBeNull();
    expect(screen.queryByTestId('temperature-migration-notice')).toBeNull();
    expect(screen.queryByTestId('temperature-warning')).toBeNull();
  });

  it('renders Identity settings with plain labels only (okabe default; no lore/about notes)', () => {
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={vi.fn()} />);
    expect(screen.getByTestId('identity-settings')).toBeTruthy();
    expect(screen.getByTestId('identity-mode-okabe')).toBeChecked();
    expect(screen.getByTestId('identity-mode-self')).not.toBeChecked();
    expect(screen.getByText('OKABE（默认）')).toBeTruthy();
    expect(screen.getByText('SELF')).toBeTruthy();
    expect(screen.queryByTestId('identity-boundary-note')).toBeNull();
    expect(screen.queryByTestId('identity-no-about')).toBeNull();
    expect(screen.queryByText(/非生身本尊/)).toBeNull();
    expect(screen.queryByText(/About this Amadeus/)).toBeNull();
    // No in-session mode switch control — only default for *new* conversations
    expect(screen.queryByTestId('identity-mode-switch-active')).toBeNull();
    expect(screen.queryByLabelText(/当前会话身份/)).toBeNull();
  });

  it('explains separate memory scope and new-conversation-only effect under identity settings', () => {
    render(<SettingsModal {...baseProps} variant="embedded" tab="basic" onSaveSettings={vi.fn()} />);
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
        variant="embedded"
        tab="basic"
        identityMode="okabe"
        onSaveSettings={onSaveSettings}
      />,
    );
    fireEvent.click(screen.getByTestId('identity-mode-self'));
    await waitFor(() =>
      expect(onSaveSettings).toHaveBeenCalledWith(
        expect.objectContaining({ identityMode: 'self' }),
      ),
    );
    expect(onSaveSettings.mock.calls[0][0]).not.toHaveProperty('temperature');
    expect(screen.queryByText(/Christina/)).toBeNull();
  });
});

describe('Memory Ledger tab (Gate 7A) retired by G60', () => {
  it('does not expose a Settings Memory Ledger product path', () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    try {
      render(<SettingsModal {...baseProps} variant="embedded" tab="basic" sessionId="s-okabe" onSaveSettings={vi.fn()} />);
      expect(screen.queryByRole('button', { name: 'MEMORY' })).toBeNull();
      expect(screen.queryByTestId('local-fact-5')).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('SettingsModal embedded isolation', () => {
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
});
