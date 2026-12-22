import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createRef, type ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkstationSystemMenu } from './WorkstationSystemMenu';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function props(overrides: Partial<ComponentProps<typeof WorkstationSystemMenu>> = {}): ComponentProps<typeof WorkstationSystemMenu> {
  return {
    open: true,
    mounted: true,
    section: 'sound',
    onSection: vi.fn(),
    onClose: vi.fn(),
    returnFocusRef: createRef<HTMLButtonElement>(),
    updateMark: false,
    relocation: null,
    onRelocationChange: vi.fn(),
    worldline: { worldline: 'steins_gate', busy: false, onShift: vi.fn() },
    connections: {
      providers: [],
      activeProviderId: 'deepseek',
      activeModelId: 'deepseek-chat',
      locked: false,
      checkFor: () => undefined,
      onCheck: vi.fn(async () => null),
      onUse: vi.fn(),
      onAdmit: vi.fn(async () => {}),
      onReload: vi.fn(async () => {}),
      onConfigChanged: vi.fn(),
      search: {
        active: 'tavily',
        providers: { tavily: { label: 'Tavily', configured: false } },
        onSelect: vi.fn(async () => {}),
        onSaveKey: vi.fn(async () => {}),
        onClear: vi.fn(async () => {}),
      },
    },
    sound: {
      voiceVolume: 0.8,
      onVoiceVolume: vi.fn(),
      voiceOn: true,
      onVoiceOn: vi.fn(),
      bgmVolume: 0.5,
      onBgmVolume: vi.fn(),
      bgmOn: false,
      onBgmOn: vi.fn(),
      sfxVolume: 0.6,
      onSfxVolume: vi.fn(),
      sfxOn: true,
      onSfxOn: vi.fn(),
    },
    voiceOutput: { address: 'http://127.0.0.1:9880', onAddress: vi.fn(), volume: 1, voiceOn: true, relocating: true },
    usage: { conversationId: null, providerName: (id) => id },
    about: {},
    settings: <p>embedded settings</p>,
    character: {},
    ...overrides,
  };
}

describe('WorkstationSystemMenu', () => {
  it('shows the three sound channels and the voice setup under 声音', () => {
    const sound = props().sound;
    render(<WorkstationSystemMenu {...props({ sound })} />);
    expect(screen.getByRole('button', { name: '启用角色语音' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '启用背景音乐' })).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByRole('button', { name: '启用角色语音' }));
    expect(sound.onVoiceOn).toHaveBeenCalledWith(false);
    fireEvent.click(screen.getByRole('button', { name: '启用背景音乐' }));
    expect(sound.onBgmOn).toHaveBeenCalledWith(true);
    expect(screen.getByRole('region', { name: '语音合成' })).toBeVisible();
  });

  it('keeps the embedded settings mounted but hidden outside 角色', () => {
    const { rerender } = render(<WorkstationSystemMenu {...props()} />);
    rerender(<WorkstationSystemMenu {...props({ section: 'usage' })} />);
    expect(screen.getByText('embedded settings')).not.toBeVisible();
    rerender(<WorkstationSystemMenu {...props({ section: 'character' })} />);
    expect(screen.getByText('embedded settings')).toBeVisible();
  });

  it('renders no panes before the menu has first been opened', () => {
    render(<WorkstationSystemMenu {...props({ open: false, mounted: false })} />);
    expect(screen.queryByText('embedded settings')).toBeNull();
    expect(screen.queryByRole('button', { name: '启用角色语音' })).toBeNull();
  });
});
