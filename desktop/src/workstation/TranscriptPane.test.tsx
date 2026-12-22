import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Message } from '../hooks/useAmadeusWS';
import { TranscriptPane, type TranscriptPaneProps } from './TranscriptPane';

const pane = (messages: Message[], over: Partial<TranscriptPaneProps> = {}) => (
  <TranscriptPane
    worldline="steins_gate" sessionId="s" activeConversationId="c" presentationScope="s:steins_gate:c"
    presentationMessages={messages} visibleMessages={messages} messages={messages} stage2Turns={{}}
    pinnedSheetId={undefined} canPinSheet={false} onPinSheet={() => {}} status="READY" sessionState="ready"
    isThinking={false} isSynthesizing={false} activeTool={null} activeQuery={null} activeNotice={null}
    reducedMotion paused={false} relocating={false} userHudLabel="冈部" lastAssistantId={messages[messages.length - 1]?.id}
    replayStatus={null} isPlaying={false} speakingId={null} onReplay={() => {}} onStopReplay={() => {}}
    onStopVoice={() => {}} onTruncateRequest={() => {}} onOpenMemory={() => {}} pushMessageNotice={() => {}}
    queuedTurns={[]} queuedTexts={undefined} onWithdrawTurn={() => {}} showRunningNotice={false} dateLabel="" dayLabel=""
    showSetupStatus={false} sessionUsable sessionConnecting={false} reconnecting={false} linkLost={false}
    reconnectStopped={false} reconnectStopMessage={null} retryCount="" retryMax={0} needsApiKey={false}
    activeProviderLabel="" onOpenConnections={() => {}} onReconnect={() => {}}
    {...over}
  />
);

const tail = (content: string, streaming = true): Message => ({ id: 'a2', turnId: 't2', role: 'assistant', content, streaming });

afterEach(cleanup);

describe('a conversation while she is replying', () => {
  it('draws only the reply that is growing, not the lines above it', () => {
    let reads = 0;
    const settled = (message: Message): Message => Object.defineProperty({ ...message }, 'content', {
      enumerable: true, get: () => { reads += 1; return message.content; },
    });
    const above = [
      settled({ id: 'u1', dbId: 1, turnId: 't1', role: 'user', content: '早' }),
      settled({ id: 'a1', dbId: 2, turnId: 't1', role: 'assistant', content: 'おはよう。' }),
      settled({ id: 'u2', dbId: 3, turnId: 't2', role: 'user', content: '讲讲看' }),
    ];
    const { rerender } = render(pane([...above, tail('そ')]));
    rerender(pane([...above, tail('そう')]));
    reads = 0;
    rerender(pane([...above, tail('そうね')]));
    rerender(pane([...above, tail('そうね。')]));
    expect(screen.getByText('そうね。')).toBeInTheDocument();
    expect(reads).toBe(0);
  });

  it('a menu opened afterwards acts on the conversation as it is now, with the handler of now', () => {
    const first: Message[] = [
      { id: 'u1', dbId: 1, turnId: 't1', role: 'user', content: '早' },
      { id: 'a1', dbId: 2, turnId: 't1', role: 'assistant', content: 'おはよう。' },
    ];
    const { rerender } = render(pane(first, { onTruncateRequest: () => { throw new Error('stale handler'); } }));
    const onTruncateRequest = vi.fn();
    rerender(pane([
      ...first,
      { id: 'u2', dbId: 3, turnId: 't2', role: 'user', content: '讲讲看' },
      { ...tail('そうね。', false), dbId: 4 },
    ], { onTruncateRequest }));
    fireEvent.keyDown(screen.getByTestId('message-menu-trigger-a1'), { key: 'Enter' });
    fireEvent.click(screen.getByRole('menuitem', { name: '回到这里…' }));
    expect(onTruncateRequest).toHaveBeenCalledWith(expect.objectContaining({ fromMessageId: 3, expectedLastMessageId: 4, deletedTurns: 1 }));
  });
});
