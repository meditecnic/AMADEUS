import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { WorkstationToasts } from './WorkstationToasts';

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

const toasts = (overrides: Partial<ComponentProps<typeof WorkstationToasts>> = {}) => {
  const props: ComponentProps<typeof WorkstationToasts> = {
    deletedRefreshFailed: false,
    onRetryRefresh: vi.fn(),
    onDismissDeletedRefresh: vi.fn(),
    sessionError: null,
    onDismissSessionError: vi.fn(),
    openError: null,
    onDismissOpenError: vi.fn(),
    createError: null,
    onDismissCreateError: vi.fn(),
    audioError: null,
    onDismissAudioError: vi.fn(),
    audioInfo: null,
    assetPackError: null,
    onDismissAssetPackError: vi.fn(),
    assetPackInfo: null,
    messageError: null,
    onDismissMessageError: vi.fn(),
    messageInfo: null,
    ...overrides,
  };
  render(<WorkstationToasts {...props} />);
  return props;
};

describe('WorkstationToasts', () => {
  it('shows nothing while every notice is clear', () => {
    toasts();
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('offers a retry and a close when the list did not refresh after a delete', () => {
    const props = toasts({ deletedRefreshFailed: true });
    fireEvent.click(screen.getByRole('button', { name: '重试刷新' }));
    expect(props.onRetryRefresh).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(props.onDismissDeletedRefresh).toHaveBeenCalledTimes(1);
  });

  it('explains a failed worldline switch in plain words, never by its code', () => {
    const props = toasts({ sessionError: { kind: 'worldline', code: 'socket_not_ready' } });
    const toast = screen.getByTestId('session-error-toast');
    expect(toast).toHaveTextContent('世界线切换失败，已留在原来的世界线。和本地服务的连接还没就绪，请等连接恢复后再试。');
    expect(toast).not.toHaveTextContent('socket_not_ready');
    fireEvent.click(screen.getByRole('button', { name: '知道了' }));
    expect(props.onDismissSessionError).toHaveBeenCalledTimes(1);
  });

  it('keeps the voice error and its note apart when both are up', () => {
    toasts({ audioError: 'service_unavailable', audioInfo: { code: 'tts_absent' } });
    expect(screen.getByTestId('audio-error-toast')).toHaveTextContent('语音服务没连上，这一轮只显示文字。到「声音」里看看缺什么。');
    expect(screen.getByTestId('audio-info-toast')).toHaveTextContent('未检测到语音服务，自动朗读已关闭');
  });

  it('lets a lone note take the error slot', () => {
    toasts({ messageInfo: { text: '已复制' } });
    expect(screen.getByTestId('message-action-toast')).toHaveTextContent('已复制');
  });
});
