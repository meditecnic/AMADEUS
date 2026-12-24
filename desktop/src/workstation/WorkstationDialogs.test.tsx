import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConversationSummary } from '../components/HistorySidebar';
import { DeleteConversationDialog, ShiftDialog, UnplugDialog } from './WorkstationDialogs';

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

describe('WorkstationDialogs', () => {
  it('asks before unplugging, and warns only while she is still replying', () => {
    const onConfirm = vi.fn();
    const { rerender } = render(<UnplugDialog open replying={false} onConfirm={onConfirm} onCancel={vi.fn()} />);
    expect(screen.getByRole('alertdialog', { name: '断开连接？' })).toBeInTheDocument();
    expect(screen.queryByText('她还在回复，断开会停下这一轮。')).toBeNull();
    rerender(<UnplugDialog open replying onConfirm={onConfirm} onCancel={vi.fn()} />);
    expect(screen.getByText('她还在回复，断开会停下这一轮。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '断开' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('shows nothing while no shift is asked, and hands the asked worldline to the confirm', () => {
    const onConfirm = vi.fn();
    const { rerender } = render(<ShiftDialog to={null} onConfirm={onConfirm} onCancel={vi.fn()} />);
    expect(screen.queryByRole('alertdialog')).toBeNull();
    rerender(<ShiftDialog to="beta" onConfirm={onConfirm} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '跃迁' }));
    expect(onConfirm).toHaveBeenCalledWith('beta');
  });

  it('names the conversation it deletes and passes the forget choice through', () => {
    const target = { id: 'c1', title: '实验记录' } as ConversationSummary;
    const onForgetLongTerm = vi.fn();
    const onConfirm = vi.fn();
    render(
      <DeleteConversationDialog
        target={target}
        numberOf={() => 'No.07'}
        hasKeptVoices={() => false}
        returnFocus={() => []}
        busy={false}
        error={null}
        forgetLongTerm={false}
        onForgetLongTerm={onForgetLongTerm}
        onConfirm={onConfirm}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByText(/「实验记录」的聊天记录/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: /同时忘掉只在这段对话里提过的事/ }));
    expect(onForgetLongTerm).toHaveBeenCalledWith(true);
    fireEvent.click(screen.getByRole('button', { name: '删除会话' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('holds the forget choice while the delete is running', () => {
    render(
      <DeleteConversationDialog
        target={{ id: 'c1', title: '实验记录' } as ConversationSummary}
        numberOf={() => undefined}
        hasKeptVoices={() => false}
        returnFocus={() => []}
        busy
        error="删除失败"
        forgetLongTerm
        onForgetLongTerm={vi.fn()}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByRole('checkbox', { name: /同时忘掉/ })).toBeDisabled();
    expect(screen.getByText('删除失败')).toBeInTheDocument();
  });
});
