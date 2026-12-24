import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Message } from '../hooks/useAmadeusWS';
import { TranscriptPane, type TranscriptPaneProps } from './TranscriptPane';

const pane = (messages: Message[], over: Partial<TranscriptPaneProps> = {}) => (
  <TranscriptPane
    worldline="steins_gate" sessionId="s" activeConversationId="c" presentationScope="s:steins_gate:c"
    presentationMessages={messages} visibleMessages={messages} messages={messages}
    pinnedSheetId={undefined} canPinSheet={false} onPinSheet={() => {}} status="READY" sessionState="ready"
    isThinking={false} isSynthesizing={false} activeTool={null} activeQuery={null} activeNotice={null}
    reducedMotion paused={false} relocating={false} userHudLabel="冈部" lastAssistantId={messages[messages.length - 1]?.id}
    replayStatus={null} isPlaying={false} speakingId={null} keepOf={() => 'open'} voiceOn={false} onKeep={() => {}} onReplay={() => {}} onStopReplay={() => {}}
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

  it('numbers assistant headers explicitly with 1-based zero-padded data-line-number, skipping user and error lines', () => {
    const rows: Message[] = [
      { id: 'u1', dbId: 1, turnId: 't1', role: 'user', content: '一' },
      { id: 'a1', dbId: 2, turnId: 't1', role: 'assistant', content: '一。' },
      { id: 'err1', role: 'assistant', content: 'SYSTEM ERROR: fail', systemError: true },
      { id: 'u2', dbId: 3, turnId: 't2', role: 'user', content: '二' },
      { id: 'a2', dbId: 4, turnId: 't2', role: 'assistant', content: '二。' },
    ];
    const { container } = render(pane(rows));
    const numbers = [...container.querySelectorAll('.ws2-line-kurisu > header')].map(
      (header) => header.getAttribute('data-line-number'),
    );
    expect(numbers).toEqual(['01', '02']);
  });
});

describe('a reply that is not whole', () => {
  const question: Message = { id: 'u1', dbId: 1, turnId: 't1', role: 'user', content: '讲讲看' };
  const cut: Message = { id: 'a1', dbId: 2, turnId: 't1', role: 'assistant', content: 'まず、', ending: { reason: 'cut' } };
  const none: Message = { id: 'a1', dbId: 2, turnId: 't1', role: 'assistant', content: '', ending: { reason: 'balance' } };
  const button = (name: string) => screen.queryByRole('button', { name });

  it('says so at its end and offers to go on, until something else is said or while nothing can be sent', () => {
    const onContinue = vi.fn();
    const { rerender } = render(pane([question, cut], { onContinue }));
    expect(screen.getByRole('note')).toHaveTextContent('没说完：服务商那边中途断了。');
    fireEvent.click(button('接着说')!);
    expect(onContinue).toHaveBeenCalledTimes(1);

    rerender(pane([question, cut]));
    expect(button('接着说')).toBeNull();
    rerender(pane([question, cut, { id: 'u2', turnId: 't2', role: 'user', content: '接着说' }], { onContinue }));
    expect(screen.getByRole('note')).toHaveTextContent('没说完');
    expect(button('接着说')).toBeNull();
  });

  it('is only marked when you stopped it yourself', () => {
    render(pane([question, { ...cut, ending: { reason: 'stopped' } }], { onContinue: vi.fn(), onRegenerate: vi.fn() }));
    expect(screen.getByRole('note')).toHaveTextContent('没说完：你按了停止。');
    expect(button('接着说')).toBeNull();
  });

  it('that never came is a line of the app, not of hers, with the ways out', () => {
    const onRegenerate = vi.fn();
    const onOpenConnections = vi.fn();
    render(pane([question, none], { onContinue: vi.fn(), onRegenerate, onOpenConnections }));
    expect(screen.getByRole('note')).toHaveTextContent('没有回复：服务商账户余额不足');
    expect(screen.queryByText('KURISU')).toBeNull();
    expect(button('接着说')).toBeNull();
    fireEvent.click(button('再试一次')!);
    expect(onRegenerate).toHaveBeenCalledWith(none);
    fireEvent.click(button('打开连接')!);
    expect(onOpenConnections).toHaveBeenCalledWith('list');
  });
});
