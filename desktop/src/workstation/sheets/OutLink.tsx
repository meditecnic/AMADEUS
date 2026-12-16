import type { ReactNode } from 'react';
import { openExternal } from '../shell';

export function webAddress(url: unknown): string | null {
  if (typeof url !== 'string') return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch {
    return null;
  }
}

export function OutLink({ url, children }: { url: unknown; children: ReactNode }) {
  const href = webAddress(url);
  if (!href) return <span className="ws2-out-plain">{children}</span>;
  return (
    <a href={href} rel="noreferrer noopener" onClick={(event) => {
      event.preventDefault();
      void openExternal(href).catch(() => undefined);
    }}>{children}</a>
  );
}
