import type { CSSProperties } from 'react';
import './tornWord.css';

/** β's page title comes in over a bad signal: three outlines of it stand apart, a strip of them tears sideways twice, they
 *  come together, slip once more and hold, and the word is inked. */
export function TornWord({ text }: { text: string }) {
  return (
    <span className="ws2-torn">
      <span className="ws2-sr-only">{text}</span>
      {[...text].map((c, i) => (
        <span key={i} aria-hidden="true" className="ch" style={{ '--i': i } as CSSProperties}>
          {c}<i className="far" data-ch={c} /><i className="near" data-ch={c} /><i className="own" data-ch={c} />
        </span>
      ))}
    </span>
  );
}
