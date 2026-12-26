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
    presence: 'idle',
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
    saying: '',
    ...overrides,
  };
  render(<StageColumn {...props} />);
  return props;
};

describe('StageColumn', () => {
  it('says nothing of her while she is quiet, and that she listens only while the microphone is open', () => {
    stage({ presence: 'idle' });
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
    expect(screen.queryByRole('button')).toBeNull();
    cleanup();
    stage({ presence: 'listening' });
    expect(screen.getByRole('status')).toHaveTextContent('聆听中');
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
