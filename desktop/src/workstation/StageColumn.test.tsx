import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { StageColumn } from './StageColumn';

vi.mock('../components/AvatarViewer', () => ({ default: () => null }));

beforeEach(() => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false, media: query,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {},
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const stage = (overrides: Partial<ComponentProps<typeof StageColumn>> = {}) => {
  const props: ComponentProps<typeof StageColumn> = {
    presence: 'listening',
    inert: false,
    offline: false,
    emotion: 'neutral',
    speaking: false,
    glitchState: 'none',
    voiceVolume: 0.8,
    voiceMuted: false,
    onVoiceVolume: vi.fn(),
    onToggleMute: vi.fn(),
    onScopeStop: vi.fn(),
    packInstalled: true,
    onInstallPack: vi.fn(),
    saying: '',
    ...overrides,
  };
  render(<StageColumn {...props} />);
  return props;
};

describe('StageColumn', () => {
  it('offers the asset pack only while it is missing', () => {
    const props = stage({ packInstalled: false });
    fireEvent.click(screen.getByRole('button', { name: '装素材包' }));
    expect(props.onInstallPack).toHaveBeenCalledTimes(1);
    cleanup();
    stage({ packInstalled: true });
    expect(screen.queryByRole('button', { name: '装素材包' })).toBeNull();
  });

  it('says over her name what she is saying while a page covers the conversation, with the stop beside it', () => {
    const props = stage({ presence: 'speaking', speaking: true, saying: '你好。' });
    expect(screen.getByText('你好。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '停止本句' }));
    expect(props.onScopeStop).toHaveBeenCalledTimes(1);
  });

  it('gives the place over her name to where she is speaking, when that is another conversation', () => {
    stage({ presence: 'speaking', speaking: true, saying: '你好。', elsewhere: { title: '实验记录', onGo: vi.fn() } });
    expect(screen.getByRole('button', { name: '在「实验记录」里说话' })).toBeInTheDocument();
    expect(screen.queryByText('你好。')).toBeNull();
  });

  it('stamps the sheet only when the link is down', () => {
    stage({ offline: true });
    expect(screen.getByText('未连接')).toBeInTheDocument();
    cleanup();
    stage({ offline: false });
    expect(screen.queryByText('未连接')).toBeNull();
  });
});
