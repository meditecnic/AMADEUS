import { useEffect, useMemo, useRef, useState } from 'react';
import { Streamdown, defaultRehypePlugins, type Components, type MermaidErrorComponentProps, type StreamdownTranslations } from 'streamdown';
import type { Pluggable } from 'unified';
import { createCodePlugin } from '@streamdown/code';
import { math } from '@streamdown/math';
import { cjk } from '@streamdown/cjk';
import { createCssVariablesTheme } from 'shiki/core';
import 'katex/dist/katex.min.css';
import { lazyMermaid } from './lazyMermaid';
import { OutLink } from '../OutLink';
import './sheetMarkdown.css';

/*
 * The inside of a code, table, formula or diagram sheet, drawn by Streamdown (vercel/streamdown, pinned): Shiki for
 * code, KaTeX for formulas, Mermaid for diagrams, GFM tables, CJK-aware emphasis. Loaded only once a sheet is on
 * screen (SheetBody lazy-loads this file). It draws no keys of its own (copy, download, fullscreen): the slip and the
 * desk have theirs. Every colour comes from the sheet's palette in sheets.css, so SG and β need no second theme: the
 * code theme hands each token a CSS variable, and the diagram reads the same variables off the page when drawn.
 */

const codeTheme = createCssVariablesTheme({ name: 'amadeus-sheet', variablePrefix: '--shiki-', fontStyle: true });
const plugins = { code: createCodePlugin({ themes: [codeTheme, codeTheme] }), math, cjk, mermaid: lazyMermaid() };

/** Just enough of a hast tree to walk it. */
interface HastNode { type: string; tagName?: string; properties?: Record<string, unknown>; children?: HastNode[] }

/**
 * A table's first column names its row (A, B, …): each body row's first cell becomes a row header, so a screen reader
 * says which row a number belongs to. GFM has no row headers of its own.
 */
function rowHeaders() {
  const walk = (node: HastNode, inBody: boolean) => {
    if (node.type === 'element' && node.tagName === 'tr' && inBody) {
      const first = node.children?.find((child) => child.type === 'element');
      if (first?.tagName === 'td') {
        first.tagName = 'th';
        first.properties = { ...first.properties, scope: 'row' };
      }
      return;
    }
    for (const child of node.children ?? []) walk(child, inBody || (node.type === 'element' && node.tagName === 'tbody'));
  };
  return (tree: HastNode) => { walk(tree, false); };
}

// Streamdown's own (raw HTML, sanitize, harden) first: the prop replaces them, so they are carried over. Harden is
// narrowed so a sheet loads no image from anywhere (its alt text stays); links are left to OutLink, http(s) only.
function narrowed([name, plugin]: [string, Pluggable]): Pluggable {
  if (name !== 'harden' || !Array.isArray(plugin)) return plugin;
  const [harden, options] = plugin as [unknown, Record<string, unknown>];
  return [harden, { ...options, allowedImagePrefixes: [], allowDataImages: false, imageBlockPolicy: 'text-only' }] as Pluggable;
}
const rehypePlugins = [...Object.entries(defaultRehypePlugins).map(narrowed), rowHeaders];

const translations: Partial<StreamdownTranslations> = {
  mermaidAriaLabel: '流程图',
  errorMermaid: '这张图画不出来',
  openExternalLink: '打开外部链接',
  close: '关闭',
};

function DiagramError({ chart }: MermaidErrorComponentProps) {
  return (
    <div className="ws2-md-diagram-error" role="note">
      <p>这张图画不出来，下面是原文。</p>
      <pre>{chart}</pre>
    </div>
  );
}

type Inks = Record<string, string>;

/** The diagram's colours, read off the sheet's own variables (Mermaid wants real colours, not var()). */
function readInks(el: Element): Inks {
  const css = getComputedStyle(el);
  const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
  const ink = v('--ws-ink', '#ecebe7');
  return {
    fontFamily: v('--ws-mono', 'monospace'),
    fontSize: '13px',
    primaryColor: v('--sheet-node', '#12161a'),
    primaryTextColor: ink,
    primaryBorderColor: v('--sheet-node-edge', '#9fd3ec'),
    secondaryColor: v('--sheet-node', '#12161a'),
    tertiaryColor: v('--sheet-node', '#12161a'),
    lineColor: v('--sheet-line', '#e58f8a'),
    textColor: ink,
    edgeLabelBackground: v('--sheet-node', '#12161a'),
    background: 'transparent',
  };
}

/** Re-read the inks when the worldline flips under an open sheet. */
function useInks(ref: React.RefObject<HTMLDivElement | null>): Inks | null {
  const [inks, setInks] = useState<Inks | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setInks((before) => {
      const next = readInks(el);
      return before && JSON.stringify(before) === JSON.stringify(next) ? before : next;
    });
    read();
    const root = el.closest('[data-wl]');
    if (!root || typeof MutationObserver === 'undefined') return;
    const watch = new MutationObserver(read);
    watch.observe(root, { attributes: true, attributeFilter: ['data-wl'] });
    return () => watch.disconnect();
  }, [ref]);
  return inks;
}

export default function SheetMarkdown({ markdown, kind, caption, wrap = false }: {
  markdown: string;
  kind: 'code' | 'table' | 'math' | 'diagram';
  /** A table's name, read out before its rows. */
  caption?: string;
  wrap?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const inks = useInks(ref);
  const components = useMemo<Components>(() => ({
    table: ({ children }) => (
      <table className="ws2-md-table">
        {caption && <caption className="ws2-vh">{caption}</caption>}
        {children}
      </table>
    ),
    a: ({ href, children }) => <OutLink url={href}>{children}</OutLink>,
  }), [caption]);
  const mermaid = useMemo(() => ({ config: { theme: 'base', themeVariables: inks ?? {} }, errorComponent: DiagramError }), [inks]);

  return (
    <div ref={ref} className={`ws2-md is-${kind}${wrap ? ' is-wrap' : ''}`}>
      {/* A diagram waits for its colours, so it is drawn once, in the worldline's inks. */}
      {(kind !== 'diagram' || inks) && (
        <Streamdown
          prefix="sd"
          mode="static"
          plugins={plugins}
          shikiTheme={[codeTheme, codeTheme]}
          controls={false}
          lineNumbers
          codeBlockMaxHeight={0}
          tableMaxHeight={0}
          linkSafety={{ enabled: false }}
          rehypePlugins={rehypePlugins}
          translations={translations}
          components={components}
          mermaid={mermaid as never}
        >
          {markdown}
        </Streamdown>
      )}
    </div>
  );
}
