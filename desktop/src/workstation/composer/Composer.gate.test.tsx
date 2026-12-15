import { useState } from 'react';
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
  it('blocks OCR document send and explains why when OCR is unverified or disabled', () => {
    const onOpenConnections = vi.fn();
    const tray = makeTray([{
      id: 'att-pdf',
      kind: 'file',
      name: 'spec.pdf',
      mime: 'application/pdf',
      size: 2048,
      ext: 'PDF',
      phase: 'ready',
    }]);
    const preview: ComposerPreview = {
      tray,
      abilities: { vision: false, web: 'unsupported' },
      modelName: 'DeepSeek V4 Pro',
      visionModel: null,
      ocr: {
        usable: false,
        via: false,
        reasonText: '未验证 · 发往 DeepSeek',
        sendsTo: ['DeepSeek'],
        providerName: 'DeepSeek',
        confirmed: false,
        onConfirmChange: vi.fn(),
      },
      onOpenConnections,
      onSwitchModel: vi.fn(),
      onRestorePaste: vi.fn(),
      voiceEnabled: false,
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

    const status = screen.getByRole('status');
    expect(status.textContent).toContain('当前无法读取文档');
    expect(status.textContent).toContain('未验证 · 发往 DeepSeek');
    fireEvent.click(screen.getByRole('button', { name: '打开连接设置' }));
    expect(onOpenConnections).toHaveBeenCalledTimes(1);
  });

  it('discloses both destinations and requires explicit confirmation for cross-vendor OCR', () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault());
    const tray = makeTray([{
      id: 'att-pptx',
      kind: 'file',
      name: 'slides.pptx',
      mime: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      size: 4096,
      ext: 'PPTX',
      phase: 'ready',
    }]);

    function Harness() {
      const [confirmed, setConfirmed] = useState(false);
      const preview: ComposerPreview = {
        tray,
        abilities: { vision: true, web: 'unsupported' },
        modelName: 'Muse Glimmer 30B',
        visionModel: null,
        ocr: {
          usable: true,
          via: true,
          reasonText: '未验证 · 已自行打开 · 经 DeepSeek 处理',
          sendsTo: ['DeepSeek'],
          providerName: 'OpenRouter 兼容端点',
          confirmed,
          onConfirmChange: setConfirmed,
        },
        onSwitchModel: vi.fn(),
        onRestorePaste: vi.fn(),
        voiceEnabled: false,
      };
      return (
        <Composer
          worldline="steins_gate"
          onSubmit={onSubmit}
          field={<textarea aria-label="输入消息" />}
          sendKey={<button type="submit" disabled={!confirmed}>发送</button>}
          model={() => <span />}
          preview={preview}
        />
      );
    }

    render(<Harness />);

    const note = screen.getByRole('status');
    expect(note.textContent).toContain('DeepSeek');
    expect(note.textContent).toContain('OpenRouter 兼容端点');
    const sendButton = screen.getByRole('button', { name: '发送' }) as HTMLButtonElement;
    expect(sendButton.disabled).toBe(true);

    const checkbox = screen.getByRole('checkbox', { name: '已知晓并同意发送' });
    fireEvent.click(checkbox);
    expect(sendButton.disabled).toBe(false);
  });

  it('explains why images are blocked when vision is unverified and offers connection settings', () => {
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
      abilities: { vision: false, web: 'unsupported' },
      modelName: 'DeepSeek Flash',
      visionModel: null,
      visionHint: {
        name: 'vision',
        label: '看图',
        usable: false,
        tone: 'unverified',
        text: '未验证 · 发往 DeepSeek',
        optIn: { required: false, enabled: false },
        sendsTo: ['DeepSeek'],
      },
      onOpenConnections,
      onSwitchModel: vi.fn(),
      onRestorePaste: vi.fn(),
      voiceEnabled: false,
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

    expect(screen.getByRole('status').textContent).toContain('未验证 · 发往 DeepSeek');
    fireEvent.click(screen.getByRole('button', { name: '打开连接设置' }));
    expect(onOpenConnections).toHaveBeenCalledTimes(1);
  });
});
