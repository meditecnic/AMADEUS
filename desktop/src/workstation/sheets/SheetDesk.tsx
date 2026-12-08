import { useEffect, useId, useRef, useState } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { PresenceIndicator, type PresenceState } from '../PresenceIndicator';
import { PencilRing } from '../TitleStrip';
import { Tip, useOverlayRoot } from '../Tip';
import { keepImeEscape } from '../menus';
import type { Sheet } from '../stage2/types';
import { SheetBody, pad2, sheetMeta, sheetText } from './SheetBody';

/*
 * The desk (v0.2 S3, with S2's presence strip): a sheet laid over the stage at full height, to read while you keep
 * writing on the left. Its head is a 44px strip that keeps her there — name, state lamp, a trace of her voice — and the
 * way back to the stage; under the sheet, the conversation's other sheets by number. Esc or 回舞台 hands the stage
 * back at once and returns you to the slip you came from. SG lays it on the slate, paper-white with a red pencil ring
 * round the number; β on dark metal inside an amber double rule.
 */

export function SheetDesk({ sheet, sheets, presence, speaking, onSelect, onClose }: {
  sheet: Sheet;
  sheets: Sheet[];
  presence: PresenceState;
  speaking: boolean;
  onSelect: (sheet: Sheet) => void;
  onClose: () => void;
}) {
  const headId = useId();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const [copied, setCopied] = useState(false);
  // Long lines read across by default, as code; wrapped on request, and the choice stays for the next sheet.
  const [wrap, setWrap] = useState(false);
  const no = pad2(sheet.no);

  // A newly laid sheet takes the focus at its title, so it is read out by number and name.
  useEffect(() => { titleRef.current?.focus({ preventScroll: true }); }, [sheet.id]);
  useEffect(() => { setCopied(false); }, [sheet.id]);

  return (
    <aside className={`ws2-desk is-${sheet.kind}`} aria-labelledby={headId} data-desk="">
      <div className="ws2-desk-strip">
        <span className="ws2-desk-who" lang="ja" aria-hidden="true">牧瀬紅莉栖</span>
        <PresenceIndicator state={presence} />
        <Trace speaking={speaking} />
        <Tip label="回到完整舞台（Esc）" side="bottom" align="end">
          <button type="button" className="ws2-desk-back" aria-label="回舞台" onClick={onClose}>
            <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M9.5 6H2.5M5.5 3 2.5 6l3 3" /></svg>
            回舞台
          </button>
        </Tip>
      </div>
      <header className="ws2-desk-head">
        <span className="ws2-desk-no" aria-hidden="true"><b>SHEET</b> <span className="ring">{no}<PencilRing seed={`desk-${sheet.id}`} rx={17} ry={12} /></span></span>
        <h2 id={headId} ref={titleRef} className="ws2-desk-title" tabIndex={-1}>
          <span className="ws2-vh">图纸 {no}：</span>{sheet.title}
        </h2>
        <span className="ws2-desk-meta">{sheetMeta(sheet)}{sheet.kind === 'sources' && sheet.via ? ` · 经 ${sheet.via} 处理` : ''}</span>
        {sheet.kind === 'code' && (
          <button type="button" className="ws2-desk-wrap" aria-label="自动换行" aria-pressed={wrap} onClick={() => setWrap((on) => !on)}>
            换行
          </button>
        )}
        <button
          type="button"
          className="ws2-desk-copy"
          aria-label={`复制图纸 ${no}`}
          onClick={() => { void navigator.clipboard?.writeText(sheetText(sheet)).catch(() => undefined); setCopied(true); }}
        >
          {copied ? '已复制' : '复制'}
        </button>
      </header>
      <div className="ws2-desk-body" data-desk-body="">
        <SheetBody sheet={sheet} wrap={wrap} />
      </div>
      {sheets.length > 1 && (
        <nav className="ws2-desk-pages" aria-label="这段对话的图纸">
          {sheets.map((row) => (
            <button
              key={row.id}
              type="button"
              aria-label={`图纸 ${pad2(row.no)}：${row.title}`}
              aria-current={row.id === sheet.id ? 'page' : undefined}
              onClick={() => onSelect(row)}
            >
              {pad2(row.no)}
            </button>
          ))}
        </nav>
      )}
      <span className="ws2-vh" aria-live="polite">{copied ? `图纸 ${no} 已复制` : ''}</span>
    </aside>
  );
}

/** Her voice on the strip: a short trace that stirs while she speaks, flat while she is quiet. Decorative; the lamp
 *  beside it says the state. */
function Trace({ speaking }: { speaking: boolean }) {
  return (
    <svg className={`ws2-desk-trace${speaking ? ' is-speaking' : ''}`} viewBox="0 0 64 16" aria-hidden="true" focusable="false">
      <path className="base" d="M0 8H64" />
      <path className="wave" d="M0 8 Q4 2 8 8 T16 8 T24 8 T32 8 T40 8 T48 8 T56 8 T64 8" />
    </svg>
  );
}

/** 图纸 N ▾ beside the conversation's title, only once it has a sheet: each sheet by number, to go to its slip in the
 *  log or to lay it on the desk. */
export function SheetIndex({ sheets, canPin, onJump, onPin }: {
  sheets: Sheet[];
  canPin: boolean;
  onJump: (sheet: Sheet) => void;
  onPin: (sheet: Sheet) => void;
}) {
  const container = useOverlayRoot();
  // A chosen row moves the focus (to the slip, or the desk) once the menu has closed, instead of back to 图纸 N.
  const after = useRef<(() => void) | null>(null);
  if (!sheets.length) return null;
  return (
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger asChild>
        <button type="button" className="ws2-sheet-index" aria-label={`图纸 ${sheets.length} 张`}>
          <span className="w">图纸</span><span className="n">{sheets.length}</span><span className="caret" aria-hidden="true">▾</span>
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal container={container}>
        <DropdownMenu.Content className="ws2-menu ws2-sheet-index-menu" data-ws2-overlay="" side="bottom" align="start" sideOffset={6} onEscapeKeyDown={keepImeEscape}
          onCloseAutoFocus={(event) => {
            const run = after.current;
            after.current = null;
            if (!run) return;
            event.preventDefault();
            run();
          }}
        >
          {sheets.map((sheet) => (
            <DropdownMenu.Group key={sheet.id} className="ws2-sheet-index-row">
              <DropdownMenu.Item className="ws2-menu-item is-jump" onSelect={() => { after.current = () => onJump(sheet); }} aria-label={`跳到图纸 ${pad2(sheet.no)}：${sheet.title}`}>
                <span className="no">{pad2(sheet.no)}</span>
                <span className="t">{sheet.title}</span>
                <small>{sheetMeta(sheet)}</small>
              </DropdownMenu.Item>
              {canPin && (
                <DropdownMenu.Item className="ws2-menu-item is-pin" onSelect={() => { after.current = () => onPin(sheet); }} aria-label={`图纸 ${pad2(sheet.no)} 铺到右侧`}>
                  右铺
                </DropdownMenu.Item>
              )}
            </DropdownMenu.Group>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
