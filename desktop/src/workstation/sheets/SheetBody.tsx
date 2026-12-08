import { Fragment, type ReactNode } from 'react';
import type { CodeSheet, Sheet, SourcesSheet, TableSheet } from '../stage2/types';

/*
 * What a drafting sheet holds, set for reading: code with its line numbers in the margin, a table whose numbers line
 * up, a lookup's sources with where and when each was published. The slip under her line shows the head of it; the
 * desk on the right shows all of it. Wide content scrolls sideways inside its own frame, never the column.
 */

export const pad2 = (n: number) => String(n).padStart(2, '0');

export function lineCount(text: string): number {
  return text.replace(/\n$/, '').split('\n').length;
}

/** Said on the sheet's tag after its number: what kind of sheet and how much of it. */
export function sheetMeta(sheet: Sheet): string {
  if (sheet.kind === 'code') return `${sheet.language} · ${lineCount(sheet.text)} 行`;
  if (sheet.kind === 'table') return `表格 · ${sheet.rows.length} 行 × ${sheet.columns.length} 列`;
  return `出处 · ${sheet.items.length} 条`;
}

/** The sheet as plain text, for 复制: code as it is, a table as tab-separated rows, sources as title and address. */
export function sheetText(sheet: Sheet): string {
  if (sheet.kind === 'code') return sheet.text;
  if (sheet.kind === 'table') return [sheet.columns, ...sheet.rows].map((row) => row.join('\t')).join('\n');
  return sheet.items.map((item) => `${item.title}\n${item.url}`).join('\n\n');
}

/** How much of a sheet the folded slip shows, and whether there is more. */
export function sheetFits(sheet: Sheet, limit: number): boolean {
  if (sheet.kind === 'code') return lineCount(sheet.text) <= limit;
  if (sheet.kind === 'table') return sheet.rows.length <= limit - 1;
  return sheet.items.length <= 2;
}

export function SheetBody({ sheet, limit, wrap = false }: { sheet: Sheet; limit?: number; wrap?: boolean }) {
  if (sheet.kind === 'code') return <CodeBody sheet={sheet} limit={limit} wrap={wrap} />;
  if (sheet.kind === 'table') return <TableBody sheet={sheet} limit={limit === undefined ? undefined : Math.max(1, limit - 1)} />;
  return <SourcesBody sheet={sheet} limit={limit === undefined ? undefined : 2} />;
}

const KEYWORDS = new Set([
  'and', 'as', 'def', 'elif', 'else', 'for', 'from', 'if', 'import', 'in', 'is', 'not', 'or', 'return', 'while', 'with',
  'yield', 'None', 'True', 'False', 'class', 'try', 'except', 'raise', 'lambda', 'const', 'let', 'function', 'export',
]);

/** A light hand on the code: comments fade, strings and numbers take the worldline's ink, keywords are set heavier. */
function tint(line: string): ReactNode[] {
  const out: ReactNode[] = [];
  const pattern = /(#.*$|\/\/.*$)|("""[^]*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|f"(?:\\.|[^"\\])*")|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]+\b)/g;
  let at = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = pattern.exec(line))) {
    if (match.index > at) out.push(line.slice(at, match.index));
    const [text, comment, string, number, word] = match;
    if (comment) out.push(<span key={key++} className="com">{text}</span>);
    else if (string) out.push(<span key={key++} className="str">{text}</span>);
    else if (number) out.push(<span key={key++} className="num">{text}</span>);
    else if (word && KEYWORDS.has(word)) out.push(<span key={key++} className="kw">{text}</span>);
    else out.push(text);
    at = match.index + text.length;
  }
  if (at < line.length) out.push(line.slice(at));
  return out;
}

function CodeBody({ sheet, limit, wrap }: { sheet: CodeSheet; limit?: number; wrap: boolean }) {
  const lines = sheet.text.replace(/\n$/, '').split('\n');
  const shown = limit === undefined ? lines : lines.slice(0, limit);
  const width = String(lines.length).length;
  return (
    <div className="ws2-sheet-scroll" tabIndex={0} role="group" aria-label={`代码：${sheet.title}`}>
      <pre className={`ws2-code${wrap ? ' is-wrap' : ''}`} style={{ ['--ln' as string]: `${width + 1}ch` }}>
        <code>
          {shown.map((line, i) => (
            <Fragment key={i}>
              <span className="ln" aria-hidden="true">{i + 1}</span>
              <span className="tx">{tint(line)}{'\n'}</span>
            </Fragment>
          ))}
        </code>
      </pre>
    </div>
  );
}

function TableBody({ sheet, limit }: { sheet: TableSheet; limit?: number }) {
  const rows = limit === undefined ? sheet.rows : sheet.rows.slice(0, limit);
  const align = (i: number) => (sheet.align?.[i] === 'right' ? 'is-num' : undefined);
  return (
    <>
      <div className="ws2-sheet-scroll" tabIndex={0} role="group" aria-label={`表格：${sheet.title}`}>
        <table className="ws2-sheet-table">
          <caption className="ws2-vh">{sheet.title}</caption>
          <thead>
            <tr>{sheet.columns.map((column, i) => <th key={i} scope="col" className={align(i)}>{column}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map((row, r) => (
              <tr key={r}>{row.map((cell, i) => (i === 0
                ? <th key={i} scope="row" className={align(i)}>{cell}</th>
                : <td key={i} className={align(i)}>{cell || '—'}</td>))}</tr>
            ))}
          </tbody>
        </table>
      </div>
      {limit === undefined && sheet.note && <p className="ws2-sheet-note">{sheet.note}</p>}
    </>
  );
}

function SourcesBody({ sheet, limit }: { sheet: SourcesSheet; limit?: number }) {
  const items = limit === undefined ? sheet.items : sheet.items.slice(0, limit);
  return (
    <ol className="ws2-sources">
      {items.map((item, i) => (
        <li key={item.url}>
          <span className="n" aria-hidden="true">{pad2(i + 1)}</span>
          <a href={item.url} target="_blank" rel="noreferrer noopener">{item.title}</a>
          <span className="where">{item.site}{item.date ? ` · ${item.date}` : ''}</span>
          {limit === undefined && <p>{item.excerpt}</p>}
        </li>
      ))}
    </ol>
  );
}
