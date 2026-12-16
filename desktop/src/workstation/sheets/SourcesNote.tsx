import { useId, useState, type CSSProperties } from 'react';
import type { SourcesSheet } from '../stage2/types';
import { OutLink } from './OutLink';
import './sources.css';

/**
 * What she looked up for a reply, said as a footnote under it (U 12-09, decision 2A: no web switch on the composer;
 * with a search service set up she decides for herself, and afterwards the reply says「查了 N 个来源」). Folded it is
 * one quiet line beside the memory marks; unfolded, the sources in the order she read them: title, site, date and
 * the line she took from it. Links open outside the app, and only http(s) ones are links (OutLink).
 */
export function SourcesNote({ sheet }: { sheet: SourcesSheet }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const n = sheet.items.length;
  if (!n) return null;
  return (
    <div className={`ws2-sources${open ? ' is-open' : ''}`}>
      <button
        type="button"
        className="ws2-sources-key"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen((was) => !was)}
      >
        <svg viewBox="0 0 14 14" aria-hidden="true"><circle cx="7" cy="7" r="5.2" /><ellipse cx="7" cy="7" rx="2.2" ry="5.2" /><path d="M1.9 5.3h10.2M1.9 8.7h10.2" /></svg>
        <span>查了 {n} 个来源</span>
        {sheet.via && <small>经 {sheet.via}</small>}
        <span className="caret" aria-hidden="true">▾</span>
      </button>
      <ol id={listId} className="ws2-sources-list" hidden={!open} aria-label={`查到的来源：${sheet.query}`}>
        {sheet.items.map((item, i) => (
          <li key={item.url} style={{ '--i': i } as CSSProperties}>
            <span className="n" aria-hidden="true">{String(i + 1).padStart(2, '0')}</span>
            <OutLink url={item.url}>{item.title}</OutLink>
            <small>{item.site}{item.date ? ` · ${item.date}` : ''}</small>
            <q>{item.excerpt}</q>
          </li>
        ))}
      </ol>
    </div>
  );
}
