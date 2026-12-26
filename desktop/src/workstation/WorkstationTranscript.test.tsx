import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Message } from '../hooks/useAmadeusWS';
import { EmptyNote, KurisuLine, QueuedTurnNotice, UserLine } from './WorkstationTranscript';

afterEach(() => {
  cleanup();
});

const reply: Message = {
  id: 'a1',
  dbId: 2,
  role: 'assistant',
  content: 'そうね。',
  segments: [{ id: 0, ja: 'そうね。', zh: '是啊。' }],
};

function kurisu(overrides: Partial<ComponentProps<typeof KurisuLine>> = {}): ComponentProps<typeof KurisuLine> {
  return {
    message: reply,
    replay: null,
    disabled: false,
    worldline: 'steins_gate',
    arriving: false,
    sentences: { ja: new Set(), zh: new Set() },
    speakingId: null,
    sheets: [],
    pinnedSheetId: undefined,
    canPin: false,
    freshSheets: new Set(),
    act: null,
    activityBusy: false,
    voicing: false,
    canStopVoice: false,
    onPin: vi.fn(),
    onReplay: vi.fn(),
    onStopReplay: vi.fn(),
    onStopVoice: vi.fn(),
    onCopy: vi.fn(),
    onTruncateRequest: vi.fn(),
    onOpenMemory: vi.fn(),
    keep: 'open',
    voiceOn: false,
    onKeep: vi.fn(),
    ...overrides,
  };
}

describe('WorkstationTranscript', () => {
  it.each([
    ['steins_gate', '要聊点什么？'], ['beta', '链路已接通'],
  ] as const)('%s: invites a first line once connected, and offers the key or another connection while one is missing', (worldline, invitation) => {
    const base = {
      worldline, kind: 'ready',
      setupPending: false, connecting: false, canReconnect: false, onReconnect: vi.fn(),
    };
    const { rerender } = render(
      <EmptyNote {...base} usable needsApiKey={false} message="" onOpenConnections={vi.fn()} />,
    );
    expect(screen.getByRole('heading', { name: invitation })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '填写密钥' })).toBeNull();

    const onOpenConnections = vi.fn();
    rerender(<EmptyNote {...base} usable needsApiKey message="> 还没有密钥" onOpenConnections={onOpenConnections} />);
    expect(screen.getByText('还没有密钥')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '填写密钥' }));
    fireEvent.click(screen.getByRole('button', { name: '换一个接入' }));
    expect(onOpenConnections.mock.calls).toEqual([['key'], ['list']]);
  });

  it('tags a user line as Japanese only when it carries kana', () => {
    const line = (content: string) => (
      <UserLine
        message={{ id: content, role: 'user', content }}
        replay={null}
        disabled={false}
        speaker="冈部"
        extras={undefined}
        onCopy={vi.fn()}
        onTruncateRequest={vi.fn()}
        onOpenMemory={vi.fn()}
      />
    );
    const { rerender } = render(line('ありがとう'));
    expect(screen.getByText('ありがとう')).toHaveAttribute('lang', 'ja');
    rerender(line('谢谢你'));
    expect(screen.getByText('谢谢你')).not.toHaveAttribute('lang');
    expect(screen.getByTestId('speaker-user')).toHaveTextContent('冈部');
  });

  it('says a replay is running and stops it, or this line, from her reply', () => {
    const props = kurisu({ replay: { messageId: 'a1', phase: 'playing', source: 'synthesized' }, canStopVoice: true });
    const { rerender } = render(<KurisuLine {...props} />);
    expect(screen.getByTestId('replay-status-bar')).toHaveTextContent('正在重播（补合成）');
    fireEvent.click(screen.getByRole('button', { name: '停止' }));
    expect(props.onStopReplay).toHaveBeenCalledTimes(1);
    rerender(<KurisuLine {...props} replay={null} />);
    fireEvent.click(screen.getByRole('button', { name: '停止本句' }));
    expect(props.onStopVoice).toHaveBeenCalledTimes(1);
  });

  it('says what she is doing while the reply streams', () => {
    render(<KurisuLine {...kurisu({ message: { ...reply, streaming: true }, act: 'searching', activityBusy: true, voicing: false })} />);
    expect(screen.getByTestId('activity-operation-label')).toBeInTheDocument();
    expect(screen.queryByText('正在合成语音…')).toBeNull();
  });

  it('renders a verified board inside the conversation and exposes its controls', async () => {
    render(<KurisuLine {...kurisu({
      sheets: [{
        id: 'board-1', no: 1, title: '条件', kind: 'board',
        plan: {
          kind: 'time', start: 1293, deadline: 1310, event: '末班车',
          steps: [{ id: 'queue', name: '排队', minutes: 10 }],
        },
      }],
    })} />);
    expect(await screen.findByRole('slider', { name: '排队' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('21:43 到，还剩 7 分钟');
  });

  it('lets a queued line be withdrawn and describes the button with its text', () => {
    const onWithdraw = vi.fn();
    render(<QueuedTurnNotice taskId="t9" text="还在吗" onWithdraw={onWithdraw} />);
    const button = screen.getByRole('button', { name: '撤回排队' });
    expect(button).toHaveAccessibleDescription('还在吗');
    fireEvent.click(button);
    expect(onWithdraw).toHaveBeenCalledTimes(1);
  });
});
