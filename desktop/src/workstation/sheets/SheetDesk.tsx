import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { PencilRing } from '../TitleStrip';
import { Tip, useOverlayRoot } from '../Tip';
import { keepImeEscape } from '../menus';
import type { DeskSheet } from '../stage2/types';
import { SheetBody, hasCode, pad2, sheetMeta, sheetText } from './SheetBody';
import { useSheetWindow } from './useSheetWindow';
import { said, type Desk, type ShelfRow } from '../working/estimate';

/*
 * A sheet taken out of the log into a window of its own (a non-modal floating window, so her figure on the
 * stage is never covered): it floats over the conversation, which you can keep reading and writing in. Drag it by its
 * head (it snaps to the columns and is held back at the stage's edge), resize it from its corner, 放大 lays it over
 * the two left columns. It comes out of its slip and goes back into it; Esc or ✕ puts it away and returns you to the
 * slip's 弹出 key. One window at a time: another sheet opens in the same window. SG: slate in a hairline frame, the
 * number ringed in red pencil; β: dark metal in an amber double rule, scanned in.
 */

/** You talk over a working sheet while it lies there: more of the conversation stays in sight under it. */
const TALK_ROOM = 200;

const EASE = 'cubic-bezier(.22, 1, .36, 1)';

function reduced() {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;
}

/** How a working sheet stands, in a word. */
function standing(sheet: DeskSheet): string {
  if (sheet.kind !== 'estimate' || !sheet.estimate) return '';
  const { guess, void: off, result: { answer, nearer }, unit } = sheet.estimate;
  if (off) return '不算';
  if (guess.you === null) return unit ? '等你猜' : '还没拆';
  if (!nearer.you || answer.you === undefined) return '还没算完';
  if (nearer.you !== nearer.her) return '还在争';
  return `${said(answer.you)} ${unit} · ${nearer.you === 'you' ? '你更近' : nearer.you === 'her' ? '她更近' : '一样近'}`;
}

/** Where the sheet's slip is, if it is on screen: the window comes out of it and goes back into it. */
function slipRect(id: string): DOMRect | null {
  const slip = document.querySelector<HTMLElement>(`.ws2-transcript [data-sheet-id="${CSS.escape(id)}"]`);
  const r = slip?.getBoundingClientRect();
  return r && r.width > 0 && r.bottom > 0 && r.top < window.innerHeight ? r : null;
}

function fromSlip(el: HTMLElement, slip: DOMRect, beta: boolean) {
  const to = el.getBoundingClientRect();
  const sx = slip.width / to.width;
  const sy = Math.min(slip.height, to.height) / to.height;
  return `translate(${slip.left - to.left}px, ${slip.top - to.top}px) scale(${sx}, ${sy})${beta ? '' : ' rotate(-0.8deg)'}`;
}

export function SheetDesk({ sheet, sheets, working, closing = false, onSelect, onClose }: {
  sheet: DeskSheet;
  sheets: DeskSheet[];
  /** What lies in the window when it is a working sheet. */
  working: ReactNode;
  /** Being put away: it goes back into its slip, then unmounts. */
  closing?: boolean;
  onSelect: (sheet: DeskSheet) => void;
  onClose: () => void;
}) {
  const headId = useId();
  const ref = useRef<HTMLElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const win = useSheetWindow(ref, sheet.kind === 'estimate' ? TALK_ROOM : undefined);
  const [copied, setCopied] = useState(false);
  // Long lines read across by default, as code; wrapped on request, and the choice stays for the next sheet.
  const [wrap, setWrap] = useState(false);
  const entered = useRef(false);
  const no = pad2(sheet.no);
  const placed = win.rect !== null;

  // A newly opened sheet takes the focus at its title, so it is read out by number and name (once the window is in its
  // place: until then it is hidden, and cannot take it).
  // On a working sheet the next number wanted of you takes it, now and after each one you give, while you are at it.
  const wanted = sheet.kind === 'estimate' && sheet.estimate
    ? `${sheet.estimate.unit}${sheet.estimate.guess.you}${sheet.estimate.lines.filter((line) => line.value === null).length}` : '';
  const came = useRef('');
  useEffect(() => {
    const el = ref.current;
    if (!el || !placed) return;
    const next = el.querySelector<HTMLElement>('[data-wanted] input');
    if (came.current !== sheet.id) (next ?? titleRef.current)?.focus({ preventScroll: true });
    else if (document.activeElement === document.body || el.contains(document.activeElement)) (next ?? (document.activeElement === document.body ? titleRef.current : null))?.focus({ preventScroll: true });
    came.current = sheet.id;
  }, [sheet.id, placed, wanted]);
  useEffect(() => { setCopied(false); }, [sheet.id]);

  // Out of its slip, once it has its place.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !placed || entered.current) return;
    entered.current = true;
    if (reduced()) { el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 120, easing: 'ease-out' }); return; }
    const beta = el.closest('[data-wl]')?.getAttribute('data-wl') === 'beta';
    const slip = slipRect(sheet.id);
    const duration = beta ? 420 : 320;
    el.animate(
      slip
        ? [{ transformOrigin: 'top left', transform: fromSlip(el, slip, beta), opacity: 0.4 }, { transformOrigin: 'top left', transform: 'none', opacity: 1 }]
        : [{ transform: 'translateY(12px)', opacity: 0 }, { transform: 'none', opacity: 1 }],
      { duration, easing: EASE },
    );
    if (beta) {
      el.classList.add('is-scanning');
      window.setTimeout(() => el.classList.remove('is-scanning'), duration + 120);
    }
  }, [placed, sheet.id]);

  // Back into its slip.
  useEffect(() => {
    const el = ref.current;
    if (!el || !closing) return;
    if (reduced()) { el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 120, fill: 'forwards' }); return; }
    const beta = el.closest('[data-wl]')?.getAttribute('data-wl') === 'beta';
    const slip = slipRect(sheet.id);
    el.animate(
      slip
        ? [{ transformOrigin: 'top left', transform: 'none', opacity: 1 }, { transformOrigin: 'top left', transform: fromSlip(el, slip, beta), opacity: 0 }]
        : [{ opacity: 1 }, { transform: 'translateY(8px)', opacity: 0 }],
      { duration: 170, easing: 'cubic-bezier(.4, 0, 1, 1)', fill: 'forwards' },
    );
  }, [closing, sheet.id]);

  const rect = win.rect;
  // While the window lies over the top of the conversation, the conversation goes on below it.
  useLayoutEffect(() => {
    const el = ref.current;
    const root = el?.closest<HTMLElement>('.ws2');
    const talk = root?.querySelector<HTMLElement>('.ws2-transcript');
    if (!el || !root || !talk || !placed || closing || win.max) return undefined;
    const make = () => {
      const [desk, lines] = [{ left: el.offsetLeft, top: el.offsetTop, right: el.offsetLeft + el.offsetWidth, bottom: el.offsetTop + el.offsetHeight }, talk.getBoundingClientRect()];
      const from = root.getBoundingClientRect();
      const over = desk.left < lines.right - from.left - 80 && desk.right > lines.left - from.left + 80 && desk.top < lines.top - from.top + 80;
      const room = desk.bottom - (lines.top - from.top) + 14;
      if (over && room < lines.height - 60) root.style.setProperty('--ws-desk-room', `${Math.round(room)}px`);
      else root.style.removeProperty('--ws-desk-room');
    };
    make();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(make);
    observer?.observe(el);
    observer?.observe(talk);
    return () => { observer?.disconnect(); root.style.removeProperty('--ws-desk-room'); };
  }, [placed, closing, win.max, rect?.x, rect?.y]);

  return (
    <aside
      ref={ref}
      className={`ws2-desk${win.max ? ' is-max' : ''}${win.moving ? ` is-${win.moving}` : ''}`}
      aria-labelledby={headId}
      data-desk=""
      style={rect
        ? { left: rect.x, top: rect.y, width: rect.w, height: rect.h ?? undefined, maxHeight: rect.h === null ? win.limit : undefined }
        : { visibility: 'hidden' }}
    >
      <header className="ws2-desk-head" {...win.dragHandle}>
        <span className="ws2-desk-grip" aria-hidden="true" />
        <span className="ws2-desk-no" aria-hidden="true"><b>SHEET</b> <span className="ring">{no}<PencilRing seed={`desk-${sheet.id}`} rx={17} ry={12} /></span></span>
        <h2 id={headId} ref={titleRef} className="ws2-desk-title" tabIndex={-1}>
          <span className="ws2-vh">图纸 {no}：</span>{sheet.title}
        </h2>
        <span className="ws2-desk-meta">{sheet.kind === 'text' ? sheetMeta(sheet) : ''}</span>
        <span className="ws2-desk-keys">
          {sheet.kind === 'text' && hasCode(sheet) && (
            <button type="button" className="ws2-desk-wrap" aria-label="自动换行" aria-pressed={wrap} onClick={() => setWrap((on) => !on)}>
              换行
            </button>
          )}
          {sheet.kind === 'text' && <button
            type="button"
            className="ws2-desk-copy"
            aria-label={`复制图纸 ${no}`}
            disabled={sheet.drawing}
            onClick={() => { void navigator.clipboard?.writeText(sheetText(sheet)).catch(() => undefined); setCopied(true); }}
          >
            {copied ? '已复制' : '复制'}
          </button>}
          <Tip label={win.max ? '还原' : '放大'} side="bottom">
            <button type="button" className="ws2-desk-icon" aria-label={win.max ? '还原图纸' : '放大图纸'} onClick={win.toggleMax}>
              {win.max
                ? <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M4.5 2.5h7v7M2.5 4.5h7v7h-7z" /></svg>
                : <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M2.5 2.5h9v9h-9z" /></svg>}
            </button>
          </Tip>
          <Tip label="关闭（Esc）" side="bottom" align="end">
            <button type="button" className="ws2-desk-icon" aria-label="关闭图纸" onClick={onClose}>
              <svg viewBox="0 0 14 14" aria-hidden="true"><path d="M3 3l8 8M11 3l-8 8" /></svg>
            </button>
          </Tip>
        </span>
      </header>
      <div className={`ws2-desk-body${sheet.kind === 'estimate' ? ' is-working' : ''}`} data-desk-body="">
        {sheet.kind === 'text' ? <SheetBody sheet={sheet} wrap={wrap} /> : working}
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
      {!win.max && <span className="ws2-desk-resize" aria-hidden="true" {...win.resizeHandle} />}
      <span className="ws2-vh" aria-live="polite">{copied ? `图纸 ${no} 已复制` : ''}</span>
    </aside>
  );
}

/** 图纸 N ▾ beside the conversation's title: each sheet by number, to go to its slip in the log or to open it in its own
 *  window; then a question of your own to work out together, and the ones from other conversations. */
export function SheetIndex({ sheets, canPin, shelf, score, onJump, onPin, onAsk, onBring }: {
  sheets: DeskSheet[];
  canPin: boolean;
  shelf: ShelfRow[];
  score: Desk['score'];
  onJump: (sheet: DeskSheet) => void;
  onPin: (sheet: DeskSheet) => void;
  onAsk: () => void;
  onBring: (row: ShelfRow) => void;
}) {
  const container = useOverlayRoot();
  // A chosen row moves the focus (to the slip, or the window) once the menu has closed, instead of back to 图纸 N.
  const after = useRef<(() => void) | null>(null);
  if (!sheets.length && !canPin) return null;
  return (
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger asChild>
        <button type="button" className="ws2-sheet-index" aria-label={sheets.length ? `图纸 ${sheets.length} 张` : '图纸'}>
          <span className="w">图纸</span>{sheets.length ? <span className="n">{sheets.length}</span> : null}<span className="caret" aria-hidden="true">▾</span>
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
                <small>{sheet.kind === 'text' ? sheetMeta(sheet) : standing(sheet)}</small>
              </DropdownMenu.Item>
              {canPin && (
                <DropdownMenu.Item className="ws2-menu-item is-pin" onSelect={() => { after.current = () => onPin(sheet); }} aria-label={`弹出图纸 ${pad2(sheet.no)}`}>
                  弹出
                </DropdownMenu.Item>
              )}
            </DropdownMenu.Group>
          ))}
          {canPin && (
            <DropdownMenu.Group className="ws2-sheet-index-more">
              <DropdownMenu.Item className="ws2-menu-item" onSelect={() => { after.current = onAsk; }}>
                出一道题，一起估{score.you + score.her > 0 ? <small>你 {score.you} : {score.her} 她</small> : null}
              </DropdownMenu.Item>
              {shelf.slice(0, 5).map((row) => (
                <DropdownMenu.Item key={row.estimate_id} className="ws2-menu-item is-shelf" onSelect={() => { after.current = () => onBring(row); }}
                  aria-label={`拿来：${row.question}`}>
                  <span className="t">{row.question}</span>
                  <small>{new Date(row.at).toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })}</small>
                </DropdownMenu.Item>
              ))}
            </DropdownMenu.Group>
          )}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
