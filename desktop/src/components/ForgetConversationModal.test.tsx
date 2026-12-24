import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ForgetConversationModal } from './ForgetConversationModal';

afterEach(cleanup);

describe('ForgetConversationModal', () => {
  it('keeps long-term memory by default and requires an explicit opt-in', () => {
    const onConfirm = vi.fn();
    const { rerender } = render(
      <ForgetConversationModal
        title="时间机器实验"
        busy={false}
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByText(/旧备份可在「05 数据」清掉/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '清空会话内容' }));
    expect(onConfirm).toHaveBeenLastCalledWith(false);

    rerender(
      <ForgetConversationModal
        title="时间机器实验"
        busy={false}
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />
    );
    expect(screen.getByText('手记也一起删。你确认、改过或置顶的记忆会保留。')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: /^同时忘掉只在这段对话里提过的事/ }));
    fireEvent.click(screen.getByRole('button', { name: '清空会话内容' }));
    expect(onConfirm).toHaveBeenLastCalledWith(true);
  });
});
