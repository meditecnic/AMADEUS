import { useEffect, useRef, useState, type ClipboardEvent, type ComponentProps, type FormEvent, type ReactNode } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Tip, useOverlayRoot } from '../Tip';
import { keepImeEscape } from '../menus';
import { useWritingReturn } from '../focusHandoff';
import type { CapabilityHint } from '../capabilities';
import { SUPPORTED_FILE_ACCEPT } from './attachmentApi';
import { PASTE_CHIP_CHARS, formatChars, formatCut, formatSize, needsEyes, toSentAttachment, type Tray, type TrayItem } from './tray';
import { useAttachmentPicture, type ThumbnailScope } from './useAttachmentPicture';
import { OrbitFrame } from './OrbitFrame';
import { useTranscriber } from './voice';
import { VoiceKey, VoiceStage, useHandedLineInView, useStageGrowth, useVoiceCapture, type VoiceScope } from './VoiceCapture';
import './composer.css';
import { VoiceSetup } from './VoiceSetup';
import './orbit.css';

/*
 * The composer as one instrument: a
 * low console under the log, its text in the middle, a tray over it for what goes with the line, and one bar along its
 * foot: ＋ at the left; at the right the model's name and its thinking level (ModelPicker.tsx, ThinkingSlider.tsx), the
 * voice key, and the send key, which stays the sheet's own. There is no web switch: with a search service set
 * up she decides for herself.
 *
 * DOM order is field → send key → bar, so Tab goes from writing to sending in one step; the bar is a single tab stop
 * and its controls are walked with ← →. SG draws it as a cut-corner drafting frame on the slate; β as one line on
 * the wall that winds round the send key (OrbitFrame.tsx).
 */

export interface ComposerPreview {
  tray: Tray;
  /** The model in use takes images. */
  seesImages: boolean;
  modelName: string;
  /** The first model on this connection that can see images, for the one-step switch. */
  visionModel: { id: string; name: string } | null;
  visionHint?: CapabilityHint;
  onOpenConnections?: () => void;
  onSwitchModel: (modelId: string) => void;
  /** Puts a paste back into the field. */
  onRestorePaste: (text: string) => void;
  /** Ignore drags and drops (a page is open over the conversation). */
  dropOff?: boolean;
  /** Where the pictures of a line being edited are kept. */
  thumbnailScope?: ThumbnailScope;
}

/** The sent line on the composer to be changed and sent again. */
export interface EditedLine {
  quote: string;
  onCancel: () => void;
}

const HIDE_PROVIDER_MARK_BELOW_PX = 300;

export function Composer({ worldline, onSubmit, field, sendKey, model, preview, voiceScope, editing = null, onEdge, speaker, onHearing }: {
  worldline: 'steins_gate' | 'beta';
  voiceScope?: VoiceScope | null;
  editing?: EditedLine | null;
  /** Stands on the frame's upper edge. */
  onEdge?: ReactNode;
  speaker?: ReactNode;
  onHearing?: (on: boolean) => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  field: ReactNode;
  sendKey: ReactNode;
  model: (compact: boolean) => ReactNode;
  preview: ComposerPreview | null;
}) {
  const formRef = useRef<HTMLFormElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const [compact, setCompact] = useState(false);
  const dropping = useFileDrop(Boolean(preview && !preview.dropOff), preview?.tray.addFiles);
  const transcriber = useTranscriber();
  const voice = useVoiceCapture(transcriber, voiceScope ?? null);
  useStageGrowth(formRef, voice.phase);
  const hearing = voice.phase === 'listening';
  useEffect(() => { onHearing?.(hearing); }, [hearing, onHearing]);
  useHandedLineInView(formRef, voice.handed);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(([entry]) => setCompact(entry.contentRect.width < HIDE_PROVIDER_MARK_BELOW_PX));
    observer.observe(bar);
    return () => observer.disconnect();
  }, []);

  useRovingBar(barRef);

  const onPaste = (event: ClipboardEvent<HTMLFormElement>) => {
    if (!preview || !(event.target instanceof HTMLTextAreaElement)) return;
    const files = [...event.clipboardData.files];
    if (files.length) {
      event.preventDefault();
      preview.tray.addFiles(files);
      return;
    }
    const text = event.clipboardData.getData('text/plain');
    if ([...text].length > PASTE_CHIP_CHARS) {
      event.preventDefault();
      preview.tray.addPaste(text);
    }
  };

  const tray = preview?.tray;
  const unseen = preview?.seesImages ? [] : tray?.items.filter(needsEyes) ?? [];
  const onlyScans = unseen.every((item) => item.kind === 'file');

  return (
    <form
      ref={formRef}
      className={`ws2-composer ws2-c2${compact ? ' is-compact' : ''}${dropping ? ' is-dropping' : ''}${voice.phase !== 'idle' ? ' is-listening' : ''}${voice.handed ? ' is-handed' : ''}${editing ? ' is-editing' : ''}`}
      data-wl={worldline}
      onSubmit={onSubmit}
      onPaste={onPaste}
    >
      <span className="ws2-console" aria-hidden="true">{worldline === 'beta' ? <OrbitFrame /> : <><i className="c tr" /><i className="c bl" /><i className="c br" /></>}{onEdge}</span>
      {speaker}
      {editing && (
        <div className="ws2-edit-out">
          <span className="ws2-vh" role="status">正在改<q>{editing.quote}</q></span>
          <Tip label="取消修改（Esc）" side="top"><CloseKey label="取消修改" onClick={editing.onCancel} /></Tip>
        </div>
      )}
      {tray && (tray.items.length > 0 || tray.errorNote) && (
        <div className="ws2-tray">
          {tray.items.length > 0 && (
            <ul className="ws2-tray-list" aria-label="附件">
              {tray.items.map((item) => (
                <TrayChip
                  key={item.id}
                  item={item}
                  blind={unseen.includes(item)}
                  again={tray.again === item.id}
                  thumbnailScope={preview!.thumbnailScope}
                  onRemove={() => tray.remove(item.id)}
                  onRestore={() => preview!.onRestorePaste(tray.unpaste(item.id))}
                />
              ))}
            </ul>
          )}
          {unseen.length > 0 && (
            <p className="ws2-tray-note" role="status">
              <span>
                {onlyScans ? '扫描件要靠看图来读。' : ''}
                {!preview!.visionModel && preview!.visionHint?.text
                  ? `「${preview!.modelName}」目前不能看图（${preview!.visionHint.text}），这条发不出去。`
                  : `「${preview!.modelName}」看不到图片，这条发不出去。`}
              </span>
              {preview!.visionModel ? (
                <button type="button" onClick={() => preview!.onSwitchModel(preview!.visionModel!.id)}>
                  换成 {preview!.visionModel.name}
                </button>
              ) : preview!.onOpenConnections ? (
                <button type="button" onClick={preview!.onOpenConnections}>打开连接设置</button>
              ) : null}
              <button type="button" onClick={() => unseen.forEach((item) => tray!.remove(item.id))}>{onlyScans ? '去掉扫描件' : '去掉图片'}</button>
            </p>
          )}
          {tray.items.map((item) => item.cut && !item.cutSeen && (
            <p key={item.id} className="ws2-tray-note" role="status">
              <span>{item.name} 太长：{formatCut(item.cut)}。</span>
              <CloseKey label="关闭提示" onClick={() => tray.dismissCut(item.id)} />
            </p>
          ))}
          {tray.errorNote && (
            <p className="ws2-tray-note" role="alert">
              <span>{tray.errorNote}</span>
              <CloseKey label="关闭提示" onClick={tray.clearError} />
            </p>
          )}
        </div>
      )}
      <div className="ws2-field-box">
        {field}
        <VoiceStage voice={voice} />
      </div>
      <VoiceSetup voice={voice} />
      <div className="ws2-send-box">{sendKey}</div>
      <div ref={barRef} className="ws2-bar" role="toolbar" aria-label="输入工具" aria-orientation="horizontal">
        {preview && <AttachMenu preview={preview} />}
        <span className="ws2-bar-leader" aria-hidden="true" />
        <div className="ws2-bar-model">{model(compact)}</div>
        <VoiceKey voice={voice} />
      </div>
      {tray && <span className="ws2-vh" aria-live="polite">{tray.said}</span>}
      {voice.available && <span className="ws2-vh" role="status">{voice.phase === 'listening' ? '正在听' : ''}</span>}
      {dropping && (
        <div className="ws2-drop" aria-hidden="true"><span>松手附到这条消息</span></div>
      )}
    </form>
  );
}

function CloseKey({ label, ...button }: { label: string } & ComponentProps<'button'>) {
  return (
    <button type="button" {...button} className="ws2-chip-x" aria-label={label}>
      <svg viewBox="0 0 10 10" aria-hidden="true"><path d="M2 2l6 6M8 2l-6 6" /></svg>
    </button>
  );
}

function SentThumb({ item, scope }: { item: TrayItem; scope: ThumbnailScope | undefined }) {
  const src = useAttachmentPicture(toSentAttachment(item), scope);
  return src ? <img className="ws2-chip-thumb" src={src} alt="" /> : <span className="ws2-chip-thumb" aria-hidden="true" />;
}

function TrayChip({ item, blind, again, thumbnailScope, onRemove, onRestore }: {
  item: TrayItem; blind: boolean; again: boolean; thumbnailScope: ThumbnailScope | undefined; onRemove: () => void; onRestore: () => void;
}) {
  const reading = item.phase === 'reading';
  const label = item.kind === 'paste' ? `粘贴文本 · ${formatChars(item.chars ?? 0)}` : item.name;
  return (
    <li className={`ws2-chip is-${item.kind}${reading ? ' is-reading' : ''}${blind ? ' is-blind' : ''}${again ? ' is-again' : ''}`}>
      {item.kind === 'image' && (item.preview
        ? <img className="ws2-chip-thumb" src={item.preview} alt="" />
        : <SentThumb item={item} scope={thumbnailScope} />)}
      {item.kind === 'file' && <span className="ws2-chip-ext" aria-hidden="true">{item.ext}</span>}
      {item.kind === 'paste' && <span className="ws2-chip-ext is-paste" aria-hidden="true">¶</span>}
      <Tip label={item.kind === 'paste' ? (item.text ?? '').slice(0, 140) + ((item.text ?? '').length > 140 ? '…' : '') : item.name} side="top">
        <span className="ws2-chip-name" tabIndex={-1}>{label}</span>
      </Tip>
      {item.kind !== 'paste' && <span className="ws2-chip-size">{formatSize(item.size)}</span>}
      {reading ? (
        <span className="ws2-chip-read" role="progressbar" aria-label={`正在读入 ${item.name}`} />
      ) : (
        <>
          {item.kind === 'paste' && item.text !== undefined && (
            <button type="button" className="ws2-chip-act" aria-label="把粘贴的文字放回输入框" onClick={onRestore}>放回</button>
          )}
          <CloseKey label={`移除 ${label}`} onClick={onRemove} />
        </>
      )}
    </li>
  );
}

/** ＋: images and files. A model that cannot see keeps 图片 greyed, says why, and offers the model that can. */
function AttachMenu({ preview }: { preview: ComposerPreview }) {
  const container = useOverlayRoot();
  const imageInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const { seesImages, modelName, visionModel, tray } = preview;
  const writing = useWritingReturn();
  const key = useRef<HTMLButtonElement>(null);
  const [stand, setStand] = useState({ over: 8, along: 0 });
  /** On top of the composer's paper, never on the line being written in it; its words start where that line does. */
  const place = (open: boolean) => {
    const [at, paper] = [key.current?.getBoundingClientRect(), key.current?.closest('form')?.querySelector('.ws2-console')?.getBoundingClientRect()];
    if (open && at && paper) setStand({ over: at.top - paper.top + 8, along: paper.left - at.left + 15 });
  };
  const take = (input: HTMLInputElement | null) => {
    if (!input?.files?.length) return;
    tray.addFiles([...input.files]);
    input.value = '';
  };
  return (
    <>
      <input ref={imageInput} type="file" accept="image/*" multiple hidden tabIndex={-1} onChange={(e) => take(e.currentTarget)} />
      <input ref={fileInput} type="file" accept={SUPPORTED_FILE_ACCEPT} multiple hidden tabIndex={-1} onChange={(e) => take(e.currentTarget)} />
      <DropdownMenu.Root modal={false} onOpenChange={place}>
        <Tip label="添加图片或文件" side="top" align="start">
          <DropdownMenu.Trigger asChild>
            <button ref={key} type="button" className="ws2-bar-key ws2-attach" aria-label="添加附件" data-bar-item="" onPointerDown={writing.mark} onKeyDown={writing.clear}>
              <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9" /></svg>
            </button>
          </DropdownMenu.Trigger>
        </Tip>
        <DropdownMenu.Portal container={container}>
          <DropdownMenu.Content
            className="ws2-menu ws2-attach-menu" data-ws2-overlay="" side="top" align="start" sideOffset={stand.over} alignOffset={stand.along} onEscapeKeyDown={keepImeEscape}
            onCloseAutoFocus={(event) => { if (writing.writing()) { event.preventDefault(); writing.back(); } }}
          >
            <DropdownMenu.Item className="ws2-menu-item" disabled={!seesImages} onSelect={() => imageInput.current?.click()}>
              <span className="main">图片…</span>
              <small>{seesImages ? 'PNG · JPG · WebP · GIF · BMP' : (preview.visionHint?.text || `「${modelName}」不能看图`)}</small>
            </DropdownMenu.Item>
            {!seesImages && visionModel && (
              <DropdownMenu.Item className="ws2-menu-item is-way" onSelect={() => preview.onSwitchModel(visionModel.id)}>
                <span className="main">换成 {visionModel.name}</span>
                <small>能看图</small>
              </DropdownMenu.Item>
            )}
            <DropdownMenu.Item className="ws2-menu-item" onSelect={() => fileInput.current?.click()}>
              <span className="main">文件…</span>
              <small>PDF · PPTX · DOCX · XLSX · 文本 · 代码</small>
            </DropdownMenu.Item>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </>
  );
}

/** Whole-window file drops while the composer can take them: the console draws its drop frame. */
function useFileDrop(active: boolean, onFiles: ((files: File[]) => void) | undefined) {
  const [dropping, setDropping] = useState(false);
  const depth = useRef(0);
  const onFilesRef = useRef(onFiles);
  onFilesRef.current = onFiles;
  useEffect(() => {
    if (!active) {
      depth.current = 0;
      setDropping(false);
      return undefined;
    }
    const hasFiles = (event: DragEvent) => Boolean(event.dataTransfer?.types.includes('Files'));
    const enter = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth.current += 1;
      setDropping(true);
    };
    const leave = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth.current = Math.max(0, depth.current - 1);
      if (!depth.current) setDropping(false);
    };
    const over = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    };
    const drop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      depth.current = 0;
      setDropping(false);
      const files = [...(event.dataTransfer?.files ?? [])];
      if (files.length) onFilesRef.current?.(files);
    };
    window.addEventListener('dragenter', enter);
    window.addEventListener('dragleave', leave);
    window.addEventListener('dragover', over);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', enter);
      window.removeEventListener('dragleave', leave);
      window.removeEventListener('dragover', over);
      window.removeEventListener('drop', drop);
    };
  }, [active]);
  return dropping;
}

/** The bar is one tab stop: the control you last used keeps it, ← → Home End walk the rest. Controls inside an open
 *  panel (the model's search, its list) are not part of the walk. */
const BAR_ITEMS = '[data-bar-item], .ws2-model-slot > * > button, .ws2-picker-trigger, .reasoning-compact-trigger';

function barItems(bar: HTMLElement): HTMLElement[] {
  return [...bar.querySelectorAll<HTMLElement>(BAR_ITEMS)]
    .filter((el, i, all) => all.indexOf(el) === i && !el.closest('.ws2-picker-pop') && !(el as HTMLButtonElement).disabled);
}

function useRovingBar(ref: React.RefObject<HTMLDivElement | null>) {
  const current = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const bar = ref.current;
    if (!bar) return undefined;
    const sync = () => {
      const items = barItems(bar);
      if (!current.current || !items.includes(current.current)) current.current = items[0] ?? null;
      for (const el of bar.querySelectorAll<HTMLElement>(BAR_ITEMS)) {
        if (el.closest('.ws2-picker-pop')) continue;
        el.tabIndex = el === current.current ? 0 : -1;
      }
    };
    const onFocus = (event: FocusEvent) => {
      const target = event.target as HTMLElement;
      if (barItems(bar).includes(target)) { current.current = target; sync(); }
    };
    const onKey = (event: globalThis.KeyboardEvent) => {
      const items = barItems(bar);
      const at = items.indexOf(event.target as HTMLElement);
      if (at < 0) return;
      const to = event.key === 'ArrowRight' ? at + 1 : event.key === 'ArrowLeft' ? at - 1
        : event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : null;
      if (to === null) return;
      event.preventDefault();
      const next = items[(to + items.length) % items.length];
      current.current = next;
      sync();
      next.focus();
    };
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(bar, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
    bar.addEventListener('focusin', onFocus);
    bar.addEventListener('keydown', onKey);
    return () => {
      observer.disconnect();
      bar.removeEventListener('focusin', onFocus);
      bar.removeEventListener('keydown', onKey);
    };
  }, [ref]);
}

