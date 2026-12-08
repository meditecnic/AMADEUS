import { useEffect, useRef, useState, type ClipboardEvent, type FormEvent, type ReactNode } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { Tip, useOverlayRoot } from '../Tip';
import { keepImeEscape } from '../menus';
import type { ModelAbilities } from '../stage2/types';
import { PASTE_CHIP_CHARS, formatChars, formatSize, type Tray, type TrayItem } from './tray';
import { AbilityGlyph } from './glyphs';
import './composer.css';

/*
 * The composer as one instrument (v0.2 direction C2, amadeus-ops design/v02-drafting-sheet-composer-directions.md):
 * a low console under the log, its text in the middle, a tray over it for what goes with the line, and one 32px bar
 * along its foot that holds every capability — attach, look things up, the voice slot (Stage 2), the thinking level
 * and the model, closed at its right end by the send key, which stays the sheet's own.
 *
 * DOM order is field → send key → bar, so Tab goes from writing to sending in one step; the bar is a single tab stop
 * and its controls are walked with ← →. SG draws it as a cut-corner drafting frame on the slate; β as an amber
 * double-ruled terminal box on dark metal.
 *
 * Attach and look-up come from the Stage 2 preview (workstation/stage2): without it (every build until the Stage 2
 * contract) they are not drawn at all, and the bar carries only what works today.
 */

export interface ComposerPreview {
  tray: Tray;
  web: boolean;
  onWeb: (on: boolean) => void;
  abilities: ModelAbilities;
  modelName: string;
  /** The first model on this connection that can see images, for the one-step switch. */
  visionModel: { id: string; name: string } | null;
  onSwitchModel: (modelId: string) => void;
  /** Puts a paste back into the field. */
  onRestorePaste: (text: string) => void;
  /** Ignore drags and drops (a page is open over the conversation). */
  dropOff?: boolean;
}

/*
 * The bar folds in two steps as it narrows, measured on the bar itself: first the thinking level moves into the
 * model's panel (and the capability marks go), then, only when the bar is really narrow, 联网 moves into ＋.
 */
const FOLD_THINKING_PX = 400;
const FOLD_WEB_PX = 260;
/** Today's bar (no ＋ or 联网) holds the voice slot, the model and the thinking level: it folds only when really narrow. */
const FOLD_THINKING_PLAIN_PX = 300;

export function Composer({ worldline, onSubmit, field, sendKey, model, preview }: {
  worldline: 'steins_gate' | 'beta';
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  field: ReactNode;
  sendKey: ReactNode;
  model: (compact: boolean) => ReactNode;
  preview: ComposerPreview | null;
}) {
  const formRef = useRef<HTMLFormElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const [fold, setFold] = useState<{ thinking: boolean; web: boolean }>({ thinking: false, web: false });
  const compact = fold.thinking;
  const plain = !preview;
  const dropping = useFileDrop(Boolean(preview && !preview.dropOff), preview?.tray.addFiles);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(([entry]) => {
      const width = entry.contentRect.width;
      const next = { thinking: width < (plain ? FOLD_THINKING_PLAIN_PX : FOLD_THINKING_PX), web: width < FOLD_WEB_PX };
      setFold((was) => (was.thinking === next.thinking && was.web === next.web ? was : next));
    });
    observer.observe(bar);
    return () => observer.disconnect();
  }, [plain]);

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
  const blind = Boolean(preview && !preview.abilities.vision && tray?.items.some((item) => item.kind === 'image'));

  return (
    <form
      ref={formRef}
      className={`ws2-composer ws2-c2${compact ? ' is-compact' : ''}${dropping ? ' is-dropping' : ''}`}
      data-wl={worldline}
      onSubmit={onSubmit}
      onPaste={onPaste}
    >
      <span className="ws2-console" aria-hidden="true"><i className="c tl" /><i className="c tr" /><i className="c bl" /><i className="c br" /></span>
      {tray && tray.items.length > 0 && (
        <div className="ws2-tray">
          <ul className="ws2-tray-list" aria-label="附件">
            {tray.items.map((item) => (
              <TrayChip
                key={item.id}
                item={item}
                blind={item.kind === 'image' && !preview!.abilities.vision}
                again={tray.again === item.id}
                onRemove={() => tray.remove(item.id)}
                onRestore={() => preview!.onRestorePaste(tray.unpaste(item.id))}
              />
            ))}
          </ul>
          {blind && (
            <p className="ws2-tray-note" role="status">
              <span>「{preview!.modelName}」看不到图片，这条发不出去。</span>
              {preview!.visionModel && (
                <button type="button" onClick={() => preview!.onSwitchModel(preview!.visionModel!.id)}>
                  换成 {preview!.visionModel.name}
                </button>
              )}
            </p>
          )}
        </div>
      )}
      <div className="ws2-field-box">
        {field}
        <i className="ws2-ul" aria-hidden="true" />
      </div>
      <div className="ws2-send-box">{sendKey}</div>
      <div ref={barRef} className="ws2-bar" role="toolbar" aria-label="输入工具" aria-orientation="horizontal">
        {preview && <AttachMenu preview={preview} compact={fold.web} />}
        {preview && !fold.web && <WebSwitch preview={preview} />}
        <VoiceSlot />
        <span className="ws2-bar-leader" aria-hidden="true" />
        {preview && <Abilities abilities={preview.abilities} />}
        <div className="ws2-bar-model">{model(compact)}</div>
      </div>
      {tray && <span className="ws2-vh" aria-live="polite">{tray.said}</span>}
      {dropping && (
        <div className="ws2-drop" aria-hidden="true"><span>松手附到这条消息</span></div>
      )}
    </form>
  );
}

function TrayChip({ item, blind, again, onRemove, onRestore }: {
  item: TrayItem; blind: boolean; again: boolean; onRemove: () => void; onRestore: () => void;
}) {
  const reading = item.phase === 'reading';
  const label = item.kind === 'paste' ? `粘贴文本 · ${formatChars(item.chars ?? 0)}` : item.name;
  return (
    <li className={`ws2-chip is-${item.kind}${reading ? ' is-reading' : ''}${blind ? ' is-blind' : ''}${again ? ' is-again' : ''}`}>
      {item.kind === 'image' && (item.preview
        ? <img className="ws2-chip-thumb" src={item.preview} alt="" />
        : <span className="ws2-chip-thumb" aria-hidden="true" />)}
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
          {item.kind === 'paste' && (
            <button type="button" className="ws2-chip-act" aria-label="把粘贴的文字放回输入框" onClick={onRestore}>放回</button>
          )}
          <button type="button" className="ws2-chip-x" aria-label={`移除 ${label}`} onClick={onRemove}>
            <svg viewBox="0 0 10 10" aria-hidden="true"><path d="M2 2l6 6M8 2l-6 6" /></svg>
          </button>
        </>
      )}
    </li>
  );
}

/** ＋: images and files; folded, the look-up switch too. A model that cannot see keeps 图片 greyed, says why, and
 *  offers the model that can. */
function AttachMenu({ preview, compact }: { preview: ComposerPreview; compact: boolean }) {
  const container = useOverlayRoot();
  const imageInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const { abilities, modelName, visionModel, tray } = preview;
  const take = (input: HTMLInputElement | null) => {
    if (!input?.files?.length) return;
    tray.addFiles([...input.files]);
    input.value = '';
  };
  return (
    <>
      <input ref={imageInput} type="file" accept="image/*" multiple hidden tabIndex={-1} onChange={(e) => take(e.currentTarget)} />
      <input ref={fileInput} type="file" multiple hidden tabIndex={-1} onChange={(e) => take(e.currentTarget)} />
      <DropdownMenu.Root modal={false}>
        <Tip label="添加图片或文件" side="top" align="start">
          <DropdownMenu.Trigger asChild>
            <button type="button" className="ws2-bar-key ws2-attach" aria-label="添加附件" data-bar-item="">
              <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9" /></svg>
            </button>
          </DropdownMenu.Trigger>
        </Tip>
        <DropdownMenu.Portal container={container}>
          <DropdownMenu.Content className="ws2-menu ws2-attach-menu" data-ws2-overlay="" side="top" align="start" sideOffset={8} onEscapeKeyDown={keepImeEscape}>
            <DropdownMenu.Item className="ws2-menu-item" disabled={!abilities.vision} onSelect={() => imageInput.current?.click()}>
              <span className="main">图片…</span>
              <small>{abilities.vision ? 'PNG · JPG · WebP' : `「${modelName}」不能看图`}</small>
            </DropdownMenu.Item>
            {!abilities.vision && visionModel && (
              <DropdownMenu.Item className="ws2-menu-item is-way" onSelect={() => preview.onSwitchModel(visionModel.id)}>
                <span className="main">换成 {visionModel.name}</span>
                <small>能看图</small>
              </DropdownMenu.Item>
            )}
            <DropdownMenu.Item className="ws2-menu-item" onSelect={() => fileInput.current?.click()}>
              <span className="main">文件…</span>
              <small>文本 · 表格 · 代码</small>
            </DropdownMenu.Item>
            {compact && (
              <>
                <DropdownMenu.Separator className="ws2-menu-sep" />
                <DropdownMenu.CheckboxItem
                  className="ws2-menu-item"
                  checked={preview.web && abilities.web !== 'unsupported'}
                  disabled={abilities.web === 'unsupported'}
                  onCheckedChange={(on) => preview.onWeb(on === true)}
                  onSelect={(event) => event.preventDefault()}
                >
                  <span className="main">联网</span>
                  <small>{webNote(abilities, modelName) ?? (preview.web ? '已打开' : '已关闭')}</small>
                </DropdownMenu.CheckboxItem>
              </>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </>
  );
}

function webNote(abilities: ModelAbilities, modelName: string): string | null {
  if (abilities.web === 'unsupported') return `「${modelName}」不能联网查资料`;
  if (abilities.web === 'via') return `经 ${abilities.via ?? '其他服务'} 处理`;
  return null;
}

/** The look-up lever: on or off at a glance. A model that cannot look things up keeps it locked and says so. */
function WebSwitch({ preview }: { preview: ComposerPreview }) {
  const { abilities, modelName } = preview;
  const locked = abilities.web === 'unsupported';
  const on = preview.web && !locked;
  const note = webNote(abilities, modelName);
  return (
    <span className="ws2-web">
      <Tip label={locked ? `${note}，换个模型就能用` : on ? '联网已打开：这条可以去查资料' : '联网已关闭：只凭她记得的回答'} side="top">
        <button
          type="button"
          role="switch"
          className={`ws2-bar-key ws2-web-key${on ? ' is-on' : ''}${locked ? ' is-locked' : ''}`}
          aria-checked={on}
          aria-label="联网"
          aria-disabled={locked || undefined}
          aria-description={note ?? undefined}
          data-bar-item=""
          onClick={() => { if (!locked) preview.onWeb(!preview.web); }}
        >
          <span className="lever" aria-hidden="true"><i /></span>
          <span className="word">联网</span>
          {locked && (
            <svg className="lock" viewBox="0 0 10 12" aria-hidden="true"><rect x="1.5" y="5" width="7" height="6" /><path d="M3 5V3.4a2 2 0 0 1 4 0V5" /></svg>
          )}
        </button>
      </Tip>
      {on && abilities.web === 'via' && <small className="ws2-web-via" aria-hidden="true">{note}</small>}
    </span>
  );
}

/** Stage 2's voice input has its place cut in the bar already; it does nothing yet and does not pretend to. */
function VoiceSlot() {
  return (
    <Tip label="语音输入 · 阶段 2 开放" side="top">
      <button type="button" className="ws2-bar-key ws2-voice" aria-label="语音输入" aria-disabled="true" data-bar-item="">
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <circle className="hole" cx="10" cy="10" r="8.5" />
          <rect className="mic" x="8" y="5" width="4" height="7" rx="2" />
          <path className="mic" d="M6.4 10.2a3.6 3.6 0 0 0 7.2 0M10 13.8v1.7" />
        </svg>
      </button>
    </Tip>
  );
}

/** What the model in use can do, engraved beside its name; read out with the switches themselves. */
function Abilities({ abilities }: { abilities: ModelAbilities }) {
  return (
    <span className="ws2-abilities" aria-hidden="true">
      <AbilityGlyph kind="vision" on={abilities.vision} />
      <AbilityGlyph kind="web" on={abilities.web !== 'unsupported'} />
    </span>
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

