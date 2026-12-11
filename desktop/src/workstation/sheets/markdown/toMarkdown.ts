import type { Sheet } from '../../stage2/types';

/*
 * A sheet's content, written out as the Markdown Streamdown draws: code as a fenced block, a table with its alignment
 * row, each formula as a display block, a diagram as a mermaid fence. Sources are not drawn this way (SheetBody).
 */

/** Formulas in a math sheet: a blank line separates one from the next. */
export function equations(tex: string): string[] {
  return tex.split(/\n\s*\n/).map((part) => part.trim()).filter(Boolean);
}

/** The tag's language name as the highlighter knows it; what it does not know stays plain text. */
const LANGUAGE_IDS: Record<string, string> = {
  shell: 'shellscript', bash: 'shellscript', zsh: 'shellscript', 'c++': 'cpp', 'c#': 'csharp',
  crontab: 'text', plain: 'text', text: 'text', 纯文本: 'text',
};

function languageId(language: string): string {
  const key = language.trim().toLowerCase();
  return LANGUAGE_IDS[key] ?? key.replace(/\s+/g, '');
}

/** A fence longer than any run of backticks inside, so code holding ``` stays one block. */
function fenceFor(text: string): string {
  const longest = Math.max(2, ...(text.match(/`{3,}/g) ?? []).map((run) => run.length));
  return '`'.repeat(longest + 1);
}

/** A cell keeps its inline Markdown (bold, links, `code`); only what would break the row is escaped. */
function cell(text: string): string {
  if (!text.trim()) return '—';
  return text.replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');
}

export function sheetMarkdown(sheet: Exclude<Sheet, { kind: 'sources' }>): string {
  if (sheet.kind === 'code') {
    const text = sheet.text.replace(/\n$/, '');
    const fence = fenceFor(text);
    return `${fence}${languageId(sheet.language)}\n${text}\n${fence}`;
  }
  if (sheet.kind === 'table') {
    const align = sheet.columns.map((_, i) => (sheet.align?.[i] === 'right' ? '---:' : ':---'));
    const row = (cells: string[]) => `| ${cells.map(cell).join(' | ')} |`;
    return [row(sheet.columns), `| ${align.join(' | ')} |`, ...sheet.rows.map(row)].join('\n');
  }
  if (sheet.kind === 'math') return equations(sheet.tex).map((formula) => `$$\n${formula}\n$$`).join('\n\n');
  const fence = fenceFor(sheet.source);
  return `${fence}mermaid\n${sheet.source.replace(/\n$/, '')}\n${fence}`;
}
