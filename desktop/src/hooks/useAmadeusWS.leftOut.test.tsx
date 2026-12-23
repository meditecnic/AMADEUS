import { act, render, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { WorkstationNotices, type WorkstationNoticesProps } from '../workstation/WorkstationNotices';
import { useAmadeusWS, type LeftOut, type UseAmadeusWSParams } from './useAmadeusWS';

class FakeWebSocket {
  static OPEN = 1;
  static last: FakeWebSocket;
  readyState = FakeWebSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor() { FakeWebSocket.last = this; }
  send() {}
  close() {}
  emit(payload: object) { this.onmessage?.({ data: JSON.stringify(payload) }); }
}

beforeEach(() => vi.stubGlobal('WebSocket', FakeWebSocket));
afterEach(() => vi.unstubAllGlobals());

const quiet: WorkstationNoticesProps = {
  isSettingsOpen: false, dataRelocation: null, onRelocationChange: vi.fn(), providerGone: false, activeProviderId: 'deepseek',
  reconnectStopped: false, reconnecting: false, linkLost: false, reconnectStopMessage: null, retryCount: '', hasVisibleMessages: true,
  onReconnect: vi.fn(), needsApiKey: false, onOpenConnections: vi.fn(), messageTooLong: false, modelApplyError: null,
  onDismissModelApplyError: vi.fn(), nextTurnNotice: null, leftOut: null, onDismissLeftOut: vi.fn(), restoreFailure: null, onOpenData: vi.fn(),
};

it.each([
  ['history_trimmed', '这段对话太长了，最早的部分她这次看不到。'],
  ['vision_degraded', '这个模型看不到图片，前面的图这次没带上。'],
])('says what did not go along: %s', (reason, text) => {
  const onLeftOut = vi.fn<(what: LeftOut) => void>();
  const params: UseAmadeusWSParams = {
    sessionId: 's', conversationId: 'c', systemPrompt: '', worldline: 'steins_gate', enableTts: false, sovitsUrl: '',
    providerId: 'deepseek', model: 'deepseek-flash', reasoningEffort: 'high', onLeftOut,
  };
  const { result } = renderHook(() => useAmadeusWS(params));
  act(() => FakeWebSocket.last.onopen?.());
  act(() => FakeWebSocket.last.emit({ type: 'status', dsk: 'thinking', state: 'thinking', tts: 'idle', notice: 'any', reason }));
  expect(onLeftOut).toHaveBeenCalledWith(reason);
  expect(result.current.activeNotice ?? null).toBeNull();

  const { getByText } = render(<WorkstationNotices {...quiet} leftOut={onLeftOut.mock.calls[0][0]} />);
  expect(getByText(text)).toBeInTheDocument();
});
