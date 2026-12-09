/*
 * The three names @streamdown/code takes from 'shiki', with the languages cut to the ones a sheet is likely to hold.
 * The full set ships ~240 grammars (about 8 MB) in the installer; these load one by one, the first time a sheet uses
 * them. Wired in by shikiLitePlugin for @streamdown/code's import only, so nothing else sees a smaller shiki.
 */
import { createBundledHighlighter } from 'shiki/core';
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript';
import type { DynamicImportLanguageRegistration } from 'shiki/core';

interface LanguageInfo {
  id: string;
  name: string;
  aliases?: string[];
  import: DynamicImportLanguageRegistration;
}

export const bundledLanguagesInfo: LanguageInfo[] = [
  { id: 'typescript', name: 'TypeScript', aliases: ['ts', 'mts', 'cts'], import: () => import('@shikijs/langs/typescript') },
  { id: 'tsx', name: 'TSX', import: () => import('@shikijs/langs/tsx') },
  { id: 'javascript', name: 'JavaScript', aliases: ['js', 'mjs', 'cjs'], import: () => import('@shikijs/langs/javascript') },
  { id: 'jsx', name: 'JSX', import: () => import('@shikijs/langs/jsx') },
  { id: 'python', name: 'Python', aliases: ['py'], import: () => import('@shikijs/langs/python') },
  { id: 'rust', name: 'Rust', aliases: ['rs'], import: () => import('@shikijs/langs/rust') },
  { id: 'go', name: 'Go', import: () => import('@shikijs/langs/go') },
  { id: 'java', name: 'Java', import: () => import('@shikijs/langs/java') },
  { id: 'c', name: 'C', import: () => import('@shikijs/langs/c') },
  { id: 'cpp', name: 'C++', aliases: ['c++'], import: () => import('@shikijs/langs/cpp') },
  { id: 'csharp', name: 'C#', aliases: ['cs', 'c#'], import: () => import('@shikijs/langs/csharp') },
  { id: 'json', name: 'JSON', import: () => import('@shikijs/langs/json') },
  { id: 'yaml', name: 'YAML', aliases: ['yml'], import: () => import('@shikijs/langs/yaml') },
  { id: 'toml', name: 'TOML', import: () => import('@shikijs/langs/toml') },
  { id: 'shellscript', name: 'Shell', aliases: ['bash', 'sh', 'shell', 'zsh'], import: () => import('@shikijs/langs/shellscript') },
  { id: 'powershell', name: 'PowerShell', aliases: ['ps', 'ps1'], import: () => import('@shikijs/langs/powershell') },
  { id: 'html', name: 'HTML', import: () => import('@shikijs/langs/html') },
  { id: 'css', name: 'CSS', import: () => import('@shikijs/langs/css') },
  { id: 'sql', name: 'SQL', import: () => import('@shikijs/langs/sql') },
  { id: 'markdown', name: 'Markdown', aliases: ['md'], import: () => import('@shikijs/langs/markdown') },
  { id: 'diff', name: 'Diff', import: () => import('@shikijs/langs/diff') },
  { id: 'latex', name: 'LaTeX', aliases: ['tex'], import: () => import('@shikijs/langs/latex') },
];

export const bundledLanguages = Object.fromEntries(bundledLanguagesInfo.map((info) => [info.id, info.import]));

export const createHighlighter = createBundledHighlighter({
  langs: bundledLanguages,
  themes: {},
  engine: () => createJavaScriptRegexEngine({ forgiving: true }),
});
