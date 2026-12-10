import { useEffect, useId, useRef, useState } from 'react';
import type { Sheet } from '../stage2/types';
import { SheetBody, pad2, sheetFits, sheetMeta, sheetText } from './SheetBody';

/*
 * A drafting sheet as it first arrives (v0.2 direction S3): a folded slip pinned under the line of hers that handed it
 * over, showing its head — the first five lines, the table's first rows, the first sources — with three keys:
 * 复制, 展开 (in place, in the log) and 弹出 (into a window of its own over the conversation, to read while you keep
 * writing; the stage stays clear).
 * SG: a paper-white slip on the slate with a torn corner and its number in red pencil. β: an amber double-ruled plate
 * on dark metal. It sits in the log's own reading order, so a screen reader meets her words, then the sheet.
 */

export const SLIP_LINES = 5;

export function SheetSlip({ sheet, pinned, canPin, arriving, onPin }: {
  sheet: Sheet;
  /** It is on the desk now. */
  pinned: boolean;
  /** The window is wide enough for the desk; narrower, the slip opens in place only. */
  canPin: boolean;
  /** Just handed over: drops in once. */
  arriving: boolean;
  onPin: (sheet: Sheet, from: HTMLElement) => void;
}) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const headId = useId();
  const bodyId = useId();
  const timer = useRef<number | undefined>(undefined);
  const no = pad2(sheet.no);
  const fits = sheetFits(sheet, SLIP_LINES);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = () => {
    void navigator.clipboard?.writeText(sheetText(sheet)).catch(() => undefined);
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <section
      className={`ws2-slip is-${sheet.kind}${open ? ' is-open' : ''}${pinned ? ' is-pinned' : ''}${arriving ? ' is-arriving' : ''}`}
      aria-labelledby={headId}
      data-sheet-id={sheet.id}
    >
      <header className="ws2-slip-head">
        <span className="ws2-slip-no" aria-hidden="true"><b>SHEET</b> {no}</span>
        <h3 id={headId} className="ws2-slip-title" tabIndex={-1}>
          <span className="ws2-vh">图纸 {no}：</span>{sheet.title}
        </h3>
        <span className="ws2-slip-meta">{sheetMeta(sheet)}</span>
        {sheet.kind === 'sources' && sheet.via && <span className="ws2-slip-via">经 {sheet.via}</span>}
      </header>
      <div id={bodyId} className={`ws2-slip-body${!fits && !open ? ' is-cut' : ''}`}>
        <SheetBody sheet={sheet} limit={open ? undefined : SLIP_LINES} />
      </div>
      <footer className="ws2-slip-keys">
        <button type="button" aria-label={`复制图纸 ${no}`} onClick={copy}>
          {copied ? '已复制' : '复制'}
        </button>
        {(!fits || sheet.kind === 'sources') && (
          <button type="button" aria-label={`${open ? '收起' : '展开'}图纸 ${no}`} aria-expanded={open} aria-controls={bodyId} onClick={() => setOpen((v) => !v)}>
            {open ? '收起' : '展开'}
          </button>
        )}
        {canPin && (
          <button
            type="button"
            className="is-pin"
            aria-label={`弹出图纸 ${no}`}
            aria-pressed={pinned}
            data-sheet-pin={sheet.id}
            onClick={(event) => onPin(sheet, event.currentTarget)}
          >
            弹出
            <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M5 2.5H2.5v7h7V7M7 2.5h2.5V5M9.5 2.5 5.5 6.5" /></svg>
          </button>
        )}
        <span className="ws2-vh" aria-live="polite">{copied ? `图纸 ${no} 已复制` : ''}</span>
      </footer>
    </section>
  );
}
