import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ModelPicker } from './ModelPicker';

afterEach(cleanup);

describe('ModelPicker', () => {
  it('follows an async provider switch instead of stranding an open picker on the now-keyless previous provider', () => {
    const onSource = vi.fn();
    const onChange = vi.fn();
    const { rerender } = render(
      <ModelPicker
        value="deepseek-chat"
        options={[{ value: 'deepseek-chat', label: 'DeepSeek Chat' }]}
        sourceId="deepseek"
        sourceName="DeepSeek"
        otherSources={[
          {
            id: 'custom',
            name: 'OpenAI-compatible',
            needsKey: false,
            models: [{ value: 'local-model', label: 'local-model' }],
          },
        ]}
        onChange={onChange}
        onSource={onSource}
      />,
    );

    const trigger = screen.getByRole('button', { name: '模型' });
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('button', { name: 'OpenAI-compatible' }));
    fireEvent.click(screen.getByRole('option', { name: 'local-model' }));
    expect(onSource).toHaveBeenCalledWith('custom', 'local-model');

    fireEvent.click(trigger);
    rerender(
      <ModelPicker
        value="local-model"
        options={[{ value: 'local-model', label: 'local-model' }]}
        sourceId="custom"
        sourceName="OpenAI-compatible"
        otherSources={[
          { id: 'deepseek', name: 'DeepSeek', needsKey: true },
        ]}
        onChange={onChange}
        onSource={onSource}
      />,
    );

    const listbox = screen.getByRole('listbox', { name: '模型' });
    expect(listbox).toBeTruthy();
    expect(screen.getByRole('option', { name: 'local-model' })).toBeTruthy();
  });
});
