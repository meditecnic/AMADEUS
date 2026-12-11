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
    preview: null,
    onStopLine: vi.fn(),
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

  it('shows her latest line beside the open menu, with a stop button while she voices it', () => {
    const props = stage({ preview: { text: '你好。', thinking: false, voicing: true } });
    expect(screen.getByText('你好。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '■ 停止本句' }));
    expect(props.onStopLine).toHaveBeenCalledTimes(1);
  });

  it('reads thinking or an empty line as an ellipsis and hides the stop button when she is quiet', () => {
    stage({ presence: 'thinking', preview: { text: '你好。', thinking: true, voicing: false } });
    expect(screen.getByText('……')).toBeInTheDocument();
    expect(screen.queryByText('你好。')).toBeNull();
    expect(screen.queryByRole('button', { name: '■ 停止本句' })).toBeNull();
  });

  it('stamps the sheet only when the link is down', () => {
    stage({ offline: true });
    expect(screen.getByText('未连接')).toBeInTheDocument();
    cleanup();
    stage({ offline: false });
    expect(screen.queryByText('未连接')).toBeNull();
  });
});
