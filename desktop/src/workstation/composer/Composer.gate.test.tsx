import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Composer, type ComposerPreview } from './Composer';
import type { Tray, TrayItem } from './tray';

afterEach(() => {
  cleanup();
});

function makeTray(items: TrayItem[]): Tray {
  return {
    items,
    said: '',
    errorNote: null,
    again: null,
    reading: false,
    addFiles: vi.fn(),
    addPaste: vi.fn(),
    remove: vi.fn(),
    unpaste: () => '',
    clear: vi.fn(),
    clearError: vi.fn(),
    release: () => [],
    forSend: () => [],
  };
}

describe('Composer capability gate', () => {
  it('says a scanned document needs a model that sees images and offers one, while a readable one passes', () => {
    const onSwitchModel = vi.fn();
    const pdf = { kind: 'file', mime: 'application/pdf', size: 2048, ext: 'PDF', phase: 'ready', pages: 3 } as const;
    const composer = (items: TrayItem[]) => (
      <Composer
        worldline="steins_gate"
        onSubmit={(e) => e.preventDefault()}
        field={<textarea aria-label="输入消息" />}
        sendKey={<button type="submit">发送</button>}
        model={() => <span />}
        preview={{
          tray: makeTray(items),
          seesImages: false,
          modelName: 'DeepSeek V4 Pro',
          visionModel: { id: 'deepseek-flash', name: 'DeepSeek Flash' },
          onSwitchModel,
          onRestorePaste: vi.fn(),
        }}
      />
    );

    const { rerender } = render(composer([{ ...pdf, id: 'readable', name: '报告.pdf', chars: 5200 }]));
    expect(screen.queryByText(/这条发不出去/)).toBeNull();

    rerender(composer([{ ...pdf, id: 'scan', name: '旧合同.pdf', chars: 0 }]));
    expect(screen.getByRole('status').textContent).toContain('扫描件要靠看图来读');
    fireEvent.click(screen.getByRole('button', { name: '换成 DeepSeek Flash' }));
    expect(onSwitchModel).toHaveBeenCalledWith('deepseek-flash');
  });

  it('explains why images are blocked when the model reads text only and offers connection settings', () => {
    const onOpenConnections = vi.fn();
    const tray = makeTray([{
      id: 'att-img',
      kind: 'image',
      name: 'board.png',
      mime: 'image/png',
      size: 1024,
      phase: 'ready',
    }]);
    const preview: ComposerPreview = {
      tray,
      seesImages: false,
      modelName: 'DeepSeek V4 Pro',
      visionModel: null,
      visionHint: {
        name: 'vision',
        label: '看图',
        usable: false,
        tone: 'off',
        text: '这个模型只读文字',
        sendsTo: [],
      },
      onOpenConnections,
      onSwitchModel: vi.fn(),
      onRestorePaste: vi.fn(),
    };

    render(
      <Composer
        worldline="steins_gate"
        onSubmit={(e) => e.preventDefault()}
        field={<textarea aria-label="输入消息" />}
        sendKey={<button type="submit" disabled>发送</button>}
        model={() => <span />}
        preview={preview}
      />,
    );

    expect(screen.getByRole('status').textContent).toContain('这个模型只读文字');
    fireEvent.click(screen.getByRole('button', { name: '打开连接设置' }));
    expect(onOpenConnections).toHaveBeenCalledTimes(1);
  });
});
