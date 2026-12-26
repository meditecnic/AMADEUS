import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ModelPicker } from './ModelPicker';

afterEach(cleanup);

describe('ModelPicker', () => {
  it('gives the caret back to the line it was opened from with the pointer, and the focus to its key when opened from the keys', () => {
    const onChange = vi.fn();
    render(
      <>
        <textarea aria-label="输入消息" defaultValue="写到一半" />
        <ModelPicker value="a" sourceName="甲" onChange={onChange}
          options={[{ value: 'a', label: '甲一' }, { value: 'b', label: '甲二' }]} />
      </>,
    );
    const field = screen.getByRole('textbox', { name: '输入消息' });
    const key = screen.getByRole('button', { name: '模型' });

    // Writing, the pointer opens the deck and picks: the next word lands in the line again.
    field.focus();
    fireEvent.pointerDown(key);
    fireEvent.click(key, { detail: 1 });
    fireEvent.click(screen.getByRole('option', { name: '甲二' }));
    expect(onChange).toHaveBeenCalledWith('b');
    expect(field).toHaveFocus();

    // Writing, the pointer opens it and Esc shuts it: the same.
    fireEvent.pointerDown(key);
    fireEvent.click(key, { detail: 1 });
    fireEvent.keyDown(screen.getByRole('textbox', { name: '搜索模型' }), { key: 'Escape' });
    expect(field).toHaveFocus();

    // From the keys, Esc goes back to the key.
    key.focus();
    fireEvent.click(key, { detail: 0 });
    fireEvent.keyDown(screen.getByRole('textbox', { name: '搜索模型' }), { key: 'Escape' });
    expect(key).toHaveFocus();
  });

  it('hides non-chat models when browsing, keeps the active model visible, and reveals hidden models when searching', () => {
    const onChange = vi.fn();
    const onSource = vi.fn();
    render(<ModelPicker value="gpt-image-1" sourceName="甲" onChange={onChange} onSource={onSource}
      options={[
        { value: 'chat', label: '聊天' },
        { value: 'gpt-image-1', label: '生图' },
        { value: 'text-embedding-3-small', label: '向量' },
      ]}
      otherSources={[{ id: 'b', name: '乙', models: [{ value: 'whisper-1', label: '语音识别' }] }]}
    />);
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('option', { name: '聊天' })).toBeVisible();
    expect(screen.getByRole('option', { name: '生图' })).toBeVisible();
    expect(screen.getByRole('option', { name: '生图' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('option', { name: '向量' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '乙' }));
    expect(screen.queryByRole('option', { name: '语音识别' })).toBeNull();

    const search = screen.getByRole('textbox', { name: '搜索模型' });
    fireEvent.change(search, { target: { value: 'embedding' } });
    expect(screen.getByRole('option', { name: '向量' })).toBeVisible();
    fireEvent.change(search, { target: { value: 'whisper' } });
    expect(screen.getByRole('option', { name: '语音识别' })).toBeVisible();
    fireEvent.click(screen.getByRole('option', { name: '语音识别' }));
    expect(onSource).toHaveBeenCalledWith('b', 'whisper-1');
  });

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

  it('closes from its own key, Esc, a click outside or focus moving on, and every way it opened (U 12-21)', () => {
    render(
      <div>
        <ModelPicker value="a" options={[{ value: 'a', label: 'Model A' }, { value: 'b', label: 'Model B' }]} sourceName="DeepSeek" onChange={vi.fn()} />
        <button type="button">elsewhere</button>
      </div>,
    );
    const trigger = screen.getByRole('button', { name: '模型' });
    const open = () => {
      fireEvent.click(trigger);
      expect(trigger).toHaveAttribute('aria-expanded', 'true');
    };

    open();
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    open();
    fireEvent.keyDown(screen.getByRole('textbox', { name: '搜索模型' }), { key: 'Escape' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();

    open();
    fireEvent.mouseDown(document.body);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    open();
    const elsewhere = screen.getByRole('button', { name: 'elsewhere' });
    fireEvent.blur(screen.getByRole('textbox', { name: '搜索模型' }), { relatedTarget: elsewhere });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('carries no thinking level of its own: the deck lists models and nothing else', () => {
    render(<ModelPicker value="a" options={[{ value: 'a', label: 'Model A' }]} sourceName="DeepSeek" onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '模型' }));
    expect(screen.getByRole('listbox', { name: '模型' })).toBeInTheDocument();
    expect(screen.queryByRole('listbox', { name: '思考' })).toBeNull();
  });
});
