import { Fragment, lazy, Suspense } from 'react';
import type { CodeSheet, Sheet, SourcesSheet, TableSheet } from '../stage2/types';
import { equations, sheetMarkdown } from './markdown/toMarkdown';
import { OutLink } from './OutLink';

/*
 * What a drafting sheet holds, set for reading: code with its line numbers in the margin, a table whose numbers line
 * up, formulas set as formulas, a diagram drawn out, a lookup's sources with where and when each was published. The
 * slip under her line shows the head of it; the desk on the right shows all of it. Wide content scrolls sideways
 * inside its own frame, never the column.
 *
 * Code, tables, formulas and diagrams are drawn by Streamdown (markdown/SheetMarkdown.tsx), loaded the first time a
 * sheet is on screen; until then the sheet shows its plain text in the same frame.
 */

const SheetMarkdown = lazy(() => import('./markdown/SheetMarkdown'));

export const pad2 = (n: number) => String(n).padStart(2, '0');

export function lineCount(text: string): number {
  return text.replace(/\n$/, '').split('\n').length;
}

/** Said on the sheet's tag after its number: what kind of sheet and how much of it. */
export function sheetMeta(sheet: Sheet): string {
  if (sheet.kind === 'code') return `${sheet.language} · ${lineCount(sheet.text)} 行`;
  if (sheet.kind === 'table') return `表格 · ${sheet.rows.length} 行 × ${sheet.columns.length} 列`;
  if (sheet.kind === 'math') return `公式 · ${equations(sheet.tex).length} 条`;
  if (sheet.kind === 'diagram') return '流程图';
  return `出处 · ${sheet.items.length} 条`;
}

/** The sheet as plain text, for 复制: code as it is, a table as tab-separated rows, formulas as LaTeX, a diagram as
 * its Mermaid text, sources as title and address. */
export function sheetText(sheet: Sheet): string {
  if (sheet.kind === 'code') return sheet.text;
  if (sheet.kind === 'table') return [sheet.columns, ...sheet.rows].map((row) => row.join('\t')).join('\n');
  if (sheet.kind === 'math') return sheet.tex;
  if (sheet.kind === 'diagram') return sheet.source;
  return sheet.items.map((item) => `${item.title}\n${item.url}`).join('\n\n');
}

/** How much of a sheet the folded slip shows, and whether there is more. A diagram always folds. */
export function sheetFits(sheet: Sheet, limit: number): boolean {
  if (sheet.kind === 'code') return lineCount(sheet.text) <= limit;
  if (sheet.kind === 'table') return sheet.rows.length <= limit - 1;
  if (sheet.kind === 'math') return equations(sheet.tex).length <= 2;
  if (sheet.kind === 'diagram') return false;
  return sheet.items.length <= 2;
}

const KIND_NAMES = { code: '代码', table: '表格', math: '公式', diagram: '流程图' } as const;

type Drawn = Exclude<Sheet, { kind: 'sources' }>;

/** The part of a sheet the folded slip shows: the first lines of code, the first rows of a table. */
function head(sheet: Drawn, limit?: number): Drawn {
  if (limit === undefined) return sheet;
  if (sheet.kind === 'code') return { ...sheet, text: sheet.text.replace(/\n$/, '').split('\n').slice(0, limit).join('\n') };
  if (sheet.kind === 'table') return { ...sheet, rows: sheet.rows.slice(0, Math.max(1, limit - 1)) };
  if (sheet.kind === 'math') return { ...sheet, tex: equations(sheet.tex).slice(0, 2).join('\n\n') };
  return sheet;
}

export function SheetBody({ sheet, limit, wrap = false }: { sheet: Sheet; limit?: number; wrap?: boolean }) {
  if (sheet.kind === 'sources') return <SourcesBody sheet={sheet} limit={limit === undefined ? undefined : 2} />;
  const shown = head(sheet, limit);
  const width = sheet.kind === 'code' ? String(lineCount(sheet.text)).length : 1;
  return (
    <>
      <div
        className="ws2-sheet-scroll"
        tabIndex={0}
        role="group"
        aria-label={`${KIND_NAMES[sheet.kind]}：${sheet.title}`}
        style={{ ['--ln' as string]: `${width + 1}ch` }}
      >
        <Suspense fallback={<PlainBody sheet={shown} wrap={wrap} />}>
          <SheetMarkdown
            markdown={sheetMarkdown(shown)}
            kind={sheet.kind}
            caption={sheet.kind === 'table' ? sheet.title : undefined}
            wrap={wrap}
          />
        </Suspense>
      </div>
      {limit === undefined && (sheet.kind === 'table' || sheet.kind === 'math') && sheet.note && <p className="ws2-sheet-note">{sheet.note}</p>}
    </>
  );
}

/** The sheet in plain text while its drawing loads: the same lines and rows, unmarked. */
function PlainBody({ sheet, wrap }: { sheet: Drawn; wrap: boolean }) {
  if (sheet.kind === 'code') return <CodeBody sheet={sheet} wrap={wrap} />;
  if (sheet.kind === 'table') return <TableBody sheet={sheet} />;
  return <pre className="ws2-code is-wrap ws2-sheet-plain"><code>{sheet.kind === 'math' ? sheet.tex : sheet.source}</code></pre>;
}

function CodeBody({ sheet, wrap }: { sheet: CodeSheet; wrap: boolean }) {
  const lines = sheet.text.replace(/\n$/, '').split('\n');
  return (
    <pre className={`ws2-code${wrap ? ' is-wrap' : ''}`}>
      <code>
        {lines.map((line, i) => (
          <Fragment key={i}>
            <span className="ln" aria-hidden="true">{i + 1}</span>
            <span className="tx">{line}{'\n'}</span>
          </Fragment>
        ))}
      </code>
    </pre>
  );
}

function TableBody({ sheet }: { sheet: TableSheet }) {
  const align = (i: number) => (sheet.align?.[i] === 'right' ? 'is-num' : undefined);
  return (
    <table className="ws2-sheet-table">
      <caption className="ws2-vh">{sheet.title}</caption>
      <thead>
        <tr>{sheet.columns.map((column, i) => <th key={i} scope="col" className={align(i)}>{column}</th>)}</tr>
      </thead>
      <tbody>
        {sheet.rows.map((row, r) => (
          <tr key={r}>{row.map((cell, i) => (i === 0
            ? <th key={i} scope="row" className={align(i)}>{cell}</th>
            : <td key={i} className={align(i)}>{cell || '—'}</td>))}</tr>
        ))}
      </tbody>
    </table>
  );
}

function SourcesBody({ sheet, limit }: { sheet: SourcesSheet; limit?: number }) {
  const items = limit === undefined ? sheet.items : sheet.items.slice(0, limit);
  return (
    <ol className="ws2-sources">
      {items.map((item, i) => (
        <li key={item.url}>
          <span className="n" aria-hidden="true">{pad2(i + 1)}</span>
          <OutLink url={item.url}>{item.title}</OutLink>
          <span className="where">{item.site}{item.date ? ` · ${item.date}` : ''}</span>
          {limit === undefined && <p>{item.excerpt}</p>}
        </li>
      ))}
    </ol>
  );
}
