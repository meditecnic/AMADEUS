import { lazy, Suspense } from 'react';
import type { TextSheet } from '../stage2/types';

/*
 * What a drafting sheet holds, set for reading. She writes it in Markdown and says nothing about its looks: headings,
 * lists, tables, code, formulas and diagrams all take the sheet's own (markdown/SheetMarkdown.tsx, loaded the first
 * time a sheet is on screen; until then the sheet shows its plain text). Your own words copied to the letter are set
 * exactly as they are and never read as Markdown.
 */

const SheetMarkdown = lazy(() => import('./markdown/SheetMarkdown'));

const FENCE = /^(`{3,}|~{3,})/;
const SLIP_LINES = 6;

export const pad2 = (n: number) => String(n).padStart(2, '0');

export function hasCode(sheet: TextSheet): boolean {
  return !sheet.original && sheet.text.split('\n').some((line) => FENCE.test(line));
}

/** Said on the sheet's tag after its number: how much of it there is. */
export function sheetMeta(sheet: TextSheet): string {
  if (sheet.drawing) return '正在写';
  return `${sheet.original ? '原文 · ' : ''}${[...sheet.text.replace(/\s/g, '')].length} 字`;
}

/** The code, when the sheet is one block of it and nothing else. */
function onlyCode(text: string): string | null {
  const lines = text.trim().split('\n');
  const fence = FENCE.exec(lines[0])?.[1];
  if (!fence || lines.length < 2) return null;
  return lines.findIndex((line, i) => i > 0 && line.trim() === fence) === lines.length - 1 ? lines.slice(1, -1).join('\n') : null;
}

/** What 复制 takes: the text as she wrote it, or only the code of a sheet that is nothing else. */
export function sheetText(sheet: TextSheet): string {
  return (sheet.original ? null : onlyCode(sheet.text)) ?? sheet.text;
}

/** Whether the folded slip shows all of it. A diagram is a few lines of text and a tall drawing. */
export function fitsSlip(sheet: TextSheet): boolean {
  return sheet.text.split('\n').length <= SLIP_LINES && !/^(`{3,}|~{3,})mermaid/m.test(sheet.text);
}

export function SheetBody({ sheet, wrap = false }: { sheet: TextSheet; wrap?: boolean }) {
  const plain = <pre className="ws2-sheet-plain">{sheet.text}</pre>;
  return (
    <div className="ws2-sheet-scroll" tabIndex={0} role="group" aria-label={`图纸内容：${sheet.title}`}>
      {sheet.original ? plain : (
        <Suspense fallback={plain}>
          <SheetMarkdown markdown={sheet.text} title={sheet.title} drawing={sheet.drawing} wrap={wrap} />
        </Suspense>
      )}
    </div>
  );
}
