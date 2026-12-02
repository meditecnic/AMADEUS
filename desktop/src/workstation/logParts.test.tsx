import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ErrorText } from './logParts';

describe('ErrorText', () => {
  it('sets the SYSTEM ERROR prefix as a plate without changing the line text', () => {
    const { container } = render(<p><ErrorText content="SYSTEM ERROR: 实验通道暂时不可用，请稍后重试。" /></p>);
    expect(container.textContent).toBe('SYSTEM ERROR: 实验通道暂时不可用，请稍后重试。');
    expect(container.querySelector('.ws2-err-tag')?.textContent).toBe('SYSTEM ERROR');
  });

  it('leaves other failure lines as they are', () => {
    const { container } = render(<p><ErrorText content="这一问中断了。" /></p>);
    expect(container.textContent).toBe('这一问中断了。');
    expect(container.querySelector('.ws2-err-tag')).toBeNull();
  });
});
