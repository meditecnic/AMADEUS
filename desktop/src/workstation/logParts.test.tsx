import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ErrorText } from './logParts';

afterEach(() => vi.useRealTimers());

describe('ErrorText', () => {
  it('says 出错 in the plate and the backend\'s own sentence after it, with no SYSTEM ERROR on the screen', () => {
    const { container } = render(<p><ErrorText content="SYSTEM ERROR: 实验通道暂时不可用，请稍后重试。" /></p>);
    expect(container.textContent).toBe('出错：实验通道暂时不可用，请稍后重试。');
    expect(container.querySelector('.ws2-err-tag')?.textContent).toBe('出错');
  });

  it('says a technical failure in words and keeps the original in the hover tip', async () => {
    vi.useFakeTimers();
    const { container } = render(<p><ErrorText content="SYSTEM ERROR: Server error: deepseek request failed with status 502" /></p>);
    expect(container.textContent).toBe('出错：服务商那边暂时出错了，这一轮没有回复。请再发一次；一直这样的话，换一个模型试试。');
    expect(container.textContent).not.toMatch(/SYSTEM ERROR|502|Server error/);
    fireEvent.pointerMove(container.querySelector('.ws2-err-text')!, { pointerType: 'mouse' });
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(screen.getByRole('tooltip')).toHaveTextContent('Server error: deepseek request failed with status 502');
  });

  it('leaves other failure lines as they are', () => {
    const { container } = render(<p><ErrorText content="这一问中断了。" /></p>);
    expect(container.textContent).toBe('这一问中断了。');
    expect(container.querySelector('.ws2-err-tag')).toBeNull();
  });
});
